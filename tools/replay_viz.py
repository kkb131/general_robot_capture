"""replay_viz — 에피소드 3D 재생 뷰어 (rerun, 스펙 T-A8).

pose 궤적 + 핸드 조인트 + pinch 곡선 + 영상을 **하나의 타임라인**에서 동기
재생한다 (타임라인 스크럽 시 pose·영상이 함께 움직임).

도커/헤드리스 환경 권장 사용법 — **웹 뷰어 모드**:
    python3 -m tools.replay_viz data/episodes/episode_... --web
    → 출력된 http://localhost:9090 주소를 호스트 브라우저로 열기
      (VSCode 원격이면 포트가 자동 포워딩됨. 안 되면 PORTS 탭에서 9090 추가)

기타 모드:
    python3 -m tools.replay_viz <ep>              # 네이티브 뷰어 spawn (GUI 환경)
    python3 -m tools.replay_viz <ep> --save x.rrd # 파일로 저장 → 다른 PC 에서
                                                  #   `rerun x.rrd` 로 열기

rerun 은 선택 의존성: pip install rerun-sdk (pyproject [viz]).
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

from canonical_schema import Episode, HAND_STREAMS, POSE_STREAMS

_COLORS = {"head": (255, 214, 102), "wrist_left": (102, 178, 255),
           "wrist_right": (255, 102, 136),
           "hand_left": (102, 178, 255), "hand_right": (255, 102, 136)}


def _require_rerun():
    try:
        import rerun as rr
        return rr
    except ImportError:
        print("rerun-sdk 미설치 — 설치: pip install rerun-sdk "
              "(또는 pip install -e '.[viz]')", file=sys.stderr)
        raise SystemExit(2)


def log_episode(ep: Episode, fps_limit: float = 30.0) -> None:
    rr = _require_rerun()
    min_dt_ns = int(1e9 / fps_limit)

    for stream in POSE_STREAMS:
        df = ep.stream(stream)
        df = df[df["valid"].astype(bool)]
        # 전체 궤적 라인 (정적 — 타임라인 무관하게 항상 표시)
        if len(df) > 1:
            rr.log("world/%s_path" % stream, rr.LineStrips3D(
                [df[["px", "py", "pz"]].to_numpy()],
                colors=[_COLORS[stream]], radii=0.002), static=True)
        last_t = -10 ** 18
        for row in df.itertuples(index=False):
            if row.t_ns - last_t < min_dt_ns:
                continue
            last_t = row.t_ns
            rr.set_time("t", duration=1e-9 * row.t_ns)
            rr.log("world/%s" % stream, rr.Transform3D(
                translation=[row.px, row.py, row.pz],
                quaternion=[row.qx, row.qy, row.qz, row.qw]))
            rr.log("world/%s/point" % stream, rr.Points3D(
                [[row.px, row.py, row.pz]],
                colors=[_COLORS[stream]], radii=0.012))

    for stream in HAND_STREAMS:
        if not ep.has_stream(stream):
            continue
        df = ep.stream(stream)
        df = df[df["valid"].astype(bool)]
        if df.empty:
            continue
        last_t = -10 ** 18
        for t_ns, grp in df.groupby("t_ns", sort=True):
            if t_ns - last_t < min_dt_ns:
                continue
            last_t = t_ns
            rr.set_time("t", duration=1e-9 * int(t_ns))
            pts = grp[["px", "py", "pz"]].to_numpy()
            rr.log("world/%s" % stream, rr.Points3D(
                pts, colors=[_COLORS[stream]], radii=0.004))

    grasp = ep.stream("grasp")
    for row in grasp.itertuples(index=False):
        rr.set_time("t", duration=1e-9 * row.t_ns)
        rr.log("plot/pinch_left", rr.Scalars([row.pinch_left]))
        rr.log("plot/pinch_right", rr.Scalars([row.pinch_right]))

    _log_video(ep, rr, fps_limit)


def _log_video(ep: Episode, rr, fps_limit: float) -> None:
    """video/*.mp4 → JPEG(EncodedImage) 로 타임라인 동기 로깅.

    raw Image 대신 JPEG 재압축을 쓰는 이유: 웹 뷰어 전송량·서버 메모리
    (기본 1GiB 제한)를 ~20배 절약. mp4v 코덱은 rerun 네이티브 비디오
    재생(AssetVideo)이 미지원이라 프레임 단위 로깅이 안전.
    """
    try:
        import cv2
    except ImportError:
        print("(opencv 미설치 — 영상 재생 생략)", file=sys.stderr)
        return
    for mp4 in sorted((ep.path / "video").glob("*.mp4")):
        stem = mp4.stem
        ts_path = ep.path / "video" / (stem + "_ts.parquet")
        if not ts_path.exists():
            continue
        import pandas as pd
        ts = pd.read_parquet(ts_path)
        t_by_idx = dict(zip(ts["frame_idx"].astype(int),
                            ts["t_ns"].astype(int)))
        cap = cv2.VideoCapture(str(mp4))
        min_dt_ns = int(1e9 / min(fps_limit, 15.0))
        last_t = -10 ** 18
        idx = 0
        n_logged = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            t_ns = t_by_idx.get(idx)
            idx += 1
            if t_ns is None or t_ns - last_t < min_dt_ns:
                continue
            last_t = t_ns
            okj, jpg = cv2.imencode(".jpg", frame,
                                    [cv2.IMWRITE_JPEG_QUALITY, 75])
            if not okj:
                continue
            rr.set_time("t", duration=1e-9 * t_ns)
            rr.log("video/%s" % stem, rr.EncodedImage(
                contents=jpg.tobytes(), media_type="image/jpeg"))
            n_logged += 1
        cap.release()
        print("  video/%s: %d프레임 로깅" % (stem, n_logged))


def main() -> None:
    ap = argparse.ArgumentParser(description="에피소드 rerun 뷰어 (T-A8)")
    ap.add_argument("episode_dir")
    ap.add_argument("--fps-limit", type=float, default=30.0)
    ap.add_argument("--web", action="store_true",
                    help="웹 뷰어 서빙 (도커/헤드리스 권장) — 브라우저로 접속")
    ap.add_argument("--web-port", type=int, default=9090)
    ap.add_argument("--grpc-port", type=int, default=9876)
    ap.add_argument("--save", default=None, help=".rrd 로 저장 (뷰어 안 띄움)")
    args = ap.parse_args()

    rr = _require_rerun()
    ep = Episode.load(Path(args.episode_dir))
    app_id = "general_robot_capture/%s" % ep.path.name

    if args.web:
        rr.init(app_id, spawn=False)
        uri = rr.serve_grpc(grpc_port=args.grpc_port,
                            server_memory_limit="2GiB")
        rr.serve_web_viewer(web_port=args.web_port, open_browser=False,
                            connect_to=uri)
        print("=" * 60)
        print("  rerun 웹 뷰어:  http://localhost:%d" % args.web_port)
        print("  (VSCode 원격이면 포트 자동 포워딩 — 호스트 브라우저로 열기)")
        print("=" * 60)
        print("데이터 로딩 중...")
        log_episode(ep, fps_limit=args.fps_limit)
        print("완료 — 브라우저에서 확인하세요. 종료: Ctrl+C")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        return

    rr.init(app_id, spawn=args.save is None)
    if args.save:
        rr.save(args.save)
    log_episode(ep, fps_limit=args.fps_limit)
    print("logged: %s" % ep.path.name)


if __name__ == "__main__":
    main()
