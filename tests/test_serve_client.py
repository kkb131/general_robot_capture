"""T-A1 완료 조건 중 개발환경에서 검증 가능한 부분:
HTTPS 서빙 200 + 인증서 자동 생성. (컨테이너 내 adb 인식은 실기 절차 —
README/CLAUDE.md 문서화)"""

import shutil
import ssl
import threading
import urllib.request

import pytest

from tests.conftest import free_port
from tools.serve_client import CLIENT_DIR, ensure_self_signed_cert, serve

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None,
                                reason="openssl not installed")


def test_cert_autogen(tmp_path):
    cert, key = ensure_self_signed_cert(tmp_path / "certs")
    assert cert.exists() and key.exists()
    # 재호출 시 재사용
    cert2, _ = ensure_self_signed_cert(tmp_path / "certs")
    assert cert2 == cert


def test_https_serves_index(tmp_path):
    port = free_port()
    th = threading.Thread(target=serve,
                          args=(port, tmp_path / "certs", CLIENT_DIR),
                          daemon=True)
    th.start()

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    import time
    deadline = time.monotonic() + 5.0
    last_err = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("https://localhost:%d/" % port,
                                        context=ctx, timeout=2) as r:
                body = r.read().decode()
                assert r.status == 200
                assert "capture.js" in body
                # COOP/COEP (crossOriginIsolated)
                assert r.headers["Cross-Origin-Opener-Policy"] == "same-origin"
                return
        except OSError as e:
            last_err = e
            time.sleep(0.2)
    raise AssertionError("https serve unreachable: %s" % last_err)
