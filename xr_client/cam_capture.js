/* cam_capture.js — 헤드셋 전면(passthrough) 카메라 캡처 (R1-①, protocol.md §5).
 *
 * capture.js 뒤에 로드 (전역 wsSend/sendEvent/liveLog/nowNs 공유).
 *
 * 전략 A (주력): getUserMedia → <video> → requestVideoFrameCallback →
 *   OffscreenCanvas JPEG → 바이너리 WS(/cam, 12B 헤더 + JPEG).
 *   타임스탬프는 metadata.captureTime 우선 (performance.now() 타임라인
 *   = pose 의 t_xr_ns 와 동일 클럭 → 정렬이 clock_sync 없이 직접).
 * 전략 B (WebXR camera-access): 두 타깃 기기 모두 미지원 확인 → 프로브만.
 *
 * 기기별 현황 (2026-01 리서치, docs/STATUS.md):
 *  - Meta Quest: HOS v77+ 에서 gUM 으로 passthrough 공식 지원
 *    ("Headset cameras" 사이트 권한, 단일 사이트 제한).
 *  - Galaxy XR: 미확인. 'user' facing 은 아바타(Likeness)일 가능성 —
 *    반드시 프리뷰로 육안 확인.
 * 모든 프로브 결과는 camera_probe 이벤트로 호스트에 송신되어
 * events.jsonl 에 기록 → T-A6 ADR 의 증거.
 *
 * URL 파라미터: cam(0=off | index | label 부분일치), cam_w=800, cam_fps=30,
 *   cam_q=0.7, cam_ws=ws://localhost:8765/cam, xrcam=1(camera-access 프로브)
 */

'use strict';

