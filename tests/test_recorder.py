import json
import threading
import time

import pytest
import zmq

from canonical_schema import Episode, EpisodeWriter
from canonical_schema.synthetic import SyntheticSpec
from host.recorder import Recorder
from host.session_manager import request
from tools.fake_xr_client import iter_messages


@pytest.fixture()
def recorder_rig(ephemeral_cfg):
    """recorder 스레드 + 테스트가 bridge 역할(PUB)을 하는 rig."""
    ctx = zmq.Context.instance()
    pub = ctx.socket(zmq.PUB)
    pub.bind(ephemeral_cfg.zmq_data)

    rec = Recorder(ephemeral_cfg)
    th = threading.Thread(target=rec.run, daemon=True)
    th.start()
    time.sleep(0.4)          # SUB 조인 + REP bind 대기

    yield ephemeral_cfg, pub

    rec.stop()
    th.join(timeout=3.0)
    pub.close(0)


def _publish_stream(pub, spec, t_host_base=None):
    """bridge 가 하듯 t_host_ns 를 붙여 frame/event PUB."""
    t_host = t_host_base or time.monotonic_ns()
    n = 0
    for msg in iter_messages(spec):
        msg["t_host_ns"] = t_host + n * 10 ** 6
        if msg["type"] == "frame":
            pub.send_multipart([b"frame", json.dumps(msg).encode()])
            n += 1
        elif msg["type"] == "event":
            pub.send_multipart([b"event", json.dumps(msg).encode()])
    return n


def test_start_record_stop_validates(recorder_rig):
    cfg, pub = recorder_rig
    # 클럭 동기 estimate 캐시 (bridge sync topic 흉내)
    pub.send_multipart([b"sync", json.dumps(
        {"type": "sync",
         "estimate": {"offset_ns": 999, "offset_mad_ns": 10, "n_total": 20,
                      "n_used": 10, "rtt_min_ns": 1, "rtt_p50_ns": 2,
                      "rtt_max_ns": 3, "method": "A4-v1"}}).encode()])
    time.sleep(0.2)

    r = request({"cmd": "start", "task_label": "pick_and_place",
                 "operator_id": "t"}, cfg)
    assert r["ok"], r

    spec = SyntheticSpec(duration_s=2.0, hz=30, seed=3,
                         hand_loss_windows={"right": [(0.5, 1.0)]})
    n_sent = _publish_stream(pub, spec)
    time.sleep(0.5)

    out = request({"cmd": "stop"}, cfg, timeout_s=30.0)
    assert out["ok"], out
    assert out["passed"], out["errors"]
    assert out["frames"] == n_sent

    ep = Episode.load(out["path"])
    assert len(ep.stream("head")) == n_sent
    assert ep.clock_sync["adopted"]["offset_ns"] == 999
    # tracking_lost begin/end 이벤트 기록 확인
    names = [e["name"] for e in ep.events]
    assert names.count("tracking_lost") == 2
    assert "episode_start" in names and "episode_stop" in names


def test_status_and_double_start(recorder_rig):
    cfg, pub = recorder_rig
    st = request({"cmd": "status"}, cfg)
    assert st["ok"] and st["recording"] is False

    r = request({"cmd": "start", "task_label": "freeform"}, cfg)
    assert r["ok"]
    r2 = request({"cmd": "start", "task_label": "freeform"}, cfg)
    assert not r2["ok"] and "already" in r2["error"]

    st = request({"cmd": "status"}, cfg)
    assert st["recording"] is True
    out = request({"cmd": "abort"}, cfg)
    assert out["ok"]
    assert "_quarantine" in out["path"]


def test_mark_event_recorded(recorder_rig):
    cfg, pub = recorder_rig
    request({"cmd": "start", "task_label": "freeform"}, cfg)
    _publish_stream(pub, SyntheticSpec(duration_s=0.5, hz=30))
    time.sleep(0.3)
    assert request({"cmd": "mark", "name": "fail"}, cfg)["ok"]
    out = request({"cmd": "stop"}, cfg, timeout_s=30.0)
    ep = Episode.load(out["path"])
    marks = [e for e in ep.events if e["name"] == "user_mark"]
    assert len(marks) == 1 and marks[0]["detail"] == "fail"
    assert marks[0]["source"] == "operator"


