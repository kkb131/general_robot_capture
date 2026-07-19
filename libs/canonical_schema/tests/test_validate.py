import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from canonical_schema import Episode, QCConfig
from canonical_schema.synthetic import SyntheticSpec, write_synthetic_episode


@pytest.fixture()
def episode(tmp_path):
    path = write_synthetic_episode(
        tmp_path, SyntheticSpec(duration_s=3.0, hz=30, jitter_ns=0))
    return path


def _rewrite(path, df):
    """pandas → parquet 재기록 (기존 dtype 유지)."""
    table = pa.Table.from_pandas(df, preserve_index=False)
    pq.write_table(table, path)


def test_pristine_passes(episode):
    r = Episode.load(episode).validate()
    assert r.passed, r.all_errors()
    assert not r.all_errors()
    assert r.streams["head"].mean_hz == pytest.approx(30.0, rel=0.02)
    assert r.streams["head"].drop_rate < 0.01


def test_nan_confidence_allowed_with_note(episode):
    r = Episode.load(episode).validate()
    assert r.passed
    assert any("NaN" in n for n in r.streams["head"].notes)


def test_missing_required_file_fails(episode):
    (episode / "poses/wrist_left.parquet").unlink()
    r = Episode.load(episode).validate()
    assert not r.passed
    assert any("wrist_left" in e for e in r.errors)


def test_missing_confidence_column_fails(episode):
    p = episode / "poses/head.parquet"
    df = pd.read_parquet(p).drop(columns=["confidence"])
    _rewrite(p, df)
    r = Episode.load(episode).validate()
    assert not r.passed
    assert any("confidence" in e for e in r.streams["head"].errors)


def test_wrong_dtype_fails(episode):
    p = episode / "poses/head.parquet"
    df = pd.read_parquet(p)
    df["t_ns"] = df["t_ns"].astype("float64")
    _rewrite(p, df)
    r = Episode.load(episode).validate()
    assert not r.passed
    assert any("t_ns" in e and "dtype" in e for e in r.streams["head"].errors)


def test_non_monotonic_fails(episode):
    p = episode / "poses/head.parquet"
    df = pd.read_parquet(p)
    t = df["t_ns"].to_numpy().copy()
    t[5], t[6] = t[6], t[5] + 10**9   # 역행 생성
    df["t_ns"] = t
    _rewrite(p, df)
    r = Episode.load(episode).validate()
    assert not r.passed
    assert any("monotonic" in e for e in r.streams["head"].errors)


def test_unnormalized_quat_fails(episode):
    p = episode / "poses/head.parquet"
    df = pd.read_parquet(p)
    df.loc[3:5, "qw"] = df.loc[3:5, "qw"] * 2.0
    _rewrite(p, df)
    r = Episode.load(episode).validate()
    assert not r.passed
    assert any("quaternion" in e for e in r.streams["head"].errors)


def test_empty_required_stream_fails(episode):
    p = episode / "poses/head.parquet"
    df = pd.read_parquet(p).iloc[0:0]
    _rewrite(p, df)
    r = Episode.load(episode).validate()
    assert not r.passed
    assert any("empty" in e for e in r.streams["head"].errors)


def test_joint_id_out_of_range_fails(episode):
    p = episode / "poses/hand_left.parquet"
    df = pd.read_parquet(p)
    df.loc[df.index[:5], "joint_id"] = np.int8(30)
    _rewrite(p, df)
    r = Episode.load(episode).validate()
    assert not r.passed
    assert any("joint_id" in e for e in r.streams["hand_left"].errors)


def test_metadata_missing_field_fails(episode):
    mp = episode / "metadata.json"
    meta = json.loads(mp.read_text())
    del meta["operator_id"]
    mp.write_text(json.dumps(meta))
    r = Episode.load(episode).validate()
    assert not r.passed
    assert any("operator_id" in e for e in r.errors)


def test_tracking_reset_disqualifies(tmp_path):
    """유예(기본 2s) 이후의 리셋 = R4 실격."""
    path = write_synthetic_episode(
        tmp_path, SyntheticSpec(duration_s=5.0, hz=30, jitter_ns=0,
                                tracking_reset_at_s=3.0))
    ep = Episode.load(path)
    r = ep.validate()
    assert not r.passed
    assert any("tracking_reset" in e for e in r.errors)
    # config 완화 시 통과
    r2 = ep.validate(QCConfig(allow_tracking_reset=True))
    assert r2.passed, r2.all_errors()


