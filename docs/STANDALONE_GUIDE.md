# 단독 수집(Standalone) 상세 사용 설명서

PC 연결 없이 **헤드셋 혼자서** 시연 데이터를 수집하고, 나중에 USB 케이블로
파일을 PC 에 옮겨 변환하는 모드의 전용 매뉴얼입니다.

- 대상 독자: 현장에서 데이터를 수집하는 운영자 (개발 지식 불필요)
- 대상 기기: Meta Quest 3 (pose + 전면 카메라), Galaxy XR (pose — 카메라는
  기기 지원 확인 중)
- 관련 문서: 일반 운영은 [USER_GUIDE.md](USER_GUIDE.md), 기술 근거는
  [standalone_capture_feasibility.md](standalone_capture_feasibility.md)

---

## 1. 개요 — 어떻게 동작하나

```
[수집 — PC·케이블 없음]
  헤드셋 브라우저 페이지(?mode=local)
    Enter AR ──────────► 에피소드 자동 시작
    시연 수행            pose 90Hz + 카메라 JPEG 가
    세션 종료 ─────────► 헤드셋 내부 저장소(OPFS)에 기록·자동 저장

[반출 — 수집 끝난 뒤 아무 때나]
  페이지 §5 [내보내기] → 헤드셋 Downloads 폴더
  USB 연결 → PC 탐색기(MTP)로 Downloads 복사

[변환 — PC]
  python3 -m tools.import_episode <복사폴더> --out data/episodes
  → 스트리밍 수집과 완전히 동일한 형식의 에피소드 생성 (QC 자동 판정)
```

스트리밍 모드와 뭐가 다른가:

| | 스트리밍 (기본) | 단독 수집 (`?mode=local`) |
|---|---|---|
| PC/케이블 | 수집 내내 필요 | **수집 중 불필요** (장소 자유) |
| 실시간 QC | stop 즉시 판정 | 세션 종료 요약 + PC 변환 시 판정 |
| 클럭 동기 | 자동 (A4) | **아예 불필요** (단일 기기) |
| 결과물 | 동일한 canonical 에피소드 | 동일 (변환 후) |

`?mode=both` 를 쓰면 두 방식을 동시에 수행합니다 (검증/비교용).

---

## 2. 사전 준비 (최초 1회, USB 연결 상태에서)

### 2.1 PC 쪽

```bash
cd /workspaces/tamp_ws/src/general_robot_capture
pip install -e libs/canonical_schema && pip install -e ".[dev]"   # 최초 1회
```

### 2.2 헤드셋에 페이지 열기

1. 헤드셋 USB 연결 → 헤드셋 안에서 "USB 디버깅 허용" 승인
2. PC 터미널:
   ```bash
   python3 -m tools.serve_client --adb
   ```
   `adb reverse tcp:8443 → OK` 확인
3. 헤드셋 브라우저(Chrome)에서:
   ```
   http://localhost:8443/?mode=local
   ```
   ⚠ **https 아님!** (Galaxy XR 은 자체서명 https 를 거부합니다)
   ⚠ 주소 뒤 `?mode=local` 을 빠뜨리면 스트리밍 모드로 동작합니다.
   §5 제목의 모드 표시가 **local** 인지 확인하세요.
4. §1 진단에서 `immersive-ar: true` 확인

### 2.3 카메라 권한 (영상 수집 시, 기기당 1회)

1. §4 **[Probe camera]** → 카메라 권한 프롬프트 승인
   - Quest: "Headset cameras" 사이트 권한 (Horizon OS v77 이상 필요)
   - Galaxy XR: 카메라 권한
2. **프리뷰 확인**: 실제 통과(passthrough) 영상이 보여야 합니다.
   - Galaxy XR 에서 아바타 얼굴이 보이면 잘못된 카메라 → 주소에
     `&cam=<번호>` 를 붙여 다른 카메라 선택 (cam HUD 에 장치 목록 표시)
3. cam HUD 에 `probe(permission): OK ...` 확인

### 2.4 케이블 분리 전 마지막 확인

- [ ] §5 모드 = local
- [ ] task / operator 입력됨
- [ ] (영상 필요 시) 카메라 프리뷰 정상
- [ ] **이제부터 페이지를 새로고침하지 마세요** — 케이블이 없으면 페이지를
  다시 불러올 수 없습니다 (데이터는 안전하지만 UI 가 사라짐 → §7.1)

**→ USB 를 뽑습니다. 이제 완전 무선입니다.**

---

## 3. 수집 절차 (에피소드마다 반복)

### 3.1 시작 전

1. §5 에서 **task** 선택 (`pick_and_place` / `key_insertion` / `valve` /
   `freeform`) — 에피소드 메타데이터에 기록됩니다
