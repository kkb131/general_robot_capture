# Stage 0 ENV-A 구현 현황 (스펙 태스크 대비)

작성: 2026-07-17. 스펙: `01 spec capture app.md` §A3 태스크 목록 기준.
각 태스크의 완료 조건은 pytest 로 구현 (`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest`).

| 태스크 | 상태 | 구현 | 테스트 | 남은 실기 작업 |
|---|---|---|---|---|
| 공통: `canonical_schema` v0 | ✅ 완료 | `libs/canonical_schema/` | 51개 (writer 라운드트립, validator 변이, P2 G-불변성, 크래시 복구) | — |
| T-A1 Docker/서빙 골격 | ✅ 코드 완료 | `docker/`, `tools/serve_client.py` | HTTPS 200 + 인증서 자동생성 + COOP/COEP | 컨테이너 빌드 후 `adb devices` 인식, `curl -k` 확인 (헤드셋 필요) |
| T-A2 XR 클라이언트 | ✅ 코드 완료 | `xr_client/capture.js` (+`protocol.md`) | `tools/stream_stats.py` + fixture 통계 검증 | 실헤드셋 60초 실측 → Hz/드랍 (R2 리스크 판정) |
| T-A3 bridge + recorder | ✅ 완료 | `host/bridge.py`, `host/recorder.py` | **합성 1분 스트림 → validator 100% 통과** (`test_e2e_synthetic.py`, @slow 60초 공식판), 크래시 복구/격리 | — |
| T-A4 session_manager | ✅ 완료 | `host/session_manager.py` | 연속 3세션 ID 무충돌, P7 힌트 metadata 기록 | — |
| T-A5 clock_sync | ✅ 완료 | `host/clock_sync.py` (bridge 자동실행) | 오프셋 복원 <1ms, RTT 스파이크 강건성, 3회 편차 리포트 | 실기 3회 측정 편차 보고 (DoD §5-3) |
| T-A6 영상 경로 (R1) | 🟢 ①(브라우저 gUM) 주력 + ③ 폴백 구현 | `xr_client/cam_capture.js` + bridge `/cam` + `HeadsetCamSink` (헤드셋 캠 → video/ego_main.*), `CamRecorder` (외부 → video/external.*, `--cam-name ego_main` 폴백) | 프레이밍/3-part/싱크/E2E(XR 클럭 직접 정렬) | 실기 프로브 → `camera_probe` 이벤트가 ADR 증거 자동 생성. Quest=gUM 공식 지원(HOS v77+), Galaxy XR=미확인(아바타 함정 — 프리뷰 육안 확인) |
| T-A7 apriltag_pipeline | ✅ 코드 완료 | `host/apriltag_pipeline.py`, `tools/make_tag_board.py`, `assets/tag_board/` | 4태그 검출, 재투영 <1px, 레이아웃 정합, 영상 e2e | 실카메라 내참 캘리브레이션 (`calibrate` 서브커맨드), 보드 인쇄·실측 |
| T-A8 QC + 뷰어 | ✅ 완료 | `host/qc.py` (HTML), `tools/replay_viz.py` (rerun) | 리포트 생성/판정/JSON, 뷰어 가드 임포트 | 실캡처 1개로 뷰어 확인 (rerun-sdk 설치) |
| T-A9 실수집 캠페인 | ⬜ 실기 전용 | (런북: README.md) | — | pick&place 5+ 에피소드, QC 통과분 ENV-B 인계 |

## 주요 설계 기록 (구현 중 결정 사항)

1. **pose 의 t_ns = XR 디바이스 클럭** (t_xr_ns). 영상 ts = 호스트 클럭.
   두 클럭의 관계는 `clock_sync.json` (`t_host_ns = t_xr_ns - offset_ns`).
2. **클럭 동기는 WS 연결마다 자동 재실행** — `performance.now()` epoch 이
   페이지 리로드마다 리셋되기 때문. 60초 주기 재동기가 T-A5 재현성 데이터를
   자동 축적.
