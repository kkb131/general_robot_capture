/* cam_worker.js — 헤드셋 카메라 인코딩/송신/기록 워커 (protocol.md §5).
 *
 * 왜 워커인가 (Quest 3 실측, 2026-07-18): immersive 세션에 들어가면 2D
 * 페이지가 백그라운드로 전환되어 메인스레드 canvas 인코딩이 극도로
 * 스로틀링된다 (JPEG 1장 ~3초 → 0.3fps 붕괴). MediaStreamTrackProcessor 의
 * ReadableStream(VideoFrame)을 워커로 transfer 하면 캡처→스케일→JPEG→
 * 송신/기록 전체가 워커 스레드에서 돌아 페이지 상태와 무관하게 유지된다.
 *
 * 싱크 2종 (동시 가능):
 *  - ws:   기존 /cam WebSocket 실시간 스트리밍 (스트리밍 모드)
 *  - opfs: rec/<episodeId>/cam.bin 로컬 기록 (단독 수집 모드) —
 *          u32 LE 길이 + (12B 헤더 + JPEG) 반복. SyncAccessHandle 은 파일
 *          단위 락이라 rec_worker(pose 파일)와 충돌 없음.
 *
 * 타임스탬프: VideoFrame.timestamp(µs, 카메라 클럭)를 첫 프레임에서 페이지
 * performance.now() 타임라인에 앵커 (ts_source = "videoframe_anchor").
 *
 * 메시지 (main → worker):
 *   {type:'start', readable(transfer), wsUrl, wsEnabled, outW, outH, fps,
 *    quality, pageTimeOriginMs, label, settings, tsSource}
 *   {type:'rec_open', episodeId}   // OPFS cam.bin 기록 시작 (start 전후 무관)
 *   {type:'rec_close'}
 *   {type:'stop'}
 * (worker → main): {type:'stats'|'cam_config'|'rec_progress'|'error'|'stopped'}
 */

'use strict';

const HEADER_SIZE = 12;
const PROTO_VER = 1;
const SOURCE_GUM = 0;

let ws = null;
let running = false;
let seq = 0;
let stats = { sent: 0, rec_written: 0, skip_inflight: 0, skip_buffer: 0,
              skip_throttle: 0, errors: 0 };

// OPFS 기록 상태
let recHandle = null;
let recOffset = 0;
let recLastFlush = 0;
let pendingEpisodeId = null;
let camConfigDoc = null;

let pageTimeOriginMs = 0;
function pageNowMs() {
  return (performance.timeOrigin + performance.now()) - pageTimeOriginMs;
}
function nowNsPage() { return Math.round(pageNowMs() * 1e6); }

self.onmessage = (ev) => {
  const m = ev.data;
  if (m.type === 'start') startPipeline(m);
  else if (m.type === 'stop') { running = false; }
  else if (m.type === 'rec_open') { pendingEpisodeId = m.episodeId; openRec(m.episodeId); }
  else if (m.type === 'rec_close') { pendingEpisodeId = null; closeRec(); }
};

async function openRec(episodeId) {
  try {
    await closeRec();
    const root = await navigator.storage.getDirectory();
    const rec = await root.getDirectoryHandle('rec', { create: true });
    const dir = await rec.getDirectoryHandle(episodeId, { create: true });
    const fh = await dir.getFileHandle('cam.bin', { create: true });
    recHandle = await fh.createSyncAccessHandle();
    recOffset = recHandle.getSize();
    recLastFlush = pageNowMs();
    stats.rec_written = 0;
    postMessage({ type: 'rec_progress', written: 0, episodeId });
  } catch (e) {
    recHandle = null;
    postMessage({ type: 'error', message: 'rec open: ' + (e.name || e) });
  }
}

async function closeRec() {
  if (!recHandle) return;
  try { recHandle.flush(); recHandle.close(); } catch (e) {}
  recHandle = null;
  postMessage({ type: 'rec_progress', written: stats.rec_written, closed: true });
}

