"""demo_synthetic — 헤드셋 없는 end-to-end 데모 (T-A3 체인 검증).

한 프로세스 안에서:
    recorder(스레드) + bridge(asyncio) 기동
    → session start → fake_xr_client 로 합성 A2 스트림 N초 송신
    → session stop → 인라인 QC 요약 출력 (+ HTML 리포트 생성 시도)

실행:
    python3 -m tools.demo_synthetic [--seconds 30] [--hz 72] [--out data/episodes]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import threading

from canonical_schema.synthetic import SyntheticSpec

from host.bridge import Bridge
from host.config import CaptureConfig
from host.recorder import Recorder
from host.session_manager import cmd_start, request
from tools.fake_xr_client import run_fake_client


async def _run(cfg: CaptureConfig, spec: SyntheticSpec) -> dict:
    bridge = Bridge(cfg)
    await bridge.start()
    await asyncio.sleep(0.3)   # ZMQ PUB-SUB 구독 전파 (slow-joiner 회피)
    url = "ws://127.0.0.1:%d/ws" % bridge.ws_port
    print("[demo] bridge up at %s" % url)
    try:
        # 연결 직후 클럭 동기가 돌 시간을 확보하려고 start 를 클라이언트
        # 접속 뒤에 하는 대신, 실전과 동일하게 start 먼저 → 스트림 수신
        started = cmd_start(cfg, task="pick_and_place", operator="demo",
                            hints=True, notes="demo_synthetic")
        print("[demo] start:", json.dumps(started, ensure_ascii=False))
        if not started.get("ok"):
            return started

        cam_url = "ws://127.0.0.1:%d/cam" % bridge.ws_port
        stats = await run_fake_client(url, spec, cam_url=cam_url,
                                      cam_fps=15.0)
        print("[demo] fake client done: %s" % stats)
        await asyncio.sleep(0.5)

        stopped = request({"cmd": "stop"}, cfg, timeout_s=30.0)
        return stopped
    finally:
        await bridge.stop()


def main() -> None:
    import logging
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="헤드셋 없는 E2E 데모")
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--hz", type=float, default=72.0)
    ap.add_argument("--offset-ms", type=float, default=42.0)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    cfg = CaptureConfig().with_overrides(data_dir=args.out)
    spec = SyntheticSpec(duration_s=args.seconds, hz=args.hz,
                         clock_offset_ns=int(args.offset_ms * 1e6),
                         hand_loss_windows={"left": [(args.seconds * 0.4,
                                                      args.seconds * 0.5)]})

    recorder = Recorder(cfg)
    th = threading.Thread(target=recorder.run, daemon=True)
    th.start()

    try:
        result = asyncio.run(_run(cfg, spec))
    finally:
        recorder.stop()
        th.join(timeout=3.0)

    print("\n[demo] === 결과 ===")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if result.get("ok") and result.get("path"):
        print("\n[demo] 검증: passed=%s" % result["passed"])
        print("[demo] 에피소드: %s" % result["path"])
        try:
            from host.qc import write_html_report
            out = write_html_report(result["path"])
            print("[demo] QC HTML 리포트: %s" % out)
        except ImportError:
            print("[demo] (host.qc 미구현/미설치 — HTML 리포트 생략)")
        print("[demo] 수동 확인: python3 -m host.qc %s" % result["path"])


if __name__ == "__main__":
    main()
