# general_robot_capture — Stage 0 ENV-A (Galaxy XR 캡처 시스템)

로봇 불특정 시점의 범용 시연 데이터 확보 전략(데이터 컴파일러)의 Stage 0
캡처 인프라. Galaxy XR 로 사람의 실물 작업 시연(head/wrist/hand pose, pinch,
이벤트)을 기록해 Canonical Episode Schema v1 로 저장한다.

- **운영자 설명서: [docs/USER_GUIDE.md](docs/USER_GUIDE.md)** — 수집 절차·체크리스트·트러블슈팅
- **단독 수집(PC 없이) 설명서: [docs/STANDALONE_GUIDE.md](docs/STANDALONE_GUIDE.md)** — `?mode=local` 상세 매뉴얼
- 스펙: [docs/00 stage0 master spec.md](docs/00%20stage0%20master%20spec.md)
  (스키마 원본) · [docs/01 spec capture app.md](docs/01%20spec%20capture%20app.md) (ENV-A)
- ENV-B(Isaac Lab)는 별도 repo/도커 — 공유 인터페이스는
  [libs/canonical_schema](libs/canonical_schema/README.md) 뿐이다.

## 아키텍처 (스펙 A0)

```
[Galaxy XR / Meta Quest]            [Host PC]
 xr_client/ (WebXR, http:8443) ──ws:8765/ws (adb reverse)──▶ host/bridge.py
   head/wrist/hand @60–90Hz          │                        │ t_host_ns 스탬프
   pinch, 이벤트, sync_pong          │                        ▼ ZMQ PUB :5556
 전면카메라 getUserMedia ──ws:8765/cam (JPEG+t_xr_ns)──▶     (frame/event/sync/cam)
   (R1-① 주력, cam_capture.js)                       host/recorder.py ──▶ 에피소드
                                                       │ HeadsetCamSink → video/ego_main.*
                                                       ▲ ZMQ REP :5557   (crash-safe)
                                                     host/session_manager.py (CLI)
[외부 카메라 (R1-③ 폴백)] ── USB ──▶ host/cam_recorder.py ──▶ video/external.*
                                 host/apriltag_pipeline.py ──▶ registration/
```

주의: 서빙은 **plain HTTP** — Galaxy XR Chrome 은 self-signed HTTPS 를
거부한다(경고 화면 없이 ERR_EMPTY_RESPONSE; `src/xr_teleop/docs/
xr_teleoperate_setup_issues.md` §1.10-11). `http://localhost` 는 W3C secure
context 예외라 WebXR·getUserMedia 모두 정상 동작한다.

## 설치

```bash
pip install -e libs/canonical_schema
pip install -e ".[dev]"            # +cam,apriltag,viz,realsense extras 선택
```

Docker (실수집 환경): `GIT_SHA=$(git rev-parse HEAD) docker compose -f docker/compose.yaml up -d --build`

## 실수집 런북 (터미널 4개)

```bash
# T0. 헤드셋 USB 연결 → adb 디버깅 승인 → 확인
adb devices        # state=device 여야 함

# T1. HTTP 서빙 + adb reverse (8443/8765)
python3 -m tools.serve_client --adb

# T2. bridge (WS → ZMQ, 클럭 동기 자동, /cam 채널 포함)
python3 -m host.bridge

# T3. recorder — 헤드셋 캠은 자동 수신(video/ego_main.*).
#   외부 카메라 병행 시 --cam uvc:0 (video/external.*),
#   헤드셋 캠 불가 기기 폴백: --cam uvc:0 --cam-name ego_main
python3 -m host.recorder --out data/episodes

# 헤드셋: Chrome → http://localhost:8443/ → Enter AR
#   HUD 에 tx=…/s, ws=open 확인
#
# ── 전면 카메라 (R1-①) ──
#   §4 "Probe camera" → 권한 승인
#     · Quest: HOS v77+, "Headset cameras" 사이트 권한 승인 (단일 사이트 제한
#       — 다른 사이트가 카메라 점유 중이면 NotReadableError)
#     · Galaxy XR: 카메라 권한 승인 후 ★프리뷰가 아바타(Likeness)가 아닌
#       실제 passthrough 영상인지 육안 확인★ (아니면 ?cam=<index|label> 변경)
#   → "Start camera streaming" → cam HUD 에 tx 카운트 확인
#   프로브 결과는 camera_probe 이벤트로 에피소드에 기록됨 (T-A6 ADR 증거)
#   URL 튜닝: ?cam_w=800&cam_fps=30&cam_q=0.7 (기본 ≈1.5–4MB/s)

# T4. 세션 제어
python3 -m host.session_manager start --task pick_and_place --operator op01 --hints on
#   → P7 시작 힌트가 표시됨. 힌트대로 시작 자세를 잡고 시연 수행
python3 -m host.session_manager mark fail        # 실패 표시 (선택)
python3 -m host.session_manager stop             # → 인라인 QC 요약(passed 여부)
python3 -m host.session_manager status           # 수신 Hz/신선도 확인

# QC 리포트 / 뷰어
python3 -m host.qc data/episodes/episode_... --html report.html
python3 -m tools.replay_viz data/episodes/episode_...     # rerun-sdk 필요
```

## 수집 시 주의사항 (스펙 A5 — 운영 체크리스트)

- **에피소드마다 태그 보드가 영상에 최소 1회 온전히 보이도록 시작/종료 시
  보드를 응시**한다 (P6 — 정합 앵커).
- **tracking_reset 이벤트가 발생한 에피소드는 현장에서 즉시 재촬영**(R4).
  HUD 로그와 `session_manager stop` 의 QC 요약(errors)에서 확인 가능.
- 손목 궤적이 UR10e workspace(반경 약 1.3m)를 크게 벗어나는 과장 동작 자제.
  단 P7 시작 다양화는 유지 (시작 pose 다양화 ≠ 궤적 극단화).
- 파지 순간 손이 물체를 완전히 가리는 고개 각도를 피하는 습관 권장
  (강제 아님 — QC 지표로만 관찰).

## 헤드셋 없는 검증

```bash
# 전체 체인 데모 (합성 XR 스트림 → bridge → recorder → 에피소드 → QC)
python3 -m tools.demo_synthetic --seconds 30

# 테스트 (tamp_ws dev 컨테이너는 ROS pytest 플러그인 회피 필요)
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest            # 빠른 세트
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest -m slow    # 60초 공식판 포함
```

## 데이터 인계 (→ ENV-B)

QC 통과 에피소드 디렉토리(`episode_*`)를 그대로 공유 볼륨/아카이브로 전달.
`_quarantine/` 및 `*.partial` 은 인계 대상이 아니다. ENV-B 는
`canonical_schema` 로 로드 → AprilTag 관측 기반 정합(G) → kinematic 재생.

## 디렉토리

| 경로 | 내용 |
|---|---|
| `libs/canonical_schema/` | 스키마 v1 reader/writer/validator (양 환경 공유, 순수 파이썬) |
| `xr_client/` | WebXR 캡처 페이지 (capture.js, [protocol.md](xr_client/protocol.md)) |
| `host/` | bridge / recorder / session_manager / clock_sync / cam / apriltag / qc |
| `tools/` | serve_client / fake_xr_client / stream_stats / demo / 태그보드 / 뷰어 |
| `docker/` | capture-env 컨테이너 (py3.11 + adb + USB 패스스루) |
| `tests/` | pytest — 스펙 태스크별 완료 조건 |
