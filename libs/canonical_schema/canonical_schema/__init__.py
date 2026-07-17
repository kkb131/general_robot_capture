"""Canonical Episode Schema v1 — 공유 reader/writer/validator.

마스터 스펙 `00 stage0 master spec.md` §2 가 이 스키마의 원본이다.
순수 파이썬 (numpy, pandas, pyarrow만) — ENV-A/ENV-B 양쪽 Docker 에서 설치.
"""

from .constants import (
    APRILTAG_ARROW_SCHEMA,
    CLOCK_SYNC_SIGN_CONVENTION,
    GRASP_ARROW_SCHEMA,
    HAND_ARROW_SCHEMA,
    HAND_STREAMS,
    JOINT_NAMES,
    NUM_HAND_JOINTS,
    POSE_ARROW_SCHEMA,
    POSE_STREAMS,
    REQUIRED_FILES,
    SCHEMA_VERSION,
    STREAM_PATHS,
    TASK_LABELS,
    VIDEO_TS_ARROW_SCHEMA,
)
from .episode import Episode
from .relative import relative_chunk_from_arrays
from .resample import resample_hand_df, resample_pose_df
from .validate import QCConfig, QCReport, StreamQC, validate
from .writer import EpisodeWriter
from . import synthetic, transforms

__version__ = "0.1.0"

__all__ = [
    "Episode", "EpisodeWriter", "QCConfig", "QCReport", "StreamQC",
    "validate", "synthetic", "transforms",
    "relative_chunk_from_arrays", "resample_pose_df", "resample_hand_df",
    "SCHEMA_VERSION", "JOINT_NAMES", "NUM_HAND_JOINTS",
    "POSE_STREAMS", "HAND_STREAMS", "STREAM_PATHS", "REQUIRED_FILES",
    "TASK_LABELS", "CLOCK_SYNC_SIGN_CONVENTION",
    "POSE_ARROW_SCHEMA", "HAND_ARROW_SCHEMA", "GRASP_ARROW_SCHEMA",
    "VIDEO_TS_ARROW_SCHEMA", "APRILTAG_ARROW_SCHEMA",
]
