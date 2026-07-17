# Stage 0 마스터 스펙 — 캡처·시뮬 인프라 구축 (4주)

> 본 문서는 두 개의 독립 Docker 환경(ENV-A: Galaxy XR 캡처, ENV-B: Isaac Lab 시뮬)에서
> 각각 Claude Code로 개발을 진행하기 위한 공통 계약(contract) 문서다.
> 각 환경의 상세 스펙은 `01_SPEC_CAPTURE_APP.md`, `02_SPEC_ISAACLAB_ENV.md` 참조.
> **두 환경이 공유하는 유일한 인터페이스는 "에피소드 데이터 스키마"이며, 본 문서가 그 정의의 원본이다.**

---

## 0. Stage 0의 목표 (한 문장)

Galaxy XR로 사람의 실물 작업 시연(손목/핸드 pose, 영상, 타임스탬프)을 기록하고,
그 기록을 Isaac Lab의 UR10e+DG-5F 환경에서 불러와 좌표계 정합 후 kinematic 재생이
가능함을 증명한다. (물체 추적·RL·힘 라벨은 Stage 1 이후 — Stage 0 범위 아님)

**Stage 0 Go/No-Go 기준: XR 기록 → 시뮬 좌표계 정합 오차가 정량화되어 보고될 것.**

---

## 1. 설계 원칙 (두 환경 공통 — 코드 작성 시 항상 준수)

이 원칙들은 선행 조사(UMI, Sunday, DexTrack, Human2Sim2Robot 등)에서 도출된 것으로,
위반 시 Stage 1 이후 전체가 재작업된다.

### P1. 원시 데이터 무손실 보존 (Raw First)
- 캡처된 모든 스트림(pose, 영상, 이벤트)은 가공 없이 원본 그대로 저장한다.
- 상대 좌표 변환, 필터링, 리샘플링 등 파생 데이터는 별도 파일로 저장하며
  원본을 덮어쓰지 않는다. 파생 데이터에는 생성 파라미터를 메타데이터로 기록한다.
- 이유: 표현 방식(상대/절대, 회전 파라미터화)은 학습 시점에 결정한다.
  원본이 없으면 재가공이 불가능하다.

### P2. 절대 pose 저장, 상대 표현은 학습 시 계산
- 저장 포맷의 pose는 임의 월드 프레임 W(헤드셋 SLAM 원점) 기준 **절대 SE(3)**로 저장한다.
- 학습에 쓰는 상대 표현 `T_t^{-1} · T_{t+k}`는 로더에서 계산한다.
- 수학적 근거: 상대 표현은 좌표 원점 선택 G에 불변
  (`(G·T_t)^{-1}·(G·T_{t+k}) = T_t^{-1}·T_{t+k}`).
  따라서 W가 세션마다 달라도 무방하나, **세션 내에서는 W가 일관되어야 한다**
  (트래킹 리셋 발생 시 이벤트로 기록 — P5 참조).

### P3. 모든 샘플에 단조 증가 타임스탬프 (ns)
- 각 디바이스의 monotonic clock 기준 nanosecond 타임스탬프를 모든 샘플에 부여한다.
- 이기종 디바이스 간(헤드셋 ↔ 호스트 PC) 클럭 오프셋은 세션 시작 시
  왕복 지연 측정(NTP-like handshake, ZMQ ping-pong 중앙값)으로 추정해
  `clock_sync.json`에 기록한다. 후보정 방식이며 실시간 동기화는 요구하지 않는다.
- 이유: UMI의 latency 보상은 "관측을 타임스탬프로 정렬"이 전제다.
  기록-후-재생 구조에서는 수집 시 지연이 문제가 아니지만, 정렬 불가능한
  데이터는 폐기 대상이 된다.

### P4. 손 추적은 신뢰도와 함께 기록 (접촉 구간 열화 대비)
- 핸드 조인트에는 트래킹 신뢰도/유효성 플래그를 반드시 함께 저장한다.
- 파지 순간 손 추적이 열화되는 것은 알려진 한계이며, Stage 2에서
  물체 궤적을 1차 라벨, 손을 soft guide로 쓰는 설계의 전제가 이 플래그다.
- 신뢰도 필드가 비어있는 에피소드는 QC에서 실격 처리한다.

### P5. 이벤트 스트림
- 트래킹 리셋/손실, 사용자 마커(에피소드 시작/종료/실패 표시), 클럭 동기 이벤트를
  타임스탬프와 함께 `events.jsonl`에 기록한다.

### P6. 장면 정합용 fiducial 필수
- 모든 캡처 세션의 작업대에 AprilTag 보드(tag36h11, ID·크기 고정, 아래 §3)를 배치한다.
- 이것이 XR 월드 프레임 ↔ 시뮬 장면 프레임 정합(registration)의 앵커다.
- 산업 데이터 수집 단계에서 마커 사용은 허용된다(배포 정책은 마커 무관).

