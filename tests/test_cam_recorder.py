"""T-A6 완료 조건: 녹화 → mp4 프레임 수 == ts parquet 행 수 + 드랍 리포트.

- CamRecorder(외부 카메라, R1-③): 기본 스트림명 external (파일 소스로 검증)
- HeadsetCamSink(헤드셋 캠, R1-①): ZMQ cam topic 소비 싱크, 기본 ego_main
"""

import json
import time

import cv2
import numpy as np
import pandas as pd
import pytest

from host.cam_recorder import (
    CamRecorder, HeadsetCamSink, UVCSource, make_cam_recorder,
)
from host.protocol import CAM_SOURCE_FAKE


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


def _jpeg(w=160, h=120, tag=0):
    img = np.full((h, w, 3), 40, dtype=np.uint8)
    cv2.putText(img, str(tag), (10, h // 2), cv2.FONT_HERSHEY_SIMPLEX,
                1, (255, 255, 255), 2)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


# ── 외부 카메라 (CamRecorder) ──────────────────────────────────────────


def test_external_default_stream_name_files(tmp_path, synthetic_video):
    ep_dir = tmp_path / "ep"
    rec = CamRecorder(UVCSource(str(synthetic_video)))     # 기본 external
    rec.start(ep_dir)
    time.sleep(1.5)                       # 파일 소스 EOF 대기
    report = rec.stop()

    assert report["ok"], report
    assert report["stream"] == "external"
    assert report["frames"] == 30 == report["ts_rows"], "T-A6 프레임/ts 불일치"

    ts = pd.read_parquet(ep_dir / "video/external_ts.parquet")
    assert len(ts) == 30
    assert (np.diff(ts["t_ns"].to_numpy()) >= 0).all()
    meta = json.loads((ep_dir / "video/external.meta.json").read_text())
    assert meta["clock"] == "host"
    assert meta["source"].startswith("external:")

    cap = cv2.VideoCapture(str(ep_dir / "video/external.mp4"))
    assert int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) == 30
    cap.release()


def test_external_ego_main_fallback_name(tmp_path, synthetic_video):
    """헤드셋 캠 불가 기기: --cam-name ego_main 으로 정본 역할 복원."""
    rec = make_cam_recorder("file:%s" % synthetic_video,
                            stream_name="ego_main")
    rec.start(tmp_path / "ep")
    time.sleep(1.5)
    report = rec.stop()
    assert report["ok"]
    assert (tmp_path / "ep/video/ego_main.mp4").exists()
    assert (tmp_path / "ep/video/ego_main_ts.parquet").exists()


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


# ── 헤드셋 캠 (HeadsetCamSink) ─────────────────────────────────────────


def _feed(sink, n, t0_ns=10 ** 9, dt_ns=33_000_000, seq_start=0,
          seq_skip=None, size=(160, 120)):
    for i in range(n):
        seq = seq_start + i
        if seq_skip:
            seq += sum(1 for s in seq_skip if seq_start + i >= s)
        meta = {"seq": seq & 0xFFFF, "t_xr_ns": t0_ns + i * dt_ns,
                "t_host_ns": t0_ns + i * dt_ns, "source": CAM_SOURCE_FAKE,
                "n_bytes": 0}
        sink.on_frame(meta, _jpeg(*size, tag=i))


def _drain(sink, timeout_s=5.0):
    deadline = time.monotonic() + timeout_s
    while not sink._queue.empty() and time.monotonic() < deadline:
        time.sleep(0.05)


def test_headset_sink_frames_match_ts_and_meta(tmp_path):
    sink = HeadsetCamSink()
    sink.start(tmp_path / "ep")
    sink.on_config({"detail": {"width": 160, "height": 120, "fps": 30,
                               "ts_source": "capture"}})
    _feed(sink, 12)
    _drain(sink)
    report = sink.stop()

    assert report["ok"], report
    assert report["active"] is True
    assert report["stream"] == "ego_main"
    assert report["frames"] == 12 == report["ts_rows"]

    ts = pd.read_parquet(tmp_path / "ep/video/ego_main_ts.parquet")
    assert len(ts) == 12
    assert ts["t_ns"].iloc[0] == 10 ** 9        # XR 클럭 그대로 보존
    meta = json.loads((tmp_path / "ep/video/ego_main.meta.json").read_text())
    assert meta["clock"] == "xr"
    assert meta["source"] == "headset"
    assert meta["ts_source"] == "capture"
    assert meta["width"] == 160 and meta["height"] == 120

    cap = cv2.VideoCapture(str(tmp_path / "ep/video/ego_main.mp4"))
    assert int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) == 12
    cap.release()


def test_headset_sink_seq_anomaly_counted(tmp_path):
    sink = HeadsetCamSink()
    sink.start(tmp_path / "ep")
    # seq 3, 7 유실 시뮬레이션
    _feed(sink, 10, seq_skip=[3, 7])
    _drain(sink)
    report = sink.stop()
    assert report["seq_lost"] == 2


def test_headset_sink_inactive_writes_nothing(tmp_path):
    sink = HeadsetCamSink()
    sink.start(tmp_path / "ep")
    report = sink.stop()
    assert report["ok"] and report["active"] is False
    assert not (tmp_path / "ep/video/ego_main.mp4").exists()
    assert not (tmp_path / "ep/video/ego_main_ts.parquet").exists()


def test_headset_sink_resolution_change_guard(tmp_path):
    sink = HeadsetCamSink()
    sink.start(tmp_path / "ep")
    _feed(sink, 5, size=(160, 120))
    _feed(sink, 3, t0_ns=10 ** 9 + 5 * 33_000_000, seq_start=5,
          size=(320, 240))                   # 해상도 변경 → 드랍
    _drain(sink)
    report = sink.stop()
    assert report["frames"] == 5
    assert report["dropped_shape"] == 3


def test_headset_sink_queue_overflow_drops_oldest(tmp_path):
    sink = HeadsetCamSink(queue_max=8)
    # 워커가 소비하기 전에 몰아넣기 위해 start 전에 큐를 직접 채울 수 없으므로
    # start 후 즉시 대량 투입 (워커 소비 속도 대비 초과)
    sink.start(tmp_path / "ep")
    _feed(sink, 200, dt_ns=1)
    _drain(sink)
    report = sink.stop()
    assert report["frames"] + report["dropped_queue"] == 200
    assert report["frames"] == report["ts_rows"]
