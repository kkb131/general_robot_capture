import numpy as np
import pytest

from canonical_schema.transforms import (
    interp_pose, pose_compose, pose_inverse, pose_to_matrix,
    quat_angle_deg, quat_multiply, quat_normalize, quat_rotate, quat_slerp,
)


def _q_axis_angle(axis, angle):
    axis = np.asarray(axis, dtype=float)
    axis = axis / np.linalg.norm(axis)
    return np.concatenate([axis * np.sin(angle / 2), [np.cos(angle / 2)]])


def test_slerp_endpoints():
    q0 = _q_axis_angle([0, 0, 1], 0.0)
    q1 = _q_axis_angle([0, 0, 1], np.pi / 2)
    np.testing.assert_allclose(quat_slerp(q0, q1, 0.0), q0, atol=1e-12)
    np.testing.assert_allclose(quat_slerp(q0, q1, 1.0), q1, atol=1e-12)


def test_slerp_midpoint_is_half_angle():
    q0 = _q_axis_angle([0, 1, 0], 0.0)
    q1 = _q_axis_angle([0, 1, 0], np.pi / 2)
    qm = quat_slerp(q0, q1, 0.5)
    expected = _q_axis_angle([0, 1, 0], np.pi / 4)
    np.testing.assert_allclose(qm, expected, atol=1e-12)


def test_slerp_shortest_path_sign_flip():
    q0 = _q_axis_angle([1, 0, 0], 0.3)
    q1 = _q_axis_angle([1, 0, 0], 0.8)
    qm_pos = quat_slerp(q0, q1, 0.5)
    qm_neg = quat_slerp(q0, -q1, 0.5)   # 같은 회전의 다른 부호 표현
    assert quat_angle_deg(qm_pos, qm_neg) < 1e-9


def test_slerp_small_angle_stable():
    q0 = _q_axis_angle([0, 0, 1], 1e-9)
    q1 = _q_axis_angle([0, 0, 1], 2e-9)
    qm = quat_slerp(q0, q1, 0.5)
    assert np.isfinite(qm).all()
    np.testing.assert_allclose(np.linalg.norm(qm), 1.0, atol=1e-12)


def test_compose_inverse_identity():
    rng = np.random.default_rng(0)
    for _ in range(20):
        p = rng.normal(size=3)
        q = quat_normalize(rng.normal(size=4))
        a = np.concatenate([p, q])
        ident = pose_compose(a, pose_inverse(a))
        np.testing.assert_allclose(ident[:3], 0.0, atol=1e-12)
        assert quat_angle_deg(ident[3:], np.array([0, 0, 0, 1.0])) < 1e-6


def test_quat_rotate_matches_matrix():
    rng = np.random.default_rng(1)
    q = quat_normalize(rng.normal(size=4))
    v = rng.normal(size=3)
    a7 = np.concatenate([np.zeros(3), q])
    m = pose_to_matrix(a7)
    np.testing.assert_allclose(quat_rotate(q, v), m[:3, :3] @ v, atol=1e-12)


def test_quat_multiply_vs_matrix_product():
    rng = np.random.default_rng(2)
    q1 = quat_normalize(rng.normal(size=4))
    q2 = quat_normalize(rng.normal(size=4))
    m1 = pose_to_matrix(np.concatenate([np.zeros(3), q1]))[:3, :3]
    m2 = pose_to_matrix(np.concatenate([np.zeros(3), q2]))[:3, :3]
    m12 = pose_to_matrix(
        np.concatenate([np.zeros(3), quat_multiply(q1, q2)]))[:3, :3]
    np.testing.assert_allclose(m12, m1 @ m2, atol=1e-12)


def test_interp_pose_at_keys_returns_keys():
    t_key = np.array([0, 100, 250], dtype=np.int64)
    pose_key = np.array([
        [0, 0, 0, 0, 0, 0, 1],
        [1, 2, 3, 0, 0, np.sin(0.4), np.cos(0.4)],
        [2, 0, 1, np.sin(0.3), 0, 0, np.cos(0.3)],
    ], dtype=float)
    out, inside = interp_pose(t_key, t_key, pose_key)
    assert inside.all()
    np.testing.assert_allclose(out[:, :3], pose_key[:, :3], atol=1e-12)
    for i in range(3):
        assert quat_angle_deg(out[i, 3:], pose_key[i, 3:]) < 1e-9


def test_interp_pose_outside_range_masked():
    t_key = np.array([100, 200], dtype=np.int64)
    pose_key = np.array([[0, 0, 0, 0, 0, 0, 1],
                         [1, 0, 0, 0, 0, 0, 1]], dtype=float)
    out, inside = interp_pose(np.array([50, 150, 250]), t_key, pose_key)
    np.testing.assert_array_equal(inside, [False, True, False])
    np.testing.assert_allclose(out[1, 0], 0.5, atol=1e-12)


def test_interp_pose_empty_raises():
    with pytest.raises(ValueError):
        interp_pose(np.array([1]), np.array([]), np.zeros((0, 7)))
