"""cam_recorder — 외부 카메라 녹화 + 프레임별 t_host_ns (스펙 T-A6, R1-③).

리스크 R1(헤드셋 passthrough 영상 접근 제한)의 확실한 폴백: 외부 RGB(-D)
카메라를 호스트 USB 로 연결해 녹화한다. 프레임 타임스탬프는 **호스트 클럭**
(time.monotonic_ns()) 이므로 XR pose 와의 정렬은 clock_sync.json 을 통한다.

산출물 (에피소드 디렉토리 안):
    video/ego_main.mp4          — mp4v 인코딩
    video/ego_main_ts.parquet   — frame_idx:int32, t_ns:int64 (host 클럭)

완료 조건(T-A6): 60초 녹화 → mp4 프레임 수 == ts parquet 행 수, 드랍 리포트.

recorder 에 --cam 로 내장되거나 단독 실행:
    python3 -m host.cam_recorder --source uvc:0 --seconds 60 --out /tmp/camtest
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from canonical_schema import VIDEO_TS_ARROW_SCHEMA


class UVCSource:
    """cv2.VideoCapture 래퍼 — UVC 인덱스 또는 동영상 파일 경로(테스트 심)."""

    def __init__(self, index_or_path):
        self._src = index_or_path
        self._cap = None
        self.fps = 30.0
        self.is_file = isinstance(index_or_path, str)

    def open(self) -> None:
        import cv2
        self._cap = cv2.VideoCapture(self._src)
        if not self._cap.isOpened():
            raise RuntimeError("camera open failed: %r" % (self._src,))
        fps = self._cap.get(cv2.CAP_PROP_FPS)
        if fps and fps > 0:
            self.fps = float(fps)

    def read(self):
        return self._cap.read()

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()


class RealSenseSource:
    """RealSense 컬러 스트림 (pyrealsense2 지연 임포트)."""

    def __init__(self, serial: Optional[str] = None,
                 width: int = 640, height: int = 480, fps: int = 30):
        self._serial = serial
        self._pipe = None
        self._shape = (width, height)
        self.fps = float(fps)
        self.is_file = False

    def open(self) -> None:
        try:
            import pyrealsense2 as rs
        except ImportError as e:
            raise RuntimeError(
                "pyrealsense2 미설치 — pip install pyrealsense2 "
                "(또는 --source uvc:N 사용)") from e
        self._rs = rs
        cfg = rs.config()
        if self._serial:
            cfg.enable_device(self._serial)
        w, h = self._shape
        cfg.enable_stream(rs.stream.color, w, h, rs.format.bgr8, int(self.fps))
        self._pipe = rs.pipeline()
        self._pipe.start(cfg)

    def read(self):
        try:
            frames = self._pipe.wait_for_frames(timeout_ms=1000)
            color = frames.get_color_frame()
            if not color:
                return False, None
            return True, np.asanyarray(color.get_data())
        except RuntimeError:
            return False, None

    def close(self) -> None:
        if self._pipe is not None:
            self._pipe.stop()


def make_cam_recorder(spec: str) -> "CamRecorder":
    """--cam 인자 파싱: uvc:<idx> | realsense[:serial] | file:<path>."""
    if spec.startswith("uvc:"):
        return CamRecorder(UVCSource(int(spec.split(":", 1)[1])))
    if spec.startswith("realsense"):
        parts = spec.split(":", 1)
        return CamRecorder(RealSenseSource(parts[1] if len(parts) > 1
                                           else None))
    if spec.startswith("file:"):
        return CamRecorder(UVCSource(spec.split(":", 1)[1]))
    raise ValueError("unknown cam spec %r (uvc:N|realsense[:serial]|file:PATH)"
                     % spec)


class CamRecorder:
    def __init__(self, source, fps_hint: float = 30.0):
        self.source = source
        self.fps_hint = fps_hint
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._t_ns: "list[int]" = []
        self._n_frames = 0
        self._out_dir: Optional[Path] = None
        self._error: Optional[str] = None

    def start(self, episode_dir) -> None:
        if self._thread is not None:
            raise RuntimeError("cam already recording")
        self._out_dir = Path(episode_dir) / "video"
        self._out_dir.mkdir(parents=True, exist_ok=True)
        self._t_ns = []
        self._n_frames = 0
        self._error = None
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="cam-recorder")
        self._thread.start()

    def _loop(self) -> None:
        import cv2
        writer = None
        try:
            self.source.open()
            fps = self.source.fps or self.fps_hint
            while not self._stop.is_set():
                ok, frame = self.source.read()
                t_ns = time.monotonic_ns()
                if not ok or frame is None:
                    if getattr(self.source, "is_file", False):
                        break              # 파일 끝
                    continue               # 라이브 캠 일시 오류
                if writer is None:
                    h, w = frame.shape[:2]
                    writer = cv2.VideoWriter(
                        str(self._out_dir / "ego_main.mp4"),
                        cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
                writer.write(frame)
                self._t_ns.append(t_ns)
                self._n_frames += 1
        except Exception as e:              # 스레드 죽음 방지 — 리포트로 전달
            self._error = "%s: %s" % (type(e).__name__, e)
        finally:
            if writer is not None:
                writer.release()
            self.source.close()

    def stop(self, join_timeout_s: float = 5.0) -> dict:
        """녹화 종료 → ts parquet 기록 + 드랍 리포트 반환."""
        if self._thread is None:
            return {"ok": False, "error": "not recording"}
        self._stop.set()
        self._thread.join(timeout=join_timeout_s)
        alive = self._thread.is_alive()
        self._thread = None

        t = np.asarray(self._t_ns, dtype=np.int64)
        table = pa.Table.from_arrays(
            [pa.array(np.arange(len(t), dtype=np.int32)), pa.array(t)],
            schema=VIDEO_TS_ARROW_SCHEMA)
        pq.write_table(table, self._out_dir / "ego_main_ts.parquet")

        report = {"ok": self._error is None and not alive,
                  "frames": self._n_frames, "ts_rows": int(len(t)),
                  "error": self._error}
        if len(t) > 1:
            dt_ms = np.diff(t) / 1e6
            nominal = 1e3 / (self.source.fps or self.fps_hint)
            report.update({
                "duration_s": float((t[-1] - t[0]) / 1e9),
                "mean_fps": float((len(t) - 1) / ((t[-1] - t[0]) / 1e9)),
                "dt_ms_p50": float(np.percentile(dt_ms, 50)),
                "dt_ms_p95": float(np.percentile(dt_ms, 95)),
                "n_gaps": int((dt_ms > 1.5 * nominal).sum()),
            })
        return report


def main() -> None:
    ap = argparse.ArgumentParser(description="외부 카메라 단독 녹화 (T-A6)")
    ap.add_argument("--source", required=True,
                    help="uvc:<idx> | realsense[:serial] | file:<path>")
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    rec = make_cam_recorder(args.source)
    out = Path(args.out)
    rec.start(out)
    print("[cam] recording %.0fs → %s/video/" % (args.seconds, out))
    try:
        time.sleep(args.seconds)
    except KeyboardInterrupt:
        pass
    report = rec.stop()
    print(json.dumps(report, indent=2))
    if report["frames"] != report["ts_rows"]:
        raise SystemExit("FRAME/TS MISMATCH")


if __name__ == "__main__":
    main()
