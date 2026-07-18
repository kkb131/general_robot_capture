# 헤드셋 단독(standalone) 데이터 수집 타당성 조사

작성: 2026-07-18. 질문: PC 연결 없이 VR 헤드셋(Quest 3 / Galaxy XR)에서 직접
수집하고, 파일을 나중에 USB 로 PC 에 옮기는 방식이 가능한가? 난이도는?

**결론: 가능하다 (5개 경로 모두 feasible). 난이도 2~3/5.**
조사 방법: 경로별 병렬 웹 리서치(2025-26 최신 공식 문서 기준) 후 핵심 주장
15건 적대적 검증. 아래 표기 [CONFIRMED]/[UNCERTAIN]/[REFUTED] 는 검증 판정.

---

## 경로 비교

| 경로 | 난이도 | 공수 (1인) | 커버리지 | 비고 |
|---|---|---|---|---|
| ① WebXR 오프라인 (기존 capture.js 확장) | 3/5 | **PoC 2-3일, 완성 1.5-2주** | Quest pose+캠, Galaxy XR pose(캠 미확인) | 재사용률 최고 — 권장 1단계 |
| ② Quest 네이티브 (OpenXR NDK/Kotlin) | 3/5 | 프로토 2-3주, v1 4-6주 | Quest 전용 | 카메라 품질 최고 (1280×960@60 + intrinsics) |
| ③ Galaxy XR 네이티브 (Jetpack XR) | 3/5 | 2-4주 | Galaxy XR 전용 | 표준 Android 지식 대부분 통용 |
| ④ Unity 크로스플랫폼 | 3/5 | 6-8주 (양 기기) | 둘 다 | 코드 공유 80-85%, 카메라만 분기 |
| ⑤ 데이터 체인 (온디바이스 포맷→PC 임포터) | 2/5 | 2-3주 | 공통 기반 | ①~④ 어디든 필요한 공통 작업 |

## 핵심 판정 사항

### 성립을 뒷받침하는 확정 사실

- **Quest 카메라(PCA)**: HOS v74+ 에서 표준 Camera2 로 passthrough 카메라 접근
  공식 지원. 현행 문서 기준 1280×960(v83+ 1280×1280) **60Hz**, 지연 20-40ms,
  GPU 오버헤드 카메라당 1-2%, **카메라 intrinsics + 렌즈 pose 메타데이터 제공**
  (우리 getUserMedia 800×600@30 대비 품질 업그레이드 — Stage 1 FoundationPose 에 유리).
  출시 초기(2025-03) 30fps 보도는 구식 정보로 판정.
  https://developers.meta.com/horizon/documentation/native/android/pca-native-overview/
- **Quest MediaCodec mp4 인코딩** [CONFIRMED(간접)]: 1차 공식 문서는 없으나
  커뮤니티 실증 + 공식 진술 간접 근거로 "동작 가능성 매우 높음" — 기술적 막힘 아님.
- **USB 반출 양 기기 확정** [CONFIRMED]:
  - Quest: MTP 공식 지원, **개발자 모드 불필요** (헤드셋 내 Allow 프롬프트만).
    USB3 마운트 시 300-400MB/s 보고 → 30분 에피소드(1.2-2.3GB) 수 초~수십 초.
  - Galaxy XR: Samsung 공식 문서에 MTP Host 절차 명시. 단 **USB-C 포트는
    데이터 전용(충전 불가)** — 전송 중 배터리 소모 유의.
  - 주의: Android 12+ 는 `Android/data` 가 MTP 에서 안 보임 → 앱은
    **MediaStore 공용 저장소(Movies/Documents)** 에 기록해야 함.
- **클럭 동기가 아예 사라짐**: 단일 기기 기록이므로 PC-헤드셋 오프셋/드리프트
  추정(A4) 자체가 불필요. OpenXR XrTime ↔ CLOCK_MONOTONIC 변환 확장
  (XR_KHR_convert_timespec_time)이 **Quest·Android XR 양쪽 런타임 지원 확정**
  [CONFIRMED] — pose·카메라를 단일 monotonic 시간축으로 기록 가능.
  (Camera2 SENSOR_INFO_TIMESTAMP_SOURCE 도메인 1회 확인만 남음)
- **hand tracking**: 양 기기 모두 OpenXR XR_EXT_hand_tracking **26 joints**
  (기존 WebXR 25 joints 와 매핑 필요 — +palm joint). Quest 는 매니페스트로
  기저 트래킹 30→60Hz 상향 가능(발열 증가), 앱 프레임레이트(72-90Hz)로 예측
  보간 샘플링. Galaxy XR 은 Jetpack XR(androidx.xr.arcore, 2026-07 beta01)
  StateFlow 로 수신 — 갱신율 미공개, 실측 필요.
- **배포**: Quest 는 조직 인증+2FA+개발자 모드 후 apk 사이드로드.
  Galaxy XR 은 개발자 모드 없이도 사이드로딩 가능 (Meta 보다 개방적).

### 남은 불확실성 (실기에서만 판정 가능)

- [UNCERTAIN] **30분+ 연속 녹화 열 안정성** — 모든 경로 공통 최대 리스크.
  Quest 3 는 MR 캡처+인코딩 병행 시 열 여유가 작다는 연구 보고(무거운 워크로드
  기준)가 있고, 우리 시나리오(경량 렌더+캡처 전용)의 직접 실측은 전무.
  1주차 소크테스트(30분 연속 × 3회) 필수. 유선 급전(45W)으로 완화 가능.
