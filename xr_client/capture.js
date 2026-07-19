/* capture.js — Galaxy XR WebXR pose 캡처 클라이언트 (스펙 T-A2).
 *
 * teleop_dev/sender/xr_common/assets/webxr_to_pose.html 의 검증된 골격
 * (세션 셋업 / rAF 루프 / 25조인트 추출 / WS 재연결 / HUD)을 A2 프로토콜로
 * 개작한 것. 주요 차이:
 *  - reference space 는 'local' 고정 (마스터 §2.2: W = WebXR 'local').
 *    local-floor 폴백 금지 — 폴백하면 W 정의가 조용히 바뀐다.
 *  - pose 는 4x4 행렬이 아니라 p + quaternion(xyzw) 송신.
 *  - t_xr_ns = performance.now()*1e6 (crossOriginIsolated 시 5µs 해상도).
 *  - sync_ping 수신 → 즉시 sync_pong (A4 클럭 동기).
 *  - 이벤트: tracking_lost(begin/end) / tracking_reset / user_mark (P5).
 *
 * wire 포맷의 파이썬 측 대응: host/protocol.py, 문서: protocol.md.
 */

'use strict';

const APP_VERSION = 'capture.js/0.1';

const $auto = document.getElementById('auto');
const $live = document.getElementById('live');
const $btnVR = document.getElementById('btn-vr');
const $btnAR = document.getElementById('btn-ar');
const $btnEnd = document.getElementById('btn-end');
const $btnMark = document.getElementById('btn-mark');

// ── 로그 헬퍼 ──────────────────────────────────────────────────────────
function autoLog(line, cls) {
  const span = cls ? `<span class="${cls}">${line}</span>` : line;
  $auto.innerHTML = ($auto.innerHTML === 'running...' ? '' : $auto.innerHTML) + span + '\n';
}
let liveBuf = [];
function liveLog(line) {
  const ts = new Date().toISOString().substr(11, 12);
  liveBuf.push(`[${ts}] ${line}`);
  if (liveBuf.length > 200) liveBuf.shift();
  $live.textContent = liveBuf.join('\n');
  $live.scrollTop = $live.scrollHeight;
}

// ── 시간 (t_xr_ns) ────────────────────────────────────────────────────
function nowNs() { return Math.round(performance.now() * 1e6); }

// ── WS 클라이언트 / 데이터 싱크 ───────────────────────────────────────
const URL_PARAMS = new URLSearchParams(location.search);
const WS_URL = URL_PARAMS.get('ws') || 'ws://localhost:8765/ws';
// 모드 (?mode=stream|local|both): stream=WS 스트리밍(현행), local=OPFS
// 로컬 기록(단독 수집 — PC 불필요), both=병행. local_rec.js 참조.
const MODE = ['stream', 'local', 'both'].includes(URL_PARAMS.get('mode'))
  ? URL_PARAMS.get('mode') : 'stream';
let ws = null;
let wsSent = 0, wsFailures = 0;

// float 6자리 반올림 (µm 정밀도) — pose jsonl 용량 2.5-3× 절감 + WS 대역폭 절감
function _round6(k, v) {
  return (typeof v === 'number' && !Number.isInteger(v))
    ? Math.round(v * 1e6) / 1e6 : v;
}

// frame/event 공용 싱크: 모드에 따라 WS 송신 및/또는 로컬 기록 라우팅.
// (hello/sync_pong 은 WS 전용이라 wsSend 를 직접 사용 — 로컬 파일의 hello
//  라인은 local_rec.episodeStart 가 기록)
function emit(obj) {
  const str = JSON.stringify(obj, _round6);
  if (MODE !== 'local') {
    if (!ws || ws.readyState !== WebSocket.OPEN) { wsFailures++; }
    else { try { ws.send(str); wsSent++; } catch (e) { wsFailures++; } }
  }
  if (MODE !== 'stream' && window.localRec) {
    window.localRec.push(str, obj.type);
  }
}

function wsState() { return ws ? ['connecting', 'open', 'closing', 'closed'][ws.readyState] : 'none'; }

