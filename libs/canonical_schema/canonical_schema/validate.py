"""에피소드 검증 + QC 리포트 (마스터 §2.4 QCReport).

에러(→ passed=False)와 경고를 구분한다. 에러 규칙:
- 필수 파일/metadata 필드 누락, schema_version 불일치
- parquet 필수 컬럼 누락 또는 dtype 불일치 (미지 확장 컬럼은 허용)
- 필수 pose 스트림(head/wrist_*)이 비어 있음
- t_ns 비단조 (hand 는 joint_id 별)
- valid 행의 쿼터니언 비정규화 (tol 1e-3)
- hand joint_id 범위 밖 (0..24)
- confidence 컬럼 부재 (P4 실격 — 단 전량 NaN 은 A2 각주에 따라 허용, note 기록)
- tracking_reset 이벤트 존재 (R4 실격, config 로 완화 가능)
- clock_sync.json 에 채택된 오프셋 없음 (config 로 완화 가능)
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from .constants import (
    GRASP_ARROW_SCHEMA,
    HAND_ARROW_SCHEMA,
    HAND_STREAMS,
    METADATA_REQUIRED_FIELDS,
    NUM_HAND_JOINTS,
    POSE_ARROW_SCHEMA,
    POSE_STREAMS,
    REQUIRED_FILES,
    SCHEMA_VERSION,
    STREAM_PATHS,
    TASK_LABELS,
    VIDEO_TS_ARROW_SCHEMA,
)
from .transforms import quat_angle_deg


@dataclass
class QCConfig:
    expected_hz: Optional[float] = None      # None → metadata 힌트 → median dt 추정
    gap_factor: float = 3.0                  # median dt 의 배수 초과 → loss 구간
    quat_norm_tol: float = 1e-3
    drop_rate_warn: float = 0.10
    valid_ratio_warn: float = 0.50
    jitter_dt_p95_warn_ms: float = 40.0
    allow_tracking_reset: bool = False
    # 스트림 시작 후 이 시간 안의 tracking_reset 은 실격(R4) 대신 경고 —
    # 세션 초기화 시 런타임이 reference space 를 정착시키며 reset 을
    # 발사하는 패턴(Quest 3 실측: 시작 +93ms). R4 의 의도는 "시연 중"
    # 불연속이며, 초기 리셋 이전 프레임은 소비자가 스킵하면 된다
    # (clarification #12). 0 으로 두면 종전대로 전부 실격.
    tracking_reset_grace_s: float = 2.0
    require_clock_sync: bool = True


@dataclass
class StreamQC:
    name: str
    n_samples: int = 0
    duration_s: float = 0.0
    mean_hz: float = 0.0
    median_dt_ms: float = 0.0
    drop_rate: float = 0.0
    max_gap_ms: float = 0.0
    jitter: dict = field(default_factory=dict)
    tracking_loss_segments: "list[tuple[int, int]]" = field(default_factory=list)
    valid_ratio: float = 0.0
    confidence: dict = field(default_factory=dict)
    errors: "list[str]" = field(default_factory=list)
    warnings: "list[str]" = field(default_factory=list)
    notes: "list[str]" = field(default_factory=list)

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["tracking_loss_segments"] = [list(s) for s in self.tracking_loss_segments]
        return d


@dataclass
class QCReport:
    episode_id: str
    schema_version: str
    passed: bool = False
    errors: "list[str]" = field(default_factory=list)
    warnings: "list[str]" = field(default_factory=list)
    notes: "list[str]" = field(default_factory=list)
    streams: "dict[str, StreamQC]" = field(default_factory=dict)

    def all_errors(self) -> "list[str]":
        out = list(self.errors)
        for s in self.streams.values():
            out.extend("%s: %s" % (s.name, e) for e in s.errors)
        return out

    def to_dict(self) -> dict:
        return {
            "episode_id": self.episode_id,
            "schema_version": self.schema_version,
            "passed": self.passed,
            "errors": self.errors,
            "warnings": self.warnings,
            "notes": self.notes,
            "streams": {k: v.to_dict() for k, v in self.streams.items()},
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False,
                          default=str)


def _percentile(a: np.ndarray, p: float) -> float:
    return float(np.percentile(a, p)) if len(a) else float("nan")


def _check_arrow_schema(path, required, qc: StreamQC) -> None:
    actual = pq.read_schema(path)
    names = set(actual.names)
    for f in required:
        if f.name not in names:
            qc.errors.append("missing column '%s'" % f.name)
            continue
        got = actual.field(f.name).type
        if got != f.type:
            qc.errors.append("column '%s' dtype %s != required %s"
                             % (f.name, got, f.type))


def _loss_segments(t: np.ndarray, valid: np.ndarray,
                   gap_thresh_ns: float) -> "list[tuple[int, int]]":
    """valid=False 연속 구간 + 큰 시간 gap → (t0_ns, t1_ns) 목록."""
    segs = []
    # invalid 런
    if len(t):
        inval = ~valid
        i = 0
        while i < len(t):
            if inval[i]:
                j = i
                while j + 1 < len(t) and inval[j + 1]:
                    j += 1
                segs.append((int(t[i]), int(t[j])))
                i = j + 1
            else:
                i += 1
    # gap 런
    if len(t) > 1:
        dt = np.diff(t)
        for k in np.nonzero(dt > gap_thresh_ns)[0]:
            segs.append((int(t[k]), int(t[k + 1])))
    segs.sort()
    # 겹침 병합
    merged: "list[tuple[int, int]]" = []
    for s in segs:
        if merged and s[0] <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], s[1]))
        else:
            merged.append(s)
    return merged


def _stream_stats(name: str, df: pd.DataFrame, cfg: QCConfig,
                  hz_hint: Optional[float]) -> StreamQC:
    """시간축 통계 (hand 는 wrist 조인트 기준으로 호출측에서 서브셋 전달)."""
    qc = StreamQC(name=name, n_samples=int(len(df)))
    if len(df) == 0:
        return qc

    t = df["t_ns"].to_numpy(dtype=np.int64)
    valid = df["valid"].to_numpy(dtype=bool)
    qc.valid_ratio = float(valid.mean())

    if len(t) > 1:
        dt = np.diff(t).astype(np.float64)
        if (dt < 0).any():
            qc.errors.append("t_ns not monotonic (%d negative steps)"
                             % int((dt < 0).sum()))
            return qc
        dur_s = float((t[-1] - t[0]) / 1e9)
        qc.duration_s = dur_s
        qc.mean_hz = (len(t) - 1) / dur_s if dur_s > 0 else 0.0
        median_dt = float(np.median(dt))
        qc.median_dt_ms = median_dt / 1e6
        qc.max_gap_ms = float(dt.max() / 1e6)

        hz_expected = cfg.expected_hz or hz_hint or (1e9 / median_dt
                                                     if median_dt > 0 else 0.0)
        if hz_expected > 0 and dur_s > 0:
            expected_n = dur_s * hz_expected + 1
            qc.drop_rate = max(0.0, 1.0 - len(t) / expected_n)

        vrows = df[valid]
        pos = vrows[["px", "py", "pz"]].to_numpy(dtype=np.float64)
        quat = vrows[["qx", "qy", "qz", "qw"]].to_numpy(dtype=np.float64)
        pos_step_mm = (np.linalg.norm(np.diff(pos, axis=0), axis=1) * 1e3
                       if len(pos) > 1 else np.array([]))
        rot_step_deg = (quat_angle_deg(quat[:-1], quat[1:])
                        if len(quat) > 1 else np.array([]))
        qc.jitter = {
            "dt_ms": {"p50": _percentile(dt, 50) / 1e6,
                      "p95": _percentile(dt, 95) / 1e6,
                      "max": float(dt.max() / 1e6)},
            "pos_step_mm": {"p50": _percentile(pos_step_mm, 50),
                            "p95": _percentile(pos_step_mm, 95),
                            "max": float(pos_step_mm.max()) if len(pos_step_mm) else float("nan")},
            "rot_step_deg": {"p50": _percentile(rot_step_deg, 50),
                             "p95": _percentile(rot_step_deg, 95),
                             "max": float(rot_step_deg.max()) if len(rot_step_deg) else float("nan")},
        }
        gap_thresh = cfg.gap_factor * median_dt
        qc.tracking_loss_segments = _loss_segments(t, valid, gap_thresh)

        if qc.drop_rate > cfg.drop_rate_warn:
            qc.warnings.append("drop_rate %.1f%% > %.1f%%"
                               % (qc.drop_rate * 100, cfg.drop_rate_warn * 100))
        if qc.valid_ratio < cfg.valid_ratio_warn:
            qc.warnings.append("valid_ratio %.2f < %.2f"
                               % (qc.valid_ratio, cfg.valid_ratio_warn))
        if qc.jitter["dt_ms"]["p95"] > cfg.jitter_dt_p95_warn_ms:
            qc.warnings.append("dt p95 %.1fms > %.1fms"
                               % (qc.jitter["dt_ms"]["p95"],
                                  cfg.jitter_dt_p95_warn_ms))

    # 쿼터니언 정규성 (valid 행만)
    vrows = df[valid]
    if len(vrows):
        qn = np.linalg.norm(
            vrows[["qx", "qy", "qz", "qw"]].to_numpy(dtype=np.float64), axis=1)
        bad = np.abs(qn - 1.0) > cfg.quat_norm_tol
        if bad.any():
            qc.errors.append("%d valid rows with non-unit quaternion"
                             % int(bad.sum()))

    # confidence 통계
    conf = df["confidence"].to_numpy(dtype=np.float64)
    nan_ratio = float(np.isnan(conf).mean()) if len(conf) else 1.0
    qc.confidence = {
        "nan_ratio": nan_ratio,
        "min": float(np.nanmin(conf)) if nan_ratio < 1.0 else None,
        "max": float(np.nanmax(conf)) if nan_ratio < 1.0 else None,
        "mean": float(np.nanmean(conf)) if nan_ratio < 1.0 else None,
    }
    if nan_ratio == 1.0:
        qc.notes.append("confidence all-NaN (A2: WebXR 미제공 — valid 만 사용)")
    return qc


def validate(episode, config: Optional[QCConfig] = None) -> QCReport:
    """Episode(duck-typed: path/metadata/clock_sync/events/stream()) → QCReport."""
    cfg = config or QCConfig()
    meta = episode.metadata or {}
    report = QCReport(episode_id=str(meta.get("episode_id", episode.path.name)),
                      schema_version=str(meta.get("schema_version", "?")))

    # 1. 필수 파일
    for rel in REQUIRED_FILES:
        if not (episode.path / rel).exists():
            report.errors.append("missing required file: %s" % rel)

    # 2. metadata
    for k in METADATA_REQUIRED_FIELDS:
        if k not in meta:
            report.errors.append("metadata missing field: %s" % k)
    if meta.get("schema_version") != SCHEMA_VERSION:
        report.errors.append("schema_version %r != %r"
                             % (meta.get("schema_version"), SCHEMA_VERSION))
    if "task_label" in meta and meta["task_label"] not in TASK_LABELS:
        report.warnings.append("task_label %r not in %r"
                               % (meta["task_label"], TASK_LABELS))

    # 3. clock_sync
    cs = episode.clock_sync
    if cfg.require_clock_sync:
        if not cs or not cs.get("adopted"):
            report.errors.append("clock_sync.json has no adopted offset")

    # 4. 이벤트 (P5 / R4) — 초기 정착 리셋은 유예 (clarification #12)
    t0_pose = None
    head_path = episode.path / STREAM_PATHS["head"]
    if head_path.exists():
        try:
            df_head = episode.stream("head")
            if len(df_head):
                t0_pose = int(df_head["t_ns"].min())
        except Exception:
            t0_pose = None
    grace_ns = cfg.tracking_reset_grace_s * 1e9
    for ev in episode.events:
        if ev.get("name") == "tracking_reset" and not cfg.allow_tracking_reset:
            t_ev = ev.get("t_ns")
            if (t0_pose is not None and isinstance(t_ev, int)
                    and t_ev - t0_pose <= grace_ns):
                n_before = int((df_head["t_ns"] < t_ev).sum())
                report.warnings.append(
                    "tracking_reset at t_ns=%s — 시작 +%.0fms (유예 %.1fs 내, "
                    "초기 정착 리셋으로 판정. 이전 %d프레임은 다른 W 기준 — "
                    "소비 시 스킵할 것)"
                    % (t_ev, (t_ev - t0_pose) / 1e6,
                       cfg.tracking_reset_grace_s, n_before))
            else:
                report.errors.append(
                    "tracking_reset event at t_ns=%s (R4: 에피소드 실격)"
                    % t_ev)

    hz_hint = meta.get("expected_hz")

    # 5. pose 스트림
    for s in POSE_STREAMS:
        path = episode.path / STREAM_PATHS[s]
        if not path.exists():
            continue
        qc = StreamQC(name=s)
        _check_arrow_schema(path, POSE_ARROW_SCHEMA, qc)
        if not qc.errors:
            df = episode.stream(s)
            if len(df) == 0:
                qc.errors.append("required stream is empty")
            else:
                qc = _stream_stats(s, df, cfg, hz_hint)
        report.streams[s] = qc

    # 6. hand 스트림 (시간 통계는 wrist 조인트 기준)
    for s in HAND_STREAMS:
        path = episode.path / STREAM_PATHS[s]
        if not path.exists():
            continue
        qc = StreamQC(name=s)
        _check_arrow_schema(path, HAND_ARROW_SCHEMA, qc)
        if not qc.errors:
            df = episode.stream(s)
            if len(df) == 0:
                qc.warnings.append("hand stream empty (미추적 — 손 없음 허용)")
            else:
                jid = df["joint_id"].to_numpy()
                if jid.min() < 0 or jid.max() >= NUM_HAND_JOINTS:
                    qc.errors.append("joint_id out of range 0..%d"
                                     % (NUM_HAND_JOINTS - 1))
                else:
                    # per-joint 단조성
                    for j in range(NUM_HAND_JOINTS):
                        tj = df.loc[df["joint_id"] == j, "t_ns"].to_numpy()
                        if len(tj) > 1 and (np.diff(tj) < 0).any():
                            qc.errors.append(
                                "t_ns not monotonic for joint_id=%d" % j)
                            break
                    if not qc.errors:
                        wrist = df[df["joint_id"] == 0].reset_index(drop=True)
                        qc = _stream_stats(s, wrist, cfg, hz_hint)
                        qc.n_samples = int(len(df))
                        qc.valid_ratio = float(df["valid"].mean())
        report.streams[s] = qc

    # 7. grasp
    gpath = episode.path / STREAM_PATHS["grasp"]
    if gpath.exists():
        qc = StreamQC(name="grasp")
        _check_arrow_schema(gpath, GRASP_ARROW_SCHEMA, qc)
        if not qc.errors:
            df = episode.stream("grasp")
            qc.n_samples = int(len(df))
            if len(df) == 0:
                qc.errors.append("required stream is empty")
            else:
                t = df["t_ns"].to_numpy(dtype=np.int64)
                if len(t) > 1 and (np.diff(t) < 0).any():
                    qc.errors.append("t_ns not monotonic")
                else:
                    dt = np.diff(t).astype(np.float64)
                    if len(dt):
                        qc.duration_s = float((t[-1] - t[0]) / 1e9)
                        qc.mean_hz = ((len(t) - 1) / qc.duration_s
                                      if qc.duration_s > 0 else 0.0)
                        qc.median_dt_ms = float(np.median(dt)) / 1e6
        report.streams["grasp"] = qc

    # 8. video ts 정합 — video/*_ts.parquet 전체 (다중 스트림: ego_main =
    #    헤드셋 캠(XR 클럭), external = 외부 캠(host 클럭) 등. 클럭 도메인은
    #    sidecar <name>.meta.json 이 선언 — clarification 참조).
    #    mp4 프레임수 대조는 ENV-A qc.py 몫.
    video_dir = episode.path / "video"
    if video_dir.is_dir():
        for ts_path in sorted(video_dir.glob("*_ts.parquet")):
            stem = ts_path.name[: -len("_ts.parquet")]
            qc = StreamQC(name=stem + "_ts")
            _check_arrow_schema(ts_path, VIDEO_TS_ARROW_SCHEMA, qc)
            if not qc.errors:
                df = pd.read_parquet(ts_path)
                qc.n_samples = int(len(df))
                t = df["t_ns"].to_numpy(dtype=np.int64)
                if len(t) > 1 and (np.diff(t) < 0).any():
                    qc.errors.append("t_ns not monotonic")
            if not (video_dir / (stem + ".mp4")).exists():
                qc.warnings.append(
                    "%s_ts.parquet exists but %s.mp4 missing" % (stem, stem))
            meta_path = video_dir / (stem + ".meta.json")
            if meta_path.exists():
                try:
                    vmeta = json.loads(meta_path.read_text(encoding="utf-8"))
                    qc.notes.append("clock=%s source=%s"
                                    % (vmeta.get("clock", "?"),
                                       vmeta.get("source", "?")))
                except (json.JSONDecodeError, OSError):
                    qc.warnings.append("unreadable %s.meta.json" % stem)
            report.streams[qc.name] = qc

    report.passed = not report.all_errors()
    return report
