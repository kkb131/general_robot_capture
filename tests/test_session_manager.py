"""T-A4 완료 조건: 세션 3회 연속 → 에피소드 디렉토리 3개, ID 충돌 없음."""

import json
import random
import threading
import time

import pytest
import zmq

from canonical_schema.synthetic import SyntheticSpec
from host.recorder import Recorder
from host.session_manager import cmd_start, make_start_hint, request
from tools.fake_xr_client import iter_messages


@pytest.fixture()
def rig(ephemeral_cfg):
    ctx = zmq.Context.instance()
    pub = ctx.socket(zmq.PUB)
    pub.bind(ephemeral_cfg.zmq_data)
    rec = Recorder(ephemeral_cfg)
    th = threading.Thread(target=rec.run, daemon=True)
    th.start()
    time.sleep(0.4)
    yield ephemeral_cfg, pub
    rec.stop()
    th.join(timeout=3.0)
    pub.close(0)


def _stream(pub, seed):
    for msg in iter_messages(SyntheticSpec(duration_s=0.5, hz=30, seed=seed)):
        msg["t_host_ns"] = time.monotonic_ns()
        topic = b"frame" if msg["type"] == "frame" else b"event"
        pub.send_multipart([topic, json.dumps(msg).encode()])


def test_three_consecutive_sessions_no_collision(rig):
    cfg, pub = rig
    paths = []
    for i in range(3):
        r = cmd_start(cfg, task="pick_and_place", operator="op%d" % i,
                      hints=True, notes="", seed=i)
        assert r["ok"], r
        _stream(pub, seed=i)
        time.sleep(0.4)
        out = request({"cmd": "stop"}, cfg, timeout_s=30.0)
        assert out["ok"], out
        paths.append(out["path"])

    assert len(set(paths)) == 3, "에피소드 디렉토리 ID 충돌"
    episodes = [d for d in cfg.data_dir.iterdir()
                if d.name.startswith("episode_")]
    assert len(episodes) == 3


def test_start_hint_recorded_in_metadata(rig):
    cfg, pub = rig
    r = cmd_start(cfg, task="valve", operator="op", hints=True, notes="n",
                  seed=42)
    assert r["ok"]
    _stream(pub, seed=9)
    time.sleep(0.4)
    out = request({"cmd": "stop"}, cfg, timeout_s=30.0)
    meta = json.loads(
        (cfg.data_dir / out["path"].split("/")[-1] / "metadata.json")
        .read_text())
    assert meta["start_hint"] == make_start_hint(random.Random(42))
    assert meta["task_label"] == "valve"
    assert meta["operator_id"] == "op"


def test_hint_generator_varies():
    hints = {make_start_hint(random.Random(s)) for s in range(30)}
    assert len(hints) > 5, "힌트 조합이 다양해야 함 (P7)"


def test_request_timeout_when_no_recorder(tmp_path):
    from host.config import CaptureConfig
    cfg = CaptureConfig(zmq_ctrl="tcp://127.0.0.1:59999")
    out = request({"cmd": "status"}, cfg, timeout_s=0.3)
    assert not out["ok"]
    assert "응답 없음" in out["error"]