### P7. 다양한 초기 조건 프로토콜 (수집 규약)
- 에피소드마다 시연자의 시작 위치/접근 각도를 의도적으로 변화시킨다.
- 관측 조건부 정책은 "초기 관측이 학습 분포 안"일 때만 성립하므로,
  항상 같은 자세로 시작하는 습관은 데이터셋 결함이 된다.
- 캡처 앱은 에피소드 시작 시 랜덤 시작 힌트(예: "왼쪽 45도에서 접근")를
  표시하는 기능을 포함한다(선택 구현, W3).

---

## 2. Canonical Episode Schema v1 (두 환경의 계약)

### 2.1 디렉토리 구조 (에피소드 = 1 디렉토리)

```
episode_{YYYYMMDD}_{HHMMSS}_{shortid}/
├── metadata.json          # 필수. 스키마 버전, 세션/디바이스 정보, task 라벨
├── clock_sync.json        # 필수. 디바이스 간 클럭 오프셋 추정 결과
├── poses/
│   ├── head.parquet       # 필수. 헤드셋 pose (W 기준 절대)
│   ├── wrist_left.parquet # 필수. 좌 손목 pose
│   ├── wrist_right.parquet# 필수. 우 손목 pose
│   ├── hand_left.parquet  # 필수. 좌 핸드 조인트 (per-joint pose + 신뢰도)
│   └── hand_right.parquet # 필수. 우 핸드 조인트
├── video/
│   ├── ego_main.mp4       # 목표(§리스크 R1). 에고센트릭 영상
│   └── ego_main_ts.parquet# 프레임별 타임스탬프
├── events.jsonl           # 필수. P5 이벤트
├── grasp.parquet          # 필수. 파지 상태 신호 (pinch strength 등)
├── registration/
│   └── apriltag_obs.parquet # W3부터. 영상에서 검출된 태그 pose 관측
└── derived/               # 파생 데이터 전용 (원본 불변 — P1)
    └── ...
```

### 2.2 pose parquet 공통 컬럼

| 컬럼 | 타입 | 설명 |
|---|---|---|
| t_ns | int64 | 디바이스 monotonic timestamp (ns) |
| px, py, pz | float64 | 위치 (m), 프레임 W 기준 |
| qx, qy, qz, qw | float64 | 회전 쿼터니언 (정규화, w-last) |
| valid | bool | 해당 샘플 트래킹 유효 여부 |
| confidence | float32 | 0.0–1.0, 미제공 디바이스는 valid만 채우고 NaN |

- hand_*.parquet은 위 컬럼에 `joint_id`(int8, WebXR 25-joint 규약 순서) 추가.
- 좌표계: 우수(오른손) 좌표계, 미터, WebXR 'local' reference space를 W로 사용.

### 2.3 metadata.json 필수 필드

```json
{
  "schema_version": "1.0",
  "episode_id": "...",
  "task_label": "pick_and_place | key_insertion | valve | freeform",
  "device": {"model": "Galaxy XR", "os": "...", "app_version": "..."},
  "capture_env": "ENV-A git commit hash",
  "operator_id": "anonymized id",
  "start_hint": "P7 랜덤 시작 힌트 (있을 경우)",
  "notes": ""
}
```

### 2.4 공유 파이썬 패키지 `canonical_schema`

- 위 스키마의 reader/writer/validator를 담은 **순수 파이썬 패키지**
  (의존성: numpy, pandas, pyarrow만. Isaac/XR 의존 금지 — 양쪽 Docker에서 설치 가능해야 함).
- 저장 위치: 별도 repo 또는 monorepo `libs/canonical_schema`, 두 환경에서 pip install -e.
- 핵심 API:
  - `Episode.load(path) -> Episode` / `Episode.validate() -> QCReport`
  - `episode.resample(stream, hz)` — 타임스탬프 기반 보간 (파생, P1 준수)
  - `episode.relative_chunk(stream, t, horizon) -> np.ndarray` — P2의 상대 표현 계산
  - `QCReport`: 샘플 드랍률, 트래킹 손실 구간, 지터(연속 pose 차분 통계), 신뢰도 분포
- **이 패키지가 W1 최우선 산출물이며, 양 환경 개발이 이것에 의존한다.**

---

## 3. AprilTag 보드 규약 (정합 앵커)

- 패밀리 tag36h11, 태그 4개(ID 0–3), 각 변 60mm, A3 보드에 고정 배치(레이아웃 SVG 포함).
- 보드 좌표계 원점 = ID 0 태그 중심, 보드 평면 = XY. 이 프레임을 **Task Frame T**로 정의.
- ENV-A: 녹화 영상에서 태그 검출 → `T_W_tag` (W 기준 태그 pose) 기록.
- ENV-B: 시뮬 장면에 동일 보드 USD 배치 → `T_S_tag` (시뮬 프레임 S 기준) 알려짐.
- 정합 변환: `G = T_S_tag · T_W_tag^{-1}` → XR 기록의 모든 pose를 `G·T`로 시뮬에 사상.
- **Stage 0 종료 지표가 이 정합의 잔차다** (§5 통합 검증).

