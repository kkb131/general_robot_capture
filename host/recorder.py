"""recorder — ZMQ SUB → canonical_schema 기록 (스펙 T-A3), 에피소드 소유자.

토폴로지:
    bridge PUB(frame/event/sync) → SUB(여기)
    session_manager REQ → REP(여기, 제어: start/stop/mark/status/abort)

설계 결정:
- 에피소드 라이프사이클(ID 생성/flush/finalize/복구)은 전부 이 프로세스가
  소유한다. session_manager 는 무상태 CLI (REQ 한 발씩).
- pose 의 t_ns 는 **XR 디바이스 클럭**(t_xr_ns) — 마스터 P3. 호스트 클럭과의
  관계는 clock_sync.json 이 담당 (부호: t_host_ns = t_xr_ns - offset_ns).
- 클럭 동기 추정은 armed 여부와 무관하게 최신값을 캐시 → start 시 seed.
  (bridge 는 WS 연결 직후 동기를 돌리므로 에피소드 시작 전에 이미 존재)
- 크래시 안전: EpisodeWriter 의 부분 flush(10s) + 기동 시 recover_all().
- stop 응답에 인라인 validator 요약 포함 → 수집 현장에서 즉시 QC 판정.

실행: python3 -m host.recorder [--out data/episodes] [--cam uvc:0|realsense]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Optional

import zmq

from canonical_schema import Episode, EpisodeWriter
from . import protocol
from .cam_recorder import HeadsetCamSink
from .config import CaptureConfig

log = logging.getLogger("recorder")


def _device_model_from_ua(ua: str) -> str:
    """User-Agent → 헤드셋 모델 추정 (실측: Quest 3 UA 에 'Quest 3' 포함)."""
    for token, model in (("Quest 3S", "Meta Quest 3S"),
                         ("Quest 3", "Meta Quest 3"),
                         ("Quest", "Meta Quest"),
                         ("SM-I610", "Galaxy XR"),
                         ("Android XR", "Galaxy XR")):
        if token in ua:
            return model
    return "unknown-headset"


def _port_holder(endpoint: str) -> str:
    """tcp://host:port 점유 프로세스 조회 (ss -tlnp) — 에러 안내용."""
    try:
        port = endpoint.rsplit(":", 1)[1]
        out = subprocess.check_output(["ss", "-tlnp"], text=True,
                                      stderr=subprocess.DEVNULL)
        for line in out.splitlines():
            if ":" + port + " " in line and "LISTEN" in line:
                return line.strip()
    except (subprocess.SubprocessError, OSError, IndexError):
        pass
    return "(조회 실패 — ss -tlnp | grep %s 로 직접 확인)" % endpoint


def _capture_env_commit() -> str:
    env = os.environ.get("CAPTURE_ENV_COMMIT")
    if env:
        return env
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parent, text=True,
            stderr=subprocess.DEVNULL).strip()
    except (subprocess.SubprocessError, OSError):
        return "unknown"


