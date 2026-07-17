"""합성 XR 캡처 데이터 생성기 (순수 numpy — 양 환경 테스트 공용).

용도:
- canonical_schema 자체 테스트 (writer/validator/resample fixture)
- ENV-A `tools/fake_xr_client.py` 가 이 궤적을 실시간 A2 JSON 으로 래핑
- ENV-B 로더/정합 테스트의 알려진-정답 입력

결정론: 같은 SyntheticSpec(seed 포함) → 같은 출력.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

from .constants import NUM_HAND_JOINTS, SCHEMA_VERSION
from .transforms import quat_multiply, quat_normalize, quat_rotate
from .writer import EpisodeWriter


@dataclass
class SyntheticSpec:
    duration_s: float = 60.0
    hz: float = 72.0
    seed: int = 0
    t0_ns: int = 1_000_000_000          # 디바이스 monotonic 시작값 (임의)
    jitter_ns: int = 200_000            # 타임스탬프 지터 표준편차 (0.2ms)
    dropout_windows: "tuple" = ()       # ((t0_s, t1_s), ...) — 프레임 전체 누락
    hand_loss_windows: "dict[str, list]" = field(default_factory=dict)
    tracking_reset_at_s: Optional[float] = None
    clock_offset_ns: int = 0            # fake client 가 XR 클럭 흉내낼 때 사용


def _quat_yaw_pitch(yaw: np.ndarray, pitch: np.ndarray) -> np.ndarray:
    """q = qY(yaw) ⊗ qX(pitch), xyzw."""
    hy, hp = yaw * 0.5, pitch * 0.5
    qy = np.stack([np.zeros_like(hy), np.sin(hy),
                   np.zeros_like(hy), np.cos(hy)], axis=-1)
    qx = np.stack([np.sin(hp), np.zeros_like(hp),
                   np.zeros_like(hp), np.cos(hp)], axis=-1)
    return quat_normalize(quat_multiply(qy, qx))


def _hand_joint_offsets() -> np.ndarray:
    """(25,3) wrist 로컬 조인트 오프셋 템플릿 (대략적 손 형상, m).

    WebXR 25조인트: wrist(0), thumb 4개(1-4), 나머지 4손가락 각 5개(5-24).
    """
    off = np.zeros((NUM_HAND_JOINTS, 3))
    seg5 = [0.03, 0.06, 0.085, 0.105, 0.12]   # metacarpal..tip 거리
    seg4 = [0.03, 0.06, 0.09, 0.11]           # thumb (intermediate 없음)
    for k in range(4):                        # thumb: joint 1-4
        off[1 + k] = [0.03, -0.02 + 0.005 * k, -seg4[k]]
    fingers = [(0.025,), (0.008,), (-0.008,), (-0.025,)]  # index..pinky x 오프셋
    for f, (x0,) in enumerate(fingers):
        for k in range(5):                    # joint 5-24
            off[5 + f * 5 + k] = [x0, 0.005 * k, -seg5[k]]
    return off


def trajectory(spec: SyntheticSpec) -> dict:
    """부드러운 Lissajous 궤적 생성.

    Returns dict:
        t_ns (T,) int64 — dropout 적용 후 남은 프레임 시각
        head/wrist_left/wrist_right (T,7)
        hand_left/hand_right (T,25,7)
        hand_tracked {side: (T,) bool} — hand_loss_windows 반영
        pinch_left/pinch_right (T,) float — 0..1
        pinch_raw_left/right (T,) float — wrist–index-tip 거리 (m)
        events [(t_ns, name, detail), ...]
    """
    rng = np.random.default_rng(spec.seed)
    n = int(round(spec.duration_s * spec.hz))
    i = np.arange(n)
    t_s = i / spec.hz
    t_ns = (spec.t0_ns + (t_s * 1e9).astype(np.int64)
            + rng.normal(0, spec.jitter_ns, n).astype(np.int64))
    t_ns = np.maximum.accumulate(t_ns)  # 지터로 인한 역행 방지 (단조 보장)

    # dropout 프레임 제거
    keep = np.ones(n, dtype=bool)
    for (a, b) in spec.dropout_windows:
        keep &= ~((t_s >= a) & (t_s < b))

    # head: 1.6m 높이, 소폭 요/피치 흔들림
    head_p = np.stack([0.05 * np.sin(0.3 * t_s),
                       1.6 + 0.02 * np.sin(0.7 * t_s),
                       0.05 * np.cos(0.4 * t_s)], axis=-1)
    head_q = _quat_yaw_pitch(0.2 * np.sin(0.25 * t_s), 0.1 * np.sin(0.5 * t_s))

    def wrist(side_sign: float, phase: float):
        p = np.stack([side_sign * 0.25 + 0.15 * np.sin(0.8 * t_s + phase),
                      1.1 + 0.10 * np.sin(1.1 * t_s + phase),
                      -0.35 + 0.12 * np.cos(0.6 * t_s + phase)], axis=-1)
        q = _quat_yaw_pitch(0.5 * np.sin(0.4 * t_s + phase),
                            0.4 * np.cos(0.9 * t_s + phase))
        return np.concatenate([p, q], axis=-1)

    wrist_l = wrist(-1.0, 0.0)
    wrist_r = wrist(+1.0, 1.3)

    # hands: wrist 프레임에 오프셋 템플릿 (per-frame flexion 스케일)
    template = _hand_joint_offsets()

    def hand(wrist7, phase):
        flex = 1.0 + 0.15 * np.sin(1.7 * t_s + phase)   # (T,)
        local = template[None, :, :] * flex[:, None, None]
        p = wrist7[:, None, :3] + quat_rotate(wrist7[:, None, 3:], local)
        q = np.broadcast_to(wrist7[:, None, 3:], (n, NUM_HAND_JOINTS, 4)).copy()
        return np.concatenate([p, q], axis=-1)

    hand_l = hand(wrist_l, 0.0)
    hand_r = hand(wrist_r, 0.9)

    # pinch: index-tip(9) 과 wrist(0) 거리 기반 (A2 규약과 동일 산식)
    d_open, d_closed = 0.17, 0.10

    def pinch(hand7):
        d = np.linalg.norm(hand7[:, 9, :3] - hand7[:, 0, :3], axis=-1)
        return np.clip((d_open - d) / (d_open - d_closed), 0.0, 1.0), d

    pinch_l, raw_l = pinch(hand_l)
    pinch_r, raw_r = pinch(hand_r)

    tracked = {}
    for side in ("left", "right"):
        m = np.ones(n, dtype=bool)
        for (a, b) in spec.hand_loss_windows.get(side, []):
            m &= ~((t_s >= a) & (t_s < b))
        tracked[side] = m

    events = []
    if spec.tracking_reset_at_s is not None:
        idx = int(round(spec.tracking_reset_at_s * spec.hz))
        idx = min(max(idx, 0), n - 1)
        events.append((int(t_ns[idx]), "tracking_reset", ""))

    sel = np.nonzero(keep)[0]
    return {
        "t_ns": t_ns[sel],
        "t_s": t_s[sel],
        "head": np.concatenate([head_p, head_q], axis=-1)[sel],
        "wrist_left": wrist_l[sel],
        "wrist_right": wrist_r[sel],
        "hand_left": hand_l[sel],
        "hand_right": hand_r[sel],
        "hand_tracked": {s: tracked[s][sel] for s in tracked},
        "pinch_left": pinch_l[sel], "pinch_right": pinch_r[sel],
        "pinch_raw_left": raw_l[sel], "pinch_raw_right": raw_r[sel],
        "events": events,
    }


def write_synthetic_episode(root, spec: Optional[SyntheticSpec] = None,
                            metadata_overrides: Optional[dict] = None) -> Path:
    """합성 궤적을 canonical 에피소드로 기록 → 최종 디렉토리 반환."""
    spec = spec or SyntheticSpec()
    data = trajectory(spec)

    meta = {
        "task_label": "pick_and_place",
        "device": {"model": "synthetic", "os": "none",
                   "app_version": "canonical_schema.synthetic"},
        "capture_env": "synthetic",
        "operator_id": "synthetic",
        "notes": "generated by canonical_schema.synthetic",
        "expected_hz": spec.hz,
        "synthetic_spec": {
            "duration_s": spec.duration_s, "hz": spec.hz, "seed": spec.seed,
            "clock_offset_ns": spec.clock_offset_ns,
        },
    }
    meta.update(metadata_overrides or {})

    w = EpisodeWriter(root, metadata=meta)
    t_ns = data["t_ns"]
    w.append_event("episode_start", int(t_ns[0]), clock="xr", source="recorder")

    ones = np.ones(NUM_HAND_JOINTS, dtype=bool)
    for k in range(len(t_ns)):
        t = int(t_ns[k])
        w.append_pose("head", t, data["head"][k, :3], data["head"][k, 3:], True)
        for side in ("left", "right"):
            wr = data["wrist_" + side][k]
            tracked = bool(data["hand_tracked"][side][k])
            w.append_pose("wrist_" + side, t,
                          wr[:3] if tracked else None,
                          wr[3:] if tracked else None, tracked)
            if tracked:
                w.append_hand("hand_" + side, t, data["hand_" + side][k], ones)
        w.append_grasp(t, data["pinch_left"][k], data["pinch_right"][k],
                       data["pinch_raw_left"][k], data["pinch_raw_right"][k])

    for (t, name, detail) in data["events"]:
        w.append_event(name, t, clock="xr", detail=detail, source="xr_client")
    w.append_event("episode_stop", int(t_ns[-1]), clock="xr", source="recorder")

    w.add_clock_sync_estimate({
        "offset_ns": spec.clock_offset_ns,
        "n_total": 20, "n_used": 10,
        "rtt_min_ns": 1_000_000, "rtt_p50_ns": 1_500_000,
        "offset_mad_ns": 50_000,
        "method": "A4-v1", "note": "synthetic",
    })
    return w.finalize()