2. **operator** 에 수집자 ID 입력 (예: op01)
3. 영상이 필요하면 §4 **[Start camera streaming]** — cam HUD 에
   `streaming start(worker)` 와 `tx=... rec=...` 카운트 확인
4. 작업대의 AprilTag 보드 위치 확인 (P6 — 시작/종료 시 보드를 응시할 것)

### 3.2 기록

1. **[Enter AR]** → 이 순간 **에피소드가 자동 시작**됩니다
   (에피소드 = XR 세션. 별도의 시작 버튼이 없습니다)
2. 시연 수행. 도중 표시가 필요하면 **user_mark 제스처**: 같은 손으로
   select(집게 pinch)를 0.6초 안에 2번
3. 시연이 끝나면 **세션 종료** (시스템 버튼) → **자동 저장**됩니다

### 3.3 종료 직후 확인 (중요!)

세션에서 나오면 §5 에 요약이 표시됩니다:

```
에피소드 episode_20260719_143012_a3f2c1: 187s, frames=16830, events=3, cam=5610
```

- `frames` 가 0 이면 → 세션에 못 들어갔거나 즉시 나온 것. 재수집
- `⚠ 카메라 0패킷` 경고 → 영상이 없습니다. §4 카메라 Start 를 안 눌렀거나
  카메라가 죽은 것 (§7.4)
- frames ≈ 초 × 90 (Quest), cam ≈ 초 × 30 이 정상 감각치입니다

수집 캠페인 수칙(스트리밍과 동일):
- 에피소드 시작/종료 시 태그 보드 1회 응시 (P6)
- 에피소드마다 시작 위치/각도 다양화 (P7)
- HUD 에 `⚠ tracking_reset` 이 뜬 에피소드는 그 자리에서 재수집 (R4 실격)

### 3.4 저장 공간 관리

- §5 하단에 `OPFS 사용량: NNNMB` 표시
- 용량 감각 (30분 에피소드 기준):
  - pose: ~0.4GB (반출 시 gzip 으로 ~0.15GB)
  - 카메라: ~2.7GB (800×600@30, JPEG)
- Quest 3 128GB 기준 여유가 크지만, **임포트 성공 확인 후 §5 [삭제]** 로
  회수하는 습관을 권장합니다

---

## 4. 데이터 반출 (헤드셋 → PC)

### 4.1 헤드셋에서 Downloads 로 내보내기

1. (세션 밖에서) §5 목록에서 에피소드 확인 — 크기와 파일 수(3개) 표시
2. **[내보내기]** 클릭 → 파일 3개가 순차 다운로드됩니다:
   ```
   episode_20260719_143012_a3f2c1.pose.a2.jsonl.gz   # pose+이벤트 (gzip)
   episode_20260719_143012_a3f2c1.cam.bin            # 카메라 JPEG 패킷
   episode_20260719_143012_a3f2c1.meta.json          # task/카운트 등
   ```
3. ⚠ 첫 반출 시 브라우저가 **"여러 파일 다운로드 허용"** 을 물으면 허용
4. 여러 에피소드는 하나씩 순서대로 내보내세요

### 4.2 USB 로 PC 복사

**Meta Quest**
1. USB 연결 → 헤드셋 안 알림에서 **"허용(Allow)"** (개발자 모드 불필요)
2. PC 탐색기 → `Quest 3` → `내부 공유 저장공간` → `Download`
3. 반출한 파일들을 PC 폴더(예: `~/캡처_0719/`)로 복사

**Galaxy XR**
1. USB 연결 → 연결 방식에서 **"MTP Host"** 선택
2. 탐색기 → `Internal Shared Storage` → `Download` → 복사
3. ⚠ Galaxy XR 의 USB-C 포트는 **데이터 전용(충전 안 됨)** — 전송 중
   배터리가 소모됩니다

---

## 5. PC 변환 (임포트)

### 5.1 기본 사용

```bash
cd /workspaces/tamp_ws/src/general_robot_capture

# 복사한 폴더 안의 모든 번들을 일괄 변환
python3 -m tools.import_episode ~/캡처_0719 --out data/episodes
```

폴더 안의 `*.pose.a2.jsonl[.gz]` 를 전부 찾아 에피소드별로 변환합니다.
같은 접두사의 `.cam.bin` / `.meta.json` 은 자동으로 짝지어집니다.

### 5.2 옵션

```bash
python3 -m tools.import_episode ~/캡처_0719 --out data/episodes \
    --task pick_and_place \     # meta.json 의 task 를 덮어씀
    --operator op01 \           # operator 덮어씀
    --notes "현장 A, 조명 어두움"
```

### 5.3 출력 해석

```
── import: episode_20260719_143012_a3f2c1.pose.a2.jsonl.gz
   → episode_20260719_143012_a3f2c1  QC PASSED  frames=16830 events=5 malformed=0 cam=5610(seq_lost=0)
```

