"""T-A7 완료 조건: 보드 fixture 에서 4개 태그 전부 검출 + 재투영 오차 통계.
fixture 는 tools.make_tag_board 렌더 (cv2.aruco 로 합성)."""

import json

import cv2
import numpy as np
import pandas as pd
import pytest

from host.apriltag_pipeline import (
    detect_in_image, estimate_tag_pose, make_detector, process_video,
)
from tools.make_tag_board import TAG_CENTERS_M, TAG_SIZE_M, render_png

DPI = 100
MM2PX = DPI / 25.4


@pytest.fixture(scope="module")
def board_img():
    return render_png(dpi=DPI)          # (H,W) uint8, fronto-parallel


def _intrinsics_for(img):
    h, w = img.shape[:2]
    f = 1000.0
    return np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1]])


def test_detector_fallback_backend():
    det = make_detector("cv2")
    assert det.name == "cv2.aruco"
    auto = make_detector("auto")        # dev 컨테이너: pupil 미설치 → cv2
    assert auto.name in ("cv2.aruco", "pupil_apriltags")


def test_all_four_tags_detected(board_img):
    K = _intrinsics_for(board_img)
    obs = detect_in_image(board_img, K, tag_size_m=TAG_SIZE_M)
    ids = sorted(o["tag_id"] for o in obs)
    assert ids == [0, 1, 2, 3], "4개 태그 전부 검출 실패: %s" % ids


def test_reprojection_error_below_1px(board_img):
    K = _intrinsics_for(board_img)
    obs = detect_in_image(board_img, K, tag_size_m=TAG_SIZE_M)
    errs = [o["reproj_err_px"] for o in obs]
    assert max(errs) < 1.0, "재투영 오차 %.3fpx" % max(errs)


def test_pose_distance_matches_pinhole(board_img):
    """fronto-parallel 보드: z ≈ f · tag_m / tag_px (핀홀 기하 sanity)."""
    K = _intrinsics_for(board_img)
    obs = detect_in_image(board_img, K, tag_size_m=TAG_SIZE_M)
    tag_px = TAG_SIZE_M * 1000 * MM2PX
    z_expected = K[0, 0] * TAG_SIZE_M / tag_px
    for o in obs:
        assert o["pose7"][2] == pytest.approx(z_expected, rel=0.02)


def test_relative_tag_positions_match_layout(board_img):
    """검출된 태그 간 상대 위치가 §3 레이아웃과 일치."""
    K = _intrinsics_for(board_img)
    obs = {o["tag_id"]: o["pose7"][:3]
           for o in detect_in_image(board_img, K, tag_size_m=TAG_SIZE_M)}
    d01 = np.linalg.norm(obs[1] - obs[0])
    d02 = np.linalg.norm(obs[2] - obs[0])
    assert d01 == pytest.approx(
        abs(TAG_CENTERS_M[1][0] - TAG_CENTERS_M[0][0]), rel=0.02)
    assert d02 == pytest.approx(
        abs(TAG_CENTERS_M[2][1] - TAG_CENTERS_M[0][1]), rel=0.02)


def test_process_video_end_to_end(tmp_path, board_img):
    """영상+ts+intrinsics → apriltag_obs.parquet + sidecar meta."""
    bgr = cv2.cvtColor(board_img, cv2.COLOR_GRAY2BGR)
    h, w = bgr.shape[:2]
    video = tmp_path / "ego_main.mp4"
    vw = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"),
                         30.0, (w, h))
    n_frames = 5
    for _ in range(n_frames):
        vw.write(bgr)
    vw.release()

    ts = pd.DataFrame({"frame_idx": np.arange(n_frames, dtype=np.int32),
                       "t_ns": (10 ** 9 + np.arange(n_frames) *
                                33_000_000).astype(np.int64)})
    ts_path = tmp_path / "ego_main_ts.parquet"
    ts.to_parquet(ts_path)

    K = _intrinsics_for(board_img)
    intr = tmp_path / "intrinsics.json"
    intr.write_text(json.dumps({"K": K.tolist(), "dist": [0, 0, 0, 0, 0]}))

    out = tmp_path / "registration/apriltag_obs.parquet"
    n_obs = process_video(video, ts_path, intr, out, tag_size_m=TAG_SIZE_M)
    assert n_obs == n_frames * 4, "프레임당 4관측 기대, got %d" % n_obs

    df = pd.read_parquet(out)
    assert set(df.columns) >= {"t_ns", "tag_id", "px", "py", "pz",
                               "qx", "qy", "qz", "qw", "reproj_err_px"}
    assert str(df["tag_id"].dtype) == "int16"
    # mp4v 인코딩 손실 후에도 재투영 오차 합리적
    assert df["reproj_err_px"].max() < 2.0

    meta = json.loads(out.with_name("apriltag_obs.meta.json").read_text())
    assert meta["reference_frame"] == "camera"
    assert meta["tag_family"] == "tag36h11"


def test_estimate_pose_quat_normalized(board_img):
    K = _intrinsics_for(board_img)
    det = make_detector("cv2")
    gray = board_img
    d = det.detect(gray)[0]
    pose7, err = estimate_tag_pose(d.corners, TAG_SIZE_M, K)
    assert np.linalg.norm(pose7[3:]) == pytest.approx(1.0, abs=1e-9)
    assert err < 1.0
