"""replay_viz — 에피소드 3D 재생 뷰어 (스펙 T-A8, rerun-sdk).

head/wrist 궤적(Transform3D) + 핸드 25조인트 포인트클라우드 + pinch 스칼라를
디바이스 타임스탬프 축으로 로깅. 영상이 있으면 동기 재생(서브샘플).

rerun 은 선택 의존성: pip install rerun-sdk (pyproject [viz]).

실행: python3 -m tools.replay_viz <episode_dir> [--fps-limit 30]
"""

from __future__ import annotations

import argparse
import sys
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
    mp4 = ep.path / "video/ego_main.mp4"
    if not (mp4.exists() and ep.has_stream("ego_main_ts")):
        return
    try:
        import cv2
    except ImportError:
        print("(opencv 미설치 — 영상 재생 생략)", file=sys.stderr)
        return
    ts = ep.stream("ego_main_ts")
    t_by_idx = dict(zip(ts["frame_idx"].astype(int), ts["t_ns"].astype(int)))
    cap = cv2.VideoCapture(str(mp4))
    min_dt_ns = int(1e9 / min(fps_limit, 10.0))
    last_t = -10 ** 18
    idx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t_ns = t_by_idx.get(idx)
        idx += 1
        if t_ns is None or t_ns - last_t < min_dt_ns:
            continue
        last_t = t_ns
        rr.set_time("t", duration=1e-9 * t_ns)
        rr.log("video/ego_main",
               rr.Image(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
    cap.release()


def main() -> None:
    ap = argparse.ArgumentParser(description="에피소드 rerun 뷰어 (T-A8)")
    ap.add_argument("episode_dir")
    ap.add_argument("--fps-limit", type=float, default=30.0)
    ap.add_argument("--save", default=None, help=".rrd 로 저장 (뷰어 안 띄움)")
    args = ap.parse_args()

    rr = _require_rerun()
    ep = Episode.load(Path(args.episode_dir))
    rr.init("general_robot_capture/%s" % ep.path.name,
            spawn=args.save is None)
    if args.save:
        rr.save(args.save)
    log_episode(ep, fps_limit=args.fps_limit)
    print("logged: %s" % ep.path.name)


if __name__ == "__main__":
    main()
