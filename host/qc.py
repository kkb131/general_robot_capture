"""qc — canonical_schema.validate 래핑 + 자립형 HTML 리포트 (스펙 T-A8).

의존성 없는 단일 HTML(인라인 SVG 스파크라인) 생성:
- 판정 배너 / metadata / 스트림별 통계 표 (Hz·드랍·지터·신뢰도)
- 스트림별 타임라인 (트래킹 손실/갭 구간 적색 표시)
- 초당 수신 Hz 스파크라인
- 이벤트 표 (P5)
- 영상 정합: mp4 프레임 수 vs ts parquet 행 수 (cv2 가용 시)

실행: python3 -m host.qc <episode_dir> [--html out.html] [--json out.json]
기본 출력: <episode>/derived/qc_report.html (P1 — 파생물은 derived/ 에)
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
from typing import Optional

import numpy as np

from canonical_schema import Episode, QCConfig, QCReport


# ── SVG 헬퍼 ───────────────────────────────────────────────────────────

def _svg_hz_sparkline(t_ns: np.ndarray, width=420, height=64) -> str:
    """초당 샘플 수 폴리라인."""
    if len(t_ns) < 2:
        return "<i>(no data)</i>"
    t_s = (t_ns - t_ns[0]) / 1e9
    dur = max(t_s[-1], 1e-9)
    counts, _ = np.histogram(t_s, bins=max(int(np.ceil(dur)), 1),
                             range=(0, np.ceil(dur)))
    peak = max(counts.max(), 1)
    pts = []
    for i, c in enumerate(counts):
        x = 4 + (width - 8) * (i + 0.5) / len(counts)
        y = height - 4 - (height - 20) * (c / peak)
        pts.append("%.1f,%.1f" % (x, y))
    return (
        '<svg width="%d" height="%d" style="background:#f7f7f7;'
        'border:1px solid #ddd">'
        '<polyline points="%s" fill="none" stroke="#2b7de9" '
        'stroke-width="1.5"/>'
        '<text x="6" y="12" font-size="10" fill="#666">Hz/s (peak %d)</text>'
        "</svg>" % (width, height, " ".join(pts), peak))


def _svg_timeline(t0: int, t1: int, segments, width=420, height=18) -> str:
    """녹색 배경 + 손실 구간 적색 바."""
    span = max(t1 - t0, 1)
    rects = ['<rect x="0" y="4" width="%d" height="%d" fill="#bfe3bf"/>'
             % (width, height - 8)]
    for (a, b) in segments:
        x = width * (a - t0) / span
        w = max(width * (b - a) / span, 1.5)
        rects.append('<rect x="%.1f" y="4" width="%.1f" height="%d" '
                     'fill="#e05252"/>' % (x, w, height - 8))
    return ('<svg width="%d" height="%d">%s</svg>'
            % (width, height, "".join(rects)))


def _video_consistency(ep: Episode) -> "list[dict]":
    """video/*.mp4 전체: mp4 프레임 수 vs ts parquet 행 수 + sidecar meta."""
    import pandas as pd
    out = []
    video_dir = ep.path / "video"
    if not video_dir.is_dir():
        return out
    for mp4 in sorted(video_dir.glob("*.mp4")):
        stem = mp4.stem
        entry = {"stream": stem, "mp4": str(mp4)}
        ts_path = video_dir / (stem + "_ts.parquet")
        entry["ts_rows"] = (int(len(pd.read_parquet(ts_path)))
                            if ts_path.exists() else None)
        meta_path = video_dir / (stem + ".meta.json")
        if meta_path.exists():
            try:
                m = json.loads(meta_path.read_text(encoding="utf-8"))
                entry["source"] = m.get("source")
                entry["clock"] = m.get("clock")
                entry["ts_source"] = m.get("ts_source")
            except (json.JSONDecodeError, OSError):
                pass
        try:
            import cv2
            cap = cv2.VideoCapture(str(mp4))
            entry["mp4_frames"] = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            cap.release()
            entry["match"] = (entry["ts_rows"] is not None
                              and entry["mp4_frames"] == entry["ts_rows"])
        except ImportError:
            entry["mp4_frames"] = None
            entry["match"] = None
        out.append(entry)
    return out


# ── HTML 생성 ───────────────────────────────────────────────────────────

def _render_html(ep: Episode, report: QCReport,
                 video: "list[dict]") -> str:
    e = html.escape
    ok = report.passed
    rows = []
    for name, s in report.streams.items():
        j = s.jitter or {}
        dt = j.get("dt_ms", {})
        rows.append(
            "<tr><td>%s</td><td>%d</td><td>%.1f</td><td>%.1f</td>"
            "<td>%.2f%%</td><td>%.2f</td><td>%.1f/%.1f</td>"
            "<td>%d</td><td>%s</td></tr>"
            % (e(name), s.n_samples, s.duration_s, s.mean_hz,
               s.drop_rate * 100, s.valid_ratio,
               dt.get("p50", float("nan")), dt.get("p95", float("nan")),
               len(s.tracking_loss_segments),
               e("; ".join(s.errors + s.warnings + s.notes) or "—")))

    spark = {}
    timeline = {}
    for name in report.streams:
        try:
            df = ep.stream(name)
            sub = df[df["joint_id"] == 0] if "joint_id" in df.columns else df
            t = sub["t_ns"].to_numpy(dtype=np.int64)
            if len(t) >= 2:
                spark[name] = _svg_hz_sparkline(t)
                segs = report.streams[name].tracking_loss_segments
                timeline[name] = _svg_timeline(int(t[0]), int(t[-1]), segs)
        except (FileNotFoundError, KeyError):
            pass

    events_rows = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>"
        % (ev.get("t_ns"), e(str(ev.get("name"))),
           e(json.dumps(ev.get("detail"), ensure_ascii=False)[:120]),
           e(str(ev.get("source"))))
        for ev in ep.events)

    video_html = ""
    if video:
        vrows = []
        for v in video:
            badge = ("—" if v.get("match") is None
                     else ("일치 ✓" if v["match"] else "불일치 ✗"))
            vrows.append(
                "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td>"
                "<td>%s</td><td><b>%s</b></td></tr>"
                % (e(v["stream"]), e(str(v.get("source", "—"))),
                   e(str(v.get("clock", "—"))), v.get("mp4_frames"),
                   v.get("ts_rows"), badge))
        video_html = ("<h2>영상 정합 (T-A6)</h2>"
                      "<table><tr><th>stream</th><th>source</th><th>clock</th>"
                      "<th>mp4 프레임</th><th>ts 행</th><th>판정</th></tr>%s"
                      "</table>" % "".join(vrows))

    files = "".join("<li><code>%s</code> (%.1f KB)</li>"
                    % (e(str(p.relative_to(ep.path))),
                       p.stat().st_size / 1024)
                    for p in sorted(ep.path.rglob("*")) if p.is_file())

    return """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<title>QC — %(eid)s</title>
<style>
 body{font-family:sans-serif;max-width:960px;margin:24px auto;color:#222}
 .banner{padding:14px 18px;border-radius:8px;font-size:22px;font-weight:700;
         color:#fff;background:%(bcolor)s}
 table{border-collapse:collapse;width:100%%;margin:8px 0}
 th,td{border:1px solid #ccc;padding:5px 8px;font-size:13px;text-align:left}
 th{background:#f0f0f0}
 h2{margin-top:28px;border-bottom:2px solid #eee;padding-bottom:4px}
 .err{color:#b00;font-weight:600}.warn{color:#a70}
 code{background:#f4f4f4;padding:1px 4px}
</style></head><body>
<div class="banner">%(verdict)s — %(eid)s</div>
<p>schema %(schema)s · task <b>%(task)s</b> · operator %(op)s ·
capture_env <code>%(cenv)s</code> · start_hint: %(hint)s</p>
%(errors)s
<h2>스트림 통계</h2>
<table><tr><th>stream</th><th>n</th><th>dur(s)</th><th>Hz</th><th>drop</th>
<th>valid</th><th>dt p50/p95(ms)</th><th>loss구간</th><th>비고</th></tr>
%(rows)s</table>
<h2>타임라인 (적색 = 트래킹 손실/갭)</h2>
%(timelines)s
<h2>수신 레이트</h2>
%(sparks)s
%(video)s
<h2>이벤트 (P5)</h2>
<table><tr><th>t_ns</th><th>name</th><th>detail</th><th>source</th></tr>
%(events)s</table>
<h2>파일 목록</h2><ul>%(files)s</ul>
<p style="color:#888">generated by host.qc — general_robot_capture ENV-A</p>
</body></html>""" % {
        "eid": e(report.episode_id),
        "verdict": "PASSED ✓" if ok else "FAILED ✗",
        "bcolor": "#2e7d32" if ok else "#b62324",
        "schema": e(report.schema_version),
        "task": e(str(ep.metadata.get("task_label"))),
        "op": e(str(ep.metadata.get("operator_id"))),
        "cenv": e(str(ep.metadata.get("capture_env"))[:12]),
        "hint": e(str(ep.metadata.get("start_hint", "—"))),
        "errors": ("" if ok else
                   "<p class='err'>오류: %s</p>"
                   % e("; ".join(report.all_errors()))),
        "rows": "".join(rows),
        "timelines": "".join("<div><b>%s</b><br>%s</div>"
                             % (e(k), v) for k, v in timeline.items()),
        "sparks": "".join("<div><b>%s</b><br>%s</div>"
                          % (e(k), v) for k, v in spark.items()),
        "video": video_html,
        "events": events_rows or "<tr><td colspan=4>—</td></tr>",
        "files": files,
    }


def write_html_report(episode_dir, out_html=None, out_json=None,
                      config: Optional[QCConfig] = None) -> Path:
    """에피소드 → QC HTML (+선택 JSON). 반환: HTML 경로."""
    ep = Episode.load(episode_dir)
    report = ep.validate(config)
    video = _video_consistency(ep)

    if out_html is None:
        (ep.path / "derived").mkdir(exist_ok=True)
        out_html = ep.path / "derived" / "qc_report.html"
    out_html = Path(out_html)
    out_html.write_text(_render_html(ep, report, video), encoding="utf-8")

    if out_json is not None:
        doc = report.to_dict()
        doc["video_consistency"] = video
        Path(out_json).write_text(
            json.dumps(doc, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8")
    return out_html


def _serve_report(html_path: Path, port: int) -> None:
    """리포트 디렉토리를 HTTP 로 서빙 — 도커/원격 환경에서 브라우저로 열기."""
    import functools
    import http.server

    directory = str(html_path.parent)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler,
                                directory=directory)
    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", port), handler)
    print("=" * 60)
    print("  QC 리포트:  http://localhost:%d/%s" % (port, html_path.name))
    print("  (VSCode 원격이면 포트 자동 포워딩 — 호스트 브라우저로 열기)")
    print("=" * 60)
    print("종료: Ctrl+C")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description="에피소드 QC 리포트 (T-A8)")
    ap.add_argument("episode_dir")
    ap.add_argument("--html", default=None)
    ap.add_argument("--json", dest="json_out", default=None)
    ap.add_argument("--allow-tracking-reset", action="store_true")
    ap.add_argument("--serve", action="store_true",
                    help="리포트를 HTTP 로 서빙해 브라우저에서 바로 열기")
    ap.add_argument("--port", type=int, default=8088)
    args = ap.parse_args()

    cfg = QCConfig(allow_tracking_reset=args.allow_tracking_reset)
    out = write_html_report(args.episode_dir, args.html, args.json_out, cfg)
    report = Episode.load(args.episode_dir).validate(cfg)
    print("QC %s — %s" % ("PASSED" if report.passed else "FAILED", out))
    if not report.passed:
        for err in report.all_errors():
            print("  ERROR:", err)
    if args.serve:
        _serve_report(Path(out), args.port)
    if not report.passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
