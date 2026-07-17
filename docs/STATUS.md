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
| T-A6 영상 경로 (R1) | 🟡 ③ 구현 완료 | `host/cam_recorder.py` (UVC/RealSense/파일) | 프레임수==ts행수, 드랍 리포트 | **ADR 작성**: ①네이티브 API 조사·②scrcpy 검증 스파이크 후 결정 문서화 |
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

## 실기 검증 순서 (헤드셋 도착 후 W1 체크)

1. `python3 -m tools.serve_client --adb` → 헤드셋 Chrome 접속
2. `python3 -m tools.stream_stats --listen 8765 --duration 60 --hz 72`
   → R2 판정 (60–90Hz 미달 시 native OpenXR 전환 검토)
3. bridge+recorder 기동 → 세션 1회 → `stop` 의 QC 요약 + clock_sync.json 확인
4. 동일 세션 3회 재동기 편차: `python3 -m host.clock_sync --replay <에피소드들>/clock_sync.json`
