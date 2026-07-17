"""serve_client — xr_client 정적 HTTPS 서빙 (스펙 T-A1).

- 8443 포트, 자체서명 인증서 자동 생성 (openssl, certs/ 재사용)
- COOP/COEP 헤더 → crossOriginIsolated: performance.now() 해상도가
  100µs → 5µs 로 향상 (클럭 동기 A4 의 잔차 축소)
- --adb: adb reverse tcp:8443/8765 자동 설정

헤드셋 절차 (README 런북 참조):
  1. USB 연결 + adb 디버깅 승인
  2. 본 스크립트 --adb 로 실행
  3. 헤드셋 Chrome 에서 https://localhost:8443/ 접속 → 인증서 경고 수락
  4. Enter AR → HUD 에 ws 연결/송신 Hz 표시 확인

실행: python3 -m tools.serve_client [--port 8443] [--adb] [--certs certs/]
"""

from __future__ import annotations

import argparse
import functools
import http.server
import ssl
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CLIENT_DIR = REPO_ROOT / "xr_client"
DEFAULT_CERT_DIR = REPO_ROOT / "certs"


def ensure_self_signed_cert(cert_dir: Path) -> "tuple[Path, Path]":
    """certs/cert.pem + key.pem 이 없으면 openssl 로 생성."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    cert, key = cert_dir / "cert.pem", cert_dir / "key.pem"
    if cert.exists() and key.exists():
        return cert, key
    cmd = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
           "-keyout", str(key), "-out", str(cert), "-days", "3650",
           "-subj", "/CN=localhost",
           "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"]
    subprocess.run(cmd, check=True, capture_output=True)
    print("[serve] self-signed cert generated: %s" % cert)
    return cert, key


class _Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        # crossOriginIsolated 확보 (performance.now() 5µs 해상도)
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):
        sys.stderr.write("[serve] %s — %s\n"
                         % (self.address_string(), fmt % args))


def serve(port: int, cert_dir: Path, client_dir: Path = CLIENT_DIR) -> None:
    cert, key = ensure_self_signed_cert(cert_dir)
    handler = functools.partial(_Handler, directory=str(client_dir))
    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", port), handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    print("[serve] https://localhost:%d/  (dir=%s)" % (port, client_dir))
    print("[serve] 헤드셋: adb reverse 후 https://localhost:%d/ 접속" % port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description="xr_client HTTPS 서빙 (T-A1)")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--certs", default=str(DEFAULT_CERT_DIR))
    ap.add_argument("--adb", action="store_true",
                    help="adb reverse tcp:8443/8765 자동 설정")
    args = ap.parse_args()

    if args.adb:
        from host.adb_util import CAPTURE_REVERSE_PORTS, AdbHelper
        helper = AdbHelper()
        if not helper.available():
            print("[serve] adb 미설치 — platform-tools 설치 후 재시도 "
                  "(CLAUDE.md 참조)")
        elif not helper.headset_connected():
            print("[serve] 헤드셋 미연결 (adb devices 확인) — 서빙은 계속")
        else:
            r = helper.ensure_reverses(CAPTURE_REVERSE_PORTS)
            for port, res in r["results"].items():
                print("[serve] adb reverse tcp:%s → %s"
                      % (port, "OK" if res["ok"] else res["output"]))

    serve(args.port, Path(args.certs))


if __name__ == "__main__":
    main()
