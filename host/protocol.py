"""A2 WS 메시지 프로토콜 — 파싱/검증 (스펙 01 §A2, xr_client/protocol.md 와 1:1).

bridge / recorder / fake_xr_client / stream_stats 가 공유하는 wire 포맷의
단일 정의처. 포맷 변경 시 xr_client/protocol.md 와 capture.js 를 함께 수정할 것.
"""

from __future__ import annotations

import struct
from typing import Optional

import numpy as np

from canonical_schema import NUM_HAND_JOINTS

# 메시지 타입
FRAME = "frame"
EVENT = "event"
SYNC_PING = "sync_ping"
SYNC_PONG = "sync_pong"
HELLO = "hello"

# ── /cam 바이너리 채널 (헤드셋 전면 카메라 — protocol.md §5) ────────────────
# teleop_dev protocol/cam_protocol.py 계승, 타임스탬프를 XR 클럭 ns(i64)로 변경.
# 레이아웃: ver u8 | source u8 | seq u16 LE | t_xr_ns i64 LE | JPEG bytes
CAM_HEADER_FMT = "<BBHq"
CAM_HEADER_SIZE = struct.calcsize(CAM_HEADER_FMT)     # 12
CAM_PROTOCOL_VERSION = 1
CAM_SOURCE_GUM = 0        # getUserMedia + rVFC (전략 A)
CAM_SOURCE_XRCAM = 1      # WebXR camera-access (전략 B — 현재 프로브만)
CAM_SOURCE_FAKE = 255     # fake_xr_client 합성 프레임
# /cam WS 의 TEXT 메시지 타입 (bridge 가 event 토픽으로 재발행)
CAM_CONFIG = "cam_config"
CAM_STATS = "cam_stats"


def pack_cam_frame(seq: int, t_xr_ns: int, jpeg: bytes,
                   source: int = CAM_SOURCE_GUM) -> bytes:
    return struct.pack(CAM_HEADER_FMT, CAM_PROTOCOL_VERSION, source,
                       seq & 0xFFFF, int(t_xr_ns)) + jpeg


def parse_cam_frame(buf: bytes) -> dict:
    """→ {ver, source, seq, t_xr_ns, jpeg}. 짧은 버퍼/버전 불일치 ValueError."""
    if len(buf) < CAM_HEADER_SIZE:
        raise ValueError("cam frame too short: %dB" % len(buf))
    ver, source, seq, t_xr_ns = struct.unpack_from(CAM_HEADER_FMT, buf)
    if ver != CAM_PROTOCOL_VERSION:
        raise ValueError("cam protocol version %d != %d"
                         % (ver, CAM_PROTOCOL_VERSION))
    return {"ver": ver, "source": source, "seq": seq,
            "t_xr_ns": t_xr_ns, "jpeg": buf[CAM_HEADER_SIZE:]}


def cam_seq_gap(prev: int, cur: int) -> int:
    """연속 seq(u16, wrap) 간 유실 프레임 수 (정상 연속이면 0)."""
    return (cur - prev - 1) & 0xFFFF

# pinch 정규화 상수 (capture.js 와 미러 — protocol.md 문서화)
PINCH_D_OPEN = 0.17    # wrist–index-tip 거리(m): 이보다 멀면 pinch=0
PINCH_D_CLOSED = 0.10  # 이보다 가까우면 pinch=1

EVENT_NAMES = ("tracking_lost", "tracking_reset", "user_mark")

_SIDES = ("left", "right")


def pinch_from_distance(d: float) -> float:
    """wrist–index-tip 거리 → 0..1 pinch (A2 규약 산식)."""
    return float(np.clip((PINCH_D_OPEN - d) / (PINCH_D_OPEN - PINCH_D_CLOSED),
                         0.0, 1.0))


def validate_frame(msg: dict) -> "list[str]":
    """frame 메시지 구조 검사 → 오류 문자열 목록 (빈 목록 = 정상)."""
    errs = []
    if msg.get("type") != FRAME:
        errs.append("type != 'frame'")
    if not isinstance(msg.get("t_xr_ns"), int):
        errs.append("t_xr_ns missing or not int")
    head = msg.get("head")
    if not isinstance(head, dict) or "p" not in head or "q" not in head:
        errs.append("head.p/q missing")
    wrist = msg.get("wrist")
    if not isinstance(wrist, dict):
        errs.append("wrist missing")
    else:
        for side in _SIDES:
            w = wrist.get(side)
            if not isinstance(w, dict) or "valid" not in w:
                errs.append("wrist.%s malformed" % side)
    hands = msg.get("hands")
    if not isinstance(hands, dict):
        errs.append("hands missing")
    else:
        for side in _SIDES:
            h = hands.get(side)
            if h is None:
                continue    # 손 미추적 프레임 — null 허용
            if not isinstance(h, list) or len(h) != NUM_HAND_JOINTS:
                errs.append("hands.%s must be null or 25-array" % side)
    pinch = msg.get("pinch")
    if not isinstance(pinch, dict):
        errs.append("pinch missing")
    return errs


def parse_head(msg: dict) -> "tuple[np.ndarray, np.ndarray]":
    h = msg["head"]
    return np.asarray(h["p"], dtype=float), np.asarray(h["q"], dtype=float)


def parse_wrist(msg: dict, side: str):
    """→ (p (3,)|None, q (4,)|None, valid bool)."""
    w = msg["wrist"][side]
    valid = bool(w.get("valid", False))
    p = w.get("p")
    q = w.get("q")
    if p is None or q is None:
        return None, None, valid and False
    return np.asarray(p, dtype=float), np.asarray(q, dtype=float), valid


def parse_hand(msg: dict, side: str):
    """→ (joints7 (25,7), valid25 (25,), radius25 (25,)) 또는 None(미추적).

    개별 조인트의 p/q 가 null 이면 해당 행 NaN + valid=False.
    """
    h = msg["hands"].get(side)
    if h is None:
        return None
    joints7 = np.full((NUM_HAND_JOINTS, 7), np.nan)
    valid25 = np.zeros(NUM_HAND_JOINTS, dtype=bool)
    radius25 = np.full(NUM_HAND_JOINTS, np.nan)
    for entry in h:
        j = int(entry["j"])
        if not (0 <= j < NUM_HAND_JOINTS):
            continue
        p, q = entry.get("p"), entry.get("q")
        if p is not None and q is not None:
            joints7[j, :3] = p
            joints7[j, 3:] = q
            valid25[j] = True
        r = entry.get("r")
        if r is not None:
            radius25[j] = float(r)
    return joints7, valid25, radius25


def parse_pinch(msg: dict) -> "tuple[float, float, Optional[float], Optional[float]]":
    """→ (pinch_left, pinch_right, raw_left, raw_right)."""
    p = msg.get("pinch", {})
    raw = msg.get("pinch_raw", {})
    return (float(p.get("left", float("nan"))),
            float(p.get("right", float("nan"))),
            raw.get("left"), raw.get("right"))
