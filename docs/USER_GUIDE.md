# 캡처 시스템 사용자 설명서 (운영자용)

Galaxy XR / Meta Quest 로 시연 데이터를 수집하는 운영자를 위한 단계별 안내서.
개발 문서가 아니라 **현장 운영 절차서**다. (아키텍처는 [README](../README.md),
태스크 현황은 [STATUS](STATUS.md) 참조)

---

## 0. 큰 그림 — 무엇이 언제 기록되는가

```
[호스트 PC — 터미널 3개, 켜두는 데몬]           [헤드셋 — Chrome 페이지]
 T1 serve_client  : 캡처 페이지 서빙(8443)  ◀── http://localhost:8443/ 접속
 T2 bridge        : 헤드셋 데이터 수신(8765)◀── pose(세션 중) + 카메라(Start 후)
 T3 recorder      : 에피소드 파일 기록      
[호스트 PC — 터미널 1개, 명령 단위]
 T4 session_manager start/stop  : 에피소드 시작/종료 (이 사이만 기록됨)
```

**가장 중요한 두 가지 규칙** (이걸 놓치면 빈 에피소드가 됩니다):

1. **pose 데이터는 헤드셋이 [Enter AR] 세션에 들어가 있는 동안만 흘러나온다.**
   페이지만 열어놓은 상태(2D 화면)에서는 클럭 동기만 되고 pose 는 0 Hz.
   → `start` 했을 때 "⚠ pose 수신 0 Hz" 경고가 뜨면 헤드셋에서 Enter AR 먼저.
2. **전면 카메라 영상은 자동으로 켜지지 않는다.** 페이지 §4에서
   [Probe camera] → 권한 승인 → [Start camera streaming] 을 눌러야
   `video/ego_main.mp4` 가 기록된다.

---

## 1. 최초 1회 준비

```bash
cd /workspaces/tamp_ws/src/general_robot_capture
pip install -e libs/canonical_schema && pip install -e ".[dev]"
```

- 헤드셋 USB 연결 → 헤드셋에서 "USB 디버깅 허용" 승인 → `adb devices` 에
  `device` 상태 확인.
- (영상 수집 시) AprilTag 보드 인쇄: `assets/tag_board/tag_board_a3.png` 를
  A3, 배율 100%로 인쇄 (하단 100mm 눈금 실측 확인) → 작업대에 고정.

## 2. 데몬 기동 (터미널 3개 — 수집하는 동안 켜둔다)

```bash
# T1 — 페이지 서빙 + adb reverse (8443/8765 터널)
python3 -m tools.serve_client --adb

# T2 — bridge (헤드셋 → 호스트 수신, 클럭 동기 자동)
python3 -m host.bridge

# T3 — recorder (에피소드 기록기)
python3 -m host.recorder --out data/episodes
```

정상 확인:
- T1 에 `adb reverse tcp:8443 → OK`, `tcp:8765 → OK`
- T3 에 `recorder up: ...`
- **에러 "제어 포트 bind 실패(5557)"** → 이전 recorder 나 demo_synthetic 이
  아직 떠 있는 것. `ps aux | grep -E 'host.recorder|demo'` 로 찾아 종료 후 재시도.
  (bridge 는 5556/8765만 사용 — 5557 은 항상 recorder 의 포트다)

## 3. 헤드셋 조작

1. 헤드셋 Chrome → **`http://localhost:8443/`** (https 아님! Galaxy XR 은
   자체서명 https 를 거부한다)
2. §1 진단에서 `immersive-ar: true` 확인
3. **(영상 수집 시) §4 카메라 먼저:**
   - [Probe camera] → 카메라 권한 승인
     - Quest: "Headset cameras" 사이트 권한 (HOS v77 이상 필요)
     - Galaxy XR: 카메라 권한 승인 후 **프리뷰가 실제 passthrough 영상인지
       육안 확인** — 아바타 얼굴이 보이면 `?cam=<번호|이름>` URL 로 다른
       카메라 선택 (cam HUD 에 장치 목록 표시됨)
   - [Start camera streaming] → cam HUD 에 `tx=...` 카운트 확인
4. **[Enter AR]** → T2(bridge) 로그에 `rx/s: frame=70 ...` 흐르는지 확인.
   이 상태가 되어야 pose 가 기록된다.

## 4. 에피소드 수집 (터미널 4)

```bash
# 시작 — 힌트가 표시되면 그 위치/각도로 시작 자세를 잡는다 (P7)
python3 -m host.session_manager start --task pick_and_place --operator op01 --hints on
#   ⚠ "pose 수신 0 Hz" 경고가 나오면 → 헤드셋 Enter AR 후 abort 하고 재시작

# (시연 수행 — 시작/종료 시 태그 보드를 한 번씩 응시)

python3 -m host.session_manager stop
```

`stop` 출력에서 즉시 확인할 것:
- `"passed": true` — QC 합격. false 면 `errors` 확인:
  - `required stream is empty` → 세션 미진입 상태로 녹화됨 (재촬영)
  - `tracking_reset event` → 트래킹 리셋 발생 (실격 — 현장 재촬영, R4)