---

## 4. 주간 스케줄 (4주, 두 환경 병렬)

| 주차 | ENV-A (캡처) | ENV-B (Isaac Lab) | 공통 |
|---|---|---|---|
| W1 | WebXR pose 로깅 클라이언트 + ADB reverse/ZMQ 스트리밍 (기 검증 워크플로우 재사용) → 호스트 수신 확인 | Docker + Isaac Lab 기동, UR10e 로드, DG-5F URDF→USD 변환 착수 | `canonical_schema` 패키지 v0 (writer/reader/validator) |
| W2 | 호스트 recorder(스키마 기록), 세션 매니저(시작/종료/이벤트), QC 리포트 | UR10e+DG-5F 결합 USD 완성, differential IK로 EE 목표 추종 데모, joint limit/자기충돌 설정 | 스키마 v1 동결(freeze), 샘플 에피소드 교환 |
| W3 | 영상 확보 경로 확정(리스크 R1 결정), AprilTag 검출 파이프라인, 클럭 동기, 시작 힌트(선택) | 에피소드 로더 + G 정합 적용 + kinematic feasibility 필터(도달성/IK 수렴/joint limit) + 재생 뷰어 | 태그 보드 인쇄·설치, 정합 리허설 |
| W4 | 실물 pick&place 5 에피소드 캡처(P7 준수), QC 통과분 인계 | 5 에피소드 재생, 정합 잔차·feasibility 리포트 자동 생성 | **통합 검증(§5) → Go/No-Go 리뷰** |

---

## 5. Stage 0 통합 검증 (Definition of Done)

아래 전부 충족 시 Stage 0 완료:

1. `canonical_schema` validator를 100% 통과하는 실캡처 에피소드 ≥ 5개
   (pick&place, 시작 조건 다양화 P7 준수, QC 리포트 첨부).
2. ENV-B에서 5개 에피소드 모두 로드 → G 정합 → 손목 궤적을 EE 목표로 하는
   kinematic 재생이 실행되고, 에피소드별 리포트가 자동 생성될 것:
   - 정합 잔차: 태그 재투영 오차(px) 및 태그 pose 잔차(mm/deg)
   - feasibility: 도달 불가/IK 발산/joint limit 위반 샘플 비율
   - 궤적 통계: 속도/가속 분포 (실행 가능성 참고치)
3. 클럭 오프셋 추정 재현성: 동일 세션 3회 측정 편차 보고.
4. 리스크 R1(영상 경로)에 대한 결정 문서(ADR) 작성 완료.
5. 위 결과를 1페이지 Gate 리뷰 문서로 정리 (다음 단계: Stage 1 물체 추적 착수 판단).

주의: Stage 0에서는 "재생 성공률" 자체를 목표로 하지 않는다. 손 시연 궤적이
로봇 workspace를 벗어나는 것은 정상이며(사람 팔 ≠ UR10e), 그 비율을 **측정**하는
것이 목표다. 이 측정치가 Stage 2의 유도 강도 설계 입력이 된다.

---

## 6. 리스크 레지스터 (Stage 0 관련만)

| ID | 리스크 | 영향 | 대응 |
|---|---|---|---|
| R1 | Galaxy XR passthrough 카메라 영상의 앱 접근이 OS 정책상 제한될 가능성 | 에고센트릭 영상 부재 → Stage 1 물체 추적 불가 | W3에 3안 비교 후 ADR로 결정: ① 네이티브 Android XR 앱 카메라 API, ② ADB 화면 녹화(scrcpy, 합성 영상임에 유의), ③ 외부 RGB(-D) 카메라(체스트/삼각대 RealSense) + 타임스탬프 동기. ③은 확실한 폴백이며 FoundationPose에 depth 활용 이점 |
| R2 | WebXR pose 주파수/지터가 기대(60–90Hz) 미달 | 참조 궤적 품질 저하 | W1에서 즉시 실측, QC 지표화. 미달 시 native OpenXR 앱 전환 판단 |
| R3 | DG-5F 공식 URDF 부재/품질 문제 | ENV-B 일정 지연 | 제조사(Tesollo) 자료 확인 → 부재 시 CAD 기반 URDF 제작 태스크 추가(+1주 버퍼) |
| R4 | 트래킹 리셋으로 세션 내 W 프레임 불연속 | 에피소드 오염 | P5 이벤트로 검출, 리셋 걸친 에피소드는 QC 실격 |

---

## 7. Claude Code 실행 지침 (양 환경 공통)

- 각 환경 repo 루트에 본 문서와 해당 환경 스펙을 두고, CLAUDE.md에서 참조시킬 것.
- 태스크는 스펙의 체크리스트 단위로 지시하고, 각 태스크 완료 조건은
  "테스트 통과"로 정의되어 있으므로 테스트를 먼저 읽고 구현하게 할 것.
- 스키마 변경이 필요해 보이는 경우 임의 변경 금지 — 본 문서 개정 후 양 환경 동기화.