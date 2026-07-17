"""bridge — WS 수신 → t_host_ns 스탬프 → ZMQ PUB (스펙 T-A3).

데이터 흐름 (A0):
    [Galaxy XR capture.js] --WS(8765, adb reverse)--> bridge
        --ZMQ PUB(tcp://127.0.0.1:5556, topic frame/event/sync)--> recorder

책임:
- 수신 즉시 `t_host_ns = time.monotonic_ns()` 부착 (지연 최소화가 목적이므로
  json 파싱보다 먼저 찍는다)
- 클럭 동기(A4): WS 연결 직후 자동 실행 + `resync_period_s` 주기 재실행.
  performance.now() epoch 은 페이지 로드마다 리셋되므로 연결마다 필수.
- 추정 결과는 topic `sync` 로 PUB + P5 요구에 따라 `clock_sync` 이벤트로도 PUB.
- 단일 클라이언트 가정(헤드셋 1대) — 두 번째 연결은 거부.

실행: python3 -m host.bridge [--ws-port 8765] [--zmq tcp://127.0.0.1:5556]
                             [--ssl certs/]   # wss 폴백 (protocol.md 참조)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import ssl
import time
from pathlib import Path
from typing import Optional

import zmq
import zmq.asyncio
from aiohttp import WSMsgType, web

from . import protocol
from .clock_sync import run_sync
from .config import CaptureConfig
from .protocol import CAM_CONFIG, CAM_STATS, EVENT, FRAME, HELLO, SYNC_PONG

log = logging.getLogger("bridge")


class Bridge:
    def __init__(self, cfg: Optional[CaptureConfig] = None,
                 ssl_dir: Optional[str] = None):
        self.cfg = cfg or CaptureConfig()
        self.ssl_dir = ssl_dir
        self.ws_port: Optional[int] = None      # start() 후 실제 포트
        self._ctx: Optional[zmq.asyncio.Context] = None
        self._pub = None
        self._runner: Optional[web.AppRunner] = None
        self._client_ws = None
        self._cam_ws = None                     # /cam 바이너리 클라이언트
        self._pending_pongs: "dict[str, asyncio.Future]" = {}
        self._sync_task: Optional[asyncio.Task] = None
        self._last_sync_est: Optional[dict] = None
        self._last_hello: Optional[dict] = None
        self._last_cam_config: Optional[dict] = None
        self._last_camera_probe: Optional[dict] = None
        self._counts = {"frame": 0, "event": 0, "sync_pong": 0,
                        "cam": 0, "cam_bytes": 0}
        self._stats_task: Optional[asyncio.Task] = None

    # ── lifecycle ───────────────────────────────────────────────────────
    async def start(self) -> None:
        self._ctx = zmq.asyncio.Context()
        self._pub = self._ctx.socket(zmq.PUB)
        self._pub.bind(self.cfg.zmq_data)

        app = web.Application()
        app.router.add_get("/ws", self._ws_handler)
        app.router.add_get("/cam", self._cam_ws_handler)
        app.router.add_get("/healthz", self._healthz)
        self._runner = web.AppRunner(app)
        await self._runner.setup()

        ssl_ctx = None
        if self.ssl_dir:
            d = Path(self.ssl_dir)
            ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ssl_ctx.load_cert_chain(d / "cert.pem", d / "key.pem")

        site = web.TCPSite(self._runner, self.cfg.ws_host, self.cfg.ws_port,
                           ssl_context=ssl_ctx)
        await site.start()
        self.ws_port = site._server.sockets[0].getsockname()[1]
        self._stats_task = asyncio.create_task(self._stats_loop())
        log.info("bridge up: ws%s://%s:%d/ws → PUB %s",
                 "s" if ssl_ctx else "", self.cfg.ws_host, self.ws_port,
                 self.cfg.zmq_data)

    async def stop(self) -> None:
        for t in (self._stats_task, self._sync_task):
            if t:
                t.cancel()
        if self._client_ws is not None:
            await self._client_ws.close()
        if self._cam_ws is not None:
            await self._cam_ws.close()
        if self._runner:
            await self._runner.cleanup()
        if self._pub is not None:
            self._pub.close(0)
        if self._ctx is not None:
            self._ctx.term()

    # ── handlers ────────────────────────────────────────────────────────
    async def _healthz(self, request) -> web.Response:
        return web.json_response({
            "client_connected": self._client_ws is not None,
            "cam_connected": self._cam_ws is not None,
            "last_sync": self._last_sync_est,
            "last_cam_config": self._last_cam_config,
            "last_camera_probe": self._last_camera_probe,
            "counts": dict(self._counts),
        })

    async def _ws_handler(self, request) -> web.WebSocketResponse:
        if self._client_ws is not None:
            log.warning("second client from %s refused", request.remote)
            return web.Response(status=409, text="already connected")

        ws = web.WebSocketResponse(heartbeat=10.0)
        await ws.prepare(request)
        self._client_ws = ws
        log.info("client connected: %s", request.remote)
        self._sync_task = asyncio.create_task(self._sync_loop(ws))

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                t_host_ns = time.monotonic_ns()   # 파싱 전에 스탬프
                try:
                    doc = json.loads(msg.data)
                except json.JSONDecodeError:
                    log.warning("bad json (%dB) dropped", len(msg.data))
                    continue
                await self._route(doc, t_host_ns)
        finally:
            self._client_ws = None
            if self._sync_task:
                self._sync_task.cancel()
            log.info("client disconnected")
        return ws

    async def _cam_ws_handler(self, request) -> web.WebSocketResponse:
        """헤드셋 전면 카메라 바이너리 채널 (protocol.md §5).

        BINARY: 12B 헤더(ver/source/seq/t_xr_ns) + JPEG → 수신 즉시 t_host_ns
        → ZMQ 3-part [b"cam", meta_json, jpeg].
        TEXT: cam_config/cam_stats → event 토픽으로 재발행 (events.jsonl 행).
        """
        if self._cam_ws is not None:
            log.warning("second cam client from %s refused", request.remote)
            return web.Response(status=409, text="cam already connected")

        ws = web.WebSocketResponse(heartbeat=10.0, max_msg_size=8 * 2 ** 20)
        await ws.prepare(request)
        self._cam_ws = ws
        log.info("cam client connected: %s", request.remote)
        try:
            async for msg in ws:
                t_host_ns = time.monotonic_ns()
                if msg.type == WSMsgType.BINARY:
                    try:
                        frame = protocol.parse_cam_frame(msg.data)
                    except ValueError as e:
                        log.warning("bad cam frame dropped: %s", e)
                        continue
                    self._counts["cam"] += 1
                    self._counts["cam_bytes"] += len(msg.data)
                    meta = {"seq": frame["seq"], "t_xr_ns": frame["t_xr_ns"],
                            "t_host_ns": t_host_ns, "source": frame["source"],
                            "n_bytes": len(frame["jpeg"])}
                    await self._pub.send_multipart(
                        [b"cam", json.dumps(meta).encode(), frame["jpeg"]])
                elif msg.type == WSMsgType.TEXT:
                    try:
                        doc = json.loads(msg.data)
                    except json.JSONDecodeError:
                        continue
                    mtype = doc.get("type")
                    if mtype in (CAM_CONFIG, CAM_STATS):
                        if mtype == CAM_CONFIG:
                            self._last_cam_config = doc
                        ev = {"type": "event", "name": mtype,
                              "t_xr_ns": doc.get("t_xr_ns"),
                              "t_host_ns": t_host_ns,
                              "detail": {k: v for k, v in doc.items()
                                         if k != "type"}}
                        await self._publish("event", ev)
        finally:
            self._cam_ws = None
            log.info("cam client disconnected")
        return ws

    async def _route(self, doc: dict, t_host_ns: int) -> None:
        mtype = doc.get("type")
        if mtype == SYNC_PONG:
            self._counts["sync_pong"] += 1
            fut = self._pending_pongs.pop(doc.get("nonce", ""), None)
            if fut is not None and not fut.done():
                fut.set_result((int(doc["t_xr_ns"]), t_host_ns))
            return
        if mtype == FRAME:
            self._counts["frame"] += 1
            doc["t_host_ns"] = t_host_ns
            await self._publish("frame", doc)
            return
        if mtype == EVENT:
            self._counts["event"] += 1
            doc["t_host_ns"] = t_host_ns
            if doc.get("name") == "camera_probe":
                self._last_camera_probe = doc      # /healthz 진단용
            await self._publish("event", doc)
            return
        if mtype == HELLO:
            ev = {"type": "event", "name": "client_hello",
                  "t_xr_ns": doc.get("t_xr_ns"), "t_host_ns": t_host_ns,
                  "detail": {k: v for k, v in doc.items() if k != "type"}}
            self._last_hello = ev
            await self._publish("event", ev)
            return
        log.warning("unknown message type: %r", mtype)

    async def _publish(self, topic: str, doc: dict) -> None:
        await self._pub.send_multipart(
            [topic.encode(), json.dumps(doc).encode()])

    # ── 클럭 동기 (A4) ──────────────────────────────────────────────────
    async def _sync_loop(self, ws) -> None:
        try:
            while not ws.closed:
                est = await self._run_sync_once(ws)
                if est is not None:
                    est["t_host_ns"] = time.monotonic_ns()
                    self._last_sync_est = est
                    await self._publish("sync", {"type": "sync", "estimate": est})
                    await self._publish("event", {
                        "type": "event", "name": "clock_sync",
                        "t_host_ns": est["t_host_ns"], "detail": est})
                    log.info("clock sync: offset=%.3fms mad=%.3fms rtt_p50=%.1fms",
                             est["offset_ns"] / 1e6, est["offset_mad_ns"] / 1e6,
                             est["rtt_p50_ns"] / 1e6)
                else:
                    log.warning("clock sync failed (insufficient pongs)")
                await asyncio.sleep(self.cfg.resync_period_s)
        except asyncio.CancelledError:
            pass

    async def _run_sync_once(self, ws) -> Optional[dict]:
        async def send_json(doc: dict) -> None:
            await ws.send_str(json.dumps(doc))

        async def wait_pong(nonce: str, timeout_s: float):
            fut = asyncio.get_running_loop().create_future()
            self._pending_pongs[nonce] = fut
            try:
                return await asyncio.wait_for(fut, timeout_s)
            except asyncio.TimeoutError:
                self._pending_pongs.pop(nonce, None)
                return None

        return await run_sync(send_json, wait_pong, time.monotonic_ns,
                              n=self.cfg.sync_n,
                              interval_s=self.cfg.sync_interval_s,
                              timeout_s=self.cfg.sync_timeout_s)

    # ── 진단 + state 재발행 ─────────────────────────────────────────────
    async def _stats_loop(self) -> None:
        """1초 주기 rx 로그 + state_republish_s 주기로 1회성 정보 재발행.

        hello/camera_probe/cam_config 는 페이지 로드 시 한 번만 오므로,
        recorder 가 나중에 (재)시작하면 놓친다. topic `state` 로 캐시를
        주기 재발행해 recorder 가 복구하게 한다 (events.jsonl 에는 기록
        안 됨 — recorder 는 state 를 캐시 갱신에만 사용).
        """
        try:
            prev = dict(self._counts)
            last_state = 0.0
            while True:
                await asyncio.sleep(1.0)
                cur = dict(self._counts)
                d = {k: cur[k] - prev[k] for k in cur}
                prev = cur
                if any(d.values()):
                    log.info("rx/s: frame=%d event=%d pong=%d cam=%d (%.2fMB/s)",
                             d["frame"], d["event"], d["sync_pong"],
                             d["cam"], d["cam_bytes"] / 1e6)
                now = time.monotonic()
                if now - last_state >= self.cfg.state_republish_s:
                    last_state = now
                    state = {"client_hello": self._last_hello,
                             "camera_probe": self._last_camera_probe,
                             "cam_config": self._last_cam_config,
                             "sync": self._last_sync_est}
                    if any(v is not None for v in state.values()):
                        await self._publish("state", {"type": "state",
                                                      **state})
        except asyncio.CancelledError:
            pass


async def _amain(args) -> None:
    cfg = CaptureConfig().with_overrides(
        ws_port=args.ws_port, zmq_data=args.zmq,
        resync_period_s=args.resync_period)
    bridge = Bridge(cfg, ssl_dir=args.ssl)
    await bridge.start()
    try:
        await asyncio.Event().wait()
    finally:
        await bridge.stop()


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="WS → ZMQ PUB bridge (T-A3)")
    ap.add_argument("--ws-port", type=int, default=None)
    ap.add_argument("--zmq", default=None, help="PUB endpoint")
    ap.add_argument("--resync-period", type=float, default=None)
    ap.add_argument("--ssl", default=None,
                    help="cert.pem/key.pem 디렉토리 → wss 서빙")
    args = ap.parse_args()
    try:
        asyncio.run(_amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
