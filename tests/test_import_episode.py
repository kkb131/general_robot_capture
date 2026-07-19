"""단독 수집 번들 임포터 (tools/import_episode) — 헤드셋 불필요 검증.

번들 fixture 는 fake_xr_client.record_jsonl(라이브와 동일 A2 포맷) +
pack_cam_frame 패킷으로 합성 — 포맷 동일성 전략의 e2e 증명.
"""

import gzip
import json
import struct

import cv2
import numpy as np
import pandas as pd
import pytest

from canonical_schema import Episode
from canonical_schema.synthetic import SyntheticSpec
from host.protocol import CAM_SOURCE_GUM, pack_cam_frame
from tools.fake_xr_client import record_jsonl
from tools.import_episode import Bundle, collect_bundles, import_bundle


def _jpeg(tag=0, w=160, h=120):
    img = np.full((h, w, 3), 60, dtype=np.uint8)
    cv2.putText(img, str(tag), (10, h // 2), cv2.FONT_HERSHEY_SIMPLEX,
                1, (255, 255, 255), 2)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def _write_cam_bin(path, n, t0_ns=1_000_000_000, dt_ns=66_000_000,
                   seq_skip=()):
    with open(path, "wb") as f:
        seq = 0
        for i in range(n):
            while seq in seq_skip:
                seq += 1
            pkt = pack_cam_frame(seq, t0_ns + i * dt_ns, _jpeg(i),
                                 source=CAM_SOURCE_GUM)
            f.write(struct.pack("<I", len(pkt)) + pkt)
            seq += 1


@pytest.fixture()
def bundle_dir(tmp_path):
    """에피소드 1개 번들: pose(2초 30Hz) + cam 20패킷 + meta."""
    d = tmp_path / "downloads"
    d.mkdir()
    eid = "episode_20260719_010101_abcdef"
    record_jsonl(str(d / (eid + ".pose.a2.jsonl")),
                 SyntheticSpec(duration_s=2.0, hz=30, jitter_ns=0))
    _write_cam_bin(d / (eid + ".cam.bin"), 20)
    (d / (eid + ".meta.json")).write_text(json.dumps({
        "episode_id": eid, "task_label": "pick_and_place",
        "operator_id": "standalone01", "expected_hz": 30,
        "cam_config": {"fps": 15, "ts_source": "videoframe_anchor"},
        "counts": {"frames": 60, "cam_packets": 20}, "closed": True}))
    return d, eid


def test_import_pose_only_passes_validator(tmp_path):
    pose = tmp_path / "pose.a2.jsonl"
    record_jsonl(str(pose), SyntheticSpec(duration_s=2.0, hz=30, jitter_ns=0))
    r = import_bundle(Bundle(pose=pose), tmp_path / "out")
    assert r.passed, r.qc_errors
    assert r.frames == 60

    ep = Episode.load(r.path)
    assert len(ep.stream("head")) == 60
    assert len(ep.stream("grasp")) == 60
    cs = ep.clock_sync
    assert cs["method"] == "single_device"
    assert cs["adopted"]["offset_ns"] == 0


def test_import_with_cam(bundle_dir, tmp_path):
    d, eid = bundle_dir
    bundles = collect_bundles(d)
    assert len(bundles) == 1
    r = import_bundle(bundles[0], tmp_path / "out")
    assert r.passed, r.qc_errors
    assert r.cam_report["frames"] == 20 == r.cam_report["ts_rows"]

    ep = Episode.load(r.path)
    assert ep.path.name == eid                     # episode_id 보존
    ts = ep.stream("ego_main_ts")
    assert len(ts) == 20
    assert int(ts["t_ns"].iloc[0]) == 1_000_000_000   # 패킷 t_xr_ns 보존
    cap = cv2.VideoCapture(str(ep.path / "video/ego_main.mp4"))
    assert int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) == 20
    cap.release()
    meta = json.loads((ep.path / "video/ego_main.meta.json").read_text())
    assert meta["clock"] == "xr"
    assert meta["ts_source"] == "videoframe_anchor"
    assert meta["pipeline"] == "standalone_import"
    # meta.json 메타데이터 반영
    assert ep.metadata["task_label"] == "pick_and_place"
    assert ep.metadata["operator_id"] == "standalone01"


def test_gzip_pose_equivalent(tmp_path):
    spec = SyntheticSpec(duration_s=1.0, hz=30, jitter_ns=0)
    plain = tmp_path / "pose.a2.jsonl"
    record_jsonl(str(plain), spec)
    gz = tmp_path / "gzdir" / "pose.a2.jsonl.gz"
    gz.parent.mkdir()
    gz.write_bytes(gzip.compress(plain.read_bytes()))

    r1 = import_bundle(Bundle(pose=plain), tmp_path / "out1")
    r2 = import_bundle(Bundle(pose=gz), tmp_path / "out2")
    assert r1.passed and r2.passed
    h1 = Episode.load(r1.path).stream("head").reset_index(drop=True)
    h2 = Episode.load(r2.path).stream("head").reset_index(drop=True)
    pd.testing.assert_frame_equal(h1, h2)


