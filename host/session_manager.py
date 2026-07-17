"""session_manager — 에피소드 시작/종료/마킹 CLI (스펙 T-A4).

무상태 설계: 모든 명령은 recorder 의 제어 REP(기본 tcp://127.0.0.1:5557)로의
단발 ZMQ REQ. 상태는 전부 recorder 가 소유하므로 이 CLI 는 아무 때나
죽어도/재시작해도 무방하다.

사용:
    python3 -m host.session_manager start --task pick_and_place \
        --operator op01 --hints on [--notes "..."]
    python3 -m host.session_manager stop
    python3 -m host.session_manager mark fail
    python3 -m host.session_manager status
    python3 -m host.session_manager abort
    python3 -m host.session_manager repl     # 대화형 (s/x/f/i/q)

P7 시작 힌트: --hints on 이면 시작 위치/접근 각도/거리 무작위 조합을
생성·표시하고 metadata.start_hint 로 기록한다. 관측 조건부 정책의 성립
조건("초기 관측이 학습 분포 안")을 위해 에피소드마다 초기 조건을 다양화.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from typing import Optional

import zmq

from canonical_schema import TASK_LABELS
from .config import CaptureConfig

# P7 랜덤 시작 힌트 요소
HINT_SIDES = ("정면", "왼쪽", "오른쪽", "왼쪽-대각", "오른쪽-대각")
HINT_ANGLES = (0, 30, 45, 60)
HINT_DISTANCES = ("가까이(~30cm)", "중간(~50cm)", "멀리(~70cm)")


def make_start_hint(rng: Optional[random.Random] = None) -> str:
    rng = rng or random.Random()
    return "%s %d도에서 %s 접근" % (
        rng.choice(HINT_SIDES), rng.choice(HINT_ANGLES),
        rng.choice(HINT_DISTANCES))


def request(doc: dict, cfg: Optional[CaptureConfig] = None,
            timeout_s: float = 5.0) -> dict:
    """recorder 제어 REP 로 단발 REQ. 타임아웃 시 error dict 반환."""
    cfg = cfg or CaptureConfig()
    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.REQ)
    sock.setsockopt(zmq.LINGER, 0)
    sock.connect(cfg.zmq_ctrl)
    try:
        sock.send_json(doc)
        if sock.poll(timeout=int(timeout_s * 1000)):
            return sock.recv_json()
        return {"ok": False,
                "error": "recorder 응답 없음 (%s) — recorder 실행 여부 확인"
                         % cfg.zmq_ctrl}
    finally:
        sock.close(0)


def cmd_start(cfg: CaptureConfig, task: str, operator: str, hints: bool,
              notes: str, seed: Optional[int] = None) -> dict:
    doc = {"cmd": "start", "task_label": task, "operator_id": operator,
           "notes": notes}
    if hints:
        hint = make_start_hint(random.Random(seed) if seed is not None
                               else None)
        doc["start_hint"] = hint
        print("=" * 50)
        print("  P7 시작 힌트:  %s" % hint)
        print("=" * 50)
    out = request(doc, cfg)
    # 빈 에피소드 예방 경고 — pose 는 헤드셋의 immersive 세션(Enter AR)
    # 중에만 송신된다 (USER_GUIDE.md 참조)
    if out.get("ok"):
        if out.get("rx_hz", 0) == 0:
            print("⚠⚠ pose 수신 0 Hz — 헤드셋에서 [Enter AR] 을 눌러 세션에"
                  " 들어갔는지 확인하세요. 이대로 stop 하면 빈 에피소드가"
                  " 됩니다 (QC FAILED).")
        if out.get("cam_rx_hz", 0) == 0:
            print("ℹ 카메라 수신 0 Hz — 영상이 필요하면 헤드셋 페이지 §4 의"
                  " [Probe camera] → [Start camera streaming] 을 누르세요.")
        if not out.get("clock_synced", True):
            print("⚠ 클럭 동기 추정 없음 — 헤드셋 WS 연결 여부 확인"
                  " (bridge 로그의 'clock sync' 라인).")
    return out


def _print(doc: dict) -> None:
    print(json.dumps(doc, indent=2, ensure_ascii=False))


def _print_stop(out: dict) -> None:
    _print(out)
    if out.get("ok") and not out.get("passed"):
        errs = " ".join(out.get("errors", []))
        if "empty" in errs:
            print("⚠ 빈 스트림으로 QC FAILED — pose 는 헤드셋이 [Enter AR]"
                  " 세션 중일 때만 기록됩니다. USER_GUIDE.md 트러블슈팅 참조.")
        if "tracking_reset" in errs:
            print("⚠ tracking_reset 발생 — 이 에피소드는 실격, 재촬영하세요"
                  " (R4).")


def repl(cfg: CaptureConfig) -> None:
    print("session_manager REPL — s=start x=stop f=mark-fail i=status "
          "a=abort q=quit")
    while True:
        try:
            ch = input("> ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            break
        if ch == "q":
            break
        elif ch == "s":
            task = input("task [%s]: " % "/".join(TASK_LABELS)).strip() \
                or "freeform"
            op = input("operator id: ").strip()
            _print(cmd_start(cfg, task, op, hints=True, notes=""))
        elif ch == "x":
            _print_stop(request({"cmd": "stop"}, cfg, timeout_s=30.0))
        elif ch == "f":
            _print(request({"cmd": "mark", "name": "fail"}, cfg))
        elif ch == "i":
            _print(request({"cmd": "status"}, cfg))
        elif ch == "a":
            _print(request({"cmd": "abort"}, cfg))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="에피소드 세션 관리 (T-A4)")
    ap.add_argument("--ctrl", default=None, help="recorder REP endpoint")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("start")
    p.add_argument("--task", required=True, choices=TASK_LABELS)
    p.add_argument("--operator", default="")
    p.add_argument("--hints", choices=("on", "off"), default="off")
    p.add_argument("--notes", default="")
    p.add_argument("--hint-seed", type=int, default=None)

    sub.add_parser("stop")
    p = sub.add_parser("mark")
    p.add_argument("name", choices=("fail", "user"))
    p.add_argument("--detail", default="")
    sub.add_parser("status")
    sub.add_parser("abort")
    sub.add_parser("repl")

    args = ap.parse_args(argv)
    cfg = CaptureConfig().with_overrides(zmq_ctrl=args.ctrl)

    if args.cmd == "start":
        out = cmd_start(cfg, args.task, args.operator,
                        args.hints == "on", args.notes, args.hint_seed)
    elif args.cmd == "stop":
        out = request({"cmd": "stop"}, cfg, timeout_s=30.0)
        _print_stop(out)
        return 0 if out.get("ok") else 1
    elif args.cmd == "mark":
        out = request({"cmd": "mark", "name": args.name,
                       "detail": args.detail}, cfg)
    elif args.cmd == "status":
        out = request({"cmd": "status"}, cfg)
    elif args.cmd == "abort":
        out = request({"cmd": "abort"}, cfg)
    elif args.cmd == "repl":
        repl(cfg)
        return 0
    else:
        return 1
    _print(out)
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