def test_tracking_reset_within_grace_is_warning(tmp_path):
    """세션 초기 정착 리셋(유예 내) = 경고 + 통과 (clarification #12).
    Quest 3 실측: 세션 시작 +93ms 에 reset 발화 — 시연 내용과 무관."""
    path = write_synthetic_episode(
        tmp_path, SyntheticSpec(duration_s=5.0, hz=30, jitter_ns=0,
                                tracking_reset_at_s=0.5))
    ep = Episode.load(path)
    r = ep.validate()
    assert r.passed, r.all_errors()
    assert any("tracking_reset" in w and "유예" in w for w in r.warnings)
    # 유예 0 이면 종전대로 실격
    r2 = ep.validate(QCConfig(tracking_reset_grace_s=0.0))
    assert not r2.passed


def test_missing_clock_sync_adopted_fails(episode):
    cp = episode / "clock_sync.json"
    cs = json.loads(cp.read_text())
    cs["adopted"] = None
    cp.write_text(json.dumps(cs))
    r = Episode.load(episode).validate()
    assert not r.passed
    assert any("clock_sync" in e for e in r.errors)
    r2 = Episode.load(episode).validate(QCConfig(require_clock_sync=False))
    assert r2.passed, r2.all_errors()


def test_dropout_detected(tmp_path):
    path = write_synthetic_episode(
        tmp_path, SyntheticSpec(duration_s=4.0, hz=30, jitter_ns=0,
                                dropout_windows=((1.0, 1.6),)))
    r = Episode.load(path).validate()
    head = r.streams["head"]
    # 4초 중 0.6초 누락 → drop_rate ≈ 0.15, gap 구간 검출
    assert head.drop_rate == pytest.approx(0.15, abs=0.03)
    assert head.max_gap_ms > 500
    assert head.tracking_loss_segments, "gap 이 loss 구간으로 검출되어야 함"
    assert any("drop_rate" in w for w in head.warnings)


def test_hand_loss_reflected_in_wrist_validity(tmp_path):
    path = write_synthetic_episode(
        tmp_path, SyntheticSpec(duration_s=4.0, hz=30, jitter_ns=0,
                                hand_loss_windows={"left": [(1.0, 2.0)]}))
    r = Episode.load(path).validate()
    wl = r.streams["wrist_left"]
    assert wl.valid_ratio == pytest.approx(0.75, abs=0.05)
    assert wl.tracking_loss_segments
    # hand_left 행 수도 그만큼 감소
    ep = Episode.load(path)
    n_frames = len(ep.stream("head"))
    assert len(ep.stream("hand_left")) == pytest.approx(
        n_frames * 0.75 * 25, rel=0.05)


def test_report_json_serializable(episode):
    r = Episode.load(episode).validate()
    doc = json.loads(r.to_json())
    assert doc["passed"] is True
    assert "head" in doc["streams"]


def _write_video_ts(path, t_ns):
    from canonical_schema import VIDEO_TS_ARROW_SCHEMA
    t = np.asarray(t_ns, dtype=np.int64)
    table = pa.Table.from_arrays(
        [pa.array(np.arange(len(t), dtype=np.int32)), pa.array(t)],
        schema=VIDEO_TS_ARROW_SCHEMA)
    pq.write_table(table, path)


def test_video_ts_glob_multiple_streams(episode):
    """다중 video 스트림 일반화: ego_main(헤드셋) + external(외부) 동시 검증."""
    vdir = episode / "video"
    _write_video_ts(vdir / "ego_main_ts.parquet", [100, 200, 300])
    (vdir / "ego_main.mp4").write_bytes(b"fake")
    (vdir / "ego_main.meta.json").write_text(
        json.dumps({"clock": "xr", "source": "headset"}))
    _write_video_ts(vdir / "external_ts.parquet", [10, 20])
    (vdir / "external.mp4").write_bytes(b"fake")

    r = Episode.load(episode).validate()
    assert r.passed, r.all_errors()
    assert "ego_main_ts" in r.streams and "external_ts" in r.streams
    assert r.streams["ego_main_ts"].n_samples == 3
    assert any("clock=xr" in n for n in r.streams["ego_main_ts"].notes)


def test_video_ts_non_monotonic_fails(episode):
    vdir = episode / "video"
    _write_video_ts(vdir / "ego_main_ts.parquet", [300, 100, 200])
    (vdir / "ego_main.mp4").write_bytes(b"fake")
    r = Episode.load(episode).validate()
    assert not r.passed
    assert any("monotonic" in e for e in r.streams["ego_main_ts"].errors)


def test_video_ts_orphan_warns(episode):
    _write_video_ts(episode / "video/external_ts.parquet", [1, 2])
    r = Episode.load(episode).validate()
    assert r.passed          # 경고만
    assert any("mp4 missing" in w for w in r.streams["external_ts"].warnings)
