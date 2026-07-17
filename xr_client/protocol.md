# WS 메시지 프로토콜 (A2) — xr_client ↔ bridge

스펙 `docs/01 spec capture app.md` §A2 의 구현 정의. 파이썬 측 단일 정의처는
`host/protocol.py`, JS 측은 `capture.js`/`cam_capture.js` — 항상 함께 수정한다.

- 전송: WebSocket text frame, 메시지당 JSON 1개 (`ws://localhost:8765/ws`,
  adb reverse 터널). 페이지는 plain HTTP(8443) — localhost secure context
  예외로 WebXR/getUserMedia 동작 (Galaxy XR 은 self-signed HTTPS 거부,
  xr_teleop setup_issues §1.10-11).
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

## 5. /cam 바이너리 채널 (헤드셋 전면 카메라 — R1-①)

pose WS 와 **별도 WebSocket** `ws://localhost:8765/cam` (JPEG 대용량으로 인한
head-of-line 블로킹 방지). 클라이언트는 `cam_capture.js`, 서버 파싱은
`host/protocol.py` (`pack_cam_frame`/`parse_cam_frame`).

### BINARY 프레임 (클라이언트 → 호스트)

| offset | 타입 | 필드 |
|---|---|---|
| 0 | u8 | version = 1 |
| 1 | u8 | source (0=getUserMedia, 1=xr_camera_access, 255=fake) |
| 2 | u16 LE | seq (송신 프레임 카운터, wrap) |
| 4 | i64 LE | t_xr_ns |
| 12.. | bytes | JPEG |

- **t_xr_ns 클럭**: pose 와 같은 performance.now() 타임라인.
  - 기본 경로(**워커**, `cam_worker.js`): `ts_source: "videoframe_anchor"` —
    VideoFrame.timestamp(카메라 클럭 µs)를 첫 프레임에서 페이지 타임라인에
    앵커. 프레임 간 간격은 카메라 클럭 그대로, 절대 바이어스 ≤~50ms.
    Quest 3 실측: immersive 세션 중 메인스레드 인코딩이 0.3fps 로 붕괴
    (백그라운드 스로틀링) → MediaStreamTrackProcessor + Worker 로 회피.
  - 폴백 경로(메인스레드 rVFC, `?cam_pipeline=main`): `ts_source: "capture"`
    (`metadata.captureTime`) — 정밀하나 immersive 중 스로틀링됨.
  어느 경로든 pose·영상 정렬에 clock_sync 불필요 (외부 카메라 대비 이점).
  cam_config 의 `pipeline` 필드("worker"|"main")로 사용 경로 기록.
- bridge 는 수신 즉시 `t_host_ns` 부착 → ZMQ 3-part
  `[b"cam", meta_json{seq,t_xr_ns,t_host_ns,source,n_bytes}, jpeg]` →
  recorder 의 `HeadsetCamSink` 가 `video/ego_main.mp4` + `ego_main_ts.parquet`
  + `ego_main.meta.json`(clock:"xr") 기록.
- 배압: 클라이언트는 인코딩 1개 in-flight(초과분 드랍) +
  `ws.bufferedAmount > 2MB` 시 skip. 카운터는 cam_stats 로 보고.

### TEXT 메시지 (같은 /cam 소켓)

```json
{"type": "cam_config", "t_xr_ns": ..., "width": 800, "height": 600,
 "fps": 30, "ts_source": "capture", "label": "...", "settings": {...}}
{"type": "cam_stats", "t_xr_ns": ..., "sent": 300, "skip_inflight": 2,
 "skip_buffer": 0, "errors": 0}
```

bridge 가 event 토픽으로 재발행 → events.jsonl 에 기록. cam_config 는
sink 의 sidecar meta 필드가 된다.

### camera_probe 이벤트 (pose WS 경유 — T-A6 ADR 증거)

기능 탐지 결과. phase: `initial`(무권한) / `permission`(gUM 시도 후) /
`session_start` / `session_start+1s` / `session_end` / `track_mute` /
`track_ended`. 주요 필드: `secure_context`, `media_devices_api`,
`devices[{label}]`, `gum{ok, error_name(NotAllowed=정책|NotFound=부재|
NotReadable=점유), label, settings}`, `rvfc_supported`,
`capture_time_available`, `ts_source`, `xr_camera_access{...}`,
트랙 생존 상태(immersive 동시성 판별). recorder 는 start 이전의 최신
프로브를 캐시했다가 에피소드 events.jsonl 에 재기록하고
metadata.device.camera 로 요약한다.
