"""fake_xr_client — 합성 궤적을 A2 프로토콜로 송신하는 헤드셋 대역 (T-A3 검증용).

canonical_schema.synthetic 궤적을 실시간 WS 스트림으로 래핑한다. 실제
capture.js 와 동일한 wire 포맷을 쓰므로 bridge/recorder 를 헤드셋 없이
end-to-end 검증할 수 있다.

- 라이브 모드: `t_xr_ns = time.monotonic_ns() + clock_offset_ns` (가짜 XR 클럭).
  sync_ping 에 즉시 sync_pong 응답 → clock_sync.json 의 오프셋 복원 검증 가능.
- 레코드 모드(--record): 네트워크 없이 결정론적 메시지 시퀀스를 jsonl 로 덤프
  (T-A2 stream_stats fixture 생성).

실행:
    python3 -m tools.fake_xr_client --url ws://127.0.0.1:8765/ws --seconds 30
    python3 -m tools.fake_xr_client --record /tmp/stream.jsonl --seconds 5
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Iterator, Optional

import aiohttp

from canonical_schema.synthetic import SyntheticSpec, trajectory

APP_VERSION = "fake_xr_client/0.1"


def _frame_msg(data: dict, k: int, t_xr_ns: int) -> dict:
    """trajectory 인덱스 k → A2 frame 메시지."""
    def pq(a7):
        return {"p": [round(float(v), 6) for v in a7[:3]],
                "q": [round(float(v), 6) for v in a7[3:]]}

    wrist = {}
    hands = {}
    for side in ("left", "right"):
        tracked = bool(data["hand_tracked"][side][k])
        w = data["wrist_" + side][k]
        if tracked:
            wrist[side] = {**pq(w), "valid": True}
            joints = data["hand_" + side][k]
            hands[side] = [{"j": j, **pq(joints[j]), "r": 0.008}
                           for j in range(25)]
        else:
            wrist[side] = {"p": None, "q": None, "valid": False}
            hands[side] = None
    return {
        "type": "frame",
        "t_xr_ns": int(t_xr_ns),
        "head": pq(data["head"][k]),
        "wrist": wrist,
        "hands": hands,
        "pinch": {"left": round(float(data["pinch_left"][k]), 4),
                  "right": round(float(data["pinch_right"][k]), 4)},
        "pinch_raw": {"left": round(float(data["pinch_raw_left"][k]), 4),
                      "right": round(float(data["pinch_raw_right"][k]), 4)},
    }


def iter_messages(spec: SyntheticSpec) -> "Iterator[dict]":
    """결정론적 메시지 시퀀스 (t_xr_ns = 합성 타임라인). 레코드/fixture 용."""
    data = trajectory(spec)
    yield {"type": "hello", "ua": "synthetic", "app_version": APP_VERSION,
           "t_xr_ns": int(data["t_ns"][0])}
    ev_idx = 0
    events = sorted(data["events"])
    prev_tracked = {"left": True, "right": True}
    for k, t in enumerate(data["t_ns"]):
        t = int(t)
        while ev_idx < len(events) and events[ev_idx][0] <= t:
            et, name, detail = events[ev_idx]
            yield {"type": "event", "t_xr_ns": int(et), "name": name,
                   "detail": detail}
            ev_idx += 1
        for side in ("left", "right"):
            now_tracked = bool(data["hand_tracked"][side][k])
            if prev_tracked[side] and not now_tracked:
                yield {"type": "event", "t_xr_ns": t, "name": "tracking_lost",
                       "detail": {"side": side, "phase": "begin"}}
            elif not prev_tracked[side] and now_tracked:
                yield {"type": "event", "t_xr_ns": t, "name": "tracking_lost",
                       "detail": {"side": side, "phase": "end"}}
            prev_tracked[side] = now_tracked
        yield _frame_msg(data, k, t)


def record_jsonl(path: str, spec: SyntheticSpec) -> int:
    """메시지 시퀀스를 jsonl 로 덤프 → 메시지 수 반환."""
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        for msg in iter_messages(spec):
            f.write(json.dumps(msg) + "\n")
            n += 1
    return n


def _make_synthetic_jpegs(n: int, width: int = 160, height: int = 120
                          ) -> "list[bytes]":
    """프레임 카운터 합성 JPEG (cv2 지연 임포트 — --cam 사용 시에만 필요)."""
    import cv2
    import numpy as np
    out = []
    for i in range(n):
        img = np.full((height, width, 3), 40, dtype=np.uint8)
        cv2.putText(img, str(i), (10, height // 2),
                    cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
        ok, buf = cv2.imencode(".jpg", img)
        assert ok
        out.append(buf.tobytes())
    return out


async def _cam_stream_task(session, cam_url: str, fake_now_ns,
                           cam_fps: float, stop_event: asyncio.Event,
                           stats: dict) -> None:
    """/cam 바이너리 채널로 합성 JPEG 송신 (헤드셋 캠 흉내)."""
    from host.protocol import CAM_SOURCE_FAKE, pack_cam_frame
    jpegs = _make_synthetic_jpegs(30)
    async with session.ws_connect(cam_url, heartbeat=10.0) as ws:
        await ws.send_str(json.dumps({
            "type": "cam_config", "t_xr_ns": fake_now_ns(),
            "width": 160, "height": 120, "fps": cam_fps,
            "ts_source": "fake"}))
        seq = 0
        dt = 1.0 / cam_fps
        while not stop_event.is_set():
            await ws.send_bytes(pack_cam_frame(
                seq, fake_now_ns(), jpegs[seq % len(jpegs)],
                source=CAM_SOURCE_FAKE))
            stats["cam_sent"] += 1
            seq += 1
            await asyncio.sleep(dt)


async def run_fake_client(url: str, spec: SyntheticSpec,
                          speed: float = 1.0,
                          stop_event: Optional[asyncio.Event] = None,
                          cam_url: Optional[str] = None,
                          cam_fps: float = 15.0) -> dict:
    """라이브 송신. 반환: {"sent": n, "pongs": n, "cam_sent": n}.

    speed>1 은 빨리감기 (테스트 단축용 — t_xr_ns 간격은 원래 타임라인 유지).
    cam_url 지정 시 /cam 채널로 합성 JPEG 도 병행 송신 (가짜 XR 클럭 공유
    — pose 와 cam 의 t_ns 가 같은 타임라인임을 e2e 로 검증 가능).
    """
    data = trajectory(spec)
    t_rel_s = (data["t_ns"] - data["t_ns"][0]) / 1e9
    stats = {"sent": 0, "pongs": 0, "cam_sent": 0}

    def fake_now_ns() -> int:
        return time.monotonic_ns() + spec.clock_offset_ns

    async with aiohttp.ClientSession() as session:
        cam_stop = asyncio.Event()
        cam_task = None
        if cam_url:
            cam_task = asyncio.create_task(_cam_stream_task(
                session, cam_url, fake_now_ns, cam_fps, cam_stop, stats))
        async with session.ws_connect(url, heartbeat=10.0) as ws:
            await ws.send_str(json.dumps(
                {"type": "hello", "ua": "synthetic",
                 "app_version": APP_VERSION, "t_xr_ns": fake_now_ns()}))

            async def pong_loop():
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    doc = json.loads(msg.data)
                    if doc.get("type") == "sync_ping":
                        await ws.send_str(json.dumps({
                            "type": "sync_pong",
                            "t_xr_ns": fake_now_ns(),
                            "nonce": doc.get("nonce")}))
                        stats["pongs"] += 1

            listener = asyncio.create_task(pong_loop())
            t_wall0 = time.monotonic()
            prev_tracked = {"left": True, "right": True}
            try:
                for k in range(len(t_rel_s)):
                    if stop_event is not None and stop_event.is_set():
                        break
                    target = t_wall0 + t_rel_s[k] / speed
                    delay = target - time.monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    t = fake_now_ns()
                    for side in ("left", "right"):
                        now_tracked = bool(data["hand_tracked"][side][k])
                        if prev_tracked[side] != now_tracked:
                            await ws.send_str(json.dumps({
                                "type": "event", "t_xr_ns": t,
                                "name": "tracking_lost",
                                "detail": {"side": side,
                                           "phase": "end" if now_tracked
                                           else "begin"}}))
                        prev_tracked[side] = now_tracked
                    await ws.send_str(json.dumps(_frame_msg(data, k, t)))
                    stats["sent"] += 1
                # 스펙에 명시된 이벤트 (tracking_reset 등)
                for (_, name, detail) in data["events"]:
                    await ws.send_str(json.dumps({
                        "type": "event", "t_xr_ns": fake_now_ns(),
                        "name": name, "detail": detail}))
            finally:
                listener.cancel()
        if cam_task is not None:
            cam_stop.set()
            try:
                await asyncio.wait_for(cam_task, timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                cam_task.cancel()
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description="합성 A2 스트림 클라이언트")
    ap.add_argument("--url", default="ws://127.0.0.1:8765/ws")
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--hz", type=float, default=72.0)
    ap.add_argument("--offset-ms", type=float, default=0.0,
                    help="가짜 XR 클럭 오프셋 (동기 검증용)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--record", default=None, help="jsonl 덤프 경로 (송신 안 함)")
    ap.add_argument("--cam", action="store_true",
                    help="/cam 채널로 합성 JPEG 병행 송신 (헤드셋 캠 흉내)")
    ap.add_argument("--cam-fps", type=float, default=15.0)
    args = ap.parse_args()

    spec = SyntheticSpec(duration_s=args.seconds, hz=args.hz, seed=args.seed,
                         clock_offset_ns=int(args.offset_ms * 1e6))
    if args.record:
        n = record_jsonl(args.record, spec)
        print("recorded %d messages → %s" % (n, args.record))
        return
    cam_url = args.url.replace("/ws", "/cam") if args.cam else None
    stats = asyncio.run(run_fake_client(args.url, spec, cam_url=cam_url,
                                        cam_fps=args.cam_fps))
    print("sent=%d pongs=%d cam_sent=%d"
          % (stats["sent"], stats["pongs"], stats["cam_sent"]))


if __name__ == "__main__":
    main()