3. **reference space 'local' 고정, 폴백 금지** — local-floor 로 폴백하면
   W 정의가 조용히 바뀌어 세션 간 비교가 오염된다 (capture.js 주석 참조).
4. **recorder 가 에피소드 라이프사이클 전권 소유** — session_manager 는
   무상태 REQ 클라이언트. stop 응답에 인라인 QC 요약 → 현장 즉시 판정.
5. **스키마 세부 clarification 은 `libs/canonical_schema/README.md`** —
   마스터 §7 (임의 변경 금지) 준수, 문서화로만 보완.
6. **OpenCV 5.0 IPPE_SQUARE 오차보고 불량** → 후보해 재투영 오차 직접 계산
   (`apriltag_pipeline.estimate_tag_pose`, 테스트로 고정).
7. **외부 카메라 태그 관측은 T_cam_tag** — sidecar meta 에
   `reference_frame: "camera"` 명시. W 연결은 T-A6 ADR 의 결정 사항.
8. **서빙은 plain HTTP** (2026-07-17 변경) — Galaxy XR Chrome 은 self-signed
   HTTPS 를 SAN+EKU 추가해도 거부 (xr_teleop setup_issues §1.10-11 실증).
   `http://localhost` 는 secure context 예외로 WebXR·getUserMedia 정상.
   스펙 01 의 "HTTPS 서빙" 문구는 자체 전제("Gate 1 검증 워크플로우
   재사용")와 모순 — 본 편차가 검증된 워크플로우다. `--ssl` 은 PC 전용.
9. **헤드셋 캠 타임스탬프 = rVFC captureTime** (presentationTime 은 파이프
   라인 지연 수십 ms 포함). captureTime 은 performance.now() 타임라인 =
   pose t_xr_ns 와 동일 클럭 → **pose·영상 정렬에 clock_sync 불필요**
   (외부 카메라 host 클럭 대비 핵심 이점). 사용 소스는 `ts_source` 로
   probe/cam_config/sidecar meta 에 전파.
10. **WebXR camera-access 는 프로브만** — Quest(명시 미지원)·Galaxy XR
    (지원 목록 부재) 모두 불가 확인, API 자체가 폰(ARCore) 전용 설계.
    `?xrcam=1` 로 enabledFeatures 리포트만. 헤더 source 바이트로 확장 여지.
11. **video 스트림 다중화**: `video/<name>.{mp4,_ts.parquet,.meta.json}` —
    ego_main=헤드셋(clock:"xr"), external=외부(clock:"host"). 클럭 도메인은
    sidecar 가 선언 (canonical_schema README clarification #10).

## 실기 검증 결과 — Meta Quest 3 (2026-07-18, R1-① 1차 판정)

episode_20260718_005833_2450fc (Quest 3, OculusBrowser 149) 실측:

| 항목 | 결과 |
|---|---|
| pose 스트림 | ✅ **90Hz, 20.4초 1837프레임, QC PASSED** — R2(60–90Hz) 충족 |
| 양손 트래킹 | ✅ hand 25조인트 valid 1.00 |
| 클럭 동기 | ✅ mad 0.02ms, 재동기 2회 |
| gUM passthrough | ✅ **"camera 2, facing back" 800×600@30 접근 성공** |
| rVFC captureTime | ✅ 제공됨 (`ts_source: "capture"`) |
| immersive 중 트랙 생존 | ✅ session_start+1s 에서 live/unmuted — 배타 접근 아님 |
| **immersive 중 인코딩** | ❌ **메인스레드 JPEG 인코딩이 0.3fps 로 붕괴** — 세션 진입 시 2D 페이지 백그라운드 스로틀링 (cam_stats: skip_inflight 초당 +36, JPEG 1장 ~3초) |

→ 대응: **워커 파이프라인** (`cam_worker.js`) — MediaStreamTrackProcessor 의
VideoFrame 스트림을 Worker 로 transfer, 스케일/JPEG/WS 송신 전체를 워커에서
수행 (페이지 가시성 무관). 타임스탬프는 VideoFrame.timestamp 를 첫 프레임에서
페이지 타임라인에 앵커 (`ts_source: "videoframe_anchor"`, 절대 바이어스
≤~50ms — 프레임 간 간격은 카메라 클럭 그대로). rVFC 메인 경로는
MSTP 미지원 브라우저 폴백으로 유지 (`?cam_pipeline=main` 강제 가능).
Galaxy XR 판정은 미실시 (다음 실기).

## 단독 수집 PoC (2026-07-19 구현 — standalone_capture_feasibility 1단계)

PC 없이 수집: `?mode=local`(또는 both) → OPFS 로컬 기록 → Downloads 반출
→ USB MTP → `tools/import_episode` 가 canonical 에피소드로 변환.

| 구성 | 파일 | 상태 |
|---|---|---|
| pose/meta 저장 워커 | `xr_client/rec_worker.js` | ✅ (SyncAccessHandle, 1s flush) |
| 모드/에피소드/반출 UI | `xr_client/local_rec.js` + index.html §5 | ✅ (에피소드=세션, gzip 반출) |
| 캠 OPFS 싱크 | `cam_worker.js` (u32 len + 12B헤더 + JPEG) | ✅ (ws/opfs 동시) |
| 공유 프레임 분해 | `host/frame_writer.py` (recorder 와 동일 코드) | ✅ |
| PC 임포터 | `tools/import_episode.py` (+`mux_cam_packets`) | ✅ 테스트 10종 |
| 클럭 | 단일 기기 → clock_sync=single_device (clarification #11) | ✅ |

설계 결정 추가:
12. **배치 flush 는 XR rAF 에서 구동** — immersive 중 메인스레드 타이머
    스로틀링(실측 교훈) 때문. tick() 이 onFrame 에서 호출됨.
13. **pose float 6자리 반올림** (emit) — jsonl 30분 1.1GB → ~0.4GB,
    WS 대역폭도 동일 절감. µm 정밀도라 손실 무의미.
14. **임포터는 mux_cam_packets(동기) 사용** — HeadsetCamSink 의 bounded
    queue 는 파일 속도 유입에서 oldest-drop 이라 임포트에 쓰면 무손실 위반.
실기 PoC 체크리스트(5항)는 USER_GUIDE §8 참조 — ①오프라인 5분 루프
②30분 소크 ③500MB 반출 ④크래시 복구 ⑤both 모드 A/B.

## 실기 검증 순서 (헤드셋 도착 후 W1 체크)

1. `python3 -m tools.serve_client --adb` → 헤드셋 Chrome `http://localhost:8443/`
2. `python3 -m tools.stream_stats --listen 8765 --duration 60 --hz 72`
   → R2 판정 (60–90Hz 미달 시 native OpenXR 전환 검토)
3. bridge+recorder 기동 → 세션 1회 → `stop` 의 QC 요약 + clock_sync.json 확인
4. 동일 세션 3회 재동기 편차: `python3 -m host.clock_sync --replay <에피소드들>/clock_sync.json`
5. **전면 카메라 (기기별 판정 — camera_probe 가 ADR 증거)**:
   - Probe → 권한 → 프리뷰 육안 확인 (Galaxy XR: 아바타 여부!) → Start
   - immersive-ar 진입 후 1초 뒤 `session_start+1s` 프로브에서 트랙 생존
     확인 (배타 접근이면 track_ended — 그 사실 자체가 ADR 데이터)
   - `ts_source` 가 capture 인지 (아니면 presentationTime 지연 수십 ms 감수)
   - 손 흔들며 캡처 → wrist pose 움직임 vs 영상 움직임 타임스탬프 정합 확인
   - gUM 불가 기기: `--cam uvc:0 --cam-name ego_main` 폴백으로 전환
