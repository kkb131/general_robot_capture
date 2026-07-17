"""T-A3 핵심 완료 조건: 합성 스트림 → validator 100% 통과 에피소드.

전체 체인: fake_xr_client(WS) → bridge(t_host_ns 스탬프, A4 동기, ZMQ PUB)
→ recorder(SUB, EpisodeWriter) → 에피소드 디렉토리 → canonical_schema 검증.

기본은 6초 축약판, `-m slow` 로 60초 공식판 실행.
"""

import asyncio
import threading
import time

import pytest

from canonical_schema import Episode
from canonical_schema.synthetic import SyntheticSpec
from host.bridge import Bridge
from host.recorder import Recorder
from host.session_manager import request
from tools.fake_xr_client import run_fake_client

OFFSET_MS = 137.0


def _run_chain(cfg, duration_s: float, hz: float,
               with_cam: bool = False) -> dict:
    recorder = Recorder(cfg)
    th = threading.Thread(target=recorder.run, daemon=True)
    th.start()
    time.sleep(0.4)

    async def scenario():
        bridge = Bridge(cfg)
        await bridge.start()
        # ZMQ PUB-SUB 구독 전파 대기 (실전에선 데몬 기동↔헤드셋 접속 간격이
        # 충분해 불필요 — 테스트는 bind 직후 송신하므로 slow-joiner 회피 필요)
        await asyncio.sleep(0.3)
        try:
            url = "ws://127.0.0.1:%d/ws" % bridge.ws_port
            cam_url = ("ws://127.0.0.1:%d/cam" % bridge.ws_port
                       if with_cam else None)
            r = request({"cmd": "start", "task_label": "pick_and_place",
                         "operator_id": "e2e", "start_hint": "정면 0도"}, cfg)
            assert r["ok"], r
            spec = SyntheticSpec(
                duration_s=duration_s, hz=hz, seed=11,
                clock_offset_ns=int(OFFSET_MS * 1e6),
                hand_loss_windows={"left": [(duration_s * 0.4,
                                             duration_s * 0.55)]})
            stats = await run_fake_client(url, spec, cam_url=cam_url,
                                          cam_fps=15.0)
            await asyncio.sleep(0.6)   # 잔여 PUB 드레인 + 동기 완료
            out = request({"cmd": "stop"}, cfg, timeout_s=30.0)
            out["_sent"] = stats["sent"]
            out["_cam_sent"] = stats["cam_sent"]
            return out
        finally:
            await bridge.stop()

    try:
        return asyncio.run(scenario())
    finally:
        recorder.stop()
        th.join(timeout=3.0)


def _assert_chain_result(out, duration_s, hz):
    assert out["ok"], out
    assert out["passed"], "validator 100%% 통과 실패: %s" % out["errors"]
    assert out["frames"] == out["_sent"], "송신 프레임 유실"

    ep = Episode.load(out["path"])
    report = ep.validate()
    assert report.passed, report.all_errors()

    # 스트림 Hz ≈ 송신 Hz
    assert report.streams["head"].mean_hz == pytest.approx(hz, rel=0.05)
    # 클럭 오프셋 복원 (로컬 루프 — 5ms 이내)
    adopted = ep.clock_sync["adopted"]
    assert adopted["offset_ns"] == pytest.approx(OFFSET_MS * 1e6, abs=5e6)
    # 손 손실 구간이 wrist validity 에 반영
    assert report.streams["wrist_left"].valid_ratio < 0.95
    assert report.streams["wrist_left"].tracking_loss_segments
    # metadata (P7 힌트 포함)
    assert ep.metadata["start_hint"] == "정면 0도"
    assert ep.metadata["task_label"] == "pick_and_place"
    assert ep.metadata["capture_env"] != ""


def test_e2e_synthetic_short(ephemeral_cfg):
    out = _run_chain(ephemeral_cfg, duration_s=6.0, hz=45)
    _assert_chain_result(out, 6.0, 45)


def test_e2e_with_headset_cam(ephemeral_cfg):
    """헤드셋 캠 병행: video/ego_main.* 생성 + XR 클럭 직접 정렬 검증."""
    import json

    out = _run_chain(ephemeral_cfg, duration_s=4.0, hz=45, with_cam=True)
    _assert_chain_result(out, 4.0, 45)

    hs = out["headset_cam"]
    assert hs["active"] is True
    assert hs["frames"] > 0
    # 인플라이트 잔여(정지 직전 송신분)는 허용 — 대부분 수신되어야 함
    assert hs["frames"] >= out["_cam_sent"] - 3
    assert hs["frames"] == hs["ts_rows"]

    ep = Episode.load(out["path"])
    assert (ep.path / "video/ego_main.mp4").exists()
    meta = json.loads((ep.path / "video/ego_main.meta.json").read_text())
    assert meta["clock"] == "xr"
    assert meta["ts_source"] == "fake"

    # 핵심 속성: cam 과 pose 가 같은 가짜 XR 클럭 → t_ns 범위가 겹침
    #  (외부 카메라라면 host 클럭이라 완전히 다른 범위가 됨)
    pose_t = ep.stream("head")["t_ns"]
    cam_t = ep.stream("ego_main_ts")["t_ns"]
    pose_lo, pose_hi = int(pose_t.min()), int(pose_t.max())
    margin = int(0.5e9)
    assert pose_lo - margin <= int(cam_t.min())
    assert int(cam_t.max()) <= pose_hi + margin

    # validator 가 video 스트림을 인식
    report = ep.validate()
    assert "ego_main_ts" in report.streams
    assert report.streams["ego_main_ts"].n_samples == hs["frames"]


@pytest.mark.slow
def test_e2e_synthetic_60s_official(ephemeral_cfg):
    """스펙 T-A3 원문 기준: 합성 스트림 1분 → validator 100% 통과."""
    out = _run_chain(ephemeral_cfg, duration_s=60.0, hz=72)
    _assert_chain_result(out, 60.0, 72)
