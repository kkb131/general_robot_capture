import socket

import pytest


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def ephemeral_cfg(tmp_path):
    """테스트용 CaptureConfig — 임의 포트 + tmp 데이터 디렉토리."""
    from host.config import CaptureConfig
    return CaptureConfig(
        ws_host="127.0.0.1",
        ws_port=0,                                   # bridge 가 실제 포트 노출
        zmq_data="tcp://127.0.0.1:%d" % free_port(),
        zmq_ctrl="tcp://127.0.0.1:%d" % free_port(),
        data_dir=tmp_path / "episodes",
        sync_n=8, sync_interval_s=0.01, sync_timeout_s=0.5,
        resync_period_s=1.0,
        state_republish_s=0.1,
        flush_interval_s=1.0,
    )
