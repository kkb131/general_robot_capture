"""cam_recorder — 영상 스트림 녹화 (스펙 T-A6, R1).

두 종류의 영상 소스를 다룬다:

1. **HeadsetCamSink** (R1-① 주력): 헤드셋 전면(passthrough) 카메라.
   xr_client 의 getUserMedia 캡처가 bridge `/cam` 을 거쳐 ZMQ topic `cam`
   으로 들어온 JPEG 를 소비하는 **수동 싱크**. 타임스탬프는 **XR 클럭**
   (rVFC captureTime) — pose 의 t_ns 와 동일 클럭이라 정렬이 직접.
   기본 스트림명 `ego_main` (정본 에고센트릭 영상).

2. **CamRecorder** (R1-③ 폴백): 호스트 USB 외부 RGB(-D) 카메라를 능동
   폴링. 타임스탬프는 **호스트 클럭** → XR pose 정렬은 clock_sync.json 경유.
   기본 스트림명 `external` (헤드셋 캠 불가 기기에서 `--cam-name ego_main`
   으로 정본 역할 복원).

산출물 (에피소드 video/ 안, 스트림별):
    <name>.mp4            — mp4v (재생용 컨테이너; ts parquet 이 시간의 원본)
    <name>_ts.parquet     — frame_idx:int32, t_ns:int64
    <name>.meta.json      — {source, clock:"xr"|"host", ts_source, ...}

완료 조건(T-A6): 녹화 → mp4 프레임 수 == ts parquet 행 수, 드랍 리포트.

단독 실행 (외부 카메라):
    python3 -m host.cam_recorder --source uvc:0 --seconds 60 --out /tmp/camtest
"""

from __future__ import annotations

import argparse
import json
import queue
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from canonical_schema import VIDEO_TS_ARROW_SCHEMA

from .protocol import cam_seq_gap


def _write_video_ts(path: Path, t_ns_list: "list[int]") -> None:
    t = np.asarray(t_ns_list, dtype=np.int64)
    table = pa.Table.from_arrays(
        [pa.array(np.arange(len(t), dtype=np.int32)), pa.array(t)],
        schema=VIDEO_TS_ARROW_SCHEMA)
    pq.write_table(table, path)


def _timing_stats(t_ns_list: "list[int]", nominal_fps: float) -> dict:
    t = np.asarray(t_ns_list, dtype=np.int64)
    if len(t) < 2:
        return {}
    dt_ms = np.diff(t) / 1e6
    nominal_ms = 1e3 / max(nominal_fps, 1e-6)
    return {
        "duration_s": float((t[-1] - t[0]) / 1e9),
        "mean_fps": float((len(t) - 1) / ((t[-1] - t[0]) / 1e9)),
        "dt_ms_p50": float(np.percentile(dt_ms, 50)),
        "dt_ms_p95": float(np.percentile(dt_ms, 95)),
        "n_gaps": int((dt_ms > 1.5 * nominal_ms).sum()),
    }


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


def make_cam_recorder(spec: str, stream_name: str = "external") -> "CamRecorder":
    """--cam 인자 파싱: uvc:<idx> | realsense[:serial] | file:<path>."""
    if spec.startswith("uvc:"):
        return CamRecorder(UVCSource(int(spec.split(":", 1)[1])),
                           stream_name=stream_name)
    if spec.startswith("realsense"):
        parts = spec.split(":", 1)
        return CamRecorder(RealSenseSource(parts[1] if len(parts) > 1
                                           else None),
                           stream_name=stream_name)
    if spec.startswith("file:"):
        return CamRecorder(UVCSource(spec.split(":", 1)[1]),
                           stream_name=stream_name)
    raise ValueError("unknown cam spec %r (uvc:N|realsense[:serial]|file:PATH)"
                     % spec)


class CamRecorder:
    def __init__(self, source, fps_hint: float = 30.0,
                 stream_name: str = "external"):
        self.source = source
        self.fps_hint = fps_hint
        self.stream_name = stream_name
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
                        str(self._out_dir / (self.stream_name + ".mp4")),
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
        """녹화 종료 → ts parquet + sidecar meta 기록 + 드랍 리포트 반환."""
        if self._thread is None:
            return {"ok": False, "error": "not recording"}
        self._stop.set()
        self._thread.join(timeout=join_timeout_s)
        alive = self._thread.is_alive()
        self._thread = None

        nominal_fps = self.source.fps or self.fps_hint
        _write_video_ts(self._out_dir / (self.stream_name + "_ts.parquet"),
                        self._t_ns)
        meta = {"source": "external:%s" % type(self.source).__name__,
                "clock": "host", "ts_source": "monotonic_ns",
                "nominal_fps": nominal_fps, "n_frames": self._n_frames,
                "encoder": "mp4v"}
        (self._out_dir / (self.stream_name + ".meta.json")).write_text(
            json.dumps(meta, indent=2), encoding="utf-8")

        report = {"ok": self._error is None and not alive,
                  "stream": self.stream_name,
                  "frames": self._n_frames, "ts_rows": len(self._t_ns),
                  "error": self._error}
        report.update(_timing_stats(self._t_ns, nominal_fps))
        return report


