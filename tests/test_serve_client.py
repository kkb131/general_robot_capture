"""T-A1 완료 조건 중 개발환경에서 검증 가능한 부분: 정적 서빙 200.

기본은 **plain HTTP** — Galaxy XR Chrome 이 self-signed HTTPS 를 거부하는
실증 이슈(xr_teleop/docs/xr_teleoperate_setup_issues.md §1.10-1.11) 때문.
http://localhost 는 secure context 예외라 WebXR/getUserMedia 동작.
--ssl(opt-in) 경로도 함께 검증한다.
"""

import shutil
import ssl
import threading
import time
import urllib.request

import pytest

from tests.conftest import free_port
from tools.serve_client import CLIENT_DIR, ensure_self_signed_cert, serve


def _wait_get(url, ctx=None, timeout_s=5.0):
    deadline = time.monotonic() + timeout_s
    last_err = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, context=ctx, timeout=2) as r:
                return r.status, r.read().decode(), dict(r.headers)
        except OSError as e:
            last_err = e
            time.sleep(0.2)
    raise AssertionError("serve unreachable: %s" % last_err)


def test_plain_http_serves_index_default(tmp_path):
    port = free_port()
    th = threading.Thread(
        target=serve, args=(port,), kwargs={"client_dir": CLIENT_DIR},
        daemon=True)
    th.start()
    status, body, headers = _wait_get("http://localhost:%d/" % port)
    assert status == 200
    assert "capture.js" in body
    # crossOriginIsolated 헤더 (localhost secure context 에서 유효)
    assert headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert headers["Cross-Origin-Embedder-Policy"] == "require-corp"
    # certs 디렉토리가 생성되지 않아야 함 (HTTP 모드)
    assert not (tmp_path / "certs").exists()


@pytest.mark.skipif(shutil.which("openssl") is None,
                    reason="openssl not installed")
def test_ssl_optin_mode(tmp_path):
    port = free_port()
    th = threading.Thread(
        target=serve, args=(port, tmp_path / "certs", CLIENT_DIR, True),
        daemon=True)
    th.start()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    status, body, _ = _wait_get("https://localhost:%d/" % port, ctx=ctx)
    assert status == 200
    assert (tmp_path / "certs" / "cert.pem").exists()


@pytest.mark.skipif(shutil.which("openssl") is None,
                    reason="openssl not installed")
def test_cert_autogen_idempotent(tmp_path):
    cert, key = ensure_self_signed_cert(tmp_path / "certs")
    assert cert.exists() and key.exists()
    cert2, _ = ensure_self_signed_cert(tmp_path / "certs")
    assert cert2 == cert
