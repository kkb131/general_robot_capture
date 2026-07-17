"""클럭 오프셋 추정 — 스펙 A4 절차 (T-A5).

절차:
1. bridge 가 `sync_ping{nonce}` 를 n(기본 20)회 송신, 클라이언트는 즉시
   `sync_pong{t_xr_ns, nonce}` 응답.
2. offset_i = t_xr_ns_i − (t_host_send_i + RTT_i/2)
3. RTT 하위 50% 표본의 중앙값을 offset 으로 채택, 산포와 함께 기록.

부호 규약 (canonical_schema README clarification #5):
    t_host_ns = t_xr_ns - offset_ns
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import uuid
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional


@dataclass
class SyncSample:
    nonce: str
    t_host_send_ns: int
    t_host_recv_ns: int
    t_xr_ns: int

    @property
    def rtt_ns(self) -> int:
        return self.t_host_recv_ns - self.t_host_send_ns

    @property
    def offset_ns(self) -> float:
        return self.t_xr_ns - (self.t_host_send_ns + self.rtt_ns / 2)


def estimate_offset(samples: "list[SyncSample]") -> dict:
    """A4 §2-3: RTT 하위 50% 의 offset 중앙값 채택 + 산포 통계."""
    if not samples:
        raise ValueError("no sync samples")
    by_rtt = sorted(samples, key=lambda s: s.rtt_ns)
    n_used = max(1, len(by_rtt) // 2)
    used = by_rtt[:n_used]
    offsets = [s.offset_ns for s in used]
    med = statistics.median(offsets)
    mad = statistics.median([abs(o - med) for o in offsets])
    rtts = [s.rtt_ns for s in samples]
    return {
        "offset_ns": int(round(med)),
        "offset_mad_ns": int(round(mad)),
        "n_total": len(samples),
        "n_used": n_used,
        "rtt_min_ns": int(min(rtts)),
        "rtt_p50_ns": int(statistics.median(rtts)),
        "rtt_max_ns": int(max(rtts)),
        "method": "A4-v1",
    }


async def run_sync(send_json: Callable[[dict], Awaitable[None]],
                   wait_pong: Callable[[str, float], "Awaitable[Optional[tuple[int, int]]]"],
                   now_ns: Callable[[], int],
                   n: int = 20, interval_s: float = 0.05,
                   timeout_s: float = 2.0) -> Optional[dict]:
    """ping-pong n회 → estimate_offset. 표본 절반 미만 수신 시 None.

    Args:
        send_json:  ping 메시지 송신 코루틴
        wait_pong:  (nonce, timeout) → (t_xr_ns, t_host_recv_ns) 또는 None
        now_ns:     호스트 monotonic ns
    """
    samples: "list[SyncSample]" = []
    for _ in range(n):
        nonce = uuid.uuid4().hex[:8]
        t_send = now_ns()
        await send_json({"type": "sync_ping", "nonce": nonce})
        got = await wait_pong(nonce, timeout_s)
        if got is not None:
            t_xr_ns, t_recv = got
            samples.append(SyncSample(nonce, t_send, t_recv, t_xr_ns))
        await asyncio.sleep(interval_s)
    if len(samples) < max(1, n // 2):
        return None
    return estimate_offset(samples)


def repeatability_report(estimates: "list[dict]") -> dict:
    """동일 조건 반복 추정의 편차 리포트 (T-A5 완료 조건, DoD §5-3)."""
    if not estimates:
        raise ValueError("no estimates")
    offs = [e["offset_ns"] for e in estimates]
    med = statistics.median(offs)
    devs = [abs(o - med) for o in offs]
    return {
        "n_runs": len(estimates),
        "offset_median_ns": int(med),
        "offset_span_ns": int(max(offs) - min(offs)),
        "max_abs_deviation_ns": int(max(devs)),
        "median_abs_deviation_ns": int(statistics.median(devs)),
        "runs": [{"offset_ns": e["offset_ns"],
                  "offset_mad_ns": e.get("offset_mad_ns"),
                  "rtt_p50_ns": e.get("rtt_p50_ns"),
                  "n_used": e.get("n_used")} for e in estimates],
    }


# ── 시뮬레이션 모드 (하드웨어 없이 절차 검증) ──────────────────────────────

def simulate_estimates(true_offset_ns: int, runs: int = 3, n: int = 20,
                       rtt_base_ns: int = 2_000_000,
                       rtt_jitter_ns: int = 1_500_000,
                       asym_ns: int = 100_000, seed: int = 0) -> "list[dict]":
    """알려진 오프셋으로 A4 표본을 합성 → 추정 반복 (테스트/데모용).

    asym_ns: 왕복 경로 비대칭(단방향 지연 차) — A4 의 잔여 오차 원인 모델.
    """
    import random
    rng = random.Random(seed)
    t = 10 ** 9
    out = []
    for _ in range(runs):
        samples = []
        for _ in range(n):
            up = rtt_base_ns / 2 + abs(rng.gauss(0, rtt_jitter_ns)) + asym_ns
            down = rtt_base_ns / 2 + abs(rng.gauss(0, rtt_jitter_ns))
            t_send = t
            t_xr = int(t_send + up + true_offset_ns)
            t_recv = int(t_send + up + down)
            samples.append(SyncSample("x", t_send, t_recv, t_xr))
            t += 50_000_000
        out.append(estimate_offset(samples))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="A4 클럭 동기 리포트 도구")
    ap.add_argument("--replay", nargs="*", default=[],
                    help="clock_sync.json 파일들 → repeatability 리포트")
    ap.add_argument("--simulate", action="store_true",
                    help="합성 표본으로 절차 자체 검증")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--true-offset-ms", type=float, default=1234.5)
    args = ap.parse_args()

    if args.simulate:
        ests = simulate_estimates(int(args.true_offset_ms * 1e6),
                                  runs=args.runs)
        rep = repeatability_report(ests)
        rep["true_offset_ns"] = int(args.true_offset_ms * 1e6)
        rep["recovery_err_ns"] = rep["offset_median_ns"] - rep["true_offset_ns"]
        print(json.dumps(rep, indent=2))
        return

    if args.replay:
        ests = []
        for p in args.replay:
            doc = json.loads(open(p, encoding="utf-8").read())
            ests.extend(doc.get("estimates", []))
        print(json.dumps(repeatability_report(ests), indent=2))
        return

    ap.print_help()


if __name__ == "__main__":
    main()