def _publish_cam_frames(pub, n, t0_ns=10 ** 9, size=(160, 120)):
    import cv2
    import numpy as np
    for i in range(n):
        img = np.full((size[1], size[0], 3), 40, dtype=np.uint8)
        cv2.putText(img, str(i), (10, size[1] // 2),
                    cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
        ok, buf = cv2.imencode(".jpg", img)
        assert ok
        meta = {"seq": i, "t_xr_ns": t0_ns + i * 33_000_000,
                "t_host_ns": time.monotonic_ns(), "source": 255,
                "n_bytes": len(buf)}
        pub.send_multipart([b"cam", json.dumps(meta).encode(),
                            buf.tobytes()])


def test_cam_recorded_only_when_armed(recorder_rig):
    cfg, pub = recorder_rig
    # 미시작 상태의 cam 프레임은 무시 (에러 없이)
    _publish_cam_frames(pub, 3)
    time.sleep(0.3)

    r = request({"cmd": "start", "task_label": "freeform"}, cfg)
    assert r["ok"], r
    _publish_stream(pub, SyntheticSpec(duration_s=0.5, hz=30, seed=1))
    _publish_cam_frames(pub, 8)
    time.sleep(0.8)

    out = request({"cmd": "stop"}, cfg, timeout_s=30.0)
    assert out["ok"], out
    hs = out["headset_cam"]
    assert hs["active"] is True
    assert hs["frames"] == 8 == hs["ts_rows"], "미시작 프레임 3개는 제외"

    ep = Episode.load(out["path"])
    assert (ep.path / "video/ego_main.mp4").exists()
    ts = ep.stream("ego_main_ts")
    assert len(ts) == 8
    assert int(ts["t_ns"].iloc[0]) == 10 ** 9      # XR 클럭 보존
    meta = json.loads((ep.path / "video/ego_main.meta.json").read_text())
    assert meta["clock"] == "xr"


def test_camera_probe_cached_and_written_at_start(recorder_rig):
    cfg, pub = recorder_rig
    probe = {"type": "event", "name": "camera_probe",
             "t_xr_ns": 5_000_000, "t_host_ns": time.monotonic_ns(),
             "detail": {"phase": "permission", "ts_source": "capture",
                        "gum": {"ok": True, "label": "passthrough-0"}}}
    pub.send_multipart([b"event", json.dumps(probe).encode()])
    time.sleep(0.3)

    r = request({"cmd": "start", "task_label": "freeform"}, cfg)
    assert r["ok"]
    _publish_stream(pub, SyntheticSpec(duration_s=0.5, hz=30, seed=2))
    time.sleep(0.4)
    out = request({"cmd": "stop"}, cfg, timeout_s=30.0)

    ep = Episode.load(out["path"])
    probes = [e for e in ep.events if e["name"] == "camera_probe"]
    assert len(probes) == 1, "start 이전 프로브가 재기록되어야 함"
    assert probes[0]["detail"]["gum"]["ok"] is True
    assert ep.metadata["device"]["camera"]["gum_ok"] is True
    assert ep.metadata["device"]["camera"]["label"] == "passthrough-0"


def test_ego_main_collision_policy(ephemeral_cfg, tmp_path):
    """외부 캠이 ego_main 점유 시 헤드셋 싱크는 ego_headset 으로."""
    from host.cam_recorder import CamRecorder, UVCSource
    ext = CamRecorder(UVCSource("/nonexistent.mp4"), stream_name="ego_main")
    rec = Recorder(ephemeral_cfg, cam=ext)
    assert rec.headset_cam.stream_name == "ego_headset"
    # 기본(외부 캠 external)은 ego_main 유지
    rec2 = Recorder(ephemeral_cfg)
    assert rec2.headset_cam.stream_name == "ego_main"


def test_state_topic_restores_caches(recorder_rig):
    """bridge state 재발행 → recorder 가 device/probe/config 캐시 복구."""
    cfg, pub = recorder_rig
    state = {"type": "state",
             "client_hello": {"detail": {"ua": "restored-ua",
                                         "app_version": "x/1"}},
             "camera_probe": {"detail": {"phase": "permission",
                                         "gum": {"ok": True,
                                                 "label": "cam0"}}},
             "cam_config": {"fps": 20, "ts_source": "capture"},
             "sync": None}
    pub.send_multipart([b"state", json.dumps(state).encode()])
    time.sleep(0.3)

    st = request({"cmd": "status"}, cfg)
    assert st["device"]["ua"] == "restored-ua"
    assert st["camera_probe"]["phase"] == "permission"

    # start 시 복구된 프로브가 에피소드에 반영
    r = request({"cmd": "start", "task_label": "freeform"}, cfg)
    assert r["ok"]
    assert "rx_hz" in r and "cam_rx_hz" in r     # 빈 에피소드 예방 신호
    _publish_stream(pub, SyntheticSpec(duration_s=0.5, hz=30, seed=7))
    time.sleep(0.4)
    out = request({"cmd": "stop"}, cfg, timeout_s=30.0)
    ep = Episode.load(out["path"])
    assert ep.metadata["device"]["camera"]["label"] == "cam0"
    assert any(e["name"] == "camera_probe" for e in ep.events)


def test_ctrl_port_conflict_friendly_exit(ephemeral_cfg):
    """5557 선점 시 SystemExit + 안내 (스택트레이스 크래시 금지)."""
    ctx = zmq.Context.instance()
    blocker = ctx.socket(zmq.REP)
    blocker.bind(ephemeral_cfg.zmq_ctrl)
    try:
        with pytest.raises(SystemExit):
            Recorder(ephemeral_cfg).run()
    finally:
        blocker.close(0)


def test_leftover_partial_recovered_on_startup(ephemeral_cfg):
    # 크래시 잔존물 생성
    w = EpisodeWriter(ephemeral_cfg.data_dir, metadata={})
    w.append_pose("head", 1000, [0, 0, 0], [0, 0, 0, 1], True)
    w.flush_partial()
    del w
    assert list(ephemeral_cfg.data_dir.glob("*.partial"))

    rec = Recorder(ephemeral_cfg)
    th = threading.Thread(target=rec.run, daemon=True)
    th.start()
    time.sleep(0.5)
    rec.stop()
    th.join(timeout=3.0)

    assert not list(ephemeral_cfg.data_dir.glob("*.partial"))
    q = list((ephemeral_cfg.data_dir / "_quarantine").iterdir())
    assert len(q) == 1
    meta = json.loads((q[0] / "metadata.json").read_text())
    assert meta["recovered"] is True
