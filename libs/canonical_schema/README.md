# canonical_schema

Canonical Episode Schema v1 의 reader/writer/validator. **스키마 원본은
`docs/00 stage0 master spec.md` §2** 이며, 이 패키지는 그것을 코드로 옮긴 것이다.
순수 파이썬 (numpy, pandas, pyarrow만) — ENV-A(capture)/ENV-B(Isaac Lab) 양쪽에서
`pip install -e libs/canonical_schema` 로 설치한다.

## API 요약

```python
from canonical_schema import Episode, EpisodeWriter, validate, synthetic

ep = Episode.load("data/episodes/episode_20260717_120000_ab12cd")
report = ep.validate()                    # → QCReport (passed/errors/streams)
df = ep.resample("wrist_right", hz=30)    # 파생 (원본 불변, P1)
rel = ep.relative_chunk("wrist_right", t_ns, horizon=16, hz=30)   # P2 상대 표현

w = EpisodeWriter(root, metadata={...})
w.append_pose("head", t_ns, p, q, valid=True)
w.append_hand("hand_right", t_ns, joints7_25x7, valid25)
w.flush_partial()                         # 크래시 안전 부분 배출
path = w.finalize()

# 합성 데이터 (양 환경 테스트 공용)
p = synthetic.write_synthetic_episode(root, synthetic.SyntheticSpec(duration_s=10))
```

`relative_chunk` 인덱스 규약: 반환 (horizon,7)의 index i 는 `T_t^{-1}·T_{t+i·dt}`,
즉 **index 0 = 항등**. 학습 로더는 `[1:]` 슬라이스로 미래 상대 pose 를 얻는다.

## 스키마 Clarifications (마스터 §2 가 비워둔 세부 — 스키마 변경 아님)

마스터 문서 §7 에 따라 스키마 자체는 임의 변경하지 않는다. 아래는 마스터가
정의하지 않은 세부를 이 패키지가 확정한 것으로, 양 환경은 이 정의를 따른다.

1. **grasp.parquet 컬럼**: `t_ns:int64, pinch_left:float32, pinch_right:float32`.
   확장 컬럼 `pinch_raw_left/right:float32`(wrist–index-tip 원시 거리, m) 허용.
2. **hand_*.parquet 확장 컬럼**: `radius:float32` (A2 "r는 참고 저장") 허용.
   validator 는 필수 컬럼의 존재·dtype 만 검사하고 미지 컬럼은 허용한다.
3. **canonical 행 순서**: pose 는 `t_ns`, hand 는 `(t_ns, joint_id)` 오름차순.
   `EpisodeWriter.finalize()` 가 정렬을 보장한다.
4. **손 미추적 프레임 규약**: 해당 프레임의 hand 행은 **기록하지 않는다**.
   wrist 행은 항상 기록하되 `valid=false`(pose NaN). 손실 구간은 wrist validity
   와 hand 커버리지 gap 으로 QC 가 계산한다.
5. **clock_sync.json 형식**:
   ```json
   {"method": "ws_pingpong_A4",
    "sign_convention": "t_host_ns = t_xr_ns - offset_ns",
    "estimates": [{"offset_ns": ..., "n_total": 20, "n_used": 10,
                   "rtt_min_ns": ..., "rtt_p50_ns": ..., "offset_mad_ns": ...,
                   "method": "A4-v1"}, ...],
    "adopted": { ...estimates 중 최신... }}
   ```
   부호 규약: **`t_host_ns = t_xr_ns - offset_ns`** (offset = XR 클럭 − 호스트 클럭).
6. **confidence**: 컬럼 부재는 QC 실격(P4). 단 WebXR 은 신뢰도를 제공하지
   않으므로 **전량 NaN 은 허용**하고 QC note 로 기록한다(A2 각주).
7. **events.jsonl 행 형식**:
   `{"t_ns": int, "clock": "xr"|"host", "t_host_ns": int|null,
     "name": str, "detail": str|obj, "source": "xr_client"|"bridge"|"operator"|"recorder"}`
8. **metadata.json**: 마스터 §2.3 필수 필드 + `status`("completed"|"aborted"|
   "recovered"), 선택 `expected_hz`(QC drop-rate 기준), `start_hint`.
9. **registration/apriltag_obs.parquet**: `t_ns:int64, tag_id:int16,
   px..qw:float64, reproj_err_px:float32`. 관측 기준 프레임(카메라 vs W)은
   sidecar `apriltag_obs.meta.json` 에 기록 (외부 카메라 채택 시 T_cam_tag 임에 유의).
10. **video 다중 스트림 + 클럭 도메인**: `video/` 아래 스트림별
    `<name>.mp4` + `<name>_ts.parquet`(VIDEO_TS 스키마) + `<name>.meta.json`.
    sidecar meta 가 `clock: "xr"|"host"` 를 선언한다 —
    - `ego_main`(정본 에고 영상, 헤드셋 전면 카메라): **clock:"xr"**
      (rVFC captureTime, pose 의 t_ns 와 동일 타임라인 → 정렬 직접)
    - `external`(외부 카메라 폴백): **clock:"host"** (monotonic_ns → 정렬은
      clock_sync.json 경유)
    validator 는 `video/*_ts.parquet` 를 일괄 검사(스키마/단조성/mp4 짝)하고
    meta 의 clock 을 note 로 남긴다. mp4 는 재생용 컨테이너일 뿐이며
    **ts parquet 이 시간의 원본**이다 (nominal fps 와 실제 도착 간격의
    차이는 정상).

11. **단일 디바이스(단독 수집) clock_sync**: 헤드셋 온디바이스 기록
    (`tools/import_episode` 로 변환)은 pose 와 카메라가 같은 디바이스 클럭을
    쓰므로 클럭 동기가 무의미하다. 이 경우 clock_sync.json 은:
    ```json
    {"method": "single_device", "estimates": [],
     "adopted": {"offset_ns": 0, "method": "single_device",
                 "note": "standalone capture — 단일 클럭"}}
    ```
    validator 는 adopted 가 non-null 이면 통과한다. ENV-B 로더는
    `method == "single_device"` 이면 오프셋 보정을 생략하면 된다.

12. **초기 정착 tracking_reset 유예** (R4 해석): XR 런타임은 세션 시작
    직후 reference space 를 정착시키며 reset 을 발화할 수 있다
    (Quest 3 실측: 세션 시작 +93ms). R4 의 의도는 **시연 중** W 불연속이므로,
    validator 는 첫 pose 샘플로부터 `tracking_reset_grace_s`(기본 2.0s) 이내의
    리셋을 실격 대신 **경고**로 처리한다. 경고에는 리셋 이전 프레임 수가
    기록되며, **소비자(ENV-B 로더)는 유예 리셋 이전 프레임을 스킵해야 한다**
    (해당 프레임들은 다른 W 기준). 유예 이후의 리셋은 종전대로 실격.
    `QCConfig(tracking_reset_grace_s=0)` 으로 종전 동작 복원 가능.

## 크래시 안전 계약

- 기록 중 디렉토리는 `<id>.partial/`, 10초 주기 part parquet 배출.
- `finalize()` 만이 최종 이름으로 rename → **`.partial` 접미사가 없는 에피소드
  디렉토리는 완결 상태임이 보장**된다.
- 잔존 `.partial` 은 `EpisodeWriter.recover_all(root)` 이 `_quarantine/` 으로
  회수한다 (`metadata.recovered=true`, QC 대상 아님).
