# ENV-A 스펙 — Galaxy XR 캡처 시스템 (Docker: capture-env)

> 전제: `00_STAGE0_MASTER_SPEC.md`의 원칙 P1–P7, 스키마 §2, 태그 규약 §3을 따른다.
> 기 검증 자산 재사용: Gate 1에서 검증된 Galaxy XR WebXR 호환성, USB-only ADB reverse
> 포트포워딩 워크플로우(무WiFi 랩 환경용)를 그대로 사용한다.

## A0. 시스템 구성

```
[Galaxy XR]                          [Host PC (Docker: capture-env)]
 WebXR 캡처 페이지 ── WebSocket ──▶ adb reverse tcp:8765 ──▶ bridge ──▶ ZMQ PUB
 (pose 60–90Hz,                                                     │
  pinch, events)                                                    ▼
                                                    recorder (ZMQ SUB) ──▶ episode dir
                                                    session_manager (CLI/TUI)
                                                    qc (validator + report)
[외부 카메라(R1-③ 채택 시)] ── USB ──▶ cam_recorder ──▶ video/ + ts
```

- 헤드셋 쪽은 정적 웹페이지(HTTPS 로컬 서빙) — 네이티브 앱은 R1 결정 전까지 만들지 않는다.
- Host 쪽은 전부 Python 3.11, Docker 단일 컨테이너. USB 장치 패스스루 필요
  (`--device`/udev: ADB, 외부 카메라).

## A1. Repo 구조 (Claude Code가 생성/유지)

```
capture-env/
├── CLAUDE.md                  # 본 스펙 요약 + 작업 규칙 참조
├── docker/Dockerfile          # python3.11-slim + adb + opencv + pyzmq + pyarrow
├── docker/compose.yaml
├── xr_client/                 # 헤드셋에서 열 정적 웹앱
│   ├── index.html
│   ├── capture.js             # WebXR 세션, pose 폴링, WS 송신
│   └── protocol.md            # WS 메시지 포맷 정의(아래 A2)
├── host/
│   ├── bridge.py              # WS 서버 → ZMQ PUB (수신 즉시 host t_ns 부착)
│   ├── recorder.py            # ZMQ SUB → canonical_schema writer
│   ├── session_manager.py     # 에피소드 시작/종료/이벤트/시작힌트(P7)
│   ├── clock_sync.py          # 오프셋 추정 (A4)
│   ├── cam_recorder.py        # R1-③ 채택 시: 외부 카메라 녹화 + ts
│   ├── apriltag_pipeline.py   # 영상 → 태그 pose 관측 parquet (W3)
│   └── qc.py                  # canonical_schema.validate 래핑 + HTML 리포트
├── tools/
│   ├── replay_viz.py          # 에피소드 3D 재생 뷰어 (rerun-sdk 권장)
│   └── serve_client.py        # xr_client HTTPS 로컬 서빙(자체서명 인증서)
├── tests/                     # pytest — 각 태스크의 완료 조건
└── pyproject.toml             # canonical_schema를 경로 의존성으로 포함
```

## A2. WS 메시지 프로토콜 (xr_client → bridge)

JSON Lines, 프레임당 1메시지:

```json
{"type":"frame","t_xr_ns":...,          // XR performance.now() 기반 ns 환산
 "head":{"p":[x,y,z],"q":[x,y,z,w]},
 "wrist":{"left":{...,"valid":true},"right":{...}},
 "hands":{"left":[{"j":0,"p":[...],"q":[...],"r":0.01},...25개],"right":[...]},
 "pinch":{"left":0.0,"right":0.87}}
{"type":"event","t_xr_ns":...,"name":"tracking_lost|tracking_reset|user_mark","detail":""}
{"type":"sync_pong","t_xr_ns":...,"nonce":"..."}
```

- WebXR `XRHand` 25조인트, `local` reference space(=W). radius `r`는 참고 저장.
- confidence: WebXR가 직접 제공하지 않으므로 valid(=joint pose 반환 여부) +
  프레임 간 불연속 휴리스틱(파생 단계에서 계산)으로 대체하고 스키마 confidence는
  NaN 허용(P4 각주로 기록).
- pinch: `wrist`–`index-tip` 거리 기반 연속값(0–1) — Stage 2에서 파지 신호 후보.

## A3. 태스크 목록 (순서대로, 각각 테스트가 완료 조건)

### T-A1. Docker 및 서빙 골격 (W1)
- [ ] Dockerfile/compose: adb 동작, USB 패스스루, 포트 8765/8443 노출
- [ ] `serve_client.py`: HTTPS 서빙(자체서명), 헤드셋 브라우저에서 접속 확인 절차 문서화
- 테스트: 컨테이너 내 `adb devices` 인식, `curl -k https://localhost:8443` 200

### T-A2. XR 클라이언트 pose 스트리밍 (W1)
- [ ] `capture.js`: immersive-ar(불가 시 immersive-vr) 세션, rAF 루프에서
      head/wrist/hand pose 추출, A2 프로토콜로 WS 송신
