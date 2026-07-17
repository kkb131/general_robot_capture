/* cam_worker.js — 헤드셋 카메라 인코딩/송신 워커 (protocol.md §5).
 *
 * 왜 워커인가 (Quest 3 실측, 2026-07-18): immersive 세션에 들어가면 2D
 * 페이지가 백그라운드로 전환되어 메인스레드 canvas 인코딩이 극도로
 * 스로틀링된다 (JPEG 1장 ~3초 → 0.3fps 붕괴, cam_stats skip_inflight 폭증).
 * MediaStreamTrackProcessor 의 ReadableStream(VideoFrame)을 워커로 transfer
 * 하면 캡처→스케일→JPEG→WebSocket 송신 전체가 워커 스레드에서 돌아
 * 페이지 가시성/세션 상태와 무관하게 유지된다.
 *
 * 타임스탬프: VideoFrame.timestamp(µs, 카메라 클럭)를 첫 프레임에서 페이지
 * performance.now() 타임라인에 앵커링 — 프레임 간 간격은 카메라 클럭
 * 그대로, 절대 바이어스는 첫 프레임 파이프라인 지연(≤~50ms) 이내.
 * ts_source = "videoframe_anchor" 로 전파 (rVFC captureTime 경로는 "capture").
 *
 * 메시지 (main → worker):
 *   {type:'start', readable(transfer), wsUrl, outW, outH, fps, quality,
 *    pageTimeOriginMs, label, settings, tsSource}
 *   {type:'stop'}
 * (worker → main): {type:'stats', ...} — HUD 표시용
 */

'use strict';

const HEADER_SIZE = 12;
const PROTO_VER = 1;
const SOURCE_GUM = 0;

let ws = null;
let running = false;
let seq = 0;
let stats = { sent: 0, skip_inflight: 0, skip_buffer: 0, skip_throttle: 0, errors: 0 };

// 워커의 performance.now 를 페이지 타임라인으로 보정
let pageTimeOriginMs = 0;
function pageNowMs() {
  return (performance.timeOrigin + performance.now()) - pageTimeOriginMs;
}

function nowNsPage() { return Math.round(pageNowMs() * 1e6); }

self.onmessage = (ev) => {
  const m = ev.data;
  if (m.type === 'start') startPipeline(m);
  else if (m.type === 'stop') { running = false; }
};

async function startPipeline(cfg) {
  running = true;
  seq = 0;
  stats = { sent: 0, skip_inflight: 0, skip_buffer: 0, skip_throttle: 0, errors: 0 };
  pageTimeOriginMs = cfg.pageTimeOriginMs;

  try {
    ws = await connectWs(cfg.wsUrl);
  } catch (e) {
    postMessage({ type: 'error', message: 'cam ws connect failed: ' + cfg.wsUrl });
    running = false;
    return;
  }
  ws.send(JSON.stringify({
    type: 'cam_config', t_xr_ns: nowNsPage(),
    width: cfg.outW, height: cfg.outH, fps: cfg.fps,
    ts_source: cfg.tsSource || 'videoframe_anchor',
    label: cfg.label, settings: cfg.settings, pipeline: 'worker',
  }));

  const canvas = new OffscreenCanvas(cfg.outW, cfg.outH);
  const ctx = canvas.getContext('2d');
  const reader = cfg.readable.getReader();

  let anchorPageMs = null, anchorFrameUs = null;
  let lastSentMs = 0;
  let encoding = false;
  let lastStatsMs = pageNowMs();
  const minDtMs = 1000 / cfg.fps;

  try {
    while (running) {
      const { value: frame, done } = await reader.read();
      if (done) break;
      if (!frame) continue;

      // 카메라 클럭 → 페이지 타임라인 앵커
      if (anchorPageMs === null) {
        anchorPageMs = pageNowMs();
        anchorFrameUs = frame.timestamp;
      }
      const tMs = (typeof frame.timestamp === 'number')
        ? anchorPageMs + (frame.timestamp - anchorFrameUs) / 1000
        : pageNowMs();

      // fps 스로틀 / in-flight / 배압
      if (tMs - lastSentMs < minDtMs * 0.9) { stats.skip_throttle++; frame.close(); continue; }
      if (encoding) { stats.skip_inflight++; frame.close(); continue; }
      if (ws.readyState !== WebSocket.OPEN || ws.bufferedAmount > 2 * 1024 * 1024) {
        stats.skip_buffer++; frame.close(); continue;
      }
      lastSentMs = tMs;
      encoding = true;

      try {
        ctx.drawImage(frame, 0, 0, cfg.outW, cfg.outH);
      } finally {
        frame.close();       // VideoFrame 은 즉시 close (풀 고갈 방지)
      }
      const tXrNs = Math.round(tMs * 1e6);
      canvas.convertToBlob({ type: 'image/jpeg', quality: cfg.quality })
        .then(b => b.arrayBuffer())
        .then(jpeg => {
          if (!running || ws.readyState !== WebSocket.OPEN) return;
          const buf = new ArrayBuffer(HEADER_SIZE + jpeg.byteLength);
          const dv = new DataView(buf);
          dv.setUint8(0, PROTO_VER);
          dv.setUint8(1, SOURCE_GUM);
          dv.setUint16(2, seq & 0xFFFF, true);
          dv.setBigInt64(4, BigInt(tXrNs), true);
          new Uint8Array(buf, HEADER_SIZE).set(new Uint8Array(jpeg));
          ws.send(buf);
          seq++;
          stats.sent++;
        })
        .catch(() => { stats.errors++; })
        .finally(() => { encoding = false; });

      const nowMs = pageNowMs();
      if (nowMs - lastStatsMs > 10000) {
        lastStatsMs = nowMs;
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: 'cam_stats', t_xr_ns: nowNsPage(),
                                   pipeline: 'worker', ...stats }));
        }
        postMessage({ type: 'stats', ...stats });
      }
    }
  } catch (e) {
    postMessage({ type: 'error', message: String(e) });
  } finally {
    try { reader.releaseLock(); } catch (e) {}
    if (ws) { try { ws.close(); } catch (e) {} ws = null; }
    postMessage({ type: 'stopped', ...stats });
  }
}

function connectWs(url) {
  return new Promise((resolve, reject) => {
    const s = new WebSocket(url);
    s.binaryType = 'arraybuffer';
    s.onopen = () => resolve(s);
    s.onerror = () => reject(new Error('connect failed'));
  });
}