def mux_cam_packets(episode_dir, packets, config=None,
                    stream_name: str = "ego_main",
                    extra_meta=None) -> dict:
    """캠 패킷 iterable → mp4 + ts parquet + sidecar meta (동기, 무손실).

    오프라인 임포트 전용 — HeadsetCamSink 는 라이브용 bounded queue 라
    파일 속도 유입에서 oldest-drop 이 발생하므로 임포트에 쓰면 안 된다.

    Args:
        packets: iterable of (meta_dict{seq?, t_xr_ns}, jpeg_bytes)
        config: cam_config detail (fps/ts_source/width/height 등, 선택)
    Returns:
        report dict (frames/ts_rows/seq_lost/dropped_shape + 타이밍 통계)
    """
    import cv2

    config = dict(config or {})
    out_dir = Path(episode_dir) / "video"
    out_dir.mkdir(parents=True, exist_ok=True)

    writer = None
    shape = None
    t_ns: "list[int]" = []
    n_frames = 0
    dropped_shape = 0
    dropped_decode = 0
    seq_lost = 0
    prev_seq = None

    for meta, jpeg in packets:
        frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8),
                             cv2.IMREAD_COLOR)
        if frame is None:
            dropped_decode += 1
            continue
        h, w = frame.shape[:2]
        if writer is None:
            shape = (w, h)
            fps = float(config.get("fps") or 30.0)
            writer = cv2.VideoWriter(
                str(out_dir / (stream_name + ".mp4")),
                cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
        elif (w, h) != shape:
            dropped_shape += 1
            continue
        seq = meta.get("seq")
        if seq is not None:
            if prev_seq is not None:
                seq_lost += cam_seq_gap(prev_seq, seq)
            prev_seq = seq
        writer.write(frame)
        t_ns.append(int(meta["t_xr_ns"]))
        n_frames += 1

    if writer is not None:
        writer.release()

    report = {"ok": True, "stream": stream_name, "active": n_frames > 0,
              "frames": n_frames, "ts_rows": len(t_ns),
              "seq_lost": seq_lost, "dropped_shape": dropped_shape,
              "dropped_decode": dropped_decode}
    if n_frames == 0:
        return report

    nominal_fps = config.get("fps")
    if not nominal_fps and len(t_ns) > 1:
        median_dt = float(np.median(np.diff(np.asarray(t_ns, dtype=np.int64))))
        nominal_fps = 1e9 / median_dt if median_dt > 0 else 30.0
    nominal_fps = float(nominal_fps or 30.0)

    _write_video_ts(out_dir / (stream_name + "_ts.parquet"), t_ns)
    meta_doc = {"source": "headset", "clock": "xr",
                "ts_source": config.get("ts_source", "unknown"),
                "nominal_fps": nominal_fps,
                "width": shape[0], "height": shape[1],
                "n_frames": n_frames, "seq_lost": seq_lost,
                "dropped_shape": dropped_shape, "encoder": "mp4v",
                "config": config}
    meta_doc.update(extra_meta or {})
    (out_dir / (stream_name + ".meta.json")).write_text(
        json.dumps(meta_doc, indent=2), encoding="utf-8")
    report.update(_timing_stats(t_ns, nominal_fps))
    return report


class HeadsetCamSink:
    """헤드셋 캠 JPEG 스트림(ZMQ topic `cam`)의 수동 싱크 (R1-①).

    recorder 의 poller 스레드에서 `on_frame()` 은 enqueue 만 하고
    (imdecode/인코딩 금지 — pose 드레인과 경합 방지), 워커 스레드가
    디코드 → VideoWriter 기록. 큐 포화 시 가장 오래된 프레임 드랍+카운트.
    타임스탬프는 헤더의 t_xr_ns (XR 클럭 — pose 와 동일 타임라인).
    """

    def __init__(self, stream_name: str = "ego_main", queue_max: int = 64):
        self.stream_name = stream_name
        self._queue: "queue.Queue[tuple[dict, bytes]]" = queue.Queue(
            maxsize=queue_max)
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._out_dir: Optional[Path] = None
        self._t_ns: "list[int]" = []
        self._n_frames = 0
        self._dropped_queue = 0
        self._dropped_shape = 0
        self._seq_lost = 0
        self._prev_seq: Optional[int] = None
        self._shape: "Optional[tuple[int, int]]" = None
        self._config: dict = {}
        self._error: Optional[str] = None

    @property
    def active(self) -> bool:
        return self._n_frames > 0

    def start(self, episode_dir) -> None:
        if self._thread is not None:
            raise RuntimeError("headset cam sink already started")
        self._out_dir = Path(episode_dir) / "video"
        self._out_dir.mkdir(parents=True, exist_ok=True)
        self._t_ns = []
        self._n_frames = 0
        self._dropped_queue = self._dropped_shape = self._seq_lost = 0
        self._prev_seq = None
        self._shape = None
        self._error = None
        self._stop.clear()
        while not self._queue.empty():      # 이전 세션 잔여물 제거
            self._queue.get_nowait()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="headset-cam-sink")
        self._thread.start()

    def on_frame(self, meta: dict, jpeg: bytes) -> None:
        """poller 스레드에서 호출 — non-blocking enqueue (포화 시 oldest 드랍)."""
        if self._thread is None:
            return
        try:
            self._queue.put_nowait((meta, jpeg))
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._dropped_queue += 1
                self._queue.put_nowait((meta, jpeg))
            except (queue.Empty, queue.Full):
                self._dropped_queue += 1

    def on_config(self, doc: dict) -> None:
        """cam_config 이벤트(detail) → sidecar meta 필드."""
        detail = doc.get("detail") if isinstance(doc.get("detail"), dict) \
            else doc
        self._config = {k: detail[k] for k in
                        ("width", "height", "fps", "ts_source", "label",
                         "settings") if k in detail}

    def _loop(self) -> None:
        import cv2
        writer = None
        try:
            while not (self._stop.is_set() and self._queue.empty()):
                try:
                    meta, jpeg = self._queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8),
                                     cv2.IMREAD_COLOR)
                if frame is None:
                    continue
                h, w = frame.shape[:2]
                if writer is None:
                    self._shape = (w, h)
                    fps = float(self._config.get("fps") or 30.0)
                    writer = cv2.VideoWriter(
                        str(self._out_dir / (self.stream_name + ".mp4")),
                        cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
                elif (w, h) != self._shape:
                    self._dropped_shape += 1
                    continue
                seq = meta.get("seq")
                if seq is not None:
                    if self._prev_seq is not None:
                        self._seq_lost += cam_seq_gap(self._prev_seq, seq)
                    self._prev_seq = seq
                writer.write(frame)
                self._t_ns.append(int(meta["t_xr_ns"]))
                self._n_frames += 1
        except Exception as e:
            self._error = "%s: %s" % (type(e).__name__, e)
        finally:
            if writer is not None:
                writer.release()

    def stop(self, join_timeout_s: float = 5.0) -> dict:
        if self._thread is None:
            return {"ok": True, "stream": self.stream_name, "frames": 0,
                    "active": False}
        self._stop.set()
        self._thread.join(timeout=join_timeout_s)
        alive = self._thread.is_alive()
        self._thread = None

        if not self.active:
            return {"ok": self._error is None, "stream": self.stream_name,
                    "frames": 0, "active": False, "error": self._error}

        # cam_config 미수신 시 실측 median dt 로 nominal fps 추정
        nominal_fps = self._config.get("fps")
        if not nominal_fps and len(self._t_ns) > 1:
            median_dt = float(np.median(np.diff(
                np.asarray(self._t_ns, dtype=np.int64))))
            nominal_fps = 1e9 / median_dt if median_dt > 0 else 30.0
        nominal_fps = float(nominal_fps or 30.0)
        _write_video_ts(self._out_dir / (self.stream_name + "_ts.parquet"),
                        self._t_ns)
        meta = {"source": "headset", "clock": "xr",
                "ts_source": self._config.get("ts_source", "unknown"),
                "nominal_fps": nominal_fps,
                "width": self._shape[0] if self._shape else None,
                "height": self._shape[1] if self._shape else None,
                "n_frames": self._n_frames,
                "seq_lost": self._seq_lost,
                "dropped_queue": self._dropped_queue,
                "dropped_shape": self._dropped_shape,
                "encoder": "mp4v",
                "config": self._config}
        (self._out_dir / (self.stream_name + ".meta.json")).write_text(
            json.dumps(meta, indent=2), encoding="utf-8")

        report = {"ok": self._error is None and not alive,
                  "stream": self.stream_name, "active": True,
                  "frames": self._n_frames, "ts_rows": len(self._t_ns),
                  "seq_lost": self._seq_lost,
                  "dropped_queue": self._dropped_queue,
                  "dropped_shape": self._dropped_shape,
                  "error": self._error}
        report.update(_timing_stats(self._t_ns, nominal_fps))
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