| 표시 | 의미 |
|---|---|
| `QC PASSED` | 검증 통과 — ENV-B 인계 가능한 정상 에피소드 |
| `QC FAILED` + `✗ ...` | 실격 사유 표시 (예: tracking_reset, 빈 스트림) |
| `⚠ jsonl line N unparseable` | 크래시 등으로 잘린 라인 — 해당 라인만 버리고 진행 |
| `⚠ cam.bin truncated ...` | 카메라 파일 꼬리 절단 — 완전한 프레임까지만 변환 |
| `⚠ frame count mismatch` | 헤드셋 기록 카운트와 불일치 — 원인 확인 권장 |
| `seq_lost=N` | 수집 중 유실된 카메라 프레임 수 (0 이 정상) |
| `⚠ episode_id 충돌` | 같은 에피소드 재임포트 — `_impXXXX` 접미사로 저장 |

종료 코드: 전부 PASSED 면 0, 하나라도 FAILED 면 1 (스크립트 연동용).

### 5.4 변환 결과 확인 / 분석 (pose·영상 동기 재생)

**① rerun 웹 뷰어 (권장 — 일반적인 로보틱스 분석 도구, LeRobot 도 내부적으로 사용)**

```bash
pip install rerun-sdk        # 최초 1회
python3 -m tools.replay_viz data/episodes/episode_... --web
```

출력된 `http://localhost:9090` 을 **호스트 브라우저로 열면** 3D 궤적 +
핸드 조인트 + pinch 그래프 + 영상이 **하나의 타임라인**에 동기 재생됩니다
(하단 타임라인을 드래그하면 pose 와 영상이 함께 움직임). 도커/원격(VSCode)
환경이면 포트가 자동 포워딩됩니다 — 안 열리면 VSCode 하단 PORTS 탭에서
9090 을 추가하세요. 다른 PC 로 가져가려면 `--save ep.rrd` 로 저장 후 그
PC 에서 `rerun ep.rrd`.

**② HTML QC 리포트 열기**

```bash
python3 -m host.qc data/episodes/episode_... --serve
# → http://localhost:8088/qc_report.html 을 호스트 브라우저로 열기
```

(`--serve` 없이 실행하면 `<에피소드>/derived/qc_report.html` 파일만 생성
됩니다 — 이 파일을 브라우저로 직접 열어도 됩니다. 도커 안이라 더블클릭이
안 되면 위 `--serve` 방식을 쓰세요.)

**③ 정적 이미지 요약 (브라우저 없이 빠르게)**

```bash
python3 -m tools.inspect_episode data/episodes/episode_...
# → derived/inspect/*.png (궤적/파지/레이트/영상 프레임 시트) + summary.txt
```

**참고 — HuggingFace LeRobot 은?** LeRobot 의 시각화 도구
(`visualize_dataset`)도 rerun 을 백엔드로 씁니다. 즉 ①이 같은 화면입니다.
LeRobot **데이터셋 포맷으로의 변환**은 학습 파이프라인에 물릴 때(Stage 1+,
데이터 컴파일러의 출력 타깃 후보) 의미가 있으며, 지금의 원시 QC 분석에는
①~③ 이 적합합니다. 필요 시 canonical→LeRobotDataset 변환기를 추가할 수
있습니다.

변환된 에피소드는 스트리밍 수집분과 **완전히 동일한 형식**입니다 — 다만
`clock_sync.json` 의 method 가 `single_device` 입니다 (단일 기기 기록이라
클럭 동기가 필요 없다는 표시. ENV-B 는 오프셋 보정을 생략하면 됩니다).

---

## 6. 규칙 요약 (꼭 기억할 3가지)

1. **에피소드 = XR 세션.** Enter AR 이 시작이고, 세션 종료가 저장입니다.
   세션에 들어가지 않으면 아무것도 기록되지 않습니다.
2. **카메라는 수동 시작.** 세션 들어가기 전에 §4 [Start camera streaming].
   세션 종료 요약에서 `cam=` 숫자를 반드시 확인하세요.
3. **오프라인 중 새로고침 금지.** 페이지가 죽으면 USB 재연결 +
   serve_client 재실행으로 다시 열 수 있고, 데이터(OPFS)는 남아 있습니다.

---

## 7. 트러블슈팅

### 7.1 오프라인 중 페이지가 닫힘/새로고침됨
데이터는 브라우저 내부 저장소(OPFS)에 안전합니다. USB 를 다시 연결하고
PC 에서 `python3 -m tools.serve_client --adb` → 헤드셋에서
`http://localhost:8443/?mode=local` 재접속 → §5 목록에 그대로 있습니다.

### 7.2 세션 요약에 frames=0
Enter AR 을 안 눌렀거나 즉시 종료된 경우입니다. 스트리밍 모드와 같은
원리 — pose 는 immersive 세션 중에만 나옵니다. 재수집하세요.

