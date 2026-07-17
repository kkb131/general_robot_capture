"""Episode — 에피소드 디렉토리 reader + 파생 계산 API (마스터 §2.4).

파생 계산(resample/relative_chunk)은 원본을 절대 수정하지 않는다(P1).
`save_derived`/`write_derived` 는 `derived/` 아래에만 쓰고 생성 파라미터를
함께 기록한다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from .constants import HAND_STREAMS, STREAM_PATHS
from .relative import relative_chunk_from_arrays
from .resample import resample_hand_df, resample_pose_df
from .validate import QCConfig, QCReport, validate as _validate


@dataclass
class Episode:
    path: Path
    metadata: dict
    clock_sync: Optional[dict]
    events: "list[dict]"
    _streams: "dict[str, pd.DataFrame]" = field(default_factory=dict, repr=False)

    # ── 로딩 ────────────────────────────────────────────────────────────
    @classmethod
    def load(cls, path) -> "Episode":
        path = Path(path)
        if not path.is_dir():
            raise FileNotFoundError("episode dir not found: %s" % path)

        def _json(name):
            p = path / name
            if not p.exists():
                return None
            return json.loads(p.read_text(encoding="utf-8"))

        events = []
        ev_path = path / "events.jsonl"
        if ev_path.exists():
            for line in ev_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    events.append(json.loads(line))

        return cls(path=path, metadata=_json("metadata.json") or {},
                   clock_sync=_json("clock_sync.json"), events=events)

    def has_stream(self, name: str) -> bool:
        return (self.path / STREAM_PATHS[name]).exists()

    def stream(self, name: str) -> pd.DataFrame:
        """parquet 스트림 로드 (캐시)."""
        if name not in self._streams:
            rel = STREAM_PATHS.get(name)
            if rel is None:
                raise KeyError("unknown stream: %s (known: %s)"
                               % (name, sorted(STREAM_PATHS)))
            p = self.path / rel
            if not p.exists():
                raise FileNotFoundError("stream file missing: %s" % p)
            self._streams[name] = pd.read_parquet(p)
        return self._streams[name]

    def pose_array(self, stream: str, joint_id: Optional[int] = None,
                   valid_only: bool = True) -> "tuple[np.ndarray, np.ndarray]":
        """(t_ns (N,), pose7 (N,7)) 반환. hand 는 joint_id 지정."""
        df = self.stream(stream)
        if stream in HAND_STREAMS:
            if joint_id is None:
                raise ValueError("hand stream requires joint_id")
            df = df[df["joint_id"] == joint_id]
        if valid_only:
            df = df[df["valid"].astype(bool)]
        df = df.sort_values("t_ns", kind="stable")
        t = df["t_ns"].to_numpy(dtype=np.int64)
        pose = df[["px", "py", "pz", "qx", "qy", "qz", "qw"]].to_numpy(
            dtype=np.float64)
        return t, pose

    # ── QC ──────────────────────────────────────────────────────────────
    def validate(self, config: Optional[QCConfig] = None) -> QCReport:
        return _validate(self, config)

    # ── 파생 (P1: derived/ 전용) ───────────────────────────────────────
    def resample(self, stream: str, hz: float, *,
                 t_start: Optional[int] = None, t_end: Optional[int] = None,
                 gap_factor: float = 3.0,
                 save_derived: bool = False) -> pd.DataFrame:
        df = self.stream(stream)
        if stream in HAND_STREAMS:
            out = resample_hand_df(df, hz, t_start=t_start, t_end=t_end,
                                   gap_factor=gap_factor)
        else:
            out = resample_pose_df(df, hz, t_start=t_start, t_end=t_end,
                                   gap_factor=gap_factor)
        if save_derived:
            self.write_derived(
                "%s_resampled_%ghz" % (stream, hz), out,
                params={"op": "resample", "stream": stream, "hz": hz,
                        "t_start": t_start, "t_end": t_end,
                        "gap_factor": gap_factor})
        return out

    def relative_chunk(self, stream: str, t: int, horizon: int, *,
                       hz: Optional[float] = None,
                       joint_id: Optional[int] = None,
                       as_matrix: bool = False) -> np.ndarray:
        """P2 상대 표현: T_t^{-1}·T_{t+i·dt}, i=0..horizon-1 (index 0 = 항등).

        dt 는 hz 지정 시 1/hz, 미지정 시 스트림 median dt.
        """
        t_key, pose_key = self.pose_array(stream, joint_id=joint_id)
        if len(t_key) < 2:
            raise ValueError("stream too short for relative_chunk")
        if hz is not None:
            dt_ns = int(round(1e9 / hz))
        else:
            dt_ns = int(np.median(np.diff(t_key)))
        return relative_chunk_from_arrays(t_key, pose_key, int(t), horizon,
                                          dt_ns, as_matrix=as_matrix)

    def write_derived(self, name: str, df: pd.DataFrame, params: dict) -> Path:
        ddir = self.path / "derived"
        ddir.mkdir(exist_ok=True)
        out = ddir / (name + ".parquet")
        df.to_parquet(out)
        (ddir / (name + ".params.json")).write_text(
            json.dumps(params, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8")
        return out
