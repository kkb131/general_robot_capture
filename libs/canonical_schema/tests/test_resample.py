import json

import numpy as np
import pytest

from canonical_schema import Episode
from canonical_schema.synthetic import SyntheticSpec, write_synthetic_episode


@pytest.fixture()
def episode(tmp_path):
    return write_synthetic_episode(
        tmp_path, SyntheticSpec(duration_s=4.0, hz=30, jitter_ns=0))


def _analytic_wrist_right(t_s):
    phase = 1.3
    return np.stack([0.25 + 0.15 * np.sin(0.8 * t_s + phase),
                     1.1 + 0.10 * np.sin(1.1 * t_s + phase),
                     -0.35 + 0.12 * np.cos(0.6 * t_s + phase)], axis=-1)


def test_resample_position_error_bound(episode):
    ep = Episode.load(episode)
    out = ep.resample("wrist_right", hz=90)
    t0 = SyntheticSpec().t0_ns
    t_s = (out["t_ns"].to_numpy() - t0) / 1e9
    expected = _analytic_wrist_right(t_s)
    got = out[["px", "py", "pz"]].to_numpy()
    err = np.linalg.norm(got - expected, axis=1)
    # 30Hz 키의 선형보간 오차 한계 (저주파 사인 → 수십 µm 수준)
    assert err.max() < 1e-3, "max interp error %.2e m" % err.max()
    assert out["valid"].all()


def test_resample_quat_normalized(episode):
    ep = Episode.load(episode)
    out = ep.resample("head", hz=45)
    qn = np.linalg.norm(out[["qx", "qy", "qz", "qw"]].to_numpy(), axis=1)
    np.testing.assert_allclose(qn, 1.0, atol=1e-9)


def test_resample_gap_marked_invalid(tmp_path):
    path = write_synthetic_episode(
        tmp_path, SyntheticSpec(duration_s=4.0, hz=30, jitter_ns=0,
                                dropout_windows=((1.0, 2.0),)))
    ep = Episode.load(path)
    out = ep.resample("head", hz=30, gap_factor=3.0)
    t0 = SyntheticSpec().t0_ns
    t_s = (out["t_ns"].to_numpy() - t0) / 1e9
    in_gap = (t_s > 1.05) & (t_s < 1.95)
    assert not out.loc[in_gap, "valid"].any(), "gap 구간은 valid=False"
    assert out.loc[~in_gap, "valid"].mean() > 0.95


def test_resample_hand_per_joint(episode):
    ep = Episode.load(episode)
    out = ep.resample("hand_right", hz=15)
    assert set(out["joint_id"].unique()) == set(range(25))
    # long 포맷 (t_ns, joint_id) 정렬 확인
    assert (out.sort_values(["t_ns", "joint_id"], kind="stable")
            .reset_index(drop=True).equals(out))
    # 각 조인트 동일 샘플 수
    counts = out.groupby("joint_id").size()
    assert counts.nunique() == 1


def test_save_derived_writes_params(episode):
    ep = Episode.load(episode)
    ep.resample("wrist_left", hz=20, save_derived=True)
    d = episode / "derived"
    files = list(d.glob("*.parquet"))
    assert len(files) == 1
    params = json.loads(
        (d / files[0].name.replace(".parquet", ".params.json")).read_text())
    assert params["op"] == "resample"
    assert params["hz"] == 20
    # 원본은 불변 (P1)
    assert (episode / "poses/wrist_left.parquet").exists()


def test_resample_no_valid_raises(tmp_path):
    path = write_synthetic_episode(
        tmp_path, SyntheticSpec(duration_s=2.0, hz=30, jitter_ns=0,
                                hand_loss_windows={"left": [(0.0, 999.0)]}))
    ep = Episode.load(path)
    with pytest.raises(ValueError):
        ep.resample("wrist_left", hz=30)
