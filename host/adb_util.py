"""adb 헬퍼 — USB-only 랩 환경의 reverse 포트포워딩 (스펙 A0/T-A1).

teleop_dev/launcher/sender/adb.py 의 AdbHelper 를 이식(watcher 제거).
Gate 1 에서 검증된 워크플로우: 헤드셋 USB 연결 → `adb reverse tcp:<p> tcp:<p>`
→ 헤드셋 브라우저의 localhost:<p> 가 호스트 PC 로 터널링.

참고: apt 의 adb 는 glibc 문제가 있어 Google platform-tools 를
/opt/platform-tools 에 설치하고 PATH 등록 (docker/Dockerfile 동일).
"""

from __future__ import annotations

import shutil
import subprocess

_TIMEOUT_S = 5.0

# 캡처 시스템 표준 reverse 포트 (스펙 A0: WS 8765 / HTTPS 8443)
CAPTURE_REVERSE_PORTS = (8765, 8443)


class AdbHelper:
    def __init__(self, binary: str = "adb"):
        self._binary = binary

    def available(self) -> bool:
        return shutil.which(self._binary) is not None

    def _run(self, *args: str) -> dict:
        """{ok, code, output} — output 은 stdout+stderr 합본."""
        try:
            r = subprocess.run([self._binary, *args], capture_output=True,
                               text=True, timeout=_TIMEOUT_S)
            return {"ok": r.returncode == 0, "code": r.returncode,
                    "output": (r.stdout + r.stderr).strip(),
                    "cmd": "%s %s" % (self._binary, " ".join(args))}
        except FileNotFoundError:
            return {"ok": False, "code": -1, "output": "adb 미설치 (PATH 확인)",
                    "cmd": "%s %s" % (self._binary, " ".join(args))}
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": -1,
                    "output": "timeout (%.0fs)" % _TIMEOUT_S,
                    "cmd": "%s %s" % (self._binary, " ".join(args))}

    def devices(self) -> "list[dict]":
        r = self._run("devices")
        return parse_devices(r["output"]) if r["ok"] else []

    def reverse_list(self) -> "list[dict]":
        r = self._run("reverse", "--list")
        return parse_reverse_list(r["output"]) if r["ok"] else []

    def reverse(self, port: int) -> dict:
        return self._run("reverse", "tcp:%d" % port, "tcp:%d" % port)

    def ensure_reverses(self, ports=CAPTURE_REVERSE_PORTS) -> dict:
        results = {}
        all_ok = True
        for p in ports:
            r = self.reverse(p)
            results[str(p)] = r
            all_ok = all_ok and r["ok"]
        return {"ok": all_ok, "results": results}

    def headset_connected(self) -> bool:
        return any(d["state"] == "device" for d in self.devices())


# ── 출력 파서 (순수 함수 — unit test 대상) ──────────────────────────────

def parse_devices(output: str) -> "list[dict]":
    """`adb devices` → [{serial, state}]."""
    devices = []
    seen_header = False
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("List of devices"):
            seen_header = True
            continue
        if not seen_header or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append({"serial": parts[0], "state": parts[1]})
    return devices


def parse_reverse_list(output: str) -> "list[dict]":
    """`adb reverse --list` → [{serial, remote, local}]."""
    out = []
    for line in output.splitlines():
        parts = line.strip().split()
        if len(parts) < 3:
            continue
        remote, local = parts[-2], parts[-1]
        if remote.startswith("tcp:") and local.startswith("tcp:"):
            out.append({"serial": parts[0].strip("()"),
                        "remote": remote, "local": local})
    return out
