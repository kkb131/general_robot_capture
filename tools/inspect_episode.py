"""inspect_episode — rerun 없이 에피소드를 정적 이미지로 검사 (도커 친화).

rerun-sdk 뷰어가 도커/헤드리스 환경에서 안 뜰 때의 대체 수단.
matplotlib 로 PNG 를 생성해 `derived/inspect/` 에 저장한다 (P1: 파생물 전용).

산출물:
    summary.txt        — QC 판정 + 스트림 통계 + 클럭 정보
    trajectory_3d.png  — head/wrist 3D 궤적
    pinch.png          — pinch 신호 (grasp.parquet)
    rate.png           — 초당 수신 프레임 수 타임라인
    hands_3d.png       — 핸드 25조인트 스냅샷 (시작/중간/끝)
    video_<name>.png   — 영상 프레임 시트 (6프레임, cv2 필요)

실행:
    python3 -m tools.inspect_episode data/episodes/episode_...  [--out DIR]
    python3 -m tools.inspect_episode data/episodes/episode_... --show-summary-only
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

from canonical_schema import Episode, HAND_STREAMS, POSE_STREAMS


def _require_matplotlib():
    try:
        import matplotlib
        matplotlib.use("Agg")           # 헤드리스
        import matplotlib.pyplot as plt
        return plt
    except ImportError:
        print("matplotlib 미설치 — pip install matplotlib", file=sys.stderr)
        raise SystemExit(2)


_COLORS = {"head": "#ffb000", "wrist_left": "#4b9fff",
           "wrist_right": "#ff5e78"}


def write_summary(ep: Episode, out: Path) -> str:
    report = ep.validate()
    lines = []
    lines.append("episode : %s" % ep.path.name)
    lines.append("QC      : %s" % ("PASSED ✓" if report.passed else "FAILED ✗"))
    if not report.passed:
        for e in report.all_errors():
            lines.append("  ERROR : %s" % e)
    m = ep.metadata
    lines.append("task=%s operator=%s hint=%s" % (
        m.get("task_label"), m.get("operator_id"), m.get("start_hint", "—")))
    lines.append("device  : %s" % m.get("device"))
    cs = ep.clock_sync or {}
    if cs.get("adopted"):
        a = cs["adopted"]
        lines.append("clock   : offset=%.3fms mad=%.3fms (%d estimates)" % (
            a["offset_ns"] / 1e6, a.get("offset_mad_ns", 0) / 1e6,
            len(cs.get("estimates", []))))
    lines.append("")
    lines.append("%-14s %8s %7s %7s %7s %6s" % (
        "stream", "n", "hz", "valid", "drop", "loss"))
    for name, s in report.streams.items():
        lines.append("%-14s %8d %7.1f %7.2f %7.3f %6d  %s" % (
            name, s.n_samples, s.mean_hz, s.valid_ratio, s.drop_rate,
            len(s.tracking_loss_segments),
            "; ".join((s.errors + s.warnings + s.notes))[:50]))
    lines.append("")
    from collections import Counter
    names = Counter(e["name"] for e in ep.events)
    lines.append("events  : %s" % dict(names))
    text = "\n".join(lines)
    (out / "summary.txt").write_text(text, encoding="utf-8")
    return text


def plot_trajectory(ep: Episode, plt, out: Path) -> bool:
    fig = plt.figure(figsize=(9, 7))
    ax = fig.add_subplot(111, projection="3d")
    drew = False
    for stream in POSE_STREAMS:
        try:
            t, pose = ep.pose_array(stream)
        except (FileNotFoundError, ValueError):
            continue
        if len(t) < 2:
            continue
        ax.plot(pose[:, 0], pose[:, 1], pose[:, 2],
                color=_COLORS[stream], label=stream, linewidth=1.2)
        ax.scatter(*pose[0, :3], color=_COLORS[stream], marker="o", s=40)
        ax.scatter(*pose[-1, :3], color=_COLORS[stream], marker="x", s=60)
        drew = True
    if not drew:
        plt.close(fig)
        return False
    ax.set_xlabel("x (m)"); ax.set_ylabel("y (m)"); ax.set_zlabel("z (m)")
    ax.set_title("head/wrist trajectory (frame W, o=start x=end)")
    ax.legend()
    fig.tight_layout()
    fig.savefig(out / "trajectory_3d.png", dpi=110)
    plt.close(fig)
    return True


def plot_pinch(ep: Episode, plt, out: Path) -> bool:
    df = ep.stream("grasp")
    if df.empty:
        return False
    t_s = (df["t_ns"] - df["t_ns"].iloc[0]) / 1e9
    fig, ax = plt.subplots(figsize=(9, 3))
    ax.plot(t_s, df["pinch_left"], label="pinch_left", color="#4b9fff")
    ax.plot(t_s, df["pinch_right"], label="pinch_right", color="#ff5e78")
    ax.set_xlabel("t (s)"); ax.set_ylabel("pinch (0-1)")
    ax.set_ylim(-0.05, 1.05)
    ax.legend(); ax.grid(alpha=0.3)
    ax.set_title("pinch signal (wrist to index-tip)")
    fig.tight_layout()
    fig.savefig(out / "pinch.png", dpi=110)
    plt.close(fig)
    return True


def plot_rate(ep: Episode, plt, out: Path) -> bool:
    fig, ax = plt.subplots(figsize=(9, 3))
    drew = False
    streams = list(POSE_STREAMS) + ["ego_main_ts"]
    for stream in streams:
        try:
            df = ep.stream(stream)
        except (FileNotFoundError, KeyError):
            continue
        if len(df) < 2:
            continue
        t = df["t_ns"].to_numpy(np.int64)
        t_s = (t - t[0]) / 1e9
        bins = np.arange(0, np.ceil(t_s[-1]) + 1)
        counts, _ = np.histogram(t_s, bins=bins)
        ax.plot(bins[:-1] + 0.5, counts, label=stream, alpha=0.8)
        drew = True
    if not drew:
        plt.close(fig)
        return False
    ax.set_xlabel("t (s)"); ax.set_ylabel("frames/s")
    ax.legend(fontsize=8); ax.grid(alpha=0.3)
    ax.set_title("stream rx rate")
    fig.tight_layout()
    fig.savefig(out / "rate.png", dpi=110)
    plt.close(fig)
    return True


def plot_hands(ep: Episode, plt, out: Path) -> bool:
    fig = plt.figure(figsize=(12, 4.5))
    drew = False
    for col, frac in enumerate((0.05, 0.5, 0.95)):
        ax = fig.add_subplot(1, 3, col + 1, projection="3d")
        for stream, color in (("hand_left", "#4b9fff"),
                              ("hand_right", "#ff5e78")):
            try:
                df = ep.stream(stream)
            except FileNotFoundError:
                continue
            df = df[df["valid"]]
            if df.empty:
                continue
            times = df["t_ns"].unique()
            t_pick = times[min(int(len(times) * frac), len(times) - 1)]
            grp = df[df["t_ns"] == t_pick]
            ax.scatter(grp["px"], grp["py"], grp["pz"], s=12, color=color,
                       label=stream if col == 0 else None)
            drew = True
        ax.set_title("t=%.0f%%" % (frac * 100), fontsize=9)
        ax.tick_params(labelsize=6)
    if not drew:
        plt.close(fig)
        return False
    fig.suptitle("hand 25-joint snapshots")
    fig.legend(loc="lower center", ncol=2, fontsize=8)
    fig.tight_layout()
    fig.savefig(out / "hands_3d.png", dpi=110)
    plt.close(fig)
    return True


def video_contact_sheet(ep: Episode, plt, out: Path) -> "list[str]":
    try:
        import cv2
    except ImportError:
        return []
    made = []
    for mp4 in sorted((ep.path / "video").glob("*.mp4")):
        cap = cv2.VideoCapture(str(mp4))
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if n <= 0:
            cap.release()
            continue
        picks = np.linspace(0, n - 1, num=min(6, n), dtype=int)
        fig, axes = plt.subplots(1, len(picks),
                                 figsize=(2.4 * len(picks), 2.4))
        if len(picks) == 1:
            axes = [axes]
        for ax, idx in zip(axes, picks):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
            ok, frame = cap.read()
            if ok:
                ax.imshow(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            ax.set_title("#%d" % idx, fontsize=8)
            ax.axis("off")
        cap.release()
        fig.suptitle("%s (%d frames)" % (mp4.name, n))
        fig.tight_layout()
        name = "video_%s.png" % mp4.stem
        fig.savefig(out / name, dpi=110)
        plt.close(fig)
        made.append(name)
    return made


def inspect(episode_dir, out_dir=None, summary_only: bool = False) -> Path:
    ep = Episode.load(episode_dir)
    out = Path(out_dir) if out_dir else ep.path / "derived" / "inspect"
    out.mkdir(parents=True, exist_ok=True)

    print(write_summary(ep, out))
    if summary_only:
        return out

    plt = _require_matplotlib()
    made = ["summary.txt"]
    if plot_trajectory(ep, plt, out):
        made.append("trajectory_3d.png")
    if plot_pinch(ep, plt, out):
        made.append("pinch.png")
    if plot_rate(ep, plt, out):
        made.append("rate.png")
    if plot_hands(ep, plt, out):
        made.append("hands_3d.png")
    made += video_contact_sheet(ep, plt, out)

    print("\n생성: %s" % out)
    for f in made:
        print("  -", f)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="에피소드 정적 검사 (rerun 대체)")
    ap.add_argument("episode_dir")
    ap.add_argument("--out", default=None,
                    help="출력 디렉토리 (기본: <episode>/derived/inspect)")
    ap.add_argument("--show-summary-only", action="store_true")
    args = ap.parse_args()
    inspect(args.episode_dir, args.out, args.show_summary_only)


if __name__ == "__main__":
    main()