function recWrite(packetBuf) {
  if (!recHandle) return;
  const framed = new ArrayBuffer(4 + packetBuf.byteLength);
  new DataView(framed).setUint32(0, packetBuf.byteLength, true);
  new Uint8Array(framed, 4).set(new Uint8Array(packetBuf));
  recHandle.write(framed, { at: recOffset });
  recOffset += framed.byteLength;
  stats.rec_written++;
  // 메인(local_rec)의 카운트 최신성 확보 — 세션 종료 요약/meta 의
  // cam_packets 지연을 ≤1초로 (10초 stats 만으로는 크게 뒤처짐, 실측 288/532)
  if (stats.rec_written % 30 === 0) {
    postMessage({ type: 'rec_progress', written: stats.rec_written });
  }
  const now = pageNowMs();
  if (now - recLastFlush >= 1000) {       // crash-safe 주기 flush
    recHandle.flush();
    recLastFlush = now;
  }
}

async function startPipeline(cfg) {
  running = true;
  seq = 0;
  stats = { sent: 0, rec_written: stats.rec_written, skip_inflight: 0,
            skip_buffer: 0, skip_throttle: 0, errors: 0 };
  pageTimeOriginMs = cfg.pageTimeOriginMs;

  camConfigDoc = {
    type: 'cam_config', t_xr_ns: nowNsPage(),
    width: cfg.outW, height: cfg.outH, fps: cfg.fps,
    ts_source: cfg.tsSource || 'videoframe_anchor',
    label: cfg.label, settings: cfg.settings, pipeline: 'worker',
  };
  postMessage({ type: 'cam_config', config: camConfigDoc });

  if (cfg.wsEnabled !== false) {
    try {
      ws = await connectWs(cfg.wsUrl);
      ws.send(JSON.stringify(camConfigDoc));
    } catch (e) {
      ws = null;
      postMessage({ type: 'error',
                    message: 'cam ws connect failed: ' + cfg.wsUrl +
                             ' (로컬 기록은 계속)' });
    }
  }
  if (pendingEpisodeId && !recHandle) await openRec(pendingEpisodeId);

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

      if (anchorPageMs === null) {
        anchorPageMs = pageNowMs();
        anchorFrameUs = frame.timestamp;
      }
      const tMs = (typeof frame.timestamp === 'number')
        ? anchorPageMs + (frame.timestamp - anchorFrameUs) / 1000
        : pageNowMs();

      const wsReady = ws && ws.readyState === WebSocket.OPEN;
      if (!wsReady && !recHandle) { frame.close(); continue; }
      if (tMs - lastSentMs < minDtMs * 0.9) { stats.skip_throttle++; frame.close(); continue; }
      if (encoding) { stats.skip_inflight++; frame.close(); continue; }
      if (wsReady && ws.bufferedAmount > 2 * 1024 * 1024 && !recHandle) {
        stats.skip_buffer++; frame.close(); continue;
      }
      lastSentMs = tMs;
      encoding = true;

      try {
        ctx.drawImage(frame, 0, 0, cfg.outW, cfg.outH);
      } finally {
        frame.close();
      }
      const tXrNs = Math.round(tMs * 1e6);
      canvas.convertToBlob({ type: 'image/jpeg', quality: cfg.quality })
        .then(b => b.arrayBuffer())
        .then(jpeg => {
          if (!running) return;
          const buf = new ArrayBuffer(HEADER_SIZE + jpeg.byteLength);
          const dv = new DataView(buf);
          dv.setUint8(0, PROTO_VER);
          dv.setUint8(1, SOURCE_GUM);
          dv.setUint16(2, seq & 0xFFFF, true);
          dv.setBigInt64(4, BigInt(tXrNs), true);
          new Uint8Array(buf, HEADER_SIZE).set(new Uint8Array(jpeg));
          if (ws && ws.readyState === WebSocket.OPEN &&
              ws.bufferedAmount <= 2 * 1024 * 1024) {
            ws.send(buf);
            stats.sent++;
          }
          recWrite(buf);
          seq++;
        })
        .catch(() => { stats.errors++; })
        .finally(() => { encoding = false; });

      const nowMs = pageNowMs();
      if (nowMs - lastStatsMs > 10000) {
        lastStatsMs = nowMs;
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: 'cam_stats', t_xr_ns: nowNsPage(),
                                   pipeline: 'worker', ...stats }));
        }
        postMessage({ type: 'stats', ...stats });
        if (recHandle) {
          postMessage({ type: 'rec_progress', written: stats.rec_written });
        }
      }
    }
  } catch (e) {
    postMessage({ type: 'error', message: String(e) });
  } finally {
    try { reader.releaseLock(); } catch (e) {}
    await closeRec();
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
