"""SE(3)/쿼터니언 수학 — 순수 numpy, 벡터화.

규약: 쿼터니언은 w-last `[x, y, z, w]` (마스터 §2.2), pose7은
`[px, py, pz, qx, qy, qz, qw]`. 배열 shape 은 `(..., 4)` / `(..., 3)` / `(..., 7)`.
"""

from __future__ import annotations

import numpy as np

_EPS = 1e-12


def quat_normalize(q: np.ndarray) -> np.ndarray:
    q = np.asarray(q, dtype=np.float64)
    n = np.linalg.norm(q, axis=-1, keepdims=True)
    return q / np.maximum(n, _EPS)


def quat_multiply(q1: np.ndarray, q2: np.ndarray) -> np.ndarray:
    """Hamilton 곱 q1 ⊗ q2 (둘 다 xyzw)."""
    q1 = np.asarray(q1, dtype=np.float64)
    q2 = np.asarray(q2, dtype=np.float64)
    x1, y1, z1, w1 = q1[..., 0], q1[..., 1], q1[..., 2], q1[..., 3]
    x2, y2, z2, w2 = q2[..., 0], q2[..., 1], q2[..., 2], q2[..., 3]
    return np.stack([
        w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
        w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
        w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2,
        w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
    ], axis=-1)


def quat_inverse(q: np.ndarray) -> np.ndarray:
    """단위 쿼터니언의 역(=켤레)."""
    q = np.asarray(q, dtype=np.float64)
    out = q.copy()
    out[..., :3] *= -1.0
    return out


def quat_rotate(q: np.ndarray, v: np.ndarray) -> np.ndarray:
    """v' = q v q*  (v: (...,3))."""
    q = np.asarray(q, dtype=np.float64)
    v = np.asarray(v, dtype=np.float64)
    qv = q[..., :3]
    w = q[..., 3:4]
    t = 2.0 * np.cross(qv, v)
    return v + w * t + np.cross(qv, t)


def quat_slerp(q0: np.ndarray, q1: np.ndarray, u) -> np.ndarray:
    """최단 경로 slerp. u: 스칼라 또는 (...,) — broadcast.

    소각(小角)에서는 nlerp 로 폴백해 수치 안정성을 확보한다.
    """
    q0 = quat_normalize(q0)
    q1 = quat_normalize(q1)
    u = np.asarray(u, dtype=np.float64)[..., None]

    dot = np.sum(q0 * q1, axis=-1, keepdims=True)
    # 최단 경로: dot<0 이면 q1 부호 반전
    q1 = np.where(dot < 0.0, -q1, q1)
    dot = np.abs(dot)
    dot = np.clip(dot, -1.0, 1.0)

    theta = np.arccos(dot)
    sin_theta = np.sin(theta)
    small = sin_theta < 1e-6

    with np.errstate(divide="ignore", invalid="ignore"):
        w0 = np.sin((1.0 - u) * theta) / sin_theta
        w1 = np.sin(u * theta) / sin_theta
    # 소각: 선형 보간
    w0 = np.where(small, 1.0 - u, w0)
    w1 = np.where(small, u, w1)
    return quat_normalize(w0 * q0 + w1 * q1)


def quat_angle_deg(q0: np.ndarray, q1: np.ndarray) -> np.ndarray:
    """두 회전 간 각거리(도)."""
    q0 = quat_normalize(q0)
    q1 = quat_normalize(q1)
    dot = np.clip(np.abs(np.sum(q0 * q1, axis=-1)), -1.0, 1.0)
    return np.degrees(2.0 * np.arccos(dot))


def pose_compose(a7: np.ndarray, b7: np.ndarray) -> np.ndarray:
    """T_a · T_b  (pose7 표현)."""
    a7 = np.asarray(a7, dtype=np.float64)
    b7 = np.asarray(b7, dtype=np.float64)
    p = a7[..., :3] + quat_rotate(a7[..., 3:], b7[..., :3])
    q = quat_multiply(a7[..., 3:], b7[..., 3:])
    return np.concatenate([p, q], axis=-1)


def pose_inverse(a7: np.ndarray) -> np.ndarray:
    """T^{-1} = (R^T, -R^T p)."""
    a7 = np.asarray(a7, dtype=np.float64)
    q_inv = quat_inverse(a7[..., 3:])
    p_inv = -quat_rotate(q_inv, a7[..., :3])
    return np.concatenate([p_inv, q_inv], axis=-1)


def pose_to_matrix(a7: np.ndarray) -> np.ndarray:
    """pose7 → 동차변환행렬 (...,4,4)."""
    a7 = np.asarray(a7, dtype=np.float64)
    x, y, z, w = a7[..., 3], a7[..., 4], a7[..., 5], a7[..., 6]
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    m = np.zeros(a7.shape[:-1] + (4, 4), dtype=np.float64)
    m[..., 0, 0] = 1 - 2 * (yy + zz)
    m[..., 0, 1] = 2 * (xy - wz)
    m[..., 0, 2] = 2 * (xz + wy)
    m[..., 1, 0] = 2 * (xy + wz)
    m[..., 1, 1] = 1 - 2 * (xx + zz)
    m[..., 1, 2] = 2 * (yz - wx)
    m[..., 2, 0] = 2 * (xz - wy)
    m[..., 2, 1] = 2 * (yz + wx)
    m[..., 2, 2] = 1 - 2 * (xx + yy)
    m[..., :3, 3] = a7[..., :3]
    m[..., 3, 3] = 1.0
    return m


def interp_pose(t_query: np.ndarray, t_key: np.ndarray,
                pose_key: np.ndarray) -> "tuple[np.ndarray, np.ndarray]":
    """키 pose 시퀀스를 임의 시각으로 보간 (위치 lerp + 회전 slerp).

    Args:
        t_query: (M,) int64/float — 조회 시각
        t_key:   (N,) 단조 증가 키 시각
        pose_key:(N,7)
    Returns:
        (pose7 (M,7), inside_mask (M,)) — inside_mask 는 [t_key[0], t_key[-1]]
        범위 내 여부. 범위 밖은 가장 가까운 끝점 pose 로 채워지되 mask=False.
    """
    t_query = np.asarray(t_query, dtype=np.float64)
    t_key = np.asarray(t_key, dtype=np.float64)
    pose_key = np.asarray(pose_key, dtype=np.float64)
    if len(t_key) == 0:
        raise ValueError("interp_pose: empty key sequence")
    if len(t_key) == 1:
        out = np.tile(pose_key[0], (len(t_query), 1))
        return out, np.isclose(t_query, t_key[0])

    idx = np.searchsorted(t_key, t_query, side="right") - 1
    idx = np.clip(idx, 0, len(t_key) - 2)
    t0, t1 = t_key[idx], t_key[idx + 1]
    with np.errstate(divide="ignore", invalid="ignore"):
        u = (t_query - t0) / np.maximum(t1 - t0, _EPS)
    u = np.clip(u, 0.0, 1.0)

    p = pose_key[idx, :3] + u[:, None] * (pose_key[idx + 1, :3] - pose_key[idx, :3])
    q = quat_slerp(pose_key[idx, 3:], pose_key[idx + 1, 3:], u)
    inside = (t_query >= t_key[0]) & (t_query <= t_key[-1])
    return np.concatenate([p, q], axis=-1), inside
