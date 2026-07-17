# ENV-B 스펙 — Isaac Lab UR10e + DG-5F 시뮬 환경 (Docker: sim-env)

> 전제: `00_STAGE0_MASTER_SPEC.md`의 원칙 P1–P7, 스키마 §2, 태그 규약 §3, DoD §5를 따른다.
> Stage 0 범위: 자산 구성 + 에피소드 재생/정합/feasibility 측정까지.
> RL·물체추적·GS렌더링·접촉력 로깅은 Stage 1–3 (단, 훅만 미리 마련 — B6 참조).

## B0. 버전 고정 (재현성 — 최우선 결정 사항)

- Isaac Sim / Isaac Lab: 컨테이너 이미지 태그를 W1에 확정하고 `VERSIONS.md`에 기록.
  이후 Stage 2에서 DexTrack 계열 코드 이식을 고려하므로, Isaac Lab 최신 안정판 권장.
- Python/PyTorch는 Isaac 이미지 내장 버전 사용(임의 업그레이드 금지).
- GPU: RTX 4090/5090 (보유). 헤드리스 실행 기본, 뷰어는 livestream/녹화로 확인.

## B1. Repo 구조

```
sim-env/
├── CLAUDE.md
├── docker/Dockerfile            # isaac-lab 베이스 + canonical_schema + 본 repo
├── docker/compose.yaml          # GPU, 공유 볼륨(/data/episodes ← ENV-A 인계)
├── VERSIONS.md
├── assets/
│   ├── ur10e/                   # Isaac 기본 자산 참조 경로 문서화
│   ├── dg5f/
│   │   ├── source/              # 제조사 원본(URDF/CAD) — 원본 불변(P1 준용)
│   │   ├── dg5f.usd             # 변환 산출물
│   │   └── CONVERSION.md        # 변환 절차·수정 내역 기록
│   ├── ur10e_dg5f.usd           # 결합 로봇 (마운트 변환 명시)
│   ├── tag_board/               # §3 규약 AprilTag 보드 USD (텍스처 포함)
│   └── scenes/table_basic.usd   # 작업대 + 보드 배치 기본 장면
├── src/simenv/
│   ├── robot_cfg.py             # ArticulationCfg: joint limits, drive gains, 자기충돌
│   ├── ik_controller.py         # differential IK 래퍼 (EE 목표 → joint 명령)
│   ├── episode_loader.py        # canonical_schema 로드 + 리샘플 + G 정합 적용
│   ├── registration.py          # T_W_tag 관측 ↔ T_S_tag → G 추정 (B4)
│   ├── feasibility.py           # 도달성/IK수렴/joint limit/자기충돌 필터 (B5)
│   ├── replay.py                # 재생 실행기 (kinematic) + 카메라 녹화
│   └── report.py                # 에피소드별 리포트(JSON+HTML) 생성
├── scripts/
│   ├── 01_convert_dg5f.py
│   ├── 02_demo_ik_teleop.py     # 키보드 EE 조작 데모(스택 검증용)
│   ├── 03_replay_episode.py     # --episode <dir> --report
│   └── 04_batch_report.py       # 인계분 전체 일괄 처리 (DoD §5-2 산출)
└── tests/                       # pytest (Isaac headless 기동 포함 smoke)
```

## B2. 로봇 자산 태스크

### T-B1. Docker + Isaac 기동 (W1)
- [ ] compose로 헤드리스 기동, 예제 씬 1프레임 렌더 저장 smoke test
- 테스트: `pytest tests/test_boot.py` — 기동·물리 1스텝·이미지 저장

### T-B2. DG-5F USD 변환 (W1–W2) — 리스크 R3 대상
- [ ] 제조사(Tesollo) URDF/CAD 확보 상태를 먼저 확인하고 결과를 CONVERSION.md에 기록
- [ ] URDF→USD 변환(Isaac urdf importer), 관절 축·리밋 검증(스펙시트 대조 표 작성)
- [ ] 충돌 메시: 시각 메시와 분리, convex 분해 단순화 버전 생성
      (주의: 시각-충돌 메시 불일치로 인한 관통 "겉보기" 현상은 정상 — 문서화)
- 테스트: 각 관절 리밋 왕복 스크립트에서 NaN/폭주 없음

### T-B3. UR10e+DG-5F 결합 (W2)
- [ ] 플랜지 마운트 변환(실물 도면 기준) 상수화, TCP 프레임 정의
      **TCP 정의는 canonical 데이터의 EE 기준점과 일치해야 하며 값 변경 시
      마스터 스펙 개정 절차를 따른다**
- [ ] `robot_cfg.py`: drive gain 초기값(위치제어), 자기충돌 활성화
- [ ] 손목 카메라 prim: TCP 대비 extrinsic을 설정 파일로 외부화
      (주의: 실기 카메라 마운트 확정 전이므로 "가변 파라미터"로 설계 —
      UMI 교훈: 손목 카메라 extrinsic은 시연-배포 정합의 핵심 변수)
- 테스트: `02_demo_ik_teleop.py`로 EE 6DoF 조작, 그리퍼 개폐 동작 확인