### 7.3 [내보내기] 를 눌러도 다운로드가 안 됨
- 브라우저의 "여러 파일 다운로드" 허용을 거부했는지 확인 (사이트 설정에서
  재허용)
- 대용량(수백 MB)에서 실패하면: USB 연결 후 `?mode=both` 로 재수집하거나,
  개발팀에 adb pull 반출을 요청하세요 (알려진 검증 항목 — PoC 체크리스트 ③)

### 7.4 카메라가 도중에 죽음 (cam HUD 에 track_ended)
다른 앱/탭이 카메라를 가져간 경우입니다 (Quest 는 한 번에 한 사이트만
카메라 사용 가능). 다른 탭을 닫고 §4 Probe → Start 를 다시 누르세요.
이미 기록된 부분까지는 저장되어 있습니다.

### 7.5 수집 중 브라우저가 죽음(크래시)
1초 주기로 디스크에 내려쓰므로 직전 데이터까지 살아 있습니다. 브라우저
재실행 → §5 반출 → 임포트하면 절단 경고와 함께 정상 변환됩니다.

### 7.6 헤드셋을 벗으면 기록이 멈춤
정상입니다 — 벗으면 근접 센서로 슬립되어 트래킹이 중단됩니다. 에피소드
사이 휴식은 세션을 종료(저장)한 뒤 하세요.

### 7.7 임포트에서 "번들을 찾지 못함"
파일명이 `*.pose.a2.jsonl[.gz]` 패턴인지 확인하세요. MTP 복사 중 이름이
바뀌었으면 원래 이름으로 되돌리면 됩니다 (세 파일의 접두사 = 에피소드 ID
가 같아야 짝지어집니다).

### 7.8 QC 에 tracking_reset 경고/실격이 뜸
- **경고 ("유예 내, 초기 정착 리셋")**: 세션 시작 직후 런타임이 좌표계를
  정착시키며 발생하는 정상 패턴 — 에피소드는 통과이며, 변환 데이터를 쓸 때
  경고에 표시된 "이전 N프레임"만 건너뛰면 됩니다.
- **실격 (시작 2초 이후 리셋)**: 시연 도중 좌표계가 튄 것 — 재수집하세요
  (R4). 헤드셋을 벗었다 쓰거나 Meta 버튼 길게 눌러 재센터링하면 발생합니다.
  **수집 중에는 재센터링 금지.**

### 7.9 손 추적이 거의 안 잡힘 (wrist valid 가 낮음)
컨트롤러를 손에 들고 있으면 핸드 트래킹이 켜지지 않습니다. Enter AR 후
**컨트롤러를 내려놓으면** 1~2초 안에 손 추적으로 자동 전환됩니다. 시연
내내 손이 헤드셋 시야 안에 있어야 합니다. 세션 종료 요약과 임포트 후
`inspect_episode` 의 wrist valid 값(0.9 이상이 정상)으로 확인하세요.

### 7.10 배터리/발열
카메라를 켠 MR 수집은 실질 1~1.5시간입니다. 긴 캠페인은 30분 에피소드
사이에 휴식(발열 완화)을 두거나 충전하며 진행하세요. 30분 이상 연속
기록의 안정성은 PoC 체크리스트 ② 로 실측 예정입니다.

---

## 8. 자주 쓰는 명령 모음 (PC)

```bash
# 페이지 서빙 (사전 준비/재접속 시)
python3 -m tools.serve_client --adb

# 일괄 임포트 + 결과 판정
python3 -m tools.import_episode ~/캡처_0719 --out data/episodes

# 에피소드 훑어보기 (요약만)
python3 -m tools.inspect_episode data/episodes/episode_... --show-summary-only

# 전체 에피소드 QC 일괄 판정
for d in data/episodes/episode_*; do
  python3 -m host.qc $d > /dev/null && echo "PASS $d" || echo "FAIL $d"
done
```

## 9. 첫 실기 검증 시 (PoC 체크리스트)

최초 도입 시 아래 5항을 순서대로 확인하고 결과를 기록하세요
(상세: USER_GUIDE §8):

- [ ] ① USB 뽑고 5분 세션 → 반출 → MTP → 임포트 → QC PASSED (완전 오프라인 루프)
- [ ] ② 30분 소크 ×2 — cam 패킷 레이트가 끝까지 유지되는지, 발열/배터리 기록
- [ ] ③ 500MB+ 반출 성공 여부 + 복사 후 파일 크기 대조
- [ ] ④ 세션 중 브라우저 강제 종료 → 복구 임포트
- [ ] ⑤ `?mode=both` 로 같은 세션 스트리밍/로컬 동시 기록 → 두 에피소드 QC 비교