- `"streams"` 의 hz 가 60–90 범위인지
- `"headset_cam": {"active": true, "frames": N}` — 영상 기록 여부.
  `active: false` 면 §3-3 카메라 Start 를 안 누른 것.

기타 명령:
```bash
python3 -m host.session_manager status      # 수신 Hz/카메라/동기 상태
python3 -m host.session_manager mark fail   # 실패 시연 표시 (기록은 계속)
python3 -m host.session_manager abort       # 폐기 (에피소드 _quarantine 으로)
python3 -m host.session_manager repl        # 대화형 (s/x/f/i/a/q)
```

## 5. 데이터 확인 (rerun 없이 — 도커 환경)

```bash
# 요약 + 정적 이미지 (궤적/파지/레이트/핸드/영상 프레임 시트)
python3 -m tools.inspect_episode data/episodes/episode_...
#   → <episode>/derived/inspect/*.png + summary.txt

# HTML QC 리포트 — --serve 로 브라우저에서 바로 열기 (도커 환경 권장)
python3 -m host.qc data/episodes/episode_... --serve
#   → http://localhost:8088/qc_report.html (VSCode 포트 자동 포워딩)

# 3D 동기 재생 (pose+핸드+pinch+영상 한 타임라인) — rerun 웹 뷰어
python3 -m tools.replay_viz data/episodes/episode_... --web
#   → http://localhost:9090 을 호스트 브라우저로 열기
python3 -m tools.replay_viz data/episodes/episode_... --save ep.rrd  # 다른 PC 용
```

정상 에피소드의 모습:
```
episode_YYYYMMDD_HHMMSS_xxxxxx/
├── metadata.json  clock_sync.json  events.jsonl  grasp.parquet
├── poses/{head,wrist_left,wrist_right,hand_left,hand_right}.parquet
├── video/ego_main.mp4 + ego_main_ts.parquet + ego_main.meta.json  ← 카메라 켰을 때
└── derived/            ← QC 리포트/inspect 산출물 (원본 아님)
```

## 6. 수집 캠페인 체크리스트 (T-A9, 스펙 A5)

- [ ] 에피소드마다 **시작·종료 시 태그 보드 응시** (정합 앵커, P6)
- [ ] 에피소드마다 **시작 힌트대로 시작 위치/각도 변경** (P7 — `--hints on`)
- [ ] tracking_reset 뜬 에피소드는 **그 자리에서 재촬영** (R4)
- [ ] 손목이 로봇 작업범위(~1.3m)를 크게 벗어나는 과장 동작 자제
- [ ] 파지 순간 손이 물체를 완전히 가리는 고개 각도 회피 (권장)
- [ ] 세션 5회마다 `status` 로 수신 상태 점검
- [ ] 하루 종료 시 `pytest` 아닌 **QC 통과 목록** 정리:
      `for d in data/episodes/episode_*; do python3 -m host.qc $d > /dev/null && echo PASS $d || echo FAIL $d; done`

## 7. 트러블슈팅

| 증상 | 원인 | 해결 |
|---|---|---|
| recorder: "제어 포트 bind 실패 (5557)" | 이전 recorder/demo_synthetic 잔존 (**bridge 아님** — bridge 는 8765/5556만 사용. recorder 는 데몬이라 Ctrl+C 전까지 5557 을 계속 쥐고 있음) | 에러 메시지에 점유 프로세스가 표시됨 → 해당 pid kill 후 재시작 |
| video 프레임이 극소수 (수십 초에 몇 장) | 구버전 메인스레드 인코딩 — immersive 세션 중 페이지 스로틀링 | 최신 코드는 워커 파이프라인 자동 사용 (cam HUD 에 `streaming start(worker)` 확인). 헤드셋 페이지 **새로고침** 후 재시도 |
| stop 결과 `required stream is empty` | 헤드셋이 Enter AR 상태가 아니었음 | 헤드셋 Enter AR → start 부터 다시. start 시 0 Hz 경고를 확인하는 습관 |
| video 가 안 생김 (`headset_cam.active: false`) | §4 카메라 Start 를 안 누름 / 권한 거부 / 기기 미지원 | 페이지 §4 Probe→Start. cam HUD 와 `status` 의 cam_rx_hz 확인. 미지원 기기면 외부 카메라 폴백: `recorder --cam uvc:0 --cam-name ego_main` |
| 페이지가 안 열림 (Galaxy XR) | https 로 접속함 | **http**://localhost:8443/ (자체서명 https 는 Galaxy XR 이 거부 — 경고 화면도 없이 실패) |
| 페이지 열리는데 `immersive-ar: false` | WebXR 미지원 브라우저/모드 | 헤드셋 기본 Chrome 사용, 최신 업데이트 확인 |
| 프리뷰에 아바타가 보임 (Galaxy XR) | 셀피 카메라(Likeness)가 잡힘 | `?cam=<index|label>` 로 world 카메라 선택. cam HUD 의 장치 목록 참조 |
| 카메라 NotReadableError | 다른 앱/사이트가 카메라 점유 (Quest 는 단일 사이트 제한) | 다른 탭/앱 종료 후 재시도 |
| `metadata.device` 가 "unknown" | 페이지 로드 후 recorder 를 재시작해 hello 를 놓침 | 10초 내 자동 복구됨(state 재발행). 급하면 헤드셋 페이지 새로고침 |
| stop 이 오래 걸림/타임아웃 | 대용량 flush 중 | 30초까지 대기. 반복되면 recorder 로그 확인 |
| rerun 뷰어가 안 뜸 (도커) | GUI 없음 | `tools.inspect_episode` 사용(§5) 또는 `--save ep.rrd` 후 로컬 PC 에서 열기 |

