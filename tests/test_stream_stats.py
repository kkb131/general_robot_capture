"""T-A2 완료 조건: 스트림 통계 (fixture 는 fake_xr_client 레코드 모드로
결정론 생성 — 스펙의 '녹화된 fixture' 를 시드 고정 합성으로 대체)."""

import pytest

from canonical_schema.synthetic import SyntheticSpec
from tools.fake_xr_client import record_jsonl
from tools.stream_stats import stats_from_jsonl


def test_stats_on_clean_stream(tmp_path):
    p = tmp_path / "stream.jsonl"
    record_jsonl(str(p), SyntheticSpec(duration_s=5.0, hz=72, jitter_ns=0))
    s = stats_from_jsonl(str(p), expected_hz=72)
    assert s["n"] == pytest.approx(5 * 72, abs=2)
    assert s["mean_hz"] == pytest.approx(72, rel=0.02)
    assert s["drop_rate"] < 0.01
    assert s["counts"]["hello"] == 1
    assert s["dt_ms"]["p95"] < 20.0


def test_stats_detect_dropout(tmp_path):
    p = tmp_path / "stream_drop.jsonl"
    record_jsonl(str(p), SyntheticSpec(
        duration_s=5.0, hz=72, jitter_ns=0,
        dropout_windows=((1.0, 2.0),),
        hand_loss_windows={"right": [(3.0, 3.5)]}))
    s = stats_from_jsonl(str(p), expected_hz=72)
    assert s["drop_rate"] == pytest.approx(0.2, abs=0.03)
    assert s["max_gap_ms"] > 900
    # 손 손실 전이 이벤트가 기록되어야 함 (begin+end)
    assert s["counts"]["event"] >= 2
