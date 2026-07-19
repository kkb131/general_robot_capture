"""T-A8 완료 조건: 에피소드 1개에 대해 리포트·뷰어 무오류 실행."""

import json

import pytest

from canonical_schema.synthetic import SyntheticSpec, write_synthetic_episode
from host.qc import write_html_report


@pytest.fixture()
def episode(tmp_path):
    return write_synthetic_episode(
        tmp_path, SyntheticSpec(duration_s=3.0, hz=30, jitter_ns=0,
                                hand_loss_windows={"left": [(1.0, 1.5)]}))


def test_html_report_generated(episode):
    out = write_html_report(episode)
    assert out.exists()
    assert out.parent.name == "derived"      # P1: 파생물은 derived/
    body = out.read_text(encoding="utf-8")
    assert "PASSED" in body
    for stream in ("head", "wrist_left", "hand_right", "grasp"):
        assert stream in body
    assert "<svg" in body                     # 스파크라인/타임라인
    assert "episode_start" in body            # 이벤트 표


def test_html_report_failed_episode(tmp_path):
    ep = write_synthetic_episode(
        tmp_path, SyntheticSpec(duration_s=5.0, hz=30,
                                tracking_reset_at_s=3.0))   # 유예(2s) 밖 → 실격
    out = write_html_report(ep, out_html=tmp_path / "r.html",
                            out_json=tmp_path / "r.json")
    body = out.read_text(encoding="utf-8")
    assert "FAILED" in body
    assert "tracking_reset" in body
    doc = json.loads((tmp_path / "r.json").read_text())
    assert doc["passed"] is False


def test_qc_cli_exit_codes(episode, tmp_path):
    from host import qc
    import sys
    argv = sys.argv
    try:
        sys.argv = ["qc", str(episode)]
        qc.main()                             # passed → 정상 종료
        bad = write_synthetic_episode(
            tmp_path / "bad", SyntheticSpec(duration_s=5.0, hz=30,
                                            tracking_reset_at_s=3.0))
        sys.argv = ["qc", str(bad)]
        with pytest.raises(SystemExit):
            qc.main()
    finally:
        sys.argv = argv


def test_replay_viz_importable_without_rerun():
    """rerun 미설치 환경에서도 모듈 임포트는 성공해야 함 (가드 임포트)."""
    import tools.replay_viz as rv
    assert callable(rv.log_episode)


def test_qc_video_table_multiple_streams(episode, tmp_path):
    """헤드셋 캠(ego_main) + 외부 캠(external) 두 스트림 정합 표."""
    import json as _json

    import cv2
    import numpy as np

    from host.cam_recorder import _write_video_ts

    vdir = episode / "video"
    for stem, n, clock in (("ego_main", 4, "xr"), ("external", 3, "host")):
        w = cv2.VideoWriter(str(vdir / (stem + ".mp4")),
                            cv2.VideoWriter_fourcc(*"mp4v"), 30, (64, 48))
        for _ in range(n):
            w.write(np.zeros((48, 64, 3), dtype=np.uint8))
        w.release()
        _write_video_ts(vdir / (stem + "_ts.parquet"),
                        list(range(100, 100 + n)))
        (vdir / (stem + ".meta.json")).write_text(
            _json.dumps({"clock": clock, "source": stem}))

    out = write_html_report(episode, out_html=tmp_path / "r.html")
    body = out.read_text(encoding="utf-8")
    assert "영상 정합" in body
    assert "ego_main" in body and "external" in body
    assert body.count("일치 ✓") == 2