## 8. 단독 수집 모드 (PC 없이 — standalone PoC)

PC 연결 없이 헤드셋 브라우저가 **OPFS 로컬 저장소**에 기록하고, 나중에
USB 로 파일을 옮기는 모드.
**→ 전용 상세 매뉴얼: [STANDALONE_GUIDE.md](STANDALONE_GUIDE.md)**
(아래는 압축 요약. 근거/한계: docs/standalone_capture_feasibility.md)

### 절차

```
[사전 1회, USB 연결 상태]
  serve_client --adb 로 페이지 로드 → http://localhost:8443/?mode=local
  (both = 스트리밍 병행. 페이지를 새로 고치지 않는 한 USB 뽑아도 페이지 유지)

[수집 — USB 뽑고!]
  1. §5 에서 task / operator 선택
  2. (영상 필요 시) §4 Probe camera → Start camera streaming
  3. Enter AR → 에피소드 자동 시작 (에피소드 = XR 세션)
  4. 시연 수행 (user_mark 제스처 = 같은 손 select 2회)
  5. 세션 종료 → 자동 저장, §5 에 요약 표시 (frames/cam 패킷 수 확인!
     "카메라 0패킷" 경고가 뜨면 영상이 없는 것)

[반출]
  6. §5 목록에서 [내보내기] → Downloads 폴더에 3개 파일
     (<id>.pose.a2.jsonl.gz / <id>.cam.bin / <id>.meta.json)
     ⚠ 브라우저의 "여러 파일 다운로드 허용" 프롬프트 승인 필요
  7. USB 연결 → MTP 로 Downloads 를 PC 에 복사

[PC 변환]
  8. python3 -m tools.import_episode <복사한 폴더> --out data/episodes
     → canonical 에피소드 생성 + QC 판정 (기존 qc/inspect 도구 그대로 사용)
  9. 임포트 성공 확인 후 §5 에서 [삭제] 로 헤드셋 공간 회수
```

### 규칙/제약

- **에피소드 = XR 세션**: Enter AR 이 시작, 세션 종료가 저장. 세션에 안
  들어가면 아무것도 기록되지 않는다 (스트리밍 모드와 동일 원리).
- 클럭 동기 불필요 — 단일 기기 기록 (임포터가 clock_sync 를 single_device
  로 기록, canonical_schema README clarification #11).
- **USB 뽑은 상태에서 페이지를 새로고침하면 페이지가 죽는다** (서빙 PC 가
  없으므로). OPFS 데이터는 살아있으니 USB 재연결 후 다시 열면 반출 가능.
- 용량 감각: pose ≈ 0.4GB/30분(압축 전), 캠 JPEG ≈ 1.5MB/s. §5 하단
  usage 로 확인. 크래시 시에도 1초 주기 flush 라 직전까지 복구된다
  (임포터가 절단 꼬리를 경고와 함께 수용).

### PoC 실기 체크리스트 (최초 검증 시)

- [ ] ① 완전 오프라인 루프: USB 뽑고 5분 세션 → 반출 → MTP → 임포트 → QC PASSED
- [ ] ② 30분 소크 ×2: pose/cam 파일 크기 선형 증가, 캠 패킷 레이트가 세션
      내내 목표 fps 유지 (= 워커 비스로틀 증명), 발열/배터리 기록
- [ ] ③ 500MB+ 반출: a[download] 성공 여부 + MTP 복사 후 파일 크기 대조
      (실패 시 폴백: USB 연결 후 mode=both 로 재수집 또는 adb pull 경로 협의)
- [ ] ④ 크래시 복구: 세션 중 브라우저 강제 종료 → 재실행 → 반출 → 임포트가
      절단 경고와 함께 성공하는지
- [ ] ⑤ A/B 대조: mode=both 로 같은 세션을 스트리밍+로컬 동시 기록 →
      두 에피소드의 QC 지표 비교 (프레임 수/Hz 동등성)

## 9. ENV-B 인계

QC **통과** 에피소드 디렉토리만 그대로 복사/아카이브해 전달한다.
`_quarantine/`, `*.partial/`, `derived/` 는 인계 대상이 아니다
(derived 는 전달해도 무해하지만 원본이 아님).