function connectWS() {
  ws = new WebSocket(WS_URL);
  ws.addEventListener('open', () => {
    liveLog(`ws open: ${WS_URL}`);
    wsSend({ type: 'hello', t_xr_ns: nowNs(), ua: navigator.userAgent, app_version: APP_VERSION });
  });
  ws.addEventListener('message', (ev) => {
    try {
      const m = JSON.parse(ev.data);
      if (m.type === 'sync_ping') {
        // A4: 즉답이 핵심 — 어떤 처리보다 먼저 t_xr_ns 를 찍는다
        wsSend({ type: 'sync_pong', t_xr_ns: nowNs(), nonce: m.nonce });
      }
    } catch (e) { /* ignore */ }
  });
  ws.addEventListener('error', () => liveLog('ws error'));
  ws.addEventListener('close', () => {
    liveLog('ws closed; reconnect in 1s');
    setTimeout(connectWS, 1000);
  });
}
if (MODE !== 'local') {
  connectWS();          // local 모드는 WS 미사용 (재연결 스팸 방지)
} else {
  setTimeout(() => liveLog('mode=local — WS 미연결, OPFS 로컬 기록 모드'), 0);
}

function wsSend(obj) {
  if (!ws || ws.readyState !== WebSocket.OPEN) { wsFailures++; return false; }
  try { ws.send(JSON.stringify(obj)); wsSent++; return true; }
  catch (e) { wsFailures++; return false; }
}

function sendEvent(name, detail) {
  emit({ type: 'event', t_xr_ns: nowNs(), name: name, detail: detail || '' });
  liveLog(`event → ${name} ${JSON.stringify(detail || '')}`);
}

// ── WebXR 25조인트 (host/protocol.py · canonical_schema JOINT_NAMES 와 1:1) ─
const JOINT_NAMES = [
  'wrist',
  'thumb-metacarpal', 'thumb-phalanx-proximal', 'thumb-phalanx-distal', 'thumb-tip',
  'index-finger-metacarpal', 'index-finger-phalanx-proximal',
  'index-finger-phalanx-intermediate', 'index-finger-phalanx-distal', 'index-finger-tip',
  'middle-finger-metacarpal', 'middle-finger-phalanx-proximal',
  'middle-finger-phalanx-intermediate', 'middle-finger-phalanx-distal', 'middle-finger-tip',
  'ring-finger-metacarpal', 'ring-finger-phalanx-proximal',
  'ring-finger-phalanx-intermediate', 'ring-finger-phalanx-distal', 'ring-finger-tip',
  'pinky-finger-metacarpal', 'pinky-finger-phalanx-proximal',
  'pinky-finger-phalanx-intermediate', 'pinky-finger-phalanx-distal', 'pinky-finger-tip',
];
const IDX_INDEX_TIP = 9;

// pinch 정규화 상수 — host/protocol.py 와 미러 (protocol.md 참조)
const PINCH_D_OPEN = 0.17;
const PINCH_D_CLOSED = 0.10;

// ── 진단 ──────────────────────────────────────────────────────────────
async function runAuto() {
  $auto.innerHTML = '';
  autoLog('User-Agent : ' + navigator.userAgent);
  autoLog('Origin     : ' + location.origin);
  autoLog('ws target  : ' + WS_URL);
  autoLog('crossOriginIsolated: ' + window.crossOriginIsolated +
          (window.crossOriginIsolated ? ' (performance.now ~5µs)' : ' (~100µs)'),
          window.crossOriginIsolated ? 'ok' : 'warn');
  const xrType = typeof navigator.xr;
  autoLog('navigator.xr: ' + xrType, xrType === 'object' ? 'ok' : 'fail');
  if (xrType !== 'object') { autoLog('→ WebXR 미노출', 'fail'); return; }
  let vrOK = false, arOK = false;
  try { vrOK = await navigator.xr.isSessionSupported('immersive-vr'); } catch (e) {}
  try { arOK = await navigator.xr.isSessionSupported('immersive-ar'); } catch (e) {}
  autoLog('immersive-vr: ' + vrOK, vrOK ? 'ok' : 'fail');
  autoLog('immersive-ar: ' + arOK, arOK ? 'ok' : 'fail');
  $btnVR.disabled = !vrOK;
  $btnAR.disabled = !arOK;
  // 헤드셋 카메라 무권한 프로브 (cam_capture.js — 결과는 camera_probe 이벤트로)
  if (window.camCapture) window.camCapture.probeQuick();
}

