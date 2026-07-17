"""ENV-A 호스트 설정 — 포트/엔드포인트/경로 (스펙 A0/A1).

기본값이 스펙과 문서의 단일 원본이다. 테스트는 ephemeral 포트로 오버라이드.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional

import yaml


@dataclass(frozen=True)
class CaptureConfig:
    # 네트워크 (스펙 A0: adb reverse tcp:8765 / HTTPS 8443)
    ws_host: str = "0.0.0.0"
    ws_port: int = 8765
    https_port: int = 8443
    # ZMQ 내부 배선
    zmq_data: str = "tcp://127.0.0.1:5556"      # bridge PUB → recorder SUB
    zmq_ctrl: str = "tcp://127.0.0.1:5557"      # session_manager REQ → recorder REP
    # 저장
    data_dir: Path = field(default_factory=lambda: Path(
        os.environ.get("CAPTURE_DATA_DIR", "data/episodes")))
    # 클럭 동기 (A4)
    sync_n: int = 20
    sync_interval_s: float = 0.05
    sync_timeout_s: float = 2.0
    resync_period_s: float = 60.0
    # hello/camera_probe/cam_config 캐시 재발행 주기 (state 토픽 —
    # recorder 가 나중에 (재)시작해도 1회성 정보를 복구)
    state_republish_s: float = 10.0
    # recorder
    flush_interval_s: float = 10.0
    stats_window_s: float = 2.0                  # status 의 Hz 계산 윈도

    def with_overrides(self, **kw) -> "CaptureConfig":
        if "data_dir" in kw and kw["data_dir"] is not None:
            kw["data_dir"] = Path(kw["data_dir"])
        kw = {k: v for k, v in kw.items() if v is not None}
        return replace(self, **kw)


def load_config(path: Optional[str] = None) -> CaptureConfig:
    """기본값 + (선택) yaml 파일 병합."""
    cfg = CaptureConfig()
    if path:
        doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        cfg = cfg.with_overrides(**doc)
    return cfg
