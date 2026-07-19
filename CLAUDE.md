# general_robot_capture — Stage 0 ENV-A (Galaxy XR 캡처)

## 스펙 (작업 전 반드시 참조)
- `docs/00 stage0 master spec.md` — 에피소드 스키마 v1(§2), AprilTag 규약(§3), 원칙 P1–P7. **스키마의 원본.**
- `docs/01 spec capture app.md` — ENV-A 시스템 구성(A0–A5), 태스크 T-A1..T-A9.
- `docs/02 spec isaaclab env.md` — ENV-B(별도 도커에서 개발, 이 repo 범위 외). 단 `libs/canonical_schema`는 ENV-B도 설치한다.

## 절대 규칙
- **스키마 임의 변경 금지** (마스터 §7): 변경이 필요하면 마스터 문서 개정 후 양 환경 동기화. 마스터가 비워둔 세부는 `libs/canonical_schema/README.md`에 "clarification"으로만 문서화.
- **원본 불변 (P1)**: 파생 데이터는 `derived/`에만, 생성 파라미터 json 동반.
- **테스트가 완료 조건**: 각 태스크의 완료 기준은 스펙의 테스트 항목. 구현 전 해당 테스트를 먼저 읽을 것.
- `canonical_schema`는 순수 파이썬(numpy/pandas/pyarrow만). Isaac/XR/ROS 의존 금지.
- 전 코드 **Python 3.10 호환** 문법 (dev 컨테이너 3.13 / capture 도커 3.11 / ENV-B Isaac 3.10).

## 포트/엔드포인트
| 용도 | 값 |
|---|---|
| WS bridge (헤드셋→호스트) | 8765 (`adb reverse tcp:8765 tcp:8765`) — pose `/ws` + 캠 `/cam` |
| HTTP 정적 서빙 (xr_client) | 8443 (`adb reverse tcp:8443 tcp:8443`) — **plain HTTP** (Galaxy XR 은 self-signed HTTPS 거부, xr_teleop §1.10-11; localhost 는 secure context 예외) |
| ZMQ PUB (bridge→recorder) | tcp://127.0.0.1:5556 (topic: frame/event/sync) |
| ZMQ REP (recorder 제어) | tcp://127.0.0.1:5557 |

## 명령 치트시트
```bash
# 설치 (순서 중요)
pip install -e libs/canonical_schema && pip install -e ".[dev]"

# 테스트 (tests/ + libs/canonical_schema/tests/)
# tamp_ws dev 컨테이너에서는 ROS pytest 플러그인 충돌 방지를 위해 autoload 차단 필요:
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest        # 빠른 세트
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest -m slow  # 60초 공식 기준 변형 포함

# 헤드셋 없는 E2E 데모: bridge+recorder 기동 → 합성 캡처 → 에피소드 → QC 리포트
python3 -m tools.demo_synthetic

# 실기 운영 (터미널 4개 또는 README 런북 참조)
python3 -m tools.serve_client --adb        # HTTP 8443 + adb reverse
python3 -m host.bridge                     # WS 8765 → ZMQ PUB
python3 -m host.recorder --out data/episodes [--cam uvc:0]
python3 -m host.session_manager start --task pick_and_place --hints on
python3 -m host.session_manager stop

# QC / 뷰어 (도커에서는 웹 모드 사용)
python3 -m host.qc <episode_dir> --serve             # 리포트 http://localhost:8088
python3 -m tools.replay_viz <episode_dir> --web      # rerun 웹 http://localhost:9090
python3 -m tools.inspect_episode <episode_dir>       # 정적 PNG (rerun 불필요)
```

## 구조 메모 (스펙 A1 대비 추가분)
`host/config.py`(포트/경로 설정), `host/protocol.py`(A2 메시지 공유 파서),
`host/adb_util.py`(teleop_dev AdbHelper 이식), `tools/fake_xr_client.py`(합성 A2 클라이언트),
`tools/stream_stats.py`(T-A2 통계), `tools/make_tag_board.py`(§3 보드 생성),
`tools/demo_synthetic.py`(E2E 데모)는 스펙 구조의 내부 보조 모듈이다.

## dev 컨테이너 주의
- pupil-apriltags는 py3.13 빌드 실패 가능 → `apriltag_pipeline`은 cv2.aruco(DICT_APRILTAG_36h11) 폴백을 자동 사용. 도커(py3.11)에서는 pupil-apriltags 사용.
- 에피소드 데이터는 `data/`(gitignore됨)에 생성.