// ── 세션 ──────────────────────────────────────────────────────────────
let xrSession = null, xrRefSpace = null, gl = null;
let frameCount = 0, lastHud = 0;
let lostStreak = 0, trackingLost = false;
const LOST_STREAK_THRESHOLD = 10;
// user_mark 제스처: 같은 손 select 2회 < 600ms
let lastSelect = { hand: null, t: 0 };

async function startSession(mode) {
  liveBuf = [];
  liveLog(`requesting ${mode}`);
  try {
    const canvas = document.createElement('canvas');
    gl = canvas.getContext('webgl2', { xrCompatible: true, alpha: true });
    if (!gl) { liveLog('FAIL: webgl2 unavailable'); return; }
    await gl.makeXRCompatible();

    // ?xrcam=1: WebXR camera-access 프로브용 (전략 B — 두 타깃 기기 모두
    // 미지원 확인됨, enabledFeatures 리포트만. cam_capture.js 참조)
    const optionalFeatures = ['hand-tracking'];
    if (URL_PARAMS.get('xrcam') === '1') optionalFeatures.push('camera-access');
    xrSession = await navigator.xr.requestSession(mode, {
      optionalFeatures: optionalFeatures,
    });
    liveLog('session started: ' + mode);
    if (window.camCapture) window.camCapture.notifySession(true, xrSession);
    // 단독 수집: 에피소드 = XR 세션 (자동 시작)
    if (window.localRec) window.localRec.episodeStart();
    xrSession.updateRenderState({ baseLayer: new XRWebGLLayer(xrSession, gl) });

    // W = 'local' 고정. 실패 시 세션 중단 (폴백 금지 — 스키마 §2.2).
    try {
      xrRefSpace = await xrSession.requestReferenceSpace('local');
      liveLog("refSpace: local (= W)");
    } catch (e) {
      liveLog("FAIL: 'local' reference space unavailable — 세션 종료 " +
              '(local-floor 폴백은 W 정의를 바꾸므로 금지)');
      await xrSession.end();
      return;
    }

    // P5: 트래킹 리셋 → W 불연속 → 에피소드 실격 (R4)
    xrRefSpace.addEventListener('reset', () => {
      sendEvent('tracking_reset', '');
      liveLog('⚠ tracking_reset — 이 에피소드는 QC 실격, 재촬영 필요');
    });

    xrSession.addEventListener('select', (ev) => {
      const hand = ev.inputSource.handedness;
      const t = performance.now();
      if (lastSelect.hand === hand && t - lastSelect.t < 600) {
        sendEvent('user_mark', { via: 'double_select', hand: hand });
        lastSelect = { hand: null, t: 0 };
      } else {
        lastSelect = { hand: hand, t: t };
      }
    });

    xrSession.addEventListener('inputsourceschange', () => {
      let hands = 0;
      for (const s of xrSession.inputSources) if (s.hand) hands++;
      liveLog(`inputsourceschange: hands=${hands}`);
    });
    xrSession.addEventListener('end', () => {
      liveLog(`session ended (frames=${frameCount} ws.sent=${wsSent})`);
      if (window.localRec) window.localRec.episodeEnd();
      if (window.camCapture) window.camCapture.notifySession(false, null);
      xrSession = null; xrRefSpace = null; gl = null;
      $btnVR.disabled = false; $btnAR.disabled = false; $btnEnd.disabled = true;
      runAuto();
    });

    $btnVR.disabled = true; $btnAR.disabled = true; $btnEnd.disabled = false;
    frameCount = 0; lastHud = performance.now();
    lostStreak = 0; trackingLost = false;
    xrSession.requestAnimationFrame(onFrame);
  } catch (e) {
    liveLog('FAIL: ' + e.name + ' — ' + e.message);
  }
}

function pq(transform) {
  const p = transform.position, q = transform.orientation;
  return {
    p: [p.x, p.y, p.z],
    q: [q.x, q.y, q.z, q.w],
  };
}