(function () {
  const P = new URLSearchParams(location.search);
  const CAM_OFF = P.get('cam') === '0';
  const CAM_SELECT = (P.get('cam') && P.get('cam') !== '0') ? P.get('cam') : null;
  const CAM_W = parseInt(P.get('cam_w') || '800', 10);
  const CAM_FPS = parseFloat(P.get('cam_fps') || '30');
  const CAM_Q = parseFloat(P.get('cam_q') || '0.7');
  const CAM_WS_URL = P.get('cam_ws') || 'ws://localhost:8765/cam';
  const XRCAM = P.get('xrcam') === '1';

  const HEADER_SIZE = 12;
  const PROTO_VER = 1;
  const SOURCE_GUM = 0;

  const $camHud = document.getElementById('cam-hud');
  const $preview = document.getElementById('cam-preview');

  let camHudBuf = [];
  function camLog(line) {
    const ts = new Date().toISOString().substr(11, 12);
    camHudBuf.push(`[${ts}] ${line}`);
    if (camHudBuf.length > 60) camHudBuf.shift();
    if ($camHud) { $camHud.textContent = camHudBuf.join('\n'); $camHud.scrollTop = $camHud.scrollHeight; }
    liveLog('[cam] ' + line);
  }

  // ── 상태 ─────────────────────────────────────────────────────────────
  let stream = null;          // MediaStream (probeFull 이후)
  let track = null;
  let camWs = null;
  let streaming = false;
  let rvfcHandle = null;
  let seq = 0;
  let encoding = false;
  let tsSource = 'unknown';   // 'capture' | 'presentation' | 'wallclock'
  let stats = { sent: 0, skip_inflight: 0, skip_buffer: 0, errors: 0 };
  let lastStatsSend = 0;
  let canvas = null, ctx = null, outW = 0, outH = 0;
  // 워커 파이프라인 (Quest 실측: immersive 중 메인스레드 인코딩이 0.3fps 로
  // 붕괴 → MediaStreamTrackProcessor + Worker 로 회피. cam_worker.js 참조)
  const MSTP_OK = typeof MediaStreamTrackProcessor !== 'undefined';
  let worker = null;
  let pipeline = 'none';      // 'worker' | 'main' | 'none'
  // 단독 수집 모드 (?mode=local|both): cam_worker 가 OPFS cam.bin 에도 기록
  const REC_MODE = ['local', 'both'].includes(P.get('mode'));
  const WS_ENABLED = P.get('mode') !== 'local';
  let pendingRecId = null;    // 에피소드 열림 상태 (워커 시작 전에도 유지)

  // ── 프로브 ───────────────────────────────────────────────────────────
  async function probeQuick() {
    const detail = {
      phase: 'initial',
      secure_context: window.isSecureContext,
      cross_origin_isolated: window.crossOriginIsolated,
      origin: location.origin,
      media_devices_api: !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia),
      rvfc_supported: 'requestVideoFrameCallback' in HTMLVideoElement.prototype,
      mstp_supported: MSTP_OK,
      offscreen_canvas: typeof OffscreenCanvas !== 'undefined',
      xr_camera_access: {
        flag_requested: XRCAM,
        get_camera_image_fn: typeof XRWebGLBinding !== 'undefined' &&
          typeof XRWebGLBinding.prototype.getCameraImage === 'function',
      },
      devices: [],
    };
    try {
      const devs = await navigator.mediaDevices.enumerateDevices();
      detail.devices = devs.filter(d => d.kind === 'videoinput')
        .map(d => ({ label: d.label || '(권한 전 미표시)', kind: d.kind }));
    } catch (e) { detail.devices_error = e.name; }
    camLog(`probe(initial): secure=${detail.secure_context} gUM_api=${detail.media_devices_api} ` +
           `rvfc=${detail.rvfc_supported} videoinputs=${detail.devices.length}`);
    sendEvent('camera_probe', detail);
    return detail;
  }

  async function probeFull() {
    // 사용자 제스처 필요 (권한 프롬프트). Quest: "Headset cameras" 사이트
    // 권한 승인 필요. Galaxy XR: 프리뷰가 아바타가 아닌지 반드시 확인.
    const detail = { phase: 'permission', gum: { ok: false }, devices: [] };
    if (!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)) {
      detail.gum.error_name = 'NoMediaDevicesAPI';
      camLog('probe(permission): mediaDevices API 없음');
      sendEvent('camera_probe', detail);
      return detail;
    }
    try {
      let constraints = {
        video: {
          facingMode: { ideal: 'environment' },
          width: { ideal: CAM_W },
          frameRate: { ideal: CAM_FPS },
        },
      };
      let s = await navigator.mediaDevices.getUserMedia(constraints);
      // 권한 후 라벨이 채워짐 → 재-enumerate
      const devs = (await navigator.mediaDevices.enumerateDevices())
        .filter(d => d.kind === 'videoinput');
      detail.devices = devs.map((d, i) => ({ index: i, label: d.label }));
      // ?cam=<index|label> 지정 시 해당 장치로 재오픈
      if (CAM_SELECT !== null) {
        const byIndex = /^\d+$/.test(CAM_SELECT) ? devs[parseInt(CAM_SELECT, 10)] : null;
        const byLabel = devs.find(d => d.label.toLowerCase()
          .includes(CAM_SELECT.toLowerCase()));
        const target = byIndex || byLabel;
        if (target) {
          s.getTracks().forEach(t => t.stop());
          s = await navigator.mediaDevices.getUserMedia({
            video: { deviceId: { exact: target.deviceId },
                     width: { ideal: CAM_W }, frameRate: { ideal: CAM_FPS } },
          });
          detail.selected_override = target.label;
        } else {
          detail.selected_override_miss = CAM_SELECT;
        }
      }
      stream = s;
      track = s.getVideoTracks()[0];
      detail.gum = { ok: true, label: track.label, settings: track.getSettings() };
      track.addEventListener('mute', () =>
        sendEvent('camera_probe', { phase: 'track_mute', label: track.label }));
      track.addEventListener('unmute', () =>
        sendEvent('camera_probe', { phase: 'track_unmute', label: track.label }));
      track.addEventListener('ended', () => {
        sendEvent('camera_probe', { phase: 'track_ended', label: track.label });
        camLog('⚠ 카메라 트랙 종료됨 (배타 접근/권한 회수 가능성)');
        stopStreaming();
      });

      if ($preview) {
        $preview.srcObject = stream;
        await $preview.play().catch(() => {});
      }
      // captureTime 가용성 프로브 (rVFC 1틱)
      detail.capture_time_available = await _probeCaptureTime();
      detail.ts_source = tsSource;
      camLog(`probe(permission): OK label="${track.label}" ` +
             `${detail.gum.settings.width}x${detail.gum.settings.height}` +
             `@${detail.gum.settings.frameRate} ts=${tsSource}`);
      camLog('★ 프리뷰 확인: passthrough 실영상인가? (아바타면 ?cam= 으로 변경)');
    } catch (e) {
      // NotAllowedError=권한 거부 / NotFoundError=장치 없음 /
      // NotReadableError=다른 앱·사이트가 점유 — ADR 판별에 중요
      detail.gum = { ok: false, error_name: e.name, error_message: String(e.message) };
      camLog(`probe(permission): FAIL ${e.name} — ${e.message}`);
    }
    sendEvent('camera_probe', detail);
    return detail;
  }

  function _probeCaptureTime() {
    return new Promise((resolve) => {
      if (!$preview || !('requestVideoFrameCallback' in HTMLVideoElement.prototype)) {
        tsSource = 'wallclock';
        resolve(false);
        return;
      }
      const timer = setTimeout(() => { tsSource = 'wallclock'; resolve(false); }, 2000);
      $preview.requestVideoFrameCallback((now, meta) => {
        clearTimeout(timer);
        if (typeof meta.captureTime === 'number') tsSource = 'capture';
        else if (typeof meta.presentationTime === 'number') tsSource = 'presentation';
        else tsSource = 'wallclock';
        resolve(tsSource === 'capture');
      });
    });
  }

  // ── 스트리밍 ─────────────────────────────────────────────────────────
  function _connectCamWs() {
    return new Promise((resolve, reject) => {
      const ws = new WebSocket(CAM_WS_URL);
      ws.binaryType = 'arraybuffer';
      ws.onopen = () => resolve(ws);
      ws.onerror = () => reject(new Error('cam ws connect failed'));
      ws.onclose = () => {
        if (streaming) {
          camLog('cam ws closed — 3초 후 재연결');
          setTimeout(() => {
            if (streaming) _connectCamWs().then(w => { camWs = w; _sendCamConfig(); })
              .catch(() => {});
          }, 3000);
        }
      };
    });
  }

  function _sendCamConfig() {
    if (!camWs || camWs.readyState !== WebSocket.OPEN) return;
    const s = track ? track.getSettings() : {};
    camWs.send(JSON.stringify({
      type: 'cam_config', t_xr_ns: nowNs(),
      width: outW, height: outH,
      fps: Math.min(CAM_FPS, s.frameRate || CAM_FPS),
      ts_source: tsSource, label: track ? track.label : null,
      settings: s, pipeline: 'main',
    }));
  }

  async function startStreaming() {
    if (streaming) return;
    if (CAM_OFF) { camLog('cam=0 — 비활성'); return; }
    if (!stream) {
      const d = await probeFull();
      if (!d.gum.ok) { camLog('카메라 없음 — 스트리밍 불가 (외부 카메라 폴백 사용)'); return; }
    }
    const s = track.getSettings();
    const scale = Math.min(1, CAM_W / (s.width || CAM_W));
    outW = Math.round((s.width || CAM_W) * scale / 2) * 2;
    outH = Math.round((s.height || CAM_W * 0.75) * scale / 2) * 2;

    if (MSTP_OK && P.get('cam_pipeline') !== 'main') {
      _startWorkerPipeline(s);
      return;
    }
    // 폴백: 메인스레드 rVFC 경로 — ⚠ immersive 세션 중 극심한 스로틀링
    camLog('⚠ MediaStreamTrackProcessor 미지원 — 메인스레드 경로 ' +
           '(immersive 중 fps 붕괴 가능)');
    if (REC_MODE) {
      camLog('⚠ 메인스레드 경로는 OPFS 로컬 기록 미지원 — 이 기기에서는 ' +
             '영상 없이 pose 만 기록됨');
    }
    try {
      camWs = await _connectCamWs();
    } catch (e) {
      camLog('cam ws 연결 실패: ' + CAM_WS_URL);
      return;
    }
    canvas = new OffscreenCanvas(outW, outH);
    ctx = canvas.getContext('2d');
    seq = 0;
    stats = { sent: 0, skip_inflight: 0, skip_buffer: 0, errors: 0 };
    lastStatsSend = performance.now();
    streaming = true;
    pipeline = 'main';
    _sendCamConfig();
    camLog(`streaming start(main): ${outW}x${outH} target ${CAM_FPS}fps q=${CAM_Q}`);
    _scheduleFrame();
  }

  function _startWorkerPipeline(settings) {
    try {
      const processor = new MediaStreamTrackProcessor({ track: track });
      worker = new Worker('cam_worker.js');
      worker.onmessage = (ev) => {
        const m = ev.data;
        if (m.type === 'stats') {
          camLog(`[worker] tx=${m.sent} rec=${m.rec_written} ` +
                 `skip[thr=${m.skip_throttle} inflight=${m.skip_inflight} ` +
                 `buf=${m.skip_buffer}] err=${m.errors}`);
        } else if (m.type === 'cam_config') {
          if (window.localRec) window.localRec.onCamConfig(m.config);
        } else if (m.type === 'rec_progress') {
          if (window.localRec) window.localRec.onCamProgress(m.written);
        } else if (m.type === 'error') {
          camLog('[worker] ERROR: ' + m.message);
        } else if (m.type === 'stopped') {
          camLog(`[worker] stopped (sent=${m.sent} rec=${m.rec_written})`);
        }
      };
      worker.postMessage({
        type: 'start',
        readable: processor.readable,
        wsUrl: CAM_WS_URL,
        wsEnabled: WS_ENABLED,
        outW: outW, outH: outH, fps: CAM_FPS, quality: CAM_Q,
        pageTimeOriginMs: performance.timeOrigin,
        label: track.label, settings: settings,
        tsSource: 'videoframe_anchor',
      }, [processor.readable]);
      if (pendingRecId) {
        worker.postMessage({ type: 'rec_open', episodeId: pendingRecId });
      }
      streaming = true;
      pipeline = 'worker';
      camLog(`streaming start(worker): ${outW}x${outH} target ${CAM_FPS}fps ` +
             `q=${CAM_Q} — immersive 세션 스로틀링 회피 경로`);
    } catch (e) {
      camLog('worker 파이프라인 실패(' + e.name + ') — 메인스레드 폴백');
      worker = null;
      streaming = false;
      _startMainFallback();
    }
  }

  async function _startMainFallback() {
    try {
      camWs = await _connectCamWs();
    } catch (e) {
      camLog('cam ws 연결 실패: ' + CAM_WS_URL);
      return;
    }
    canvas = new OffscreenCanvas(outW, outH);
    ctx = canvas.getContext('2d');
    seq = 0;
    stats = { sent: 0, skip_inflight: 0, skip_buffer: 0, errors: 0 };
    lastStatsSend = performance.now();
    streaming = true;
    pipeline = 'main';
    _sendCamConfig();
    _scheduleFrame();
  }

  let lastFrameT = 0;
  function _scheduleFrame() {
    if (!streaming) return;
    rvfcHandle = $preview.requestVideoFrameCallback(_onVideoFrame);
  }

  function _onVideoFrame(now, meta) {
    if (!streaming) return;
    _scheduleFrame();

    // fps 스로틀 (rVFC 는 소스 fps 로 옴)
    const minDt = 1000 / CAM_FPS;
    if (now - lastFrameT < minDt * 0.9) return;

    // 타임스탬프: captureTime 우선 (protocol.md §5)
    let tMs;
    if (typeof meta.captureTime === 'number') tMs = meta.captureTime;
    else if (typeof meta.presentationTime === 'number') tMs = meta.presentationTime;
    else tMs = now;
    const tXrNs = Math.round(tMs * 1e6);

    if (encoding) { stats.skip_inflight++; return; }
    if (!camWs || camWs.readyState !== WebSocket.OPEN) return;
    if (camWs.bufferedAmount > 2 * 1024 * 1024) { stats.skip_buffer++; return; }
    lastFrameT = now;

    encoding = true;
    ctx.drawImage($preview, 0, 0, outW, outH);
    canvas.convertToBlob({ type: 'image/jpeg', quality: CAM_Q })
      .then(blob => blob.arrayBuffer())
      .then(jpeg => {
        if (!streaming || !camWs || camWs.readyState !== WebSocket.OPEN) return;
        const buf = new ArrayBuffer(HEADER_SIZE + jpeg.byteLength);
        const dv = new DataView(buf);
        dv.setUint8(0, PROTO_VER);
        dv.setUint8(1, SOURCE_GUM);
        dv.setUint16(2, seq & 0xFFFF, true);
        dv.setBigInt64(4, BigInt(tXrNs), true);
        new Uint8Array(buf, HEADER_SIZE).set(new Uint8Array(jpeg));
        camWs.send(buf);
        seq++;
        stats.sent++;
      })
      .catch(() => { stats.errors++; })
      .finally(() => {
        encoding = false;
        const nowMs = performance.now();
        if (nowMs - lastStatsSend > 10000) {
          lastStatsSend = nowMs;
          if (camWs && camWs.readyState === WebSocket.OPEN) {
            camWs.send(JSON.stringify({ type: 'cam_stats', t_xr_ns: nowNs(), ...stats }));
          }
          camLog(`tx=${stats.sent} skip[inflight=${stats.skip_inflight} ` +
                 `buffer=${stats.skip_buffer}] err=${stats.errors}`);
        }
      });
  }

  function stopStreaming() {
    if (!streaming) return;
    streaming = false;
    if (worker) {
      worker.postMessage({ type: 'stop' });
      const w = worker;
      setTimeout(() => w.terminate(), 1500);   // 종료 통계 수신 후 정리
      worker = null;
      camLog('streaming stop (worker)');
    }
    if (rvfcHandle && $preview) $preview.cancelVideoFrameCallback(rvfcHandle);
    if (camWs) { camWs.close(); camWs = null; }
    if (pipeline === 'main') camLog(`streaming stop (sent=${stats.sent})`);
    pipeline = 'none';
  }

  function releaseCamera() {
    stopStreaming();
    if (stream) { stream.getTracks().forEach(t => t.stop()); stream = null; track = null; }
    if ($preview) $preview.srcObject = null;
    camLog('camera released');
  }

  // ── 세션 연동 (동시성 프로브 — gUM 이 immersive 진입에서 살아남는지) ──
  function notifySession(active, session) {
    const detail = {
      phase: active ? 'session_start' : 'session_end',
      streaming: streaming,
      track_state: track ? track.readyState : null,
      track_muted: track ? track.muted : null,
    };
    if (active && session && XRCAM) {
      detail.xr_camera_access = {
        in_enabled_features: !!(session.enabledFeatures &&
          session.enabledFeatures.includes('camera-access')),
      };
    }
    sendEvent('camera_probe', detail);
    if (active && track) {
      // 세션 진입 1초 후 트랙 생존 재확인 (배타 접근 판별)
      setTimeout(() => {
        sendEvent('camera_probe', {
          phase: 'session_start+1s',
          track_state: track ? track.readyState : null,
          track_muted: track ? track.muted : null,
          streaming: streaming,
        });
      }, 1000);
    }
  }

  // ── 단독 수집 연동 (local_rec.js 의 에피소드 lifecycle 에서 호출) ─────
  function recOpen(episodeId) {
    pendingRecId = episodeId;
    if (worker) worker.postMessage({ type: 'rec_open', episodeId });
    else if (REC_MODE) {
      camLog('에피소드 열림 — 카메라 미시작 (영상 원하면 Start camera 먼저)');
    }
  }
  function recClose() {
    pendingRecId = null;
    if (worker) worker.postMessage({ type: 'rec_close' });
  }

  window.camCapture = {
    probeQuick, probeFull,
    start: startStreaming, stop: stopStreaming, release: releaseCamera,
    notifySession, recOpen, recClose,
    status: () => ({ streaming, pipeline, tsSource, stats: { ...stats } }),
  };
})();
