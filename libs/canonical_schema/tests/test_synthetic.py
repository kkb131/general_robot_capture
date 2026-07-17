import numpy as np

from canonical_schema.synthetic import SyntheticSpec, trajectory


def test_seed_determinism():
    a = trajectory(SyntheticSpec(duration_s=2.0, hz=30, seed=42))
    b = trajectory(SyntheticSpec(duration_s=2.0, hz=30, seed=42))
    np.testing.assert_array_equal(a["t_ns"], b["t_ns"])
    np.testing.assert_array_equal(a["wrist_left"], b["wrist_left"])
    c = trajectory(SyntheticSpec(duration_s=2.0, hz=30, seed=43))
    assert not np.array_equal(a["t_ns"], c["t_ns"])


def test_timestamps_monotonic_with_jitter():
    d = trajectory(SyntheticSpec(duration_s=3.0, hz=90, jitter_ns=500_000))
    assert (np.diff(d["t_ns"]) >= 0).all()


def test_dropout_window_removes_frames():
    spec = SyntheticSpec(duration_s=4.0, hz=30, jitter_ns=0,
                         dropout_windows=((1.0, 2.0),))
    d = trajectory(spec)
    t_s = d["t_s"]
    assert not ((t_s >= 1.0) & (t_s < 2.0)).any()
    n_expected = 4.0 * 30 - 1.0 * 30
    assert abs(len(t_s) - n_expected) <= 2


def test_hand_loss_window():
    spec = SyntheticSpec(duration_s=4.0, hz=30, jitter_ns=0,
                         hand_loss_windows={"right": [(0.5, 1.5)]})
    d = trajectory(spec)
    in_win = (d["t_s"] >= 0.5) & (d["t_s"] < 1.5)
    assert not d["hand_tracked"]["right"][in_win].any()
    assert d["hand_tracked"]["right"][~in_win].all()
    assert d["hand_tracked"]["left"].all()


def test_tracking_reset_event():
    d = trajectory(SyntheticSpec(duration_s=3.0, hz=30,
                                 tracking_reset_at_s=1.0))
    names = [name for (_, name, _) in d["events"]]
    assert "tracking_reset" in names


def test_shapes_and_quaternions():
    d = trajectory(SyntheticSpec(duration_s=1.0, hz=30, jitter_ns=0))
    n = len(d["t_ns"])
    assert d["head"].shape == (n, 7)
    assert d["hand_left"].shape == (n, 25, 7)
    for key in ("head", "wrist_left", "wrist_right"):
        qn = np.linalg.norm(d[key][:, 3:], axis=1)
        np.testing.assert_allclose(qn, 1.0, atol=1e-9)
    # pinch 0..1
    assert (d["pinch_left"] >= 0).all() and (d["pinch_left"] <= 1).all()
    # 손 조인트가 wrist 주변에 분포 (0.2m 이내)
    dist = np.linalg.norm(
        d["hand_right"][:, :, :3] - d["wrist_right"][:, None, :3], axis=-1)
    assert dist.max() < 0.25