class Recorder:
    def __init__(self, cfg: Optional[CaptureConfig] = None, cam=None):
        self.cfg = cfg or CaptureConfig()
        self.cam = cam                       # 외부 카메라 CamRecorder (선택)
        # 헤드셋 전면 카메라 싱크 (topic `cam` 소비). 외부 캠이 ego_main 을
        # 점유하면(폴백 역할) 헤드셋 스트림은 ego_headset 으로 비켜간다.
        sink_name = "ego_main"
        if cam is not None and getattr(cam, "stream_name", "") == "ego_main":
            sink_name = "ego_headset"
            log.warning("외부 캠이 ego_main 점유 — 헤드셋 캠은 ego_headset 으로 기록")
        self.headset_cam = HeadsetCamSink(stream_name=sink_name)
        self._writer: Optional[EpisodeWriter] = None
        self._device_info: dict = {}
        self._latest_sync: Optional[dict] = None
        self._last_camera_probe: Optional[dict] = None
        self._ring: "deque[tuple[int, str]]" = deque(maxlen=8192)
        self._last_frame_host_ns: Optional[int] = None
        self._last_cam_host_ns: Optional[int] = None
        self._stop_flag = threading.Event()
        self._frames_recorded = 0

    # ── 메인 루프 ───────────────────────────────────────────────────────
    def run(self) -> None:
        recovered = EpisodeWriter.recover_all(self.cfg.data_dir)
        for p in recovered:
            log.warning("recovered leftover episode → %s", p)

        ctx = zmq.Context.instance()
        sub = ctx.socket(zmq.SUB)
        sub.connect(self.cfg.zmq_data)
        sub.setsockopt(zmq.SUBSCRIBE, b"")
        rep = ctx.socket(zmq.REP)
        try:
            rep.bind(self.cfg.zmq_ctrl)
        except zmq.ZMQError as e:
            log.error(
                "제어 포트 bind 실패 (%s): %s\n"
                "  ── 이 포트(5557)는 recorder 전용입니다. bridge 는 8765/5556\n"
                "     만 사용하므로 점유자는 이전 recorder/demo_synthetic 잔존\n"
                "     프로세스입니다. 현재 점유자:\n"
                "  %s\n"
                "  → 해당 pid 를 kill 후 재시도하거나 --ctrl 로 다른 포트 지정.",
                self.cfg.zmq_ctrl, e, _port_holder(self.cfg.zmq_ctrl))
            sub.close(0)
            rep.close(0)
            raise SystemExit(1)
        poller = zmq.Poller()
        poller.register(sub, zmq.POLLIN)
        poller.register(rep, zmq.POLLIN)
        log.info("recorder up: SUB %s, REP %s, out=%s",
                 self.cfg.zmq_data, self.cfg.zmq_ctrl, self.cfg.data_dir)

        try:
            while not self._stop_flag.is_set():
                socks = dict(poller.poll(timeout=100))
                if sub in socks:
                    # 밀린 메시지 일괄 드레인 (cam 은 3-part, 나머지 2-part)
                    while True:
                        try:
                            parts = sub.recv_multipart(zmq.NOBLOCK)
                        except zmq.Again:
                            break
                        topic = parts[0].decode()
                        if topic == "cam":
                            self._on_cam(json.loads(parts[1]), parts[2])
                        else:
                            self._on_message(topic, json.loads(parts[1]))
                if rep in socks:
                    req = rep.recv_json()
                    rep.send_json(self._handle_ctrl(req))
                if self._writer is not None:
                    self._writer.maybe_flush()
        finally:
            if self._writer is not None:
                log.warning("shutdown while recording — aborting to quarantine")
                self._abort()
            sub.close(0)
            rep.close(0)

    def stop(self) -> None:
        self._stop_flag.set()

    # ── 데이터 경로 ─────────────────────────────────────────────────────
    def _on_message(self, topic: str, doc: dict) -> None:
        if topic == "state":
            # bridge 의 1회성 정보 캐시 재발행 — 캐시 갱신 전용
            # (events.jsonl 에는 기록하지 않는다)
            hello = doc.get("client_hello")
            if hello and not self._device_info:
                detail = hello.get("detail") or {}
                ua = detail.get("ua", "")
                self._device_info = {
                    "model": _device_model_from_ua(ua),
                    "ua": ua,
                    "app_version": detail.get("app_version", "")}
            probe = doc.get("camera_probe")
            if probe and self._last_camera_probe is None:
                self._last_camera_probe = probe
            cam_cfg = doc.get("cam_config")
            if cam_cfg:
                self.headset_cam.on_config(cam_cfg)
            est = doc.get("sync")
            if est and self._latest_sync is None:
                self._latest_sync = est
            return
        if topic == "frame":
            t_host = doc.get("t_host_ns")
            if isinstance(t_host, int):
                self._last_frame_host_ns = t_host
                self._ring.append((t_host, "frame"))
            if self._writer is not None:
                self._record_frame(doc)
        elif topic == "event":
            self._on_event(doc)
        elif topic == "sync":
            est = doc.get("estimate")
            if est:
                self._latest_sync = est
                if self._writer is not None:
                    self._writer.add_clock_sync_estimate(est)

    def _on_cam(self, meta: dict, jpeg: bytes) -> None:
        t_host = meta.get("t_host_ns")
        if isinstance(t_host, int):
            self._last_cam_host_ns = t_host
            self._ring.append((t_host, "cam"))
        if self._writer is not None:
            self.headset_cam.on_frame(meta, jpeg)

    def _record_frame(self, doc: dict) -> None:
        errs = protocol.validate_frame(doc)
        if errs:
            log.warning("malformed frame dropped: %s", errs[:3])
            return
        w = self._writer
        t = int(doc["t_xr_ns"])
        hp, hq = protocol.parse_head(doc)
        w.append_pose("head", t, hp, hq, True)
        for side in ("left", "right"):
            p, q, valid = protocol.parse_wrist(doc, side)
            w.append_pose("wrist_" + side, t, p, q, valid)
            hand = protocol.parse_hand(doc, side)
            if hand is not None:
                joints7, valid25, radius25 = hand
                w.append_hand("hand_" + side, t, joints7, valid25, radius25)
        pl, pr, rl, rr = protocol.parse_pinch(doc)
        w.append_grasp(t, pl, pr, rl, rr)
        self._frames_recorded += 1

    def _on_event(self, doc: dict) -> None:
        name = doc.get("name", "")
        if name == "client_hello":
            detail = doc.get("detail") or {}
            ua = detail.get("ua", "")
            self._device_info = {"model": _device_model_from_ua(ua),
                                 "ua": ua,
                                 "app_version": detail.get("app_version", "")}
        elif name == "camera_probe":
            # 프로브는 보통 start 이전 발생 → 캐시 후 _start 에서 재기록
            self._last_camera_probe = doc
        elif name == "cam_config":
            self.headset_cam.on_config(doc)
        if self._writer is None:
            return
        t_xr = doc.get("t_xr_ns")
        if isinstance(t_xr, int):
            t_ns, clock = t_xr, "xr"
        else:
            t_ns, clock = int(doc.get("t_host_ns") or
                              time.monotonic_ns()), "host"
        self._writer.append_event(
            name or "unknown", t_ns, clock=clock,
            t_host_ns=doc.get("t_host_ns"), detail=doc.get("detail", ""),
            source=doc.get("source", "xr_client"))

    # ── 제어 (REP) ──────────────────────────────────────────────────────
    def _handle_ctrl(self, req: dict) -> dict:
        cmd = req.get("cmd")
        try:
            if cmd == "start":
                return self._start(req)
            if cmd == "stop":
                return self._finalize(status=req.get("status", "completed"))
            if cmd == "abort":
                return self._abort()
            if cmd == "mark":
                return self._mark(req)
            if cmd == "status":
                return self._status()
            return {"ok": False, "error": "unknown cmd %r" % cmd}
        except Exception as e:            # REP 는 반드시 응답해야 함
            log.exception("ctrl %r failed", cmd)
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}

    def _start(self, req: dict) -> dict:
        if self._writer is not None:
            return {"ok": False, "error": "already recording %s"
                    % self._writer.episode_id}
        meta = {
            "task_label": req.get("task_label", "freeform"),
            "device": self._device_info or {"model": "unknown"},
            "capture_env": _capture_env_commit(),
            "operator_id": req.get("operator_id", ""),
            "notes": req.get("notes", ""),
        }
        if req.get("start_hint"):
            meta["start_hint"] = req["start_hint"]
        if self._last_camera_probe:
            # 프로브 요약을 metadata.device.camera 로 (ADR/QC 참조용)
            detail = self._last_camera_probe.get("detail") or {}
            gum = detail.get("gum") or {}
            meta["device"] = dict(meta["device"])
            meta["device"]["camera"] = {
                "phase": detail.get("phase"),
                "gum_ok": gum.get("ok"),
                "label": gum.get("label"),
                "ts_source": detail.get("ts_source"),
            }
        self._writer = EpisodeWriter(
            self.cfg.data_dir, metadata=meta,
            flush_interval_s=self.cfg.flush_interval_s)
        self._frames_recorded = 0
        if self._latest_sync:
            self._writer.add_clock_sync_estimate(self._latest_sync)
        self._writer.append_event("episode_start", time.monotonic_ns(),
                                  clock="host", detail=req.get("task_label", ""),
                                  source="recorder")
        if self._last_camera_probe:
            # start 이전에 발생한 프로브 증거를 이 에피소드에 재기록 (T-A6 ADR)
            p = self._last_camera_probe
            self._writer.append_event(
                "camera_probe",
                int(p.get("t_xr_ns") or p.get("t_host_ns")
                    or time.monotonic_ns()),
                clock="xr" if p.get("t_xr_ns") else "host",
                t_host_ns=p.get("t_host_ns"),
                detail=p.get("detail", ""), source="xr_client")
        self.headset_cam.start(self._writer.path)
        if self.cam is not None:
            self.cam.start(self._writer.path)
        log.info("episode started: %s", self._writer.episode_id)
        # 시작 시점 수신 상태 — 0Hz 면 클라이언트가 세션 미진입 상태
        st = self._status()
        return {"ok": True, "episode_id": self._writer.episode_id,
                "path": str(self._writer.path),
                "rx_hz": st["rx_hz"], "cam_rx_hz": st["cam_rx_hz"],
                "clock_synced": self._latest_sync is not None}

    def _finalize(self, status: str = "completed") -> dict:
        if self._writer is None:
            return {"ok": False, "error": "not recording"}
        cam_report = None
        if self.cam is not None:
            cam_report = self.cam.stop()
        headset_report = self.headset_cam.stop()
        self._writer.append_event("episode_stop", time.monotonic_ns(),
                                  clock="host", detail=status,
                                  source="recorder")
        path = self._writer.finalize(status=status)
        self._writer = None
        # 인라인 QC 요약 — 현장에서 즉시 합격 판정
        report = Episode.load(path).validate()
        summary = {
            s.name: {"n": s.n_samples, "hz": round(s.mean_hz, 1),
                     "drop": round(s.drop_rate, 4)}
            for s in report.streams.values()}
        log.info("episode finalized: %s passed=%s frames=%d cam_frames=%d",
                 path.name, report.passed, self._frames_recorded,
                 headset_report.get("frames", 0))
        return {"ok": True, "path": str(path), "passed": report.passed,
                "errors": report.all_errors(), "warnings": report.warnings,
                "streams": summary, "frames": self._frames_recorded,
                "cam": cam_report, "headset_cam": headset_report}

    def _abort(self) -> dict:
        if self._writer is None:
            return {"ok": False, "error": "not recording"}
        if self.cam is not None:
            self.cam.stop()
        self.headset_cam.stop()
        path = self._writer.abort()
        self._writer = None
        log.info("episode aborted → %s", path)
        return {"ok": True, "path": str(path)}

    def _mark(self, req: dict) -> dict:
        if self._writer is None:
            return {"ok": False, "error": "not recording"}
        name = req.get("name", "user_mark")
        self._writer.append_event("user_mark", time.monotonic_ns(),
                                  clock="host", detail=name,
                                  source="operator")
        return {"ok": True, "marked": name}

    def _status(self) -> dict:
        now = time.monotonic_ns()
        win_ns = int(self.cfg.stats_window_s * 1e9)
        n_win = sum(1 for (t, k) in self._ring
                    if k == "frame" and now - t <= win_ns)
        n_cam = sum(1 for (t, k) in self._ring
                    if k == "cam" and now - t <= win_ns)
        fresh_ms = (None if self._last_frame_host_ns is None
                    else (now - self._last_frame_host_ns) / 1e6)
        cam_fresh_ms = (None if self._last_cam_host_ns is None
                        else (now - self._last_cam_host_ns) / 1e6)
        return {
            "ok": True,
            "recording": self._writer is not None,
            "episode_id": (self._writer.episode_id
                           if self._writer else None),
            "frames_recorded": self._frames_recorded,
            "rx_hz": round(n_win / self.cfg.stats_window_s, 1),
            "cam_rx_hz": round(n_cam / self.cfg.stats_window_s, 1),
            "last_frame_age_ms": (round(fresh_ms, 1)
                                  if fresh_ms is not None else None),
            "last_cam_age_ms": (round(cam_fresh_ms, 1)
                                if cam_fresh_ms is not None else None),
            "camera_probe": (self._last_camera_probe or {}).get("detail"),
            "clock_sync": self._latest_sync,
            "device": self._device_info,
        }


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="episode recorder (T-A3)")
    ap.add_argument("--out", default=None, help="에피소드 저장 루트")
    ap.add_argument("--zmq", default=None, help="bridge PUB endpoint")
    ap.add_argument("--ctrl", default=None, help="제어 REP endpoint")
    ap.add_argument("--cam", default=None,
                    help="uvc:<idx>|realsense[:serial]|file:<path> — 외부 카메라(R1-③)")
    ap.add_argument("--cam-name", default="external",
                    help="외부 카메라 스트림명 (헤드셋 캠 불가 시 ego_main)")
    args = ap.parse_args()

    cfg = CaptureConfig().with_overrides(
        data_dir=args.out, zmq_data=args.zmq, zmq_ctrl=args.ctrl)
    cam = None
    if args.cam:
        from .cam_recorder import make_cam_recorder
        cam = make_cam_recorder(args.cam, stream_name=args.cam_name)
    Recorder(cfg, cam=cam).run()


if __name__ == "__main__":
    main()
