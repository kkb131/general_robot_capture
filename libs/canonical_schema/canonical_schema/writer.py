"""EpisodeWriter — 캡처 스트림을 Canonical Episode Schema v1 로 기록.

크래시 안전 설계(스펙 T-A3):
- 기록 중에는 `<root>/<episode_id>.partial/` 아래에 쓴다.
- `maybe_flush()`/`flush_partial()` 이 메모리 버퍼를 part parquet
  (`poses/head.part-0000.parquet` 등, tmp→rename)로 주기 배출한다.
- `finalize()` 가 part 들을 단일 canonical 파일로 병합하고 metadata/clock_sync
  를 쓴 뒤 디렉토리를 원자적으로 최종 이름으로 rename 한다.
- 프로세스가 죽어 `.partial` 이 남으면 `EpisodeWriter.recover()` 가
  `<root>/_quarantine/` 로 회수한다(metadata.recovered=true).

이벤트(events.jsonl)는 P5 요구상 유실이 가장 아까운 데이터라 버퍼링 없이
즉시 append 한다.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from .constants import (
    CLOCK_SYNC_SIGN_CONVENTION,
    GRASP_ARROW_SCHEMA,
    GRASP_RAW_FIELDS,
    HAND_ARROW_SCHEMA,
    HAND_RADIUS_FIELD,
    HAND_STREAMS,
    NUM_HAND_JOINTS,
    POSE_ARROW_SCHEMA,
    POSE_STREAMS,
    SCHEMA_VERSION,
    STREAM_PATHS,
)

_PARTIAL_SUFFIX = ".partial"
_QUARANTINE_DIR = "_quarantine"


def _write_parquet_atomic(table: pa.Table, path: Path) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    pq.write_table(table, tmp)
    os.replace(tmp, path)


class _StreamBuffer:
    """컬럼별 파이썬 list 누적 → flush 시 arrow table 로 변환."""

    def __init__(self, schema: pa.Schema):
        self.schema = schema
        self.cols: "dict[str, list]" = {name: [] for name in schema.names}
        self.n_flushed_parts = 0

    def __len__(self) -> int:
        return len(self.cols[self.schema.names[0]])

    def to_table(self) -> pa.Table:
        arrays = []
        for field in self.schema:
            arrays.append(pa.array(self.cols[field.name], type=field.type))
        return pa.Table.from_arrays(arrays, schema=self.schema)

    def clear(self) -> None:
        for v in self.cols.values():
            v.clear()


class EpisodeWriter:
    def __init__(self, root, *, episode_id: Optional[str] = None,
                 metadata: Optional[dict] = None,
                 flush_interval_s: float = 10.0):
        self.root = Path(root)
        self.episode_id = episode_id or self.make_episode_id()
        self.metadata = dict(metadata or {})
        self.flush_interval_s = flush_interval_s
        self._last_flush = time.monotonic()
        self._finalized = False
        self._clock_sync_estimates: "list[dict]" = []

        self.path = self.root / (self.episode_id + _PARTIAL_SUFFIX)
        (self.path / "poses").mkdir(parents=True, exist_ok=True)
        (self.path / "video").mkdir(exist_ok=True)
        (self.path / "registration").mkdir(exist_ok=True)
        (self.path / "derived").mkdir(exist_ok=True)

        hand_schema = HAND_ARROW_SCHEMA.append(HAND_RADIUS_FIELD)
        grasp_schema = GRASP_ARROW_SCHEMA
        for f in GRASP_RAW_FIELDS:
            grasp_schema = grasp_schema.append(f)
        self._buffers: "dict[str, _StreamBuffer]" = {}
        for s in POSE_STREAMS:
            self._buffers[s] = _StreamBuffer(POSE_ARROW_SCHEMA)
        for s in HAND_STREAMS:
            self._buffers[s] = _StreamBuffer(hand_schema)
        self._buffers["grasp"] = _StreamBuffer(grasp_schema)

        self._events_file = open(self.path / "events.jsonl", "a", encoding="utf-8")

    # ── id ──────────────────────────────────────────────────────────────
    @staticmethod
    def make_episode_id(now: Optional[datetime] = None) -> str:
        now = now or datetime.now()
        return "episode_{}_{}".format(now.strftime("%Y%m%d_%H%M%S"),
                                      uuid.uuid4().hex[:6])

    # ── append ──────────────────────────────────────────────────────────
    def append_pose(self, stream: str, t_ns: int, p, q, valid: bool,
                    confidence: float = float("nan")) -> None:
        buf = self._buffers[stream]
        if p is None or q is None or not valid:
            px = py = pz = qx = qy = qz = qw = float("nan")
            if p is not None and q is not None:
                px, py, pz = float(p[0]), float(p[1]), float(p[2])
                qx, qy, qz, qw = (float(q[0]), float(q[1]),
                                  float(q[2]), float(q[3]))
        else:
            px, py, pz = float(p[0]), float(p[1]), float(p[2])
            qx, qy, qz, qw = float(q[0]), float(q[1]), float(q[2]), float(q[3])
        c = buf.cols
        c["t_ns"].append(int(t_ns))
        c["px"].append(px); c["py"].append(py); c["pz"].append(pz)
        c["qx"].append(qx); c["qy"].append(qy); c["qz"].append(qz); c["qw"].append(qw)
        c["valid"].append(bool(valid))
        c["confidence"].append(float(confidence) if confidence is not None
                               else float("nan"))

    def append_hand(self, stream: str, t_ns: int, joints7, valid25,
                    radius25=None, confidence25=None) -> None:
        """25조인트 한 프레임 추가. joints7: (25,7) — invalid 조인트는 NaN 허용."""
        buf = self._buffers[stream]
        joints7 = np.asarray(joints7, dtype=np.float64)
        if joints7.shape != (NUM_HAND_JOINTS, 7):
            raise ValueError("joints7 must be (25,7), got %s" % (joints7.shape,))
        c = buf.cols
        for j in range(NUM_HAND_JOINTS):
            c["t_ns"].append(int(t_ns))
            row = joints7[j]
            c["px"].append(row[0]); c["py"].append(row[1]); c["pz"].append(row[2])
            c["qx"].append(row[3]); c["qy"].append(row[4])
            c["qz"].append(row[5]); c["qw"].append(row[6])
            c["valid"].append(bool(valid25[j]))
            conf = float("nan")
            if confidence25 is not None:
                conf = float(confidence25[j])
            c["confidence"].append(conf)
            c["joint_id"].append(j)
            c["radius"].append(float(radius25[j]) if radius25 is not None
                               else float("nan"))

    def append_grasp(self, t_ns: int, left: float, right: float,
                     raw_left: Optional[float] = None,
                     raw_right: Optional[float] = None) -> None:
        c = self._buffers["grasp"].cols
        c["t_ns"].append(int(t_ns))
        c["pinch_left"].append(float(left) if left is not None else float("nan"))
        c["pinch_right"].append(float(right) if right is not None else float("nan"))
        c["pinch_raw_left"].append(float(raw_left) if raw_left is not None
                                   else float("nan"))
        c["pinch_raw_right"].append(float(raw_right) if raw_right is not None
                                    else float("nan"))

    def append_event(self, name: str, t_ns: int, clock: str = "host",
                     t_host_ns: Optional[int] = None, detail="",
                     source: str = "recorder") -> None:
        rec = {"t_ns": int(t_ns), "clock": clock,
               "t_host_ns": int(t_host_ns) if t_host_ns is not None else None,
               "name": name, "detail": detail, "source": source}
        self._events_file.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self._events_file.flush()

    def add_clock_sync_estimate(self, est: dict) -> None:
        self._clock_sync_estimates.append(dict(est))

    # ── flush / finalize ────────────────────────────────────────────────
    def maybe_flush(self) -> bool:
        if time.monotonic() - self._last_flush >= self.flush_interval_s:
            self.flush_partial()
            return True
        return False

    def flush_partial(self) -> None:
        for stream, buf in self._buffers.items():
            if len(buf) == 0:
                continue
            rel = STREAM_PATHS[stream]
            part = self.path / rel.replace(
                ".parquet", ".part-%04d.parquet" % buf.n_flushed_parts)
            _write_parquet_atomic(buf.to_table(), part)
            buf.n_flushed_parts += 1
            buf.clear()
        self._last_flush = time.monotonic()

    def _consolidate(self, out_dir: Path) -> None:
        """part 파일 + 잔여 버퍼 → 단일 canonical parquet (정렬 포함)."""
        for stream, buf in self._buffers.items():
            rel = STREAM_PATHS[stream]
            parts = sorted(self.path.glob(
                rel.replace(".parquet", ".part-*.parquet")))
            tables = [pq.read_table(p) for p in parts]
            if len(buf):
                tables.append(buf.to_table())
                buf.clear()
            if tables:
                table = pa.concat_tables(tables)
            else:
                table = buf.to_table()  # 빈 테이블(스키마 유지)
            # canonical 행 순서: (t_ns[, joint_id]) 안정 정렬
            sort_keys = [("t_ns", "ascending")]
            if "joint_id" in table.schema.names:
                sort_keys.append(("joint_id", "ascending"))
            if table.num_rows:
                table = table.sort_by(sort_keys)
            _write_parquet_atomic(table, out_dir / rel)
            for p in parts:
                p.unlink()

    def _write_clock_sync(self, out_dir: Path) -> None:
        adopted = None
        if self._clock_sync_estimates:
            # 가장 최근 추정 채택 (세션 중 재동기 시 최신이 최선)
            adopted = self._clock_sync_estimates[-1]
        doc = {
            "method": "ws_pingpong_A4",
            "sign_convention": CLOCK_SYNC_SIGN_CONVENTION,
            "estimates": self._clock_sync_estimates,
            "adopted": adopted,
        }
        (out_dir / "clock_sync.json").write_text(
            json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")

    def _write_metadata(self, out_dir: Path, status: str) -> None:
        meta = {
            "schema_version": SCHEMA_VERSION,
            "episode_id": self.episode_id,
            "task_label": "freeform",
            "device": {},
            "capture_env": "",
            "operator_id": "",
            "notes": "",
        }
        meta.update(self.metadata)
        meta["schema_version"] = SCHEMA_VERSION
        meta["episode_id"] = self.episode_id
        meta["status"] = status
        (out_dir / "metadata.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

    def finalize(self, status: str = "completed") -> Path:
        if self._finalized:
            raise RuntimeError("episode already finalized")
        self._consolidate(self.path)
        self._write_clock_sync(self.path)
        self._write_metadata(self.path, status)
        self._events_file.close()
        final = self.root / self.episode_id
        os.replace(self.path, final)
        self.path = final
        self._finalized = True
        return final

    def abort(self) -> Path:
        """진행분을 _quarantine 으로 회수 (QC 대상 아님)."""
        if self._finalized:
            raise RuntimeError("episode already finalized")
        self._consolidate(self.path)
        self._write_clock_sync(self.path)
        self.metadata["recovered"] = False
        self.metadata["aborted"] = True
        self._write_metadata(self.path, "aborted")
        self._events_file.close()
        qdir = self.root / _QUARANTINE_DIR
        qdir.mkdir(exist_ok=True)
        final = qdir / self.episode_id
        os.replace(self.path, final)
        self.path = final
        self._finalized = True
        return final

    # ── 크래시 복구 ─────────────────────────────────────────────────────
    @classmethod
    def recover(cls, partial_dir) -> Optional[Path]:
        """잔존 `.partial` 디렉토리를 _quarantine 으로 회수.

        part parquet 들을 스트림별 단일 파일로 병합해 살릴 수 있는 만큼
        살린다. 반환: 회수된 디렉토리 경로 (없으면 None).
        """
        partial_dir = Path(partial_dir)
        if not partial_dir.name.endswith(_PARTIAL_SUFFIX):
            return None
        episode_id = partial_dir.name[: -len(_PARTIAL_SUFFIX)]
        root = partial_dir.parent
        qdir = root / _QUARANTINE_DIR
        qdir.mkdir(exist_ok=True)
        dest = qdir / episode_id
        if dest.exists():
            dest = qdir / (episode_id + "_" + uuid.uuid4().hex[:4])

        for stream, rel in STREAM_PATHS.items():
            full = partial_dir / rel
            parts = sorted(partial_dir.glob(
                rel.replace(".parquet", ".part-*.parquet")))
            if not parts:
                continue
            table = pa.concat_tables([pq.read_table(p) for p in parts])
            sort_keys = [("t_ns", "ascending")]
            if "joint_id" in table.schema.names:
                sort_keys.append(("joint_id", "ascending"))
            if table.num_rows:
                table = table.sort_by(sort_keys)
            _write_parquet_atomic(table, full)
            for p in parts:
                p.unlink()

        meta_path = partial_dir / "metadata.json"
        meta = {}
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                meta = {}
        meta.setdefault("schema_version", SCHEMA_VERSION)
        meta.setdefault("episode_id", episode_id)
        meta["recovered"] = True
        meta["status"] = "recovered"
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False),
                             encoding="utf-8")
        shutil.move(str(partial_dir), str(dest))
        return dest

    @classmethod
    def recover_all(cls, root) -> "list[Path]":
        """root 아래 모든 잔존 .partial 을 회수."""
        root = Path(root)
        out = []
        if not root.exists():
            return out
        for d in sorted(root.glob("*" + _PARTIAL_SUFFIX)):
            got = cls.recover(d)
            if got is not None:
                out.append(got)
        return out
