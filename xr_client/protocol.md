# WS 메시지 프로토콜 (A2) — xr_client ↔ bridge

스펙 `docs/01 spec capture app.md` §A2 의 구현 정의. 파이썬 측 단일 정의처는
`host/protocol.py`, JS 측은 `capture.js` — 세 곳은 항상 함께 수정한다.

- 전송: WebSocket text frame, 메시지당 JSON 1개 (`ws://localhost:8765/ws`,
  adb reverse 터널). wss 폴백: bridge `--ssl` + `?ws=wss://localhost:8765/ws`.
- 시간: `t_xr_ns` = 헤드셋 `performance.now()*1e6` (ns, **페이지 로드 기준
  monotonic** — epoch 이 리로드마다 리셋되므로 bridge 가 WS 연결마다 클럭
  동기를 재실행한다). bridge 는 수신 즉시 `t_host_ns`(호스트 monotonic ns)를
  부착해 ZMQ 로 중계한다.
- 좌표: WebXR `'local'` reference space = 월드 프레임 W (마스터 §2.2).
  우수 좌표계, 미터, 쿼터니언 w-last `[x,y,z,w]`.
  **`local-floor` 폴백 금지** — W 정의가 조용히 바뀐다.

## 1. frame (클라이언트 → 호스트, 매 rAF ≈ 60–90Hz)

```json
{"type": "frame", "t_xr_ns": 123456789000,
 "head":  {"p": [x,y,z], "q": [x,y,z,w]},
 "wrist": {"left":  {"p": [...], "q": [...], "valid": true},
           "right": {"p": null, "q": null, "valid": false}},
 "hands": {"left": [{"j": 0, "p": [...], "q": [...], "r": 0.008}, ... 25개],
           "right": null},
 "pinch":     {"left": 0.0, "right": 0.87},
 "pinch_raw": {"left": 0.171, "right": 0.104}}
```

- `wrist.<side>`: **항상 존재**. 미추적 시 `p/q=null, valid=false`
  (recorder 는 wrist 행을 항상 기록, NaN + valid=false — clarification #4).
- `hands.<side>`: 손 입력소스 부재 시 `null`. 존재 시 WebXR 25조인트 배열
  (`j`=joint_id, 순서는 canonical_schema `JOINT_NAMES`). 개별 조인트의
  `getJointPose` 실패 시 해당 엔트리 `p/q/r=null`.
- `r`: 조인트 radius (m) — 참고 저장 (hand parquet `radius` 컬럼).
- `pinch`: `clamp((D_OPEN − d)/(D_OPEN − D_CLOSED), 0, 1)`,
  `d = |wrist − index-finger-tip|`, `D_OPEN=0.17`, `D_CLOSED=0.10`
  (스펙 A2 정의 — Stage 2 파지 신호 후보). `pinch_raw` = 원시 거리 d (m).

## 2. event (클라이언트 → 호스트, P5)

```json
{"type": "event", "t_xr_ns": ..., "name": "tracking_lost", "detail": {"phase": "begin"}}
```

| name | detail | 발생 조건 |
|---|---|---|
| `tracking_lost` | `{"phase": "begin"\|"end"}` (+fake client 는 `side`) | viewerPose null 연속 ≥10프레임 / 회복 |
| `tracking_reset` | `""` | refSpace `reset` 이벤트 — **에피소드 QC 실격(R4)** |
| `user_mark` | `{"via": "hud_button"\|"double_select", ...}` | HUD 버튼 또는 같은 손 select 2회 <600ms |

bridge 자체 생성 이벤트(ZMQ 단): `clock_sync`(추정치 detail), `client_hello`.

## 3. 클럭 동기 (A4)

```
bridge → client: {"type": "sync_ping", "nonce": "ab12cd34"}
client → bridge: {"type": "sync_pong", "t_xr_ns": ..., "nonce": "ab12cd34"}
```

- 클라이언트는 **수신 즉시** 응답 (다른 처리보다 t_xr_ns 스탬프 우선).
- bridge 는 WS 연결 직후 20회 + 60초 주기 재실행. RTT 하위 50% 중앙값 채택.
- 부호 규약: `t_host_ns = t_xr_ns - offset_ns`.
- crossOriginIsolated(serve_client 의 COOP/COEP 헤더) 시 performance.now()
  해상도 5µs — 미확보 시 100µs (동기 잔차에 반영, A4 중앙값이 흡수).

## 4. hello (클라이언트 → 호스트, WS open 직후)

```json
{"type": "hello", "t_xr_ns": ..., "ua": "...", "app_version": "capture.js/0.1"}
```

bridge 가 `client_hello` 이벤트로 변환 → recorder 가 metadata.device 에 반영.
