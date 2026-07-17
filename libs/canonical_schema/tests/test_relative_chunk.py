import numpy as np
import pytest

from canonical_schema import Episode, relative_chunk_from_arrays
from canonical_schema.synthetic import SyntheticSpec, write_synthetic_episode
from canonical_schema.transforms import (
    pose_compose, quat_angle_deg, quat_normalize,
)


@pytest.fixture()
def episode(tmp_path):
    return write_synthetic_episode(
        tmp_path, SyntheticSpec(duration_s=4.0, hz=30, jitter_ns=0))


def test_first_step_is_identity(episode):
    ep = Episode.load(episode)
    t_key, _ = ep.pose_array("wrist_right")
    t0 = int(t_key[len(t_key) // 2])
    rel = ep.relative_chunk("wrist_right", t0, horizon=8, hz=30)
    np.testing.assert_allclose(rel[0, :3], 0.0, atol=1e-9)
    assert quat_angle_deg(rel[0, 3:], np.array([0, 0, 0, 1.0])) < 1e-6


def test_invariance_under_global_transform(episode):
    """마스터 P2: (G·T_t)^{-1}·(G·T_{t+k}) = T_t^{-1}·T_{t+k} — 원점 선택 불변."""
    ep = Episode.load(episode)
    t_key, pose_key = ep.pose_array("wrist_right")
    t0 = int(t_key[10])
    dt_ns = int(round(1e9 / 30))

    rng = np.random.default_rng(7)
    for _ in range(5):
        g = np.concatenate([rng.normal(size=3) * 2.0,
                            quat_normalize(rng.normal(size=4))])
        pose_g = pose_compose(g, pose_key)   # 모든 pose 에 전역 G 적용
        rel_a = relative_chunk_from_arrays(t_key, pose_key, t0, 12, dt_ns)
        rel_b = relative_chunk_from_arrays(t_key, pose_g, t0, 12, dt_ns)
        np.testing.assert_allclose(rel_b[:, :3], rel_a[:, :3], atol=1e-9)
        assert quat_angle_deg(rel_a[:, 3:], rel_b[:, 3:]).max() < 1e-6


def test_analytic_straight_line():
    """+x 1m/s 등속, 회전 없음 → 상대 pose 는 x = i·dt."""
    n = 100
    t = (np.arange(n) * 1e8).astype(np.int64)         # 10Hz
    pose = np.zeros((n, 7))
    pose[:, 0] = np.arange(n) * 0.1                    # 1 m/s
    pose[:, 6] = 1.0
    rel = relative_chunk_from_arrays(t, pose, int(t[20]), horizon=5,
                                     dt_ns=int(1e8))
    np.testing.assert_allclose(rel[:, 0], np.arange(5) * 0.1, atol=1e-12)
    np.testing.assert_allclose(rel[:, 1:3], 0.0, atol=1e-12)


def test_rotating_frame_expresses_delta_in_local_frame():
    """t0 에서 z축 90° 회전 상태로 +x 이동 → 로컬 프레임에선 -y 방향."""
    n = 10
    t = (np.arange(n) * 1e8).astype(np.int64)
    pose = np.zeros((n, 7))
    pose[:, 0] = np.arange(n) * 0.1
    # 전 구간 z축 +90° 회전 고정
    pose[:, 5] = np.sin(np.pi / 4)
    pose[:, 6] = np.cos(np.pi / 4)
    rel = relative_chunk_from_arrays(t, pose, int(t[2]), horizon=3,
                                     dt_ns=int(1e8))
    # world +x 이동을 R_z(90°)^T 로 돌리면 local -y
    np.testing.assert_allclose(rel[1, :3], [0.0, -0.1, 0.0], atol=1e-12)


def test_out_of_range_raises(episode):
    ep = Episode.load(episode)
    t_key, _ = ep.pose_array("wrist_right")
    with pytest.raises(ValueError):
        ep.relative_chunk("wrist_right", int(t_key[-1]), horizon=10, hz=30)


def test_matrix_output_shape(episode):
    ep = Episode.load(episode)
    t_key, _ = ep.pose_array("head")
    m = ep.relative_chunk("head", int(t_key[5]), horizon=4, hz=30,
                          as_matrix=True)
    assert m.shape == (4, 4, 4)
    np.testing.assert_allclose(m[0], np.eye(4), atol=1e-9)
