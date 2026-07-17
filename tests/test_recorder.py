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