function onFrame(time, frame) {
  if (!xrSession) return;
  xrSession.requestAnimationFrame(onFrame);
  frameCount++;

  // 렌더는 clear 만 (pose 캡처 전용 — 카메라 plane 등 없음)
  const layer = xrSession.renderState.baseLayer;
  gl.bindFramebuffer(gl.FRAMEBUFFER, layer.framebuffer);
  gl.clearColor(0, 0, 0, 0);
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);

  const t_xr_ns = nowNs();
  const viewerPose = frame.getViewerPose(xrRefSpace);

  // tracking_lost 검출 (P5): viewerPose null 연속 N 프레임
  if (!viewerPose) {
    lostStreak++;
    if (!trackingLost && lostStreak >= LOST_STREAK_THRESHOLD) {
      trackingLost = true;
      sendEvent('tracking_lost', { phase: 'begin' });
    }
    return;
  }
  if (trackingLost) {
    trackingLost = false;
    sendEvent('tracking_lost', { phase: 'end' });
  }
  lostStreak = 0;

  // ── A2 frame 메시지 조립 ──
  const msg = {
    type: 'frame',
    t_xr_ns: t_xr_ns,
    head: pq(viewerPose.transform),
    wrist: {
      left: { p: null, q: null, valid: false },
      right: { p: null, q: null, valid: false },
    },
    hands: { left: null, right: null },
    pinch: { left: 0.0, right: 0.0 },
    pinch_raw: { left: null, right: null },
  };

  let handCount = 0;
  for (const src of frame.session.inputSources) {
    if (!src.hand) continue;
    const side = src.handedness;   // 'left' | 'right'
    if (side !== 'left' && side !== 'right') continue;
    handCount++;

    const joints = new Array(JOINT_NAMES.length);
    let wristPose = null, indexTipPos = null, wristPos = null;
    for (let i = 0; i < JOINT_NAMES.length; i++) {
      const joint = src.hand.get(JOINT_NAMES[i]);
      const jp = joint ? frame.getJointPose(joint, xrRefSpace) : null;
      if (!jp) {
        joints[i] = { j: i, p: null, q: null, r: null };
        continue;
      }
      const e = pq(jp.transform);
      joints[i] = { j: i, p: e.p, q: e.q, r: jp.radius ?? null };
      if (i === 0) { wristPose = e; wristPos = e.p; }
      if (i === IDX_INDEX_TIP) indexTipPos = e.p;
    }

    if (wristPose) {
      msg.wrist[side] = { p: wristPose.p, q: wristPose.q, valid: true };
      msg.hands[side] = joints;
      if (indexTipPos && wristPos) {
        const d = Math.hypot(indexTipPos[0] - wristPos[0],
                             indexTipPos[1] - wristPos[1],
                             indexTipPos[2] - wristPos[2]);
        msg.pinch_raw[side] = d;
        msg.pinch[side] = Math.min(1, Math.max(0,
          (PINCH_D_OPEN - d) / (PINCH_D_OPEN - PINCH_D_CLOSED)));
      }
    }
  }

  emit(msg);
  // 로컬 기록 배치 flush — immersive 중 스로틀 없는 유일한 메인스레드
  // 루프인 XR rAF 에서 구동 (메인스레드 타이머 금지 — Quest 실측 교훈)
  if (window.localRec) window.localRec.tick();

  // HUD 1Hz
  const now = performance.now();
  if (now - lastHud > 1000) {
    const sent = wsSent; wsSent = 0;
    const fail = wsFailures; wsFailures = 0;
    lastHud = now;
    liveLog(`xrFrame=${frameCount} tx=${sent}/s fail=${fail}/s ws=${wsState()} ` +
            `hands=${handCount} pinch=[${msg.pinch.left.toFixed(2)}, ` +
            `${msg.pinch.right.toFixed(2)}]`);
  }
}

$btnVR.onclick = () => startSession('immersive-vr');
$btnAR.onclick = () => startSession('immersive-ar');
$btnEnd.onclick = () => xrSession && xrSession.end();
$btnMark.onclick = () => sendEvent('user_mark', { via: 'hud_button' });

runAuto();
