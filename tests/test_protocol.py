import numpy as np

from canonical_schema.synthetic import SyntheticSpec
from host import protocol
from tools.fake_xr_client import iter_messages


def _first_frame(spec=None):
    for msg in iter_messages(spec or SyntheticSpec(duration_s=1.0, hz=30)):
        if msg["type"] == "frame":
            return msg
    raise AssertionError("no frame")


def test_fake_client_frames_pass_validation():
    spec = SyntheticSpec(duration_s=1.0, hz=30,
                         hand_loss_windows={"left": [(0.3, 0.6)]})
    n = 0
    for msg in iter_messages(spec):
        if msg["type"] == "frame":
            assert protocol.validate_frame(msg) == []
            n += 1
    assert n > 20


def test_validate_frame_detects_missing_fields():
    f = _first_frame()
    bad = dict(f)
    del bad["head"]
    assert any("head" in e for e in protocol.validate_frame(bad))
    bad = dict(f)
    bad["t_xr_ns"] = "not-int"
    assert any("t_xr_ns" in e for e in protocol.validate_frame(bad))
    bad = dict(f)
    bad["hands"] = {"left": [{"j": 0}], "right": None}
    assert any("25-array" in e for e in protocol.validate_frame(bad))


def test_parse_hand_shapes_and_nulls():
    f = _first_frame()
    got = protocol.parse_hand(f, "right")
    assert got is not None
    joints7, valid25, radius25 = got
    assert joints7.shape == (25, 7)
    assert valid25.all()
    assert np.isfinite(radius25).all()

    # 미추적 손 → None
    spec = SyntheticSpec(duration_s=1.0, hz=30,
                         hand_loss_windows={"left": [(0.0, 99.0)]})
    f2 = _first_frame(spec)
    assert protocol.parse_hand(f2, "left") is None
    p, q, valid = protocol.parse_wrist(f2, "left")
    assert p is None and not valid


def test_parse_hand_partial_joint_null():
    f = _first_frame()
    f["hands"]["right"][3]["p"] = None
    joints7, valid25, _ = protocol.parse_hand(f, "right")
    assert not valid25[3]
    assert np.isnan(joints7[3]).all()
    assert valid25[4]


def test_pinch_from_distance():
    assert protocol.pinch_from_distance(0.20) == 0.0
    assert protocol.pinch_from_distance(0.05) == 1.0
    mid = protocol.pinch_from_distance(
        (protocol.PINCH_D_OPEN + protocol.PINCH_D_CLOSED) / 2)
    assert abs(mid - 0.5) < 1e-9
