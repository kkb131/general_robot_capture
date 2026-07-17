"""Canonical Episode Schema v1 — 상수 정의 (마스터 스펙 §2가 원본).

스키마 변경은 마스터 문서 개정 절차를 따른다(§7). 여기의 값은 문서를 코드로
옮긴 것일 뿐이며, 마스터 문서와 불일치하면 문서가 우선한다.
"""

from __future__ import annotations

import pyarrow as pa

SCHEMA_VERSION = "1.0"

# WebXR XRHand 25조인트 규약 순서 (마스터 §2.2 — hand_*.parquet joint_id 순서).
# teleop_dev/sender/xr_common 의 JOINT_NAMES 와 1:1 일치.
JOINT_NAMES = (
    "wrist",
    "thumb-metacarpal", "thumb-phalanx-proximal", "thumb-phalanx-distal", "thumb-tip",
    "index-finger-metacarpal", "index-finger-phalanx-proximal",
    "index-finger-phalanx-intermediate", "index-finger-phalanx-distal", "index-finger-tip",
    "middle-finger-metacarpal", "middle-finger-phalanx-proximal",
    "middle-finger-phalanx-intermediate", "middle-finger-phalanx-distal", "middle-finger-tip",
    "ring-finger-metacarpal", "ring-finger-phalanx-proximal",
    "ring-finger-phalanx-intermediate", "ring-finger-phalanx-distal", "ring-finger-tip",
    "pinky-finger-metacarpal", "pinky-finger-phalanx-proximal",
    "pinky-finger-phalanx-intermediate", "pinky-finger-phalanx-distal", "pinky-finger-tip",
)
NUM_HAND_JOINTS = len(JOINT_NAMES)  # 25

POSE_STREAMS = ("head", "wrist_left", "wrist_right")
HAND_STREAMS = ("hand_left", "hand_right")
ALL_POSE_FILES = POSE_STREAMS + HAND_STREAMS

# ── arrow 스키마 (dtype 고정 — validator 는 parquet 스키마를 직접 검사) ──────
_POSE_FIELDS = [
    pa.field("t_ns", pa.int64()),
    pa.field("px", pa.float64()),
    pa.field("py", pa.float64()),
    pa.field("pz", pa.float64()),
    pa.field("qx", pa.float64()),
    pa.field("qy", pa.float64()),
    pa.field("qz", pa.float64()),
    pa.field("qw", pa.float64()),
    pa.field("valid", pa.bool_()),
    pa.field("confidence", pa.float32()),
]

POSE_ARROW_SCHEMA = pa.schema(_POSE_FIELDS)
# hand: pose 컬럼 + joint_id. radius 는 선택 컬럼(A2 "r는 참고 저장") — 필수 아님.
HAND_ARROW_SCHEMA = pa.schema(_POSE_FIELDS + [pa.field("joint_id", pa.int8())])
HAND_RADIUS_FIELD = pa.field("radius", pa.float32())

GRASP_ARROW_SCHEMA = pa.schema([
    pa.field("t_ns", pa.int64()),
    pa.field("pinch_left", pa.float32()),
    pa.field("pinch_right", pa.float32()),
])
# 허용 확장 컬럼(원시 wrist–index-tip 거리, m)
GRASP_RAW_FIELDS = (pa.field("pinch_raw_left", pa.float32()),
                    pa.field("pinch_raw_right", pa.float32()))

VIDEO_TS_ARROW_SCHEMA = pa.schema([
    pa.field("frame_idx", pa.int32()),
    pa.field("t_ns", pa.int64()),
])

APRILTAG_ARROW_SCHEMA = pa.schema([
    pa.field("t_ns", pa.int64()),
    pa.field("tag_id", pa.int16()),
    pa.field("px", pa.float64()),
    pa.field("py", pa.float64()),
    pa.field("pz", pa.float64()),
    pa.field("qx", pa.float64()),
    pa.field("qy", pa.float64()),
    pa.field("qz", pa.float64()),
    pa.field("qw", pa.float64()),
    pa.field("reproj_err_px", pa.float32()),
])

# ── 에피소드 디렉토리 레이아웃 (마스터 §2.1) ────────────────────────────────
REQUIRED_FILES = (
    "metadata.json",
    "clock_sync.json",
    "poses/head.parquet",
    "poses/wrist_left.parquet",
    "poses/wrist_right.parquet",
    "poses/hand_left.parquet",
    "poses/hand_right.parquet",
    "events.jsonl",
    "grasp.parquet",
)
OPTIONAL_FILES = (
    "video/ego_main.mp4",
    "video/ego_main_ts.parquet",
    "registration/apriltag_obs.parquet",
)

STREAM_PATHS = {
    "head": "poses/head.parquet",
    "wrist_left": "poses/wrist_left.parquet",
    "wrist_right": "poses/wrist_right.parquet",
    "hand_left": "poses/hand_left.parquet",
    "hand_right": "poses/hand_right.parquet",
    "grasp": "grasp.parquet",
    "ego_main_ts": "video/ego_main_ts.parquet",
    "apriltag_obs": "registration/apriltag_obs.parquet",
}

TASK_LABELS = ("pick_and_place", "key_insertion", "valve", "freeform")

# 마스터 §2.3 — start_hint 는 "있을 경우"이므로 선택.
METADATA_REQUIRED_FIELDS = (
    "schema_version", "episode_id", "task_label", "device",
    "capture_env", "operator_id", "notes",
)

# clock_sync.json 부호 규약 (clarification — libs/canonical_schema/README.md 참조)
CLOCK_SYNC_SIGN_CONVENTION = "t_host_ns = t_xr_ns - offset_ns"

# P5 이벤트 표준 이름 (자유 확장 허용, tracking_reset 은 QC 실격 사유 — R4)
EVENT_NAMES = (
    "tracking_lost", "tracking_reset", "user_mark",
    "clock_sync", "client_hello", "episode_start", "episode_stop",
)