- [UNCERTAIN] immersive 세션 + 카메라 스트림 + 인코딩 병행의 실효 fps.
- [UNCERTAIN] **Galaxy XR Camera2 ID 0 실증 공백** — Google 공식 발표(world
  카메라 = camera_id 0, CAMERA 권한)는 있으나 출시 실기에서의 서드파티 성공
  보고를 못 찾음. 1-2일 스파이크 앱으로 최우선 확인 필요.
- [UNCERTAIN] (경로① 한정) immersive 중 MediaRecorder 인코딩 지속 —
  카메라 트랙 생존은 우리가 실측했으나 인코딩 지속은 미검증. 아키텍처상
  canvas 스로틀링과 무관(미디어 파이프라인)하나 Quest 실증 사례 전무.
  실패 시 WebCodecs VideoEncoder 대체 경로 존재 (+3-5일).
- [UNCERTAIN] (경로① 한정) 수백 MB Blob 의 a[download] 반출 — 실패 시
  반출 시점에 어차피 USB 연결하므로 adb reverse + HTTP 업로드 폴백 가능
  (기존 bridge 인프라 재사용).
- [REFUTED 주의] 브라우저 storage quota "수십 GB 표시" 기대 —
  Chrome 133+ 는 estimate() 가 항상 "usage+10GiB" 를 반환(보고값 고정).
  단 실제 enforced quota 는 디스크의 ~60% 라 **실저장은 문제없음**.
  quota 표시값으로 잔여 공간을 판단하는 UI 를 만들면 안 됨.

### 용량/운영 감각

- 30분 에피소드 ≈ pose 240-270MB(float32 binary) + 영상 0.9-1.8GB(H.264)
  = **합계 1.2-2.3GB** → Quest 3 128GB 로도 40+ 에피소드, Galaxy XR 256GB 여유.
- 트래킹은 **착용 + 포그라운드 immersive 앱**에서만 동작 (벗으면 근접센서 슬립).
- 실시간 모니터링 부재가 단독 수집의 구조적 약점 — 30분 에피소드가 통째로
  불량(트래킹 유실/카메라 정지)임을 사후에야 발견할 위험. 온디바이스 상태
  HUD(수신 Hz/드랍 카운트) + 에피소드 종료 시 온디바이스 간이 QC 필수.

## 권장 전략 (단계적)

**1단계 — WebXR 오프라인 모드 (PoC 2-3일 → 완성 1.5-2주)**
기존 capture.js 에 "로컬 기록 모드"를 추가: WS 송신 대신 OPFS(워커
SyncAccessHandle, 1-5초 주기 crash-safe flush)에 기록 + MediaRecorder 로
영상 저장 → 에피소드 종료 시 Downloads 폴더로 반출 → USB MTP 로 PC 복사
→ **PC 임포터가 canonical_schema 로 변환** (검증/QC 파이프라인 그대로 재사용).
- 이미 실증된 자산(pose 90Hz, gUM 카메라) 위에 얹는 최소 변경 경로
- 페이지 서빙: PWA 설치(최초 1회만 네트워크) 또는 공개 호스팅.
  getUserMedia 는 secure context 필요 → 정식 인증서 https 호스팅이면
  Galaxy XR self-signed 문제도 없음
- PoC 에서 [UNCERTAIN] 3건(MediaRecorder 지속/Blob 반출/quota)을 전부 소거 가능

**2단계 — 필요 시 네이티브 앱 (Quest 4-6주, Galaxy XR 2-4주, 둘 다 Unity 6-8주)**
다음 요구가 생기면 전환: ① 카메라 품질(1280×960@60 + **intrinsics/렌즈 pose**
— Stage 1 물체 추적에 실질 이득), ② 26-joint + 고주파 핸드트래킹,
③ 장시간 안정성(브라우저 OOM 회피), ④ 운영 UX(컨트롤러 없이 시작/종료).

**공통 — PC 임포터 (경로⑤, 어느 경로든 필요)**
온디바이스는 parquet 불가(Arrow Java 가 Android 미지원) → length-prefixed
binary + events.jsonl + mp4 로 쓰고, PC 에서 `tools/import_episode.py`(신규)가
canonical_schema 에피소드로 변환. 임포터에서 25↔26 joint 매핑과 클럭 도메인
기록을 처리. 기존 validator/QC/inspect 도구는 무수정 재사용.

## 스트리밍(현행) 대비 트레이드오프

| | 현행 (PC 스트리밍) | 단독 수집 |
|---|---|---|
| 이동성 | USB 케이블 반경 | **완전 자유** (수집 장소 제약 없음) |
| 클럭 | A4 동기 필요 | **동기 자체가 불필요** |
| 영상 품질 | JPEG 800×600 재압축 | H.264 원본 (+네이티브면 intrinsics) |
| 실시간 QC | stop 즉시 판정 | 사후 발견 위험 → 온디바이스 HUD 필요 |
| 프레임 드랍 | WS/터널 병목 가능 | 로컬 기록이라 없음 |
| 운영 | 터미널 4개 | 헤드셋 단독 + 반출 절차 |

두 모드는 배타가 아님 — WebXR 경로는 같은 코드베이스에서 "스트리밍/로컬"
모드 토글로 공존 가능 (랩에서는 스트리밍+실시간 QC, 현장에서는 로컬).
