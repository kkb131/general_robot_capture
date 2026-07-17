import json

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

from canonical_schema import Episode, EpisodeWriter
from canonical_schema.synthetic import SyntheticSpec, trajectory


def _write_episode(root, flush_every=None, spec=None):
    """합성 궤적을 EpisodeWriter 로 기록. flush_every: k프레임마다 부분 flush."""
    spec = spec or SyntheticSpec(duration_s=2.0, hz=30, jitter_ns=0)
    data = trajectory(spec)
    w = EpisodeWriter(root, metadata={"task_label": "pick_and_place",
                                      "expected_hz": spec.hz})
    ones = np.ones(25, dtype=bool)
    for k, t in enumerate(data["t_ns"]):
        t = int(t)
        w.append_pose("head", t, data["head"][k, :3], data["head"][k, 3:], True)
        for side in ("left", "right"):
            wr = data["wrist_" + side][k]
            w.append_pose("wrist_" + side, t, wr[:3], wr[3:], True)
            w.append_hand("hand_" + side, t, data["hand_" + side][k], ones)
        w.append_grasp(t, data["pinch_left"][k], data["pinch_right"][k])
        if flush_every and (k + 1) % flush_every == 0:
            w.flush_partial()
    w.append_event("user_mark", int(data["t_ns"][-1]), source="operator")
    w.add_clock_sync_estimate({"offset_ns": 123, "n_total": 20, "n_used": 10,
                               "rtt_min_ns": 1, "rtt_p50_ns": 2,
                               "offset_mad_ns": 0, "method": "A4-v1"})
    return w.finalize(), data


def test_roundtrip_lossless(tmp_path):
    path, data = _write_episode(tmp_path)
    ep = Episode.load(path)

    head = ep.stream("head")
    np.testing.assert_array_equal(head["t_ns"].to_numpy(), data["t_ns"])
    np.testing.assert_allclose(
        head[["px", "py", "pz"]].to_numpy(), data["head"][:, :3], atol=0)
    np.testing.assert_allclose(
        head[["qx", "qy", "qz", "qw"]].to_numpy(), data["head"][:, 3:], atol=0)

    hand = ep.stream("hand_right")
    assert len(hand) == len(data["t_ns"]) * 25
    # canonical 행 순서: (t_ns, joint_id)
    assert (hand.sort_values(["t_ns", "joint_id"], kind="stable")
            .reset_index(drop=True).equals(hand.reset_index(drop=True)))

    # arrow dtype 고정 확인
    sch = pq.read_schema(path / "poses/head.parquet")
    assert str(sch.field("t_ns").type) == "int64"
    assert str(sch.field("confidence").type) == "float"   # float32
    sch_h = pq.read_schema(path / "poses/hand_right.parquet")
    assert str(sch_h.field("joint_id").type) == "int8"


def test_partial_flush_equals_no_flush(tmp_path):
    p1, _ = _write_episode(tmp_path / "a", flush_every=None)
    p2, _ = _write_episode(tmp_path / "b", flush_every=7)
    for stream in ("head", "wrist_left", "hand_right", "grasp"):
        d1 = Episode.load(p1).stream(stream).reset_index(drop=True)
        d2 = Episode.load(p2).stream(stream).reset_index(drop=True)
        pd.testing.assert_frame_equal(d1, d2)
    # part 파일이 남아있지 않아야 함
    assert not list(p2.rglob("*.part-*.parquet"))


def test_finalize_writes_metadata_and_clock_sync(tmp_path):
    path, _ = _write_episode(tmp_path)
    meta = json.loads((path / "metadata.json").read_text())
    assert meta["schema_version"] == "1.0"
    assert meta["episode_id"] == path.name
    assert meta["status"] == "completed"
    cs = json.loads((path / "clock_sync.json").read_text())
    assert cs["adopted"]["offset_ns"] == 123
    assert cs["sign_convention"] == "t_host_ns = t_xr_ns - offset_ns"
    events = (path / "events.jsonl").read_text().splitlines()
    assert any(json.loads(l)["name"] == "user_mark" for l in events)


def test_finalize_removes_partial_suffix(tmp_path):
    path, _ = _write_episode(tmp_path)
    assert not path.name.endswith(".partial")
    assert not list(tmp_path.glob("*.partial"))


def test_recover_quarantines_crashed_episode(tmp_path):
    spec = SyntheticSpec(duration_s=2.0, hz=30, jitter_ns=0)
    data = trajectory(spec)
    w = EpisodeWriter(tmp_path, metadata={"task_label": "freeform"})
    for k, t in enumerate(data["t_ns"]):
        w.append_pose("head", int(t), data["head"][k, :3],
                      data["head"][k, 3:], True)
    w.flush_partial()          # 디스크에 part 존재
    # 추가 버퍼분은 flush 안 된 채 크래시 시뮬레이션 (finalize 미호출)
    w.append_pose("head", int(data["t_ns"][-1]) + 10**7,
                  [0, 0, 0], [0, 0, 0, 1], True)
    del w

    recovered = EpisodeWriter.recover_all(tmp_path)
    assert len(recovered) == 1
    qdir = recovered[0]
    assert qdir.parent.name == "_quarantine"
    meta = json.loads((qdir / "metadata.json").read_text())
    assert meta["recovered"] is True
    assert meta["status"] == "recovered"
    # flush 된 분량은 병합되어 읽을 수 있어야 함
    head = pd.read_parquet(qdir / "poses/head.parquet")
    assert len(head) == len(data["t_ns"])   # 마지막 미flush 행은 유실 (예상)
    assert not list(tmp_path.glob("*.partial"))


def test_abort_goes_to_quarantine(tmp_path):
    w = EpisodeWriter(tmp_path, metadata={"task_label": "freeform"})
    w.append_pose("head", 1000, [0, 0, 0], [0, 0, 0, 1], True)
    path = w.abort()
    assert path.parent.name == "_quarantine"
    meta = json.loads((path / "metadata.json").read_text())
    assert meta["status"] == "aborted"


def test_episode_id_no_collision(tmp_path):
    ids = {EpisodeWriter.make_episode_id() for _ in range(50)}
    assert len(ids) == 50


def test_append_hand_shape_check(tmp_path):
    w = EpisodeWriter(tmp_path)
    with pytest.raises(ValueError):
        w.append_hand("hand_left", 0, np.zeros((24, 7)), np.ones(24, bool))
    w.abort()
