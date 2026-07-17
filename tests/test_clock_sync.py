import statistics

import pytest

from host.clock_sync import (
    SyncSample, estimate_offset, repeatability_report, simulate_estimates,
)


def test_estimate_recovers_known_offset():
    """T-A5: 알려진 오프셋 주입 → 복원 오차 한계 내."""
    true_offset = 1_234_567_890
    ests = simulate_estimates(true_offset, runs=3, seed=1)
    for e in ests:
        # 경로 비대칭 100µs 모델 → 복원 오차는 1ms 이내여야 함
        assert abs(e["offset_ns"] - true_offset) < 1_000_000
        assert e["n_used"] == 10
        assert e["method"] == "A4-v1"


def test_outlier_rtt_samples_ignored():
    """RTT 상위 절반은 채택에서 제외 — 지연 스파이크에 강건."""
    base_offset = 5_000_000
    samples = []
    t = 10 ** 9
    for i in range(20):
        if i % 2 == 0:
            rtt = 2_000_000          # 정상 RTT 2ms
            wild = 0
        else:
            rtt = 80_000_000         # 스파이크 80ms
            wild = 40_000_000        # 큰 비대칭 오차
        t_xr = t + rtt // 2 + base_offset + wild * (i % 2)
        samples.append(SyncSample("n%d" % i, t, t + rtt, t_xr))
        t += 50_000_000
    est = estimate_offset(samples)
    assert abs(est["offset_ns"] - base_offset) < 100_000
    assert est["n_used"] == 10


def test_repeatability_report_shape():
    ests = simulate_estimates(777_000_000, runs=3, seed=2)
    rep = repeatability_report(ests)
    assert rep["n_runs"] == 3
    assert rep["max_abs_deviation_ns"] >= rep["median_abs_deviation_ns"]
    assert len(rep["runs"]) == 3
    # 3회 편차가 비대칭 모델(100µs) 수준에 머무는지
    assert rep["offset_span_ns"] < 2_000_000


def test_estimate_empty_raises():
    with pytest.raises(ValueError):
        estimate_offset([])


def test_offset_sign_convention():
    """t_host_ns = t_xr_ns - offset_ns 부호 검증 (clarification #5)."""
    # XR 클럭이 호스트보다 100ms 앞섬 → offset = +100ms
    t_host = 10 ** 9
    rtt = 2_000_000
    t_xr = t_host + rtt // 2 + 100_000_000
    s = SyncSample("n", t_host, t_host + rtt, t_xr)
    est = estimate_offset([s])
    assert est["offset_ns"] == pytest.approx(100_000_000, abs=1000)
    # 복원: XR 시각에서 offset 을 빼면 호스트 시각
    assert (t_xr - est["offset_ns"]) == pytest.approx(t_host + rtt // 2,
                                                      abs=1000)
