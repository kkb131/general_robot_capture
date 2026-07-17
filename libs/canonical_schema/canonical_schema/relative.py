"""상대 표현 계산 (마스터 P2).

저장 pose 는 임의 월드 프레임 W 기준 절대 SE(3)이고, 학습용 상대 표현
`T_t^{-1} · T_{t+k}` 는 여기서 계산한다. 이 표현은 전역 원점 선택 G 에
불변하다: `(G·T_t)^{-1}·(G·T_{t+k}) = T_t^{-1}·T_{t+k}` — 단위 테스트로 실증.
"""

from __future__ import annotations

import numpy as np

from .transforms import interp_pose, pose_compose, pose_inverse, pose_to_matrix


def relative_chunk_from_arrays(t_ns: np.ndarray, pose7: np.ndarray,
                               t0_ns: int, horizon: int, dt_ns: int,
                               as_matrix: bool = False) -> np.ndarray:
    """T(t0)^{-1} · T(t0 + i·dt), i = 0..horizon-1.

    index 0 은 항등(≈identity, 수치 sanity 앵커)이며 학습 로더는 [1:] 을
    사용하면 horizon-1 개의 미래 상대 pose 를 얻는다.

    Args:
        t_ns:  (N,) 키 시각 (단조 증가, valid 샘플만 전달할 것)
        pose7: (N,7)
        t0_ns: 기준 시각 (키 범위 내)
        horizon: 반환 스텝 수 (>=1)
        dt_ns: 스텝 간격 (ns)
    Returns:
        (horizon, 7) pose7 배열, as_matrix=True 면 (horizon, 4, 4).
    Raises:
        ValueError: 조회 시각이 키 범위를 벗어날 때.
    """
    if horizon < 1:
        raise ValueError("horizon must be >= 1")
    t_query = np.asarray(
        [t0_ns + i * dt_ns for i in range(horizon)], dtype=np.int64)
    poses, inside = interp_pose(t_query, np.asarray(t_ns), np.asarray(pose7))
    if not inside.all():
        raise ValueError(
            "relative_chunk: query times [%d..%d] exceed stream range" %
            (int(t_query[0]), int(t_query[-1])))
    t0_pose, inside0 = interp_pose(np.asarray([t0_ns], dtype=np.int64),
                                   np.asarray(t_ns), np.asarray(pose7))
    if not inside0.all():
        raise ValueError("relative_chunk: t0 outside stream range")
    rel = pose_compose(pose_inverse(t0_pose[0]), poses)
    if as_matrix:
        return pose_to_matrix(rel)
    return rel
