"""apriltag_pipeline — 영상 → tag36h11 pose 관측 parquet (스펙 T-A7, 마스터 §3).

출력: registration/apriltag_obs.parquet
    (t_ns, tag_id, px..qw, reproj_err_px — APRILTAG_ARROW_SCHEMA)
+ sidecar apriltag_obs.meta.json — 관측 기준 프레임 기록.

⚠ 기준 프레임 주의 (마스터 §3 대비): 외부 카메라(R1-③) 영상의 태그 pose 는
`T_cam_tag` 이지 `T_W_tag` 가 아니다. 카메라↔W 연결(핸드아이 또는 헤드셋
영상 채택)은 T-A6 ADR 의 결정 사항 — sidecar 의 `reference_frame` 필드로
ENV-B 에 명시 전달한다.

백엔드: pupil-apriltags(도커 py3.11) → cv2.aruco DICT_APRILTAG_36h11 폴백
(dev 컨테이너 py3.13). 코너 순서는 TL,TR,BR,BL 로 정규화.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from canonical_schema import APRILTAG_ARROW_SCHEMA


@dataclass
class TagDetection:
    tag_id: int
    corners: np.ndarray          # (4,2) float — TL, TR, BR, BL 순


# ── 검출 백엔드 ─────────────────────────────────────────────────────────

class _PupilBackend:
    name = "pupil_apriltags"

    def __init__(self):
        from pupil_apriltags import Detector
        self._det = Detector(families="tag36h11")

    def detect(self, gray: np.ndarray) -> "list[TagDetection]":
        out = []
        for r in self._det.detect(gray):
            # pupil corners 는 반시계(BL,BR,TR,TL) → TL,TR,BR,BL 정규화
            c = np.asarray(r.corners, dtype=np.float64)[[3, 2, 1, 0]]
            out.append(TagDetection(int(r.tag_id), c))
        return out


class _Cv2ArucoBackend:
    name = "cv2.aruco"

    def __init__(self):
        import cv2
        d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
        self._det = cv2.aruco.ArucoDetector(d, cv2.aruco.DetectorParameters())

    def detect(self, gray: np.ndarray) -> "list[TagDetection]":
        corners, ids, _ = self._det.detectMarkers(gray)
        if ids is None:
            return []
        # aruco corners: (1,4,2) TL,TR,BR,BL — 그대로 사용
        return [TagDetection(int(i), np.asarray(c, dtype=np.float64)[0])
                for c, i in zip(corners, ids.flatten())]


def make_detector(backend: str = "auto"):
    if backend in ("auto", "pupil"):
        try:
            return _PupilBackend()
        except ImportError:
            if backend == "pupil":
                raise
    return _Cv2ArucoBackend()


# ── pose 추정 ───────────────────────────────────────────────────────────

def _rotmat_to_quat_xyzw(R: np.ndarray) -> np.ndarray:
    """Shepperd 법 (teleop_dev xr_frame_align 과 동일 계열, xyzw 반환)."""
    t = np.trace(R)
    if t > 0:
        s = np.sqrt(t + 1.0) * 2
        w = 0.25 * s
        x = (R[2, 1] - R[1, 2]) / s
        y = (R[0, 2] - R[2, 0]) / s
        z = (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = np.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2
        w = (R[2, 1] - R[1, 2]) / s
        x = 0.25 * s
        y = (R[0, 1] + R[1, 0]) / s
        z = (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = np.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2
        w = (R[0, 2] - R[2, 0]) / s
        x = (R[0, 1] + R[1, 0]) / s
        y = 0.25 * s
        z = (R[1, 2] + R[2, 1]) / s
    else:
        s = np.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2
        w = (R[1, 0] - R[0, 1]) / s
        x = (R[0, 2] + R[2, 0]) / s
        y = (R[1, 2] + R[2, 1]) / s
        z = 0.25 * s
    q = np.array([x, y, z, w])
    return q / np.linalg.norm(q)


def tag_object_points(tag_size_m: float) -> np.ndarray:
    """TL,TR,BR,BL — cv2 IPPE_SQUARE 규약 (태그 중심 원점, Z=0 평면)."""
    s = tag_size_m / 2.0
    return np.array([[-s, s, 0], [s, s, 0], [s, -s, 0], [-s, -s, 0]],
                    dtype=np.float64)


def estimate_tag_pose(corners: np.ndarray, tag_size_m: float,
                      K: np.ndarray, dist: Optional[np.ndarray] = None
                      ) -> "tuple[np.ndarray, float]":
    """→ (pose7 [p,q_xyzw] — T_cam_tag, 재투영 오차 px).

    IPPE_SQUARE 는 평면 pose 의 2중해를 반환하는데, 내부 오차 보고가
    신뢰 불가한 빌드가 있어(OpenCV 5.0 확인) 후보 해 전부의 재투영 오차를
    직접 계산해 최소를 채택한다. ITERATIVE 해도 후보에 포함(폴백).
    """
    import cv2
    obj = tag_object_points(tag_size_m)
    img = np.ascontiguousarray(corners, dtype=np.float64).reshape(4, 1, 2)
    dist = np.zeros(5) if dist is None else np.asarray(dist, dtype=np.float64)

    candidates = []
    try:
        n, rvecs, tvecs, _ = cv2.solvePnPGeneric(
            obj, img, K, dist, flags=cv2.SOLVEPNP_IPPE_SQUARE)
        candidates.extend(zip(rvecs, tvecs))
    except cv2.error:
        pass
    ok, rvec, tvec = cv2.solvePnP(obj, img, K, dist,
                                  flags=cv2.SOLVEPNP_ITERATIVE)
    if ok:
        candidates.append((rvec, tvec))
    if not candidates:
        raise RuntimeError("solvePnP failed")

    best = None
    for rvec, tvec in candidates:
        proj, _ = cv2.projectPoints(obj, rvec, tvec, K, dist)
        err = float(np.linalg.norm(proj.reshape(4, 2) - corners,
                                   axis=1).mean())
        if best is None or err < best[0]:
            best = (err, rvec, tvec)
    err, rvec, tvec = best
    R, _ = cv2.Rodrigues(rvec)
    q = _rotmat_to_quat_xyzw(R)
    return np.concatenate([tvec.flatten(), q]), err


def detect_in_image(img: np.ndarray, K: np.ndarray, tag_size_m: float = 0.06,
                    dist: Optional[np.ndarray] = None, detector=None
                    ) -> "list[dict]":
    """단일 프레임 → [{tag_id, pose7, reproj_err_px, corners}]."""
    import cv2
    detector = detector or make_detector()
    gray = (cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            if img.ndim == 3 else img)
    out = []
    for det in detector.detect(gray):
        pose7, err = estimate_tag_pose(det.corners, tag_size_m, K, dist)
        out.append({"tag_id": det.tag_id, "pose7": pose7,
                    "reproj_err_px": err, "corners": det.corners})
    return out


# ── 영상 처리 ───────────────────────────────────────────────────────────

def process_video(video_path, ts_parquet, intrinsics_json, out_parquet,
                  tag_size_m: float = 0.06, backend: str = "auto",
                  camera_label: str = "external") -> int:
    """영상 전 프레임 태그 검출 → apriltag_obs.parquet. 반환: 관측 행 수."""
    import cv2
    import pandas as pd

    intr = json.loads(Path(intrinsics_json).read_text(encoding="utf-8"))
    K = np.asarray(intr["K"], dtype=np.float64)
    dist = np.asarray(intr.get("dist", [0, 0, 0, 0, 0]), dtype=np.float64)

    ts = pd.read_parquet(ts_parquet)
    t_by_idx = dict(zip(ts["frame_idx"].astype(int), ts["t_ns"].astype(int)))

    detector = make_detector(backend)
    cap = cv2.VideoCapture(str(video_path))
    rows = {k: [] for k in APRILTAG_ARROW_SCHEMA.names}
    idx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t_ns = t_by_idx.get(idx)
        if t_ns is not None:
            for obs in detect_in_image(frame, K, tag_size_m, dist, detector):
                p7 = obs["pose7"]
                rows["t_ns"].append(t_ns)
                rows["tag_id"].append(obs["tag_id"])
                for i, c in enumerate(("px", "py", "pz",
                                       "qx", "qy", "qz", "qw")):
                    rows[c].append(float(p7[i]))
                rows["reproj_err_px"].append(obs["reproj_err_px"])
        idx += 1
    cap.release()

    table = pa.Table.from_arrays(
        [pa.array(rows[f.name], type=f.type) for f in APRILTAG_ARROW_SCHEMA],
        schema=APRILTAG_ARROW_SCHEMA)
    out_parquet = Path(out_parquet)
    out_parquet.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, out_parquet)

    meta = {"camera": camera_label,
            "reference_frame": "camera",     # T_cam_tag — W 연결은 T-A6 ADR
            "tag_family": "tag36h11", "tag_size_m": tag_size_m,
            "intrinsics_file": str(intrinsics_json),
            "backend": detector.name, "n_frames": idx,
            "n_observations": table.num_rows}
    out_parquet.with_name("apriltag_obs.meta.json").write_text(
        json.dumps(meta, indent=2), encoding="utf-8")
    return table.num_rows


# ── 내참 캘리브레이션 ───────────────────────────────────────────────────

def calibrate_intrinsics(image_paths, pattern_dims=(9, 6),
                         square_m: float = 0.024) -> dict:
    """체스보드 내참 캘리브레이션 → {K, dist, rms, n_used}.

    절차(T-A7): 패턴 인쇄 → 카메라로 15~30장 다양한 각도 촬영 →
    본 함수 → intrinsics.json 저장 → process_video 에 전달.
    """
    import cv2
    objp = np.zeros((pattern_dims[0] * pattern_dims[1], 3), np.float64)
    objp[:, :2] = (np.mgrid[0:pattern_dims[0], 0:pattern_dims[1]]
                   .T.reshape(-1, 2)) * square_m
    obj_pts, img_pts = [], []
    shape = None
    for p in image_paths:
        img = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
        if img is None:
            continue
        shape = img.shape[::-1]
        found, corners = cv2.findChessboardCorners(img, pattern_dims)
        if not found:
            continue
        corners = cv2.cornerSubPix(
            img, corners, (11, 11), (-1, -1),
            (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 1e-3))
        obj_pts.append(objp)
        img_pts.append(corners)
    if len(obj_pts) < 3:
        raise RuntimeError("chessboard found in only %d images (need >=3)"
                           % len(obj_pts))
    rms, K, dist, _, _ = cv2.calibrateCamera(obj_pts, img_pts, shape,
                                             None, None)
    return {"K": K.tolist(), "dist": dist.flatten().tolist(),
            "rms": float(rms), "n_used": len(obj_pts),
            "image_size": list(shape)}


def main() -> None:
    ap = argparse.ArgumentParser(description="AprilTag 파이프라인 (T-A7)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("detect", help="에피소드 영상 → apriltag_obs.parquet")
    p.add_argument("episode_dir")
    p.add_argument("--intrinsics", required=True, help="intrinsics.json")
    p.add_argument("--tag-size-m", type=float, default=0.06)
    p.add_argument("--backend", default="auto",
                   choices=("auto", "pupil", "cv2"))

    p = sub.add_parser("calibrate", help="체스보드 이미지 → intrinsics.json")
    p.add_argument("images", nargs="+")
    p.add_argument("--out", default="intrinsics.json")
    p.add_argument("--dims", default="9x6")
    p.add_argument("--square-m", type=float, default=0.024)

    args = ap.parse_args()
    if args.cmd == "detect":
        ep = Path(args.episode_dir)
        n = process_video(ep / "video/ego_main.mp4",
                          ep / "video/ego_main_ts.parquet",
                          args.intrinsics,
                          ep / "registration/apriltag_obs.parquet",
                          tag_size_m=args.tag_size_m, backend=args.backend)
        print("observations: %d → %s" % (n, ep / "registration"))
    elif args.cmd == "calibrate":
        dims = tuple(int(x) for x in args.dims.split("x"))
        out = calibrate_intrinsics(args.images, dims, args.square_m)
        Path(args.out).write_text(json.dumps(out, indent=2))
        print("rms=%.3fpx n=%d → %s" % (out["rms"], out["n_used"], args.out))


if __name__ == "__main__":
    main()