### T-B4. differential IK 컨트롤러 (W2)
- [ ] Isaac Lab DifferentialIKController 래핑: 입력 = W4 시점 기준 "장면 프레임 S의
      EE 목표 pose 시퀀스", 출력 = joint position 명령
- [ ] 특이점 근처 damping, 수렴 실패 플래그 반환(feasibility 입력)
- 테스트: 원호·직선 궤적 추종 오차 통계 산출 스크립트

## B3. 에피소드 재생 파이프라인

### T-B5. episode_loader (W3)
- [ ] canonical_schema로 로드 → 손목 스트림 선택(좌/우/양) → 지정 Hz 리샘플
- [ ] pose에 `G` 적용(등록 §B4 산출물) → 장면 프레임 S 궤적 생성
- [ ] 파생물은 episode `derived/`에 기록(P1): 사용 파라미터 포함
- 테스트: ENV-A 샘플 에피소드(W2 교환분) round-trip 무손실 검증

### T-B6. registration (W3) — 마스터 §3 구현
- [ ] 입력: `registration/apriltag_obs.parquet`(W 기준 태그 관측), 장면의 `T_S_tag`
- [ ] 다관측 평균화(회전은 쿼터니언 평균), `G` 추정 + 잔차(mm/deg) 산출
- [ ] 검증 유틸: 정합 후 태그 pose 잔차, (영상 있으면) 재투영 오차
- [ ] 상대 표현 불변성 실증 테스트 포함: 임의 G'를 곱해도
      `relative_chunk` 결과가 불변임을 수치로 확인(마스터 P2의 실코드 검증)
- 테스트: 합성 데이터(알려진 G) 복원 오차 < 1e-6, 노이즈 주입 시 잔차 보고

### T-B7. feasibility 필터 (W3)
- [ ] 샘플 단위 판정: (a) 도달성(IK 해 존재), (b) IK 수렴 여부/오차,
      (c) joint limit 여유, (d) 자기충돌, (e) 속도/가속 한계 초과
- [ ] 에피소드 요약: 각 사유별 위반 비율, 최장 연속 유효 구간
- [ ] **판정만 하고 수정하지 않는다** — Stage 0은 측정 단계. 궤적 클리핑/스케일링
      등 보정은 Stage 2 유도 강도 설계의 입력이므로 여기서 구현 금지
- 테스트: 의도적으로 workspace 밖 궤적 fixture에서 위반이 정확히 검출

### T-B8. replay + report (W3–W4)
- [ ] kinematic 재생(물리 접촉 상호작용은 Stage 1 이후 — 로봇만 구동, 씬은 정적)
- [ ] 손목 카메라·외부 카메라 시점 mp4 녹화
- [ ] `report.py`: DoD §5-2의 3개 섹션(정합 잔차 / feasibility / 궤적 통계)
      JSON + HTML 자동 생성
- [ ] `04_batch_report.py`: `/data/episodes` 전체 순회 → 종합 표
- 테스트: 샘플 에피소드 1개 end-to-end 30초 내 무오류(렌더 제외 헤드리스 모드)

## B4. Stage 1+ 대비 훅 (Stage 0에서는 인터페이스만)

- [ ] contact 센서 활성화 지점 주석 및 설정 스텁 (Stage 3 힘 라벨용):
      Isaac Lab ContactSensor를 그리퍼 핑거·TCP에 붙일 위치 정의만
- [ ] 삽입류 대비 SDF collision 사용 후보 지점 문서화(키/자물쇠 자산 도입 시)
- [ ] 장면 자산 슬롯: `scenes/`에 key_cabinet, valve 자리(빈 USD + TODO)
- [ ] GS 렌더 치환 지점: 카메라 파이프라인에서 관측 소스를 추상화
      (mesh render ↔ 향후 GS/NuRec 스왑 가능하게 인터페이스 분리)

## B5. 완료 기준 (ENV-B 단독)

1. `04_batch_report.py`가 인계 에피소드 5개에 대해 무인 실행 완료.
2. 정합 잔차, feasibility 비율, 궤적 통계가 리포트로 산출되고 수치가 재현 가능
   (동일 입력 2회 실행 결과 일치).
3. 재생 영상(손목 카메라 시점 포함)이 에피소드별로 저장.
4. VERSIONS.md, CONVERSION.md, TCP 정의 문서 완비.

## B6. 주의사항 (구현 시 반복 참조)

- **좌표 규약 단일화**: Isaac(USD)은 기본 Z-up, 스키마의 W는 WebXR 규약(Y-up).
  변환은 `registration.py` 한 곳에서만 수행하고 상수를 테스트로 고정할 것.
  (축 혼동은 이 파이프라인의 1순위 버그 원인)
- **리샘플은 파생**: 원본 타임스탬프 불균일을 로더에서 보간하되 원본 보존(P1).
- **재생 목표는 "성공"이 아니라 "측정"**: 사람 궤적이 로봇에 불가능한 것은
  예상된 결과다. feasibility 수치가 낮게 나와도 버그가 아니면 정상 산출물.
- **TCP·카메라 extrinsic은 설정 파일**: 하드코딩 금지. 실기 확정 전 가변 상태
  유지가 Stage 4 정합의 전제.