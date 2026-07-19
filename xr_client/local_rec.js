/* local_rec.js — 단독 수집 모드 컨트롤러 (PC 없이 OPFS 로컬 기록).
 *
 * 모드 (?mode=stream|local|both, 기본 stream — 기존 동작 무변경):
 *   stream = 현행 WS 스트리밍 / local = OPFS 로컬 기록만 / both = 둘 다
 * 에피소드 = XR 세션 (자동 시작/종료 — 세션 중 2D UI 불가 문제 회피).
 * capture.js 의 emit() 이 push() 를 호출하고, XR rAF(onFrame)가 tick() 을
 * 호출해 배치를 flush 한다 — 메인스레드 타이머는 immersive 중 스로틀링
 * 되므로 flush 타이밍의 원천으로 쓰지 않는다 (Quest 실측 교훈).
 *
 * 반출: OPFS rec/<id>/ → pose 는 gzip(CompressionStream) → a[download]
 * → Downloads → USB MTP → PC `python3 -m tools.import_episode`.
 */

'use strict';

(function () {
  const P = new URLSearchParams(location.search);
  const MODE = ['stream', 'local', 'both'].includes(P.get('mode'))
    ? P.get('mode') : 'stream';
  const LOCAL_ON = MODE !== 'stream';

  const APP_VERSION = 'capture.js/0.2-standalone';
  const BATCH_MAX = 30;          // 프레임 수 기준 flush
  const BATCH_MAX_MS = 500;
  const META_PERIOD_MS = 5000;

  const $sum = document.getElementById('rec-summary');
  const $list = document.getElementById('rec-list');
  const $usage = document.getElementById('rec-usage');
  const $task = document.getElementById('rec-task');
  const $operator = document.getElementById('rec-operator');

  let worker = null;
  let episodeId = null;
  let buffer = [];
  let lastFlush = 0;
  let lastMeta = 0;
  let counts = { frames: 0, events: 0 };
  let camInfo = { config: null, packets: 0 };
  let epStartWall = 0;

  function log(line) {
    if (typeof liveLog === 'function') liveLog('[rec] ' + line);
  }

  function nowNsLocal() { return Math.round(performance.now() * 1e6); }

  function makeEpisodeId() {
    const d = new Date();
    const p = (n, w) => String(n).padStart(w || 2, '0');
    const rand = Array.from(crypto.getRandomValues(new Uint8Array(3)))
      .map(b => b.toString(16).padStart(2, '0')).join('');
    return `episode_${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}` +
           `_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}_${rand}`;
  }

  function buildMeta(closed) {
    return {
      episode_id: episodeId,
      task_label: $task ? $task.value : 'freeform',
      operator_id: $operator ? $operator.value.trim() : '',
      ua: navigator.userAgent,
      app_version: APP_VERSION,
      mode: MODE,
      t_wall_start_ms: epStartWall,
      cam_config: camInfo.config,
      counts: { frames: counts.frames, events: counts.events,
                cam_packets: camInfo.packets },
      closed: !!closed,
    };
  }

  // ── 에피소드 lifecycle (capture.js 세션 훅에서 호출) ──────────────────
  function episodeStart() {
    if (!LOCAL_ON) return;
    if (!worker) {
      worker = new Worker('rec_worker.js');
      worker.onmessage = (ev) => {
        const m = ev.data;
        if (m.type === 'error') log('worker ERROR: ' + m.message);
        else if (m.type === 'closed') {
          log(`saved ${m.lines} lines (${(m.bytes / 1e6).toFixed(1)}MB)`);
        }
      };
    }
    episodeId = makeEpisodeId();
    counts = { frames: 0, events: 0 };
    camInfo.packets = 0;
    epStartWall = Date.now();
    buffer = [];
    // hello 라인을 직접 기록 — record_jsonl fixture 와 동일한 파일 형태 유지
    buffer.push(JSON.stringify({
      type: 'hello', t_xr_ns: nowNsLocal(),
      ua: navigator.userAgent, app_version: APP_VERSION }));
    worker.postMessage({ type: 'open', episodeId: episodeId,
                         meta: buildMeta(false) });
    if (window.camCapture && window.camCapture.recOpen) {
      window.camCapture.recOpen(episodeId);
    }
    log(`episode start: ${episodeId} (task=${$task ? $task.value : '?'})`);
  }

  function episodeEnd() {
    if (!LOCAL_ON || !episodeId) return;
    flush(true);
    if (window.camCapture && window.camCapture.recClose) {
      window.camCapture.recClose();
    }
    worker.postMessage({ type: 'close', meta: buildMeta(true) });
    const dur = ((Date.now() - epStartWall) / 1000).toFixed(0);
    const summary = `에피소드 ${episodeId}: ${dur}s, frames=${counts.frames}, ` +
      `events=${counts.events}, cam=${camInfo.packets}` +
      (camInfo.packets === 0 ? ' ⚠ 카메라 0패킷 (Start camera 안 눌렀나?)' : '');
    if ($sum) $sum.textContent = summary;
    log(summary);
    episodeId = null;
    setTimeout(refreshList, 800);
  }

  // ── 데이터 유입 (capture.js emit 에서 호출) ───────────────────────────
  function push(str, mtype) {
    if (!LOCAL_ON || !episodeId) return;
    buffer.push(str);
    if (mtype === 'frame') counts.frames++;
    else if (mtype === 'event') counts.events++;
  }

  // XR rAF 에서 호출 — immersive 중에도 확실히 도는 유일한 메인스레드 루프
  function tick() {
    if (!LOCAL_ON || !episodeId) return;
    const now = performance.now();
    if (buffer.length >= BATCH_MAX || (buffer.length && now - lastFlush > BATCH_MAX_MS)) {
      flush(now - lastMeta > META_PERIOD_MS);
      if (now - lastMeta > META_PERIOD_MS) lastMeta = now;
      lastFlush = now;
    }
  }

  function flush(withMeta) {
    if (!buffer.length || !worker) return;
    const msg = { type: 'a2_batch', lines: buffer };
    if (withMeta) msg.meta = buildMeta(false);
    worker.postMessage(msg);
    buffer = [];
  }

  // cam_worker 가 main 경유로 알려주는 정보 (cam_capture.js 에서 호출)
  function onCamConfig(cfg) { camInfo.config = cfg; }
  function onCamProgress(written) { camInfo.packets = written; }

  // ── 에피소드 목록 / 반출 / 삭제 (2D UI — 세션 밖에서만 사용) ─────────
  async function recRoot() {
    const root = await navigator.storage.getDirectory();
    return root.getDirectoryHandle('rec', { create: true });
  }

  async function listEpisodes() {
    const rec = await recRoot();
    const out = [];
    for await (const [name, handle] of rec.entries()) {
      if (handle.kind !== 'directory') continue;
      let bytes = 0, files = 0;
      for await (const [, fh] of handle.entries()) {
        if (fh.kind === 'file') {
          try { bytes += (await fh.getFile()).size; files++; } catch (e) {}
        }
      }
      out.push({ id: name, bytes, files });
    }
    return out.sort((a, b) => a.id < b.id ? 1 : -1);
  }

  async function refreshList() {
    if (!$list) return;
    const eps = await listEpisodes();
    $list.innerHTML = eps.length ? '' : '<i>(저장된 에피소드 없음)</i>';
    for (const ep of eps) {
      const row = document.createElement('div');
      row.style.cssText = 'margin:6px 0;padding:8px;border:1px solid #333;border-radius:6px';
      row.innerHTML =
        `<code>${ep.id}</code> — ${(ep.bytes / 1e6).toFixed(1)}MB, ${ep.files}개 파일 ` +
        `<button data-act="export" data-id="${ep.id}" style="width:auto;display:inline;padding:6px 10px;margin:2px">내보내기</button>` +
        `<button data-act="delete" data-id="${ep.id}" class="danger" style="width:auto;display:inline;padding:6px 10px;margin:2px">삭제</button>`;
      $list.appendChild(row);
    }
    if ($usage && navigator.storage.estimate) {
      const est = await navigator.storage.estimate();
      // Chrome 133+ 는 quota 가 usage+10GiB 로 고정 보고 — usage 만 표시
      $usage.textContent = `OPFS 사용량: ${(est.usage / 1e6).toFixed(0)}MB`;
    }
  }

  function download(blob, filename) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 30000);
  }

  async function exportEpisode(id) {
    const rec = await recRoot();
    const dir = await rec.getDirectoryHandle(id);
    let n = 0;
    for await (const [name, handle] of dir.entries()) {
      if (handle.kind !== 'file') continue;
      const file = await handle.getFile();
      if (name === 'pose.a2.jsonl') {
        // gzip 압축 후 반출 (약 3배 절감) — 임포터가 .gz 자동 감지
        const gzStream = file.stream().pipeThrough(new CompressionStream('gzip'));
        const blob = await new Response(gzStream).blob();
        download(blob, `${id}.pose.a2.jsonl.gz`);
      } else {
        download(file, `${id}.${name}`);
      }
      n++;
      await new Promise(r => setTimeout(r, 600));   // 다중 다운로드 간격
    }
    log(`${id}: ${n}개 파일 → Downloads (브라우저의 다중 다운로드 허용 필요)`);
  }

  async function deleteEpisode(id) {
    const rec = await recRoot();
    await rec.removeEntry(id, { recursive: true });
    log(`${id} 삭제됨`);
    refreshList();
  }

  if ($list) {
    $list.addEventListener('click', (ev) => {
      const b = ev.target.closest('button');
      if (!b) return;
      if (b.dataset.act === 'export') exportEpisode(b.dataset.id);
      else if (b.dataset.act === 'delete') deleteEpisode(b.dataset.id);
    });
    refreshList();
  }
  const $badge = document.getElementById('rec-mode');
  if ($badge) {
    $badge.textContent = MODE;
    $badge.className = LOCAL_ON ? 'ok' : 'muted';
  }

  window.localRec = {
    mode: MODE, localOn: LOCAL_ON,
    episodeStart, episodeEnd, push, tick,
    onCamConfig, onCamProgress,
    refreshList, exportEpisode, deleteEpisode,
    status: () => ({ mode: MODE, episodeId, counts: { ...counts },
                     camPackets: camInfo.packets, buffered: buffer.length }),
  };
})();
