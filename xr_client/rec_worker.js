/* rec_worker.js — pose/meta 로컬 저장 워커 (단독 수집 모드, USER_GUIDE 참조).
 *
 * OPFS `rec/<episodeId>/pose.a2.jsonl` 에 A2 메시지 라인을 append 하고
 * `meta.json` 을 주기 갱신한다. SyncAccessHandle 은 파일 단위 배타 락 —
 * cam.bin 은 cam_worker 가 자기 핸들로 직접 쓰므로 충돌 없음.
 *
 * 워커에서 도는 이유: immersive 세션 중 2D 페이지 메인스레드는 스로틀링
 * 되지만(Quest 실측) 워커는 영향 없음. flush 는 write 마다 ≥1초 간격.
 *
 * 메시지 (main → worker):
 *   {type:'open', episodeId, meta}
 *   {type:'a2_batch', lines:[str], meta?}   // meta 동봉 시 meta.json 갱신
 *   {type:'close', meta}                    // 최종 meta(closed:true) 기록
 *   {type:'status'}
 * (worker → main): {type:'opened'|'closed'|'status'|'error', ...}
 */

'use strict';

const enc = new TextEncoder();

let dir = null;            // rec/<id> 디렉토리 핸들
let poseHandle = null;     // SyncAccessHandle (pose.a2.jsonl)
let poseOffset = 0;
let lastFlush = 0;
let episodeId = null;
let bytesWritten = 0;
let linesWritten = 0;

async function recRoot() {
  const root = await navigator.storage.getDirectory();
  return root.getDirectoryHandle('rec', { create: true });
}

async function open(id, meta) {
  if (poseHandle) await close(null);
  const rec = await recRoot();
  dir = await rec.getDirectoryHandle(id, { create: true });
  const fh = await dir.getFileHandle('pose.a2.jsonl', { create: true });
  poseHandle = await fh.createSyncAccessHandle();
  poseOffset = poseHandle.getSize();       // 재개 시 append
  episodeId = id;
  bytesWritten = 0;
  linesWritten = 0;
  lastFlush = performance.now();
  if (meta) await writeMeta(meta);
  postMessage({ type: 'opened', episodeId: id });
}

function appendLines(lines) {
  if (!poseHandle || !lines || !lines.length) return;
  const buf = enc.encode(lines.join('\n') + '\n');
  poseHandle.write(buf, { at: poseOffset });
  poseOffset += buf.byteLength;
  bytesWritten += buf.byteLength;
  linesWritten += lines.length;
  const now = performance.now();
  if (now - lastFlush >= 1000) {           // crash-safe 주기 flush
    poseHandle.flush();
    lastFlush = now;
  }
}

async function writeMeta(meta) {
  if (!dir) return;
  try {
    const fh = await dir.getFileHandle('meta.json', { create: true });
    const h = await fh.createSyncAccessHandle();
    const buf = enc.encode(JSON.stringify(meta, null, 1));
    h.truncate(0);
    h.write(buf, { at: 0 });
    h.flush();
    h.close();
  } catch (e) {
    postMessage({ type: 'error', message: 'meta write: ' + e.name });
  }
}

async function close(meta) {
  if (poseHandle) {
    try { poseHandle.flush(); poseHandle.close(); } catch (e) {}
    poseHandle = null;
  }
  if (meta) await writeMeta(meta);
  postMessage({ type: 'closed', episodeId: episodeId,
                bytes: bytesWritten, lines: linesWritten });
  dir = null;
  episodeId = null;
}

async function handle(m) {
  try {
    if (m.type === 'open') await open(m.episodeId, m.meta);
    else if (m.type === 'a2_batch') {
      appendLines(m.lines);
      if (m.meta) await writeMeta(m.meta);
    } else if (m.type === 'close') await close(m.meta);
    else if (m.type === 'status') {
      postMessage({ type: 'status', episodeId, bytes: bytesWritten,
                    lines: linesWritten });
    }
  } catch (e) {
    // QuotaExceededError 등 — 메인 HUD 로 전달
    postMessage({ type: 'error', message: (e.name || '') + ': ' + e.message });
  }
}

// 메시지 처리 직렬화 — async 핸들러가 await 지점에서 인터리빙되면
// a2_batch 의 meta(closed:false)가 close 의 meta(closed:true)를 나중에
// 덮어쓰는 레이스 발생 (실기에서 closed:false 로 관측됨). 체인으로 순서 보장.
let chain = Promise.resolve();
self.onmessage = (ev) => {
  const m = ev.data;
  chain = chain.then(() => handle(m));
};
