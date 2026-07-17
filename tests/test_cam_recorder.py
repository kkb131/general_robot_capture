"""T-A6 완료 조건: 녹화 → mp4 프레임 수 == ts parquet 행 수 + 드랍 리포트.
(개발환경은 실카메라가 없으므로 파일 소스로 검증 — 실기는 --source uvc:0)"""

import time

import cv2
import numpy as np
import pandas as pd
import pytest

from host.cam_recorder import CamRecorder, UVCSource, make_cam_recorder


@pytest.fixture()
def synthetic_video(tmp_path):
    """30프레임 640x480 합성 동영상."""
    path = tmp_path / "src.mp4"
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"),
                        30.0, (640, 480))
    rng = np.random.default_rng(0)
    for i in range(30):
        frame = rng.integers(0, 255, (480, 640, 3), dtype=np.uint8)
        cv2.putText(frame, str(i), (50, 240), cv2.FONT_HERSHEY_SIMPLEX,
                    3, (255, 255, 255), 5)
        w.write(frame)
    w.release()
    return path


def test_file_source_frames_match_ts_rows(tmp_path, synthetic_video):
    ep_dir = tmp_path / "ep"
    rec = CamRecorder(UVCSource(str(synthetic_video)))
    rec.start(ep_dir)
    # 파일 소스는 EOF 에서 스레드 자연 종료 — 여유 대기 후 stop
    time.sleep(1.5)
    report = rec.stop()

    assert report["ok"], report
    assert report["frames"] == 30
    assert report["frames"] == report["ts_rows"], "T-A6: 프레임/ts 불일치"

    ts = pd.read_parquet(ep_dir / "video/ego_main_ts.parquet")
    assert len(ts) == 30
    assert (ts["frame_idx"].to_numpy() == np.arange(30)).all()
    assert (np.diff(ts["t_ns"].to_numpy()) >= 0).all()

    cap = cv2.VideoCapture(str(ep_dir / "video/ego_main.mp4"))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()
    assert n == 30, "기록된 mp4 프레임 수 불일치"


def test_report_contains_drop_metrics(tmp_path, synthetic_video):
    rec = CamRecorder(UVCSource(str(synthetic_video)))
    rec.start(tmp_path / "ep")
    time.sleep(1.5)
    report = rec.stop()
    for key in ("duration_s", "mean_fps", "dt_ms_p50", "dt_ms_p95", "n_gaps"):
        assert key in report, "드랍 리포트 필드 누락: %s" % key


def test_make_cam_recorder_specs(synthetic_video):
    assert isinstance(make_cam_recorder("uvc:0").source, UVCSource)
    assert make_cam_recorder("file:%s" % synthetic_video).source.is_file
    with pytest.raises(ValueError):
        make_cam_recorder("webcam:0")


def test_bad_source_reports_error(tmp_path):
    rec = CamRecorder(UVCSource("/nonexistent/video.mp4"))
    rec.start(tmp_path / "ep")
    time.sleep(0.5)
    report = rec.stop()
    assert not report["ok"]
    assert "failed" in (report["error"] or "")
