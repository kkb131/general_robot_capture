"""stream_stats — XR 스트림 Hz/드랍/지터 측정 (스펙 T-A2 완료 조건 도구).

두 모드:
- `--listen`: 모의 WS 서버로 떠서 실제 헤드셋(capture.js)의 송신을 수신,
  초당 라이브 통계 + 종료 시 요약 출력. (실기 W1 검증용 — R2 리스크 실측)
- `--jsonl`: 녹화된 메시지 fixture(jsonl, tools/fake_xr_client --record 산출)
  를 오프라인 분석.

통계 산식은 canonical_schema QC 와 동일 의미론 (drop_rate = 1 - n/expected).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Optional

import numpy as np


def compute_stats(t_ns: np.ndarray, expected_hz: Optional[float] = None) -> dict:
    """frame 타임스탬프 배열 → Hz/드랍/지터 통계."""
    t_ns = np.asarray(t_ns, dtype=np.int64)
    n = len(t_ns)
    if n < 2:
        return {"n": n, "duration_s": 0.0, "mean_hz": 0.0,
                "drop_rate": None, "dt_ms": None, "max_gap_ms": None}
    dt = np.diff(t_ns).astype(np.float64)
    dur_s = float((t_ns[-1] - t_ns[0]) / 1e9)
    median_dt = float(np.median(dt))
    hz_exp = expected_hz or (1e9 / median_dt if median_dt > 0 else 0.0)
    drop = max(0.0, 1.0 - n / (dur_s * hz_exp + 1)) if hz_exp else None
    return {
        "n": n,
        "duration_s": dur_s,
        "mean_hz": (n - 1) / dur_s if dur_s > 0 else 0.0,
        "expected_hz": hz_exp,
        "drop_rate": drop,
        "dt_ms": {"p50": float(np.percentile(dt, 50)) / 1e6,
                  "p95": float(np.percentile(dt, 95)) / 1e6,
                  "max": float(dt.max()) / 1e6},
        "max_gap_ms": float(dt.max()) / 1e6,
    }


def stats_from_jsonl(path: str, expected_hz: Optional[float] = None) -> dict:
    """jsonl fixture → frame t_xr_ns 기반 통계 + 타입별 카운트."""
    t_frames = []
    counts: "dict[str, int]" = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            doc = json.loads(line)
            mtype = doc.get("type", "?")
            counts[mtype] = counts.get(mtype, 0) + 1
            if mtype == "frame":
                t_frames.append(doc["t_xr_ns"])
    out = compute_stats(np.asarray(t_frames), expected_hz)
    out["counts"] = counts
    return out


async def listen(port: int, duration_s: float,
                 expected_hz: Optional[float]) -> dict:
    """모의 WS 서버 — 헤드셋 실측 (T-A2: 60초 수신 → 평균 Hz/드랍률)."""
    from aiohttp import WSMsgType, web

    t_frames: "list[int]" = []
    t_recv: "list[float]" = []

    async def handler(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        print("[stream_stats] client connected: %s" % request.remote)
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            doc = json.loads(msg.data)
            if doc.get("type") == "frame":
                t_frames.append(int(doc["t_xr_ns"]))
                t_recv.append(time.monotonic())
        return ws

    app = web.Application()
    app.router.add_get("/ws", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print("[stream_stats] listening ws://0.0.0.0:%d/ws for %.0fs"
          % (port, duration_s))

    t0 = time.monotonic()
    last_n = 0
    try:
        while time.monotonic() - t0 < duration_s:
            await asyncio.sleep(1.0)
            n = len(t_frames)
            print("[stream_stats] rx %d frames (+%d/s)" % (n, n - last_n))
            last_n = n
    finally:
        await runner.cleanup()

    out = compute_stats(np.asarray(t_frames), expected_hz)
    if len(t_recv) > 1:
        rdt = np.diff(np.asarray(t_recv)) * 1e3
        out["recv_dt_ms"] = {"p50": float(np.percentile(rdt, 50)),
                             "p95": float(np.percentile(rdt, 95)),
                             "max": float(rdt.max())}
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="XR 스트림 통계 (T-A2)")
    ap.add_argument("--jsonl", default=None, help="녹화 fixture 오프라인 분석")
    ap.add_argument("--listen", type=int, default=None, help="WS 수신 포트")
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--hz", type=float, default=None, help="기대 Hz (드랍률 기준)")
    args = ap.parse_args()

    if args.jsonl:
        print(json.dumps(stats_from_jsonl(args.jsonl, args.hz), indent=2))
    elif args.listen:
        out = asyncio.run(listen(args.listen, args.duration, args.hz))
        print(json.dumps(out, indent=2))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
