"""타임스탬프 기반 리샘플 (파생 — P1: 원본 불변, 파라미터 기록은 호출측 책임).

보간은 valid 샘플만 키로 사용한다. 인접 valid 키 간격이
`gap_factor × (키 스트림 median dt)` 를 초과하는 구간의 출력 샘플은
valid=False 로 표시한다 (validator 의 loss 구간 판정과 동일한 의미론).
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from .constants import NUM_HAND_JOINTS
from .transforms import interp_pose

POSE_COLS = ["px", "py", "pz", "qx", "qy", "qz", "qw"]


def _uniform_grid(t_start_ns: int, t_end_ns: int, hz: float) -> np.ndarray:
    dt_ns = int(round(1e9 / hz))
    if t_end_ns < t_start_ns:
        raise ValueError("t_end < t_start")
    n = int((t_end_ns - t_start_ns) // dt_ns) + 1
    return t_start_ns + dt_ns * np.arange(n, dtype=np.int64)


def resample_pose_df(df: pd.DataFrame, hz: float, *,
                     t_start: Optional[int] = None,
                     t_end: Optional[int] = None,
                     gap_factor: float = 3.0) -> pd.DataFrame:
    """pose parquet DataFrame → 균일 hz 그리드 DataFrame (같은 컬럼)."""
    valid_df = df[df["valid"].astype(bool)]
    t_key = valid_df["t_ns"].to_numpy(dtype=np.int64)
    if len(t_key) == 0:
        raise ValueError("resample: no valid samples in stream")
    order = np.argsort(t_key, kind="stable")
    t_key = t_key[order]
    pose_key = valid_df[POSE_COLS].to_numpy(dtype=np.float64)[order]
    conf_key = valid_df["confidence"].to_numpy(dtype=np.float64)[order]

    t0 = int(t_key[0] if t_start is None else t_start)
    t1 = int(t_key[-1] if t_end is None else t_end)
    grid = _uniform_grid(t0, t1, hz)

    pose_out, inside = interp_pose(grid, t_key, pose_key)

    # gap 검사: 각 grid 점을 둘러싼 valid 키 간격
    idx = np.searchsorted(t_key, grid, side="right") - 1
    idx = np.clip(idx, 0, len(t_key) - 2) if len(t_key) > 1 else np.zeros(len(grid), int)
    if len(t_key) > 1:
        gap_ns = t_key[idx + 1] - t_key[idx]
        max_gap_ns = gap_factor * float(np.median(np.diff(t_key)))
    else:
        gap_ns = np.zeros(len(grid))
        max_gap_ns = np.inf
    ok = inside & (gap_ns <= max_gap_ns)

    conf_out = np.interp(grid.astype(np.float64), t_key.astype(np.float64), conf_key)

    out = pd.DataFrame({
        "t_ns": grid,
        "px": pose_out[:, 0], "py": pose_out[:, 1], "pz": pose_out[:, 2],
        "qx": pose_out[:, 3], "qy": pose_out[:, 4],
        "qz": pose_out[:, 5], "qw": pose_out[:, 6],
        "valid": ok,
        "confidence": conf_out.astype(np.float32),
    })
    return out


def resample_hand_df(df: pd.DataFrame, hz: float, *,
                     t_start: Optional[int] = None,
                     t_end: Optional[int] = None,
                     gap_factor: float = 3.0) -> pd.DataFrame:
    """hand parquet DataFrame → per-joint 리샘플, long 포맷(t_ns, joint_id) 정렬."""
    frames = []
    for j in range(NUM_HAND_JOINTS):
        sub = df[df["joint_id"] == j]
        if sub.empty or not sub["valid"].any():
            continue
        r = resample_pose_df(sub, hz, t_start=t_start, t_end=t_end,
                             gap_factor=gap_factor)
        r["joint_id"] = np.int8(j)
        frames.append(r)
    if not frames:
        raise ValueError("resample: hand stream has no valid joints")
    out = pd.concat(frames, ignore_index=True)
    return out.sort_values(["t_ns", "joint_id"], kind="stable",
                           ignore_index=True)