def test_events_preserved_and_hello_renamed(tmp_path):
    pose = tmp_path / "pose.a2.jsonl"
    record_jsonl(str(pose), SyntheticSpec(
        duration_s=2.0, hz=30, jitter_ns=0,
        hand_loss_windows={"left": [(0.5, 1.0)]}))
    # user_mark 수동 추가 (record_jsonl 은 user_mark 를 생성하지 않음)
    with open(pose, "a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "event", "t_xr_ns": 2_500_000_000,
                            "name": "user_mark",
                            "detail": {"via": "test"}}) + "\n")

    r = import_bundle(Bundle(pose=pose), tmp_path / "out")
    assert r.passed, r.qc_errors
    ep = Episode.load(r.path)
    names = [e["name"] for e in ep.events]
    assert "client_hello" in names                 # hello 개명
    assert names.count("tracking_lost") == 2       # begin/end
    assert "user_mark" in names
    assert "episode_start" in names and "episode_stop" in names
    marks = [e for e in ep.events if e["name"] == "user_mark"]
    assert marks[0]["clock"] == "xr"
    # hello → device 모델 파싱 (synthetic UA 는 unknown)
    assert ep.metadata["device"]["app_version"].startswith("fake_xr_client")


def test_truncation_tolerated(tmp_path):
    pose = tmp_path / "pose.a2.jsonl"
    record_jsonl(str(pose), SyntheticSpec(duration_s=1.0, hz=30, jitter_ns=0))
    # jsonl 꼬리 절단 (마지막 라인 반토막)
    data = pose.read_bytes()
    pose.write_bytes(data[: len(data) - 40])
    # cam.bin 중간 절단
    cam = tmp_path / "cam.bin"
    _write_cam_bin(cam, 10)
    cdata = cam.read_bytes()
    cam.write_bytes(cdata[: len(cdata) - 100])

    r = import_bundle(Bundle(pose=pose, cam=cam), tmp_path / "out")
    assert r.passed, r.qc_errors
    assert r.frames == 29                          # 마지막 프레임 손실
    assert r.cam_report["frames"] == 9             # 마지막 패킷 손실
    assert any("unparseable" in w for w in r.warnings)
    assert any("truncated" in w for w in r.warnings)


def test_task_override_and_id_collision(bundle_dir, tmp_path):
    d, eid = bundle_dir
    out = tmp_path / "out"
    b = collect_bundles(d)[0]
    r1 = import_bundle(b, out, task="valve", operator="cli-op")
    assert Episode.load(r1.path).metadata["task_label"] == "valve"
    assert Episode.load(r1.path).metadata["operator_id"] == "cli-op"
    # 같은 번들 재임포트 → id 충돌 suffix
    r2 = import_bundle(b, out)
    assert r2.path.name != eid
    assert r2.path.name.startswith(eid + "_imp")
    assert any("충돌" in w for w in r2.warnings)


def test_cam_seq_gap_reported(tmp_path):
    pose = tmp_path / "pose.a2.jsonl"
    record_jsonl(str(pose), SyntheticSpec(duration_s=1.0, hz=30, jitter_ns=0))
    cam = tmp_path / "cam.bin"
    _write_cam_bin(cam, 10, seq_skip=(3, 7))       # 2프레임 유실 시뮬레이션
    r = import_bundle(Bundle(pose=pose, cam=cam), tmp_path / "out")
    assert r.cam_report["seq_lost"] == 2


def test_tracking_reset_still_fails_qc(tmp_path):
    """R4 실격(유예 이후 리셋)이 임포트 경로로 가려지지 않아야 함."""
    pose = tmp_path / "pose.a2.jsonl"
    record_jsonl(str(pose), SyntheticSpec(duration_s=5.0, hz=30, jitter_ns=0,
                                          tracking_reset_at_s=3.0))
    r = import_bundle(Bundle(pose=pose), tmp_path / "out")
    assert not r.passed
    assert any("tracking_reset" in e for e in r.qc_errors)


def test_early_tracking_reset_passes_with_warning(tmp_path):
    """세션 초기(유예 내) 리셋은 임포트 후에도 경고+통과."""
    pose = tmp_path / "pose.a2.jsonl"
    record_jsonl(str(pose), SyntheticSpec(duration_s=5.0, hz=30, jitter_ns=0,
                                          tracking_reset_at_s=0.3))
    r = import_bundle(Bundle(pose=pose), tmp_path / "out")
    assert r.passed, r.qc_errors
    report = Episode.load(r.path).validate()
    assert any("유예" in w for w in report.warnings)


def test_frame_writer_shared_unit(tmp_path):
    """추출된 write_frame 단위 검증 (recorder 경로는 기존 테스트가 가드)."""
    from canonical_schema import EpisodeWriter
    from host.frame_writer import write_frame
    from tools.fake_xr_client import iter_messages

    w = EpisodeWriter(tmp_path)
    frame = next(m for m in iter_messages(
        SyntheticSpec(duration_s=1.0, hz=30)) if m["type"] == "frame")
    assert write_frame(w, frame) == []
    bad = dict(frame)
    del bad["head"]
    assert write_frame(w, bad) != []
    w.abort()


def test_cli_main(bundle_dir, tmp_path, capsys):
    from tools.import_episode import main
    d, eid = bundle_dir
    rc = main([str(d), "--out", str(tmp_path / "out")])
    assert rc == 0
    out = capsys.readouterr().out
    assert "QC PASSED" in out