- [ ] 트래킹 손실 시 event 송신(P5)
- [ ] 화면에 송신 Hz·연결 상태 HUD 표시
- 테스트: 모의 WS 서버로 60초 수신 → 평균 Hz, 드랍률 로그 출력 스크립트
  (`tests/test_stream_stats.py`는 녹화된 fixture로 검증)

### T-A3. bridge + recorder (W2)
- [ ] `bridge.py`: 수신 즉시 `t_host_ns` 부착 → ZMQ PUB (topic: frame/event)
- [ ] `recorder.py`: SUB → 링버퍼 → 에피소드 종료 시 canonical_schema로 flush
      (poses/*.parquet, grasp.parquet, events.jsonl, metadata.json)
- [ ] 크래시 안전: 진행 중 데이터 주기적 부분 flush, 재시작 시 잔존물 복구/격리
- 테스트: 합성 스트림 1분 → validator 100% 통과 에피소드 생성

### T-A4. session_manager (W2)
- [ ] CLI/TUI: `start --task pick_and_place`, `stop`, `mark fail`, task 라벨·operator 입력
- [ ] P7 시작 힌트 생성·표시·metadata 기록 (`--hints on`)
- 테스트: 세션 3회 연속 수행 시 에피소드 디렉토리 3개, ID 충돌 없음

### T-A5. clock_sync (W3) — A4 절차 참조
- 테스트: 동일 조건 3회 오프셋 추정 편차 리포트 생성

### T-A6. 영상 경로 (W3) — 리스크 R1 결정 태스크
- [ ] 스파이크 3건 수행 후 ADR 작성:
      ① Android XR 네이티브 카메라 API 가용성 조사(문서·권한·프레임 접근)
      ② scrcpy/ADB 화면 녹화 검증(주의: 합성 UI 포함 영상 — 학습 관측으로 부적합,
         디버그용 한정 명시)
      ③ 외부 RealSense D435i(보유 자산) 녹화 + t_host_ns 프레임 스탬프
- [ ] 채택안 구현(기본 권고: ③을 W3에 구현하고 ①은 병행 조사 — ③은 depth 제공으로
      Stage 1 FoundationPose에 유리)
- 테스트: 60초 녹화 → 프레임 수와 ts parquet 행 수 일치, 드랍 리포트

### T-A7. apriltag_pipeline (W3)
- [ ] 채택된 영상에서 tag36h11 검출(pupil-apriltags), 카메라 내참 캘리브레이션 절차 포함
- [ ] 출력: `registration/apriltag_obs.parquet` (t_ns, tag_id, p, q, reproj_err_px)
- 테스트: 태그 보드 인쇄물 fixture 영상에서 4개 태그 전부 검출, 재투영 오차 통계 출력

### T-A8. QC + 뷰어 (W3–W4)
- [ ] `qc.py`: validator + 스트림 Hz/드랍/지터/트래킹손실 구간 HTML 리포트
- [ ] `replay_viz.py`: rerun으로 head/wrist/hand + (있으면) 영상 동기 재생
- 테스트: 실캡처 에피소드 1개에 대해 리포트·뷰어 무오류 실행

### T-A9. 실수집 캠페인 (W4)
- [ ] 실물 pick&place 5+ 에피소드 (P6 태그 보드 배치, P7 시작 다양화)
- [ ] QC 통과분을 ENV-B에 인계(공유 볼륨 또는 아카이브), 인계 목록 문서화

## A4. 클럭 동기 절차 (T-A5 상세)

1. session 시작 시 bridge가 `sync_ping{nonce}` 20회 송신, 클라이언트는 즉시
   `sync_pong{t_xr_ns, nonce}` 응답.
2. 왕복시간 RTT_i와 `t_host_send_i`, `t_host_recv_i`, `t_xr_ns_i`로
   offset_i = t_xr_ns_i − (t_host_send_i + RTT_i/2) 계산.
3. RTT 하위 50% 표본의 중앙값을 offset으로 채택, 분산과 함께 `clock_sync.json` 저장.
4. 외부 카메라(③) 채택 시 카메라 프레임은 host 클럭이므로 추가 동기 불필요.

## A5. 수집 시 주의사항 (운영 체크리스트 — README에 포함)

- 에피소드당 태그 보드가 영상에 최소 1회 이상 온전히 보이도록 시작/종료 시 보드 응시.
- 트래킹 리셋 이벤트 발생 에피소드는 현장에서 즉시 재촬영(R4).
- 손목 궤적이 향후 UR10e workspace(반경 약 1.3m)를 크게 벗어나는 과장 동작 자제 —
  단 P7의 다양화는 유지(모순 아님: 시작 pose 다양화 ≠ 궤적 극단화).
- 파지 순간 손이 물체를 완전히 가리는 각도를 피하는 습관(고개 각도) 권장 —
  강제는 아니며 QC 지표로만 관찰.