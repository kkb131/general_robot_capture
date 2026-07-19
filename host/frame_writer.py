"""frame_writer — A2 frame 메시지 → EpisodeWriter 분해 (단일 정의처).

라이브 스트리밍(recorder)과 오프라인 임포트(tools/import_episode)가
**같은 함수**로 프레임을 기록한다 — 두 데이터 경로의 동등성이 이 함수
하나로 정의되며, 프로토콜 변경 시 두 경로가 갈라지는 것을 방지한다.
"""

from __future__ import annotations

from canonical_schema import EpisodeWriter

from . import protocol


def write_frame(writer: EpisodeWriter, doc: dict) -> "list[str]":
    """A2 frame 메시지 1건을 EpisodeWriter 에 기록.

    Returns:
        검증 오류 목록 — 비어 있으면 기록됨, 아니면 스킵됨.
    """
    errs = protocol.validate_frame(doc)
    if errs:
        return errs
    t = int(doc["t_xr_ns"])
    hp, hq = protocol.parse_head(doc)
    writer.append_pose("head", t, hp, hq, True)
    for side in ("left", "right"):
        p, q, valid = protocol.parse_wrist(doc, side)
        writer.append_pose("wrist_" + side, t, p, q, valid)
        hand = protocol.parse_hand(doc, side)
        if hand is not None:
            joints7, valid25, radius25 = hand
            writer.append_hand("hand_" + side, t, joints7, valid25, radius25)
    pl, pr, rl, rr = protocol.parse_pinch(doc)
    writer.append_grasp(t, pl, pr, rl, rr)
    return []
