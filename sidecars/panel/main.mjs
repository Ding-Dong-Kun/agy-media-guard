/**
 * AGY Media Guard Sidecar Backend (Node ESM).
 *
 * Strictly read-only on conversation files; physically decoupled from the Python
 * hooks so hook protection works 100% independently even if this panel is closed.
 *
 * Modes:
 * - Default (AGY host): uses built-in `sidecar_sdk` (`SidecarApp`, `Response`).
 * - Standalone (`--standalone --port 8799`): pure Node HTTP server for browser tests.
 */

import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, openSync, closeSync, readdirSync, readFileSync, renameSync, statSync, unlinkSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { homedir } from 'node:os';
import { basename, dirname, extname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(__dirname, '..', '..');
const MB = 1024 * 1024;

const IMAGE_EXTS = new Set(['.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.tif', '.tiff', '.heic', '.heif', '.avif']);
const VIDEO_EXTS = new Set(['.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v', '.wmv', '.flv', '.mpeg', '.mpg', '.ts', '.3gp']);
const AUDIO_EXTS = new Set(['.mp3', '.wav', '.m4a', '.aac', '.ogg', '.flac', '.wma', '.opus']);
const PDF_EXTS = new Set(['.pdf']);

const NO_STORE = { 'Cache-Control': 'no-store, no-cache, must-revalidate' };

function getCacheDir() {
  const override = String(process.env.AGY_MEDIA_GUARD_CACHE_DIR || '').trim();
  return override ? resolve(override) : join(PLUGIN_ROOT, '.cache');
}

function getConfigPath() {
  const override = String(process.env.AGY_MEDIA_GUARD_CONFIG || '').trim();
  return override ? resolve(override) : join(PLUGIN_ROOT, 'config.json');
}

function readJsonSafe(filePath, fallback) {
  try {
    if (!existsSync(filePath)) return fallback;
    return JSON.parse(readFileSync(filePath, 'utf-8'));
  } catch {
    return fallback;
  }
}

function loadConfig() {
  const defaults = {
    yellow_mb: 14.0,
    red_mb: 20.0,
    base64_overhead_factor: 1.3333,
    progress_step_mb: 3.0,
    show_session_start_banner: true,
    enable_floating_pill: true,
    max_image_mb: 1.5,
    max_video_mb: 3.0,
    max_audio_mb: 3.0,
    max_pdf_mb: 5.0,
    safe_escape_models: ['argon', 'flash'],
    force_bypass_keyword: '[强制放行]',
    raw_image_keyword: '[原图]',
    cache_retention_days: 7,
  };
  const raw = readJsonSafe(getConfigPath(), {});
  const merged = { ...defaults };
  if (raw && typeof raw === 'object') {
    for (const [k, v] of Object.entries(raw)) {
      if (!k.startsWith('_')) merged[k] = v;
    }
  }
  return merged;
}

function classifyMedia(filePath, mimeType = '') {
  const ext = extname(String(filePath || '')).toLowerCase();
  if (IMAGE_EXTS.has(ext)) return 'image';
  if (VIDEO_EXTS.has(ext)) return 'video';
  if (AUDIO_EXTS.has(ext)) return 'audio';
  if (PDF_EXTS.has(ext)) return 'pdf';
  const mt = String(mimeType || '').toLowerCase();
  if (mt.startsWith('image/')) return 'image';
  if (mt.startsWith('video/')) return 'video';
  if (mt.startsWith('audio/')) return 'audio';
  if (mt === 'application/pdf') return 'pdf';
  return null;
}

function normalizePath(raw) {
  if (!raw) return '';
  let p = String(raw).trim();
  if (p.toLowerCase().startsWith('file://')) {
    try {
      p = fileURLToPath(p);
    } catch {
      p = p.replace(/^file:\/\/\/?/i, '');
    }
  }
  return resolve(p);
}

function safeFileSize(p) {
  try {
    const st = statSync(p);
    return st.isFile() ? st.size : 0;
  } catch {
    return 0;
  }
}

/**
 * Fallback on-demand audit of a conversation transcript if hooks haven't logged it yet.
 */
function auditConversationOnDemand(convId, cfg) {
  if (!convId || !/^[a-zA-Z0-9_-]{6,80}$/.test(convId)) return null;
  const brainDir = join(homedir(), '.gemini', 'antigravity', 'brain', convId);
  const tp = join(brainDir, '.system_generated', 'logs', 'transcript.jsonl');
  if (!existsSync(tp)) return null;

  const factor = Number(cfg.base64_overhead_factor || 1.3333);
  const rows = [];
  try {
    const lines = readFileSync(tp, 'utf-8').split(/\r?\n/);
    for (const line of lines) {
      if (!line.trim()) continue;
      try {
        rows.push(JSON.parse(line));
      } catch {
        // ignore malformed partial line
      }
    }
  } catch {
    return null;
  }

  let lastCpPos = -1;
  let lastModel = '';
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    if (r?.type === 'CHECKPOINT' && (!r.status || r.status === 'DONE')) {
      lastCpPos = i;
    }
    if (r?.model) lastModel = String(r.model);
  }

  const active = lastCpPos >= 0 ? rows.slice(lastCpPos + 1) : rows;
  const items = [];
  let textBytes = 0;

  for (let i = 0; i < active.length; i++) {
    const r = active[i];
    if (typeof r?.content === 'string') textBytes += Buffer.byteLength(r.content, 'utf-8');
    if (r?.type === 'USER_INPUT' && Array.isArray(r.media)) {
      for (const m of r.media) {
        const uri = m?.uri || m?.path || '';
        if (!uri) continue;
        const p = normalizePath(uri);
        const rawBytes = safeFileSize(p);
        if (rawBytes <= 0) continue;
        items.push({
          name: basename(p),
          path: p,
          kind: classifyMedia(p, m?.mime_type || m?.mimeType) || 'image',
          source: 'user_upload',
          raw_bytes: rawBytes,
          wire_bytes: Math.round(rawBytes * factor),
        });
      }
    } else if (r?.type === 'PLANNER_RESPONSE' && Array.isArray(r.tool_calls) && r.tool_calls.length) {
      const generics = [];
      for (let j = i + 1; j < active.length && generics.length < r.tool_calls.length; j++) {
        const nxt = active[j];
        if (nxt?.type === 'GENERIC') generics.push(nxt);
        else if (['PLANNER_RESPONSE', 'USER_INPUT', 'CHECKPOINT'].includes(nxt?.type)) break;
      }
      for (let k = 0; k < r.tool_calls.length; k++) {
        const tc = r.tool_calls[k];
        const name = String(tc?.name || '').toLowerCase();
        if (name !== 'read_file' && name !== 'view_file') continue;
        if (k >= generics.length || generics[k]?.status !== 'DONE') continue;
        const args = tc?.args || {};
        const rawPath = args.Path || args.AbsolutePath || args.path || args.file_path || '';
        if (!rawPath) continue;
        const p = normalizePath(rawPath);
        const kind = classifyMedia(p);
        if (!kind) continue;
        const rawBytes = safeFileSize(p);
        if (rawBytes <= 0) continue;
        items.push({
          name: basename(p),
          path: p,
          kind,
          source: 'read_file',
          raw_bytes: rawBytes,
          wire_bytes: Math.round(rawBytes * factor),
        });
      }
    }
  }

  const rawSum = items.reduce((s, x) => s + x.raw_bytes, 0);
  const wireSum = items.reduce((s, x) => s + x.wire_bytes, 0);
  const yellowBytes = Number(cfg.yellow_mb || 14) * MB;
  const redBytes = Number(cfg.red_mb || 20) * MB;
  const level = wireSum >= redBytes ? 'red' : wireSum >= yellowBytes ? 'yellow' : 'green';
  items.sort((a, b) => b.wire_bytes - a.wire_bytes);

  return {
    conversationId: convId,
    level,
    model: lastModel || '当前对话',
    raw_bytes: rawSum,
    wire_bytes: wireSum,
    text_bytes: textBytes,
    yellow_mb: Number(cfg.yellow_mb || 14),
    red_mb: Number(cfg.red_mb || 20),
    media_count: items.length,
    top_items: items.slice(0, 5),
    last_event: 'live_scan',
    last_summary: '实时扫描当前对话记录完成',
    updated_at: new Date().toISOString(),
  };
}

function readLogs(limit = 120) {
  const logPath = join(getCacheDir(), 'guard.jsonl');
  if (!existsSync(logPath)) return [];
  try {
    const lines = readFileSync(logPath, 'utf-8').split(/\r?\n/).filter((l) => l.trim());
    const slice = lines.slice(-Math.max(1, Math.min(400, Number(limit) || 120)));
    const parsed = [];
    for (const line of slice) {
      try {
        parsed.push(JSON.parse(line));
      } catch {
        // skip corrupted line
      }
    }
    return parsed.reverse();
  } catch {
    return [];
  }
}

function readHandoffs(limit = 6) {
  const dir = join(getCacheDir(), 'handoffs');
  if (!existsSync(dir)) return [];
  try {
    const entries = readdirSync(dir)
      .filter((f) => f.endsWith('.md'))
      .map((name) => {
        const full = join(dir, name);
        const st = statSync(full);
        return { name, path: full, mtimeMs: st.mtimeMs, size: st.size };
      })
      .sort((a, b) => b.mtimeMs - a.mtimeMs)
      .slice(0, limit);

    return entries.map((e) => {
      let relayPrompt = `请先读取交接卡 ${e.path}，接手上一个对话的进度并继续执行。`;
      try {
        const text = readFileSync(e.path, 'utf-8');
        const m = text.match(/```text\s*([\s\S]*?)```/);
        if (m && m[1].trim()) relayPrompt = m[1].trim();
      } catch {
        // fallback prompt
      }
      return {
        name: e.name,
        path: e.path,
        updated_at: new Date(e.mtimeMs).toISOString(),
        size: e.size,
        relay_prompt: relayPrompt,
      };
    });
  } catch {
    return [];
  }
}

function buildSnapshot(query = {}) {
  const cfg = loadConfig();
  const cacheDir = getCacheDir();
  const live = readJsonSafe(join(cacheDir, 'live_status.json'), {
    updated_at: new Date().toISOString(),
    active_conversation_id: '',
    stats: {
      checks: 0,
      images_compressed: 0,
      bytes_saved: 0,
      videos_blocked: 0,
      yellow_alerts: 0,
      red_stops: 0,
    },
    conversations: {},
  });

  const convsMap = { ...(live.conversations || {}) };
  const requestedCid = String(query?.conversationId || '').trim();

  if (requestedCid && !convsMap[requestedCid]) {
    const scanned = auditConversationOnDemand(requestedCid, cfg);
    if (scanned) convsMap[requestedCid] = scanned;
  }

  const convList = Object.values(convsMap).sort((a, b) =>
    String(b?.updated_at || '').localeCompare(String(a?.updated_at || ''))
  );

  let selected = null;
  if (requestedCid && convsMap[requestedCid]) {
    selected = convsMap[requestedCid];
  } else if (live.active_conversation_id && convsMap[live.active_conversation_id]) {
    selected = convsMap[live.active_conversation_id];
  } else if (convList.length > 0) {
    selected = convList[0];
  } else {
    selected = {
      conversationId: requestedCid || '',
      level: 'green',
      model: '待命',
      raw_bytes: 0,
      wire_bytes: 0,
      text_bytes: 0,
      yellow_mb: Number(cfg.yellow_mb || 14),
      red_mb: Number(cfg.red_mb || 20),
      media_count: 0,
      top_items: [],
      last_event: 'idle',
      last_summary: '媒体护盾已就位，发送任意消息即可实时刷新水位',
      updated_at: new Date().toISOString(),
    };
  }

  return {
    ok: true,
    server_time: new Date().toISOString(),
    config: {
      yellow_mb: Number(cfg.yellow_mb || 14),
      red_mb: Number(cfg.red_mb || 20),
      base64_overhead_factor: Number(cfg.base64_overhead_factor || 1.3333),
      progress_step_mb: Number(cfg.progress_step_mb || 3),
      max_image_mb: Number(cfg.max_image_mb || 1.5),
      max_video_mb: Number(cfg.max_video_mb || 3.0),
      safe_escape_models: cfg.safe_escape_models || ['argon', 'flash'],
      force_bypass_keyword: cfg.force_bypass_keyword || '[强制放行]',
      raw_image_keyword: cfg.raw_image_keyword || '[原图]',
      cache_retention_days: Number(cfg.cache_retention_days || 7),
    },
    stats: live.stats || {
      checks: 0,
      images_compressed: 0,
      bytes_saved: 0,
      videos_blocked: 0,
      yellow_alerts: 0,
      red_stops: 0,
    },
    selected,
    conversations: convList.map((c) => ({
      conversationId: c.conversationId,
      level: c.level || 'green',
      wire_bytes: c.wire_bytes || 0,
      model: c.model || '',
      updated_at: c.updated_at || '',
    })),
    logs: readLogs(query?.limit || 120),
    handoffs: readHandoffs(6),
    pill: getPillStatus(cfg),
  };
}

function isPidAliveSafe(pid) {
  const n = Number(pid || 0);
  if (!Number.isFinite(n) || n <= 0) return false;
  try {
    process.kill(n, 0);
    return true;
  } catch (err) {
    return err?.code === 'EPERM';
  }
}

function getPillStatus(cfgOverride = null) {
  const cfg = cfgOverride || loadConfig();
  const cacheDir = getCacheDir();
  const rt = readJsonSafe(join(cacheDir, 'pill_runtime.json'), null);
  const lock = readJsonSafe(join(cacheDir, 'pill.lock'), null);
  const pidFromProc = (pillProc && pillProc.exitCode === null && !pillProc.killed) ? Number(pillProc.pid || 0) : 0;
  const pidFromFile = Number((rt && rt.pid) || (lock && lock.pid) || 0);
  const pid = pidFromProc || pidFromFile;
  const running = pidFromProc > 0 || (pid > 0 && isPidAliveSafe(pid));
  const hiddenToTray = Boolean(running && rt && rt.hidden_to_tray);
  const visible = Boolean(running && !hiddenToTray && (rt ? rt.visible !== false : true));
  return {
    enabled: cfg.enable_floating_pill !== false,
    running,
    visible,
    hidden_to_tray: hiddenToTray,
    tray_active: Boolean(running && rt && rt.tray_active),
    pid: running ? pid : 0,
  };
}

function sendPillControl(action = 'toggle', allowSpawn = true) {
  const act = ['show', 'hide', 'toggle', 'shutdown'].includes(String(action || '').toLowerCase())
    ? String(action).toLowerCase()
    : 'toggle';
  const cacheDir = getCacheDir();
  mkdirSync(cacheDir, { recursive: true });
  const ctrlPath = join(cacheDir, 'pill_control.json');
  const prev = readJsonSafe(ctrlPath, { seq: 0 });
  const nextSeq = Number(prev?.seq || 0) + 1;

  const statusBefore = getPillStatus();
  const resolvedAction = act === 'toggle'
    ? (statusBefore.visible ? 'hide' : 'show')
    : act;

  if (resolvedAction === 'show' && allowSpawn && !statusBefore.running) {
    reconcileFloatingPill(true);
  }

  const tmp = join(cacheDir, `pill_control.${process.pid}.tmp`);
  writeFileSync(tmp, JSON.stringify({
    seq: nextSeq,
    action: resolvedAction,
    ts: new Date().toISOString(),
  }, null, 2), 'utf-8');
  try {
    renameSync(tmp, ctrlPath);
  } catch {
    writeFileSync(ctrlPath, readFileSync(tmp, 'utf-8'), 'utf-8');
    try { unlinkSync(tmp); } catch {}
  }
  return {
    ok: true,
    action: resolvedAction,
    seq: nextSeq,
    pill: {
      ...getPillStatus(),
      visible: resolvedAction === 'show',
      hidden_to_tray: resolvedAction === 'hide',
    },
  };
}

function clearLogs() {
  const cacheDir = getCacheDir();
  mkdirSync(cacheDir, { recursive: true });
  writeFileSync(join(cacheDir, 'guard.jsonl'), '', 'utf-8');
  return { ok: true };
}

function readAsset(name) {
  return readFileSync(join(__dirname, name), 'utf-8');
}

const STANDALONE_PRELOAD_JS = `
(function () {
  const params = new URLSearchParams(window.location.search);
  window.sidecar = {
    conversationId: params.get('conversationId') || '',
    fetch: (url, opts) => fetch(url, opts),
    agent: {
      async startConversation(message, title) {
        return { ok: true, simulated: true, title, preview: String(message || '').slice(0, 80) };
      }
    },
    ui: {}
  };
})();
`;

async function startStandalone(port) {
  const server = createServer((req, res) => {
    const url = new URL(req.url || '/', `http://127.0.0.1:${port}`);
    const pathname = url.pathname;

    if (req.method === 'GET' && pathname === '/preload.js') {
      res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8', ...NO_STORE });
      res.end(STANDALONE_PRELOAD_JS);
      return;
    }
    if (req.method === 'GET' && pathname === '/') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', ...NO_STORE });
      res.end(readAsset('index.html'));
      return;
    }
    if (req.method === 'GET' && pathname === '/styles.css') {
      res.writeHead(200, { 'Content-Type': 'text/css; charset=utf-8', ...NO_STORE });
      res.end(readAsset('styles.css'));
      return;
    }
    if (req.method === 'GET' && pathname === '/app.js') {
      res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8', ...NO_STORE });
      res.end(readAsset('app.js'));
      return;
    }
    if (req.method === 'GET' && pathname === '/api/snapshot') {
      const q = Object.fromEntries(url.searchParams.entries());
      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', ...NO_STORE });
      res.end(JSON.stringify(buildSnapshot(q)));
      return;
    }
    if (req.method === 'POST' && pathname === '/api/clear-logs') {
      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', ...NO_STORE });
      res.end(JSON.stringify(clearLogs()));
      return;
    }
    if (req.method === 'POST' && pathname === '/api/pill/visibility') {
      let body = '';
      req.on('data', (c) => { body += c; });
      req.on('end', () => {
        let parsed = {};
        try { parsed = body ? JSON.parse(body) : {}; } catch {}
        res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', ...NO_STORE });
        res.end(JSON.stringify(sendPillControl(parsed?.action || 'toggle', false)));
      });
      return;
    }
    if (req.method === 'GET' && pathname === '/favicon.ico') {
      res.writeHead(204, NO_STORE);
      res.end();
      return;
    }
    if (req.method === 'GET' && pathname === '/healthz') {
      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', ...NO_STORE });
      res.end(JSON.stringify({ ok: true }));
      return;
    }
    res.writeHead(404);
    res.end('Not found');
  });

  await new Promise((resolveListen) => server.listen(port, '127.0.0.1', resolveListen));
  const actualPort = server.address().port;
  console.log(`[agy-media-guard] standalone panel listening on http://127.0.0.1:${actualPort}`);
  process.on('SIGINT', () => server.close(() => process.exit(0)));
  process.on('SIGTERM', () => server.close(() => process.exit(0)));
}

let pillProc = null;
let sidecarShuttingDown = false;

function stopFloatingPill() {
  if (!pillProc) return;
  pillProc = null;
  // Signal graceful shutdown via pill_control.json so floating_pill.py runs Shell_NotifyIconW(NIM_DELETE)
  // cleanly before exiting (~300ms); its parent-PID OpenProcess watchdog also guarantees exit within ~1.5s.
  try {
    sendPillControl('shutdown', false);
  } catch {
    // fallback: parent-PID watchdog still shuts down floating_pill cleanly
  }
}

function resolvePythonGuiExe() {
  if (process.platform !== 'win32') return 'python3';
  const explicit = String(process.env.AGY_MEDIA_GUARD_PYTHONW || '').trim();
  if (explicit && existsSync(explicit)) return explicit;

  // Dynamically discover newest Python 3.x installation under %LOCALAPPDATA%\Programs\Python
  const pyRoot = join(process.env.LOCALAPPDATA || '', 'Programs', 'Python');
  if (existsSync(pyRoot)) {
    try {
      const dirs = readdirSync(pyRoot)
        .filter((d) => /^Python3\d+$/i.test(d))
        .sort((a, b) => b.localeCompare(a, undefined, { numeric: true }));
      for (const d of dirs) {
        const cand = join(pyRoot, d, 'pythonw.exe');
        if (existsSync(cand)) return cand;
      }
    } catch {
      // fallback to PATH
    }
  }
  return 'pythonw.exe';
}

function reconcileFloatingPill(forceSpawn = false) {
  if (sidecarShuttingDown || process.env.AGY_MEDIA_GUARD_DISABLE_PILL === '1') return;
  const cfg = loadConfig();
  if (!cfg.enable_floating_pill && !forceSpawn) {
    stopFloatingPill();
    return;
  }
  if (pillProc && pillProc.exitCode === null && !pillProc.killed) return;

  const pillScript = join(PLUGIN_ROOT, 'scripts', 'floating_pill.py');
  if (!existsSync(pillScript)) return;

  const cacheDir = getCacheDir();
  mkdirSync(cacheDir, { recursive: true });
  const errLogPath = join(cacheDir, 'pill_error.log');
  let errFd = 'ignore';
  try {
    errFd = openSync(errLogPath, 'a');
  } catch {
    errFd = 'ignore';
  }

  const pyExe = resolvePythonGuiExe();
  try {
    const child = spawn(
      pyExe,
      ['-X', 'utf8', pillScript, '--parent-pid', String(process.pid)],
      {
        cwd: PLUGIN_ROOT,
        env: {
          ...process.env,
          AGY_MEDIA_GUARD_CACHE_DIR: cacheDir,
          AGY_MEDIA_GUARD_CONFIG: getConfigPath(),
        },
        stdio: ['ignore', 'ignore', errFd],
        windowsHide: false,
        detached: false,
      }
    );
    if (typeof errFd === 'number') {
      try { closeSync(errFd); } catch {}
    }
    pillProc = child;
    console.log(`[agy-media-guard] floating pill spawned (pid=${child.pid}, exe=${pyExe})`);
    child.on('exit', (code, signal) => {
      console.log(`[agy-media-guard] floating pill exited (code=${code}, signal=${signal})`);
      if (pillProc === child) pillProc = null;
    });
    child.on('error', (err) => {
      console.error(`[agy-media-guard] floating pill spawn error: ${err?.message || err}`);
      if (pillProc === child) pillProc = null;
    });
  } catch (err) {
    if (typeof errFd === 'number') {
      try { closeSync(errFd); } catch {}
    }
    console.error(`[agy-media-guard] floating pill launch failed: ${err?.message || err}`);
    pillProc = null;
  }
}

async function loadSidecarSdk() {
  try {
    return await import('sidecar_sdk');
  } catch (err) {
    if (err?.code !== 'ERR_MODULE_NOT_FOUND') throw err;
    const candidates = [
      join(homedir(), '.gemini', 'config', 'node_modules', 'sidecar_sdk', 'index.mjs'),
      join(homedir(), '.gemini', 'antigravity', 'lib', 'node_modules', 'sidecar_sdk', 'index.mjs'),
    ];
    for (const dir of String(process.env.NODE_PATH || '').split(process.platform === 'win32' ? ';' : ':').filter(Boolean)) {
      candidates.push(join(dir, 'sidecar_sdk', 'index.mjs'));
    }
    for (const cand of candidates) {
      if (existsSync(cand)) {
        return await import(pathToFileURL(cand).href);
      }
    }
    throw err;
  }
}

async function startSidecarHost() {
  const { SidecarApp, Response } = await loadSidecarSdk();
  const app = new SidecarApp();

  app.page('/', () => new Response(readAsset('index.html'), {
    contentType: 'text/html; charset=utf-8',
    headers: NO_STORE,
  }));
  app.page('/styles.css', () => new Response(readAsset('styles.css'), {
    contentType: 'text/css; charset=utf-8',
    headers: NO_STORE,
  }));
  app.page('/app.js', () => new Response(readAsset('app.js'), {
    contentType: 'application/javascript; charset=utf-8',
    headers: NO_STORE,
  }));
  app.page('/favicon.ico', () => new Response('', {
    status: 204,
    contentType: 'image/x-icon',
    headers: NO_STORE,
  }));

  app.api('/api/snapshot', (data) => new Response(JSON.stringify(buildSnapshot(data || {})), {
    contentType: 'application/json; charset=utf-8',
    headers: NO_STORE,
  }), 'GET');

  app.api('/api/clear-logs', () => new Response(JSON.stringify(clearLogs()), {
    contentType: 'application/json; charset=utf-8',
    headers: NO_STORE,
  }), 'POST');

  app.api('/api/pill/visibility', (data) => new Response(JSON.stringify(sendPillControl(data?.action || 'toggle', true)), {
    contentType: 'application/json; charset=utf-8',
    headers: NO_STORE,
  }), 'POST');

  app.api('/healthz', () => new Response(JSON.stringify({ ok: true }), {
    contentType: 'application/json; charset=utf-8',
    headers: NO_STORE,
  }), 'GET');

  await app.run();

  // Record our own sidecar PID and boot mtimes so edits to main.mjs OR floating_pill.py self-reload cleanly
  const selfFile = fileURLToPath(import.meta.url);
  const pillScriptFile = join(PLUGIN_ROOT, 'scripts', 'floating_pill.py');
  const getMtime = (p) => {
    try { return statSync(p).mtimeMs; } catch { return 0; }
  };
  const bootMtimeMs = getMtime(selfFile);
  const bootPillMtimeMs = getMtime(pillScriptFile);
  try {
    const cd = getCacheDir();
    mkdirSync(cd, { recursive: true });
    writeFileSync(join(cd, 'sidecar.pid'), JSON.stringify({ pid: process.pid, started_at: new Date().toISOString() }), 'utf-8');
  } catch {}

  // Launch and supervise the independent desktop floating pill tied to AGY's lifecycle
  reconcileFloatingPill();
  const pillTimer = setInterval(reconcileFloatingPill, 5000);
  pillTimer.unref?.();

  const driftTimer = setInterval(() => {
    if (sidecarShuttingDown || !bootMtimeMs) return;
    try {
      const cur = getMtime(selfFile);
      const curPill = getMtime(pillScriptFile);
      if (Math.abs(cur - bootMtimeMs) > 10 || (bootPillMtimeMs && Math.abs(curPill - bootPillMtimeMs) > 10)) {
        console.log('[agy-media-guard] plugin sidecar/pill script updated on disk; exiting cleanly for AGY auto-restart');
        cleanupAndExit(0);
      }
    } catch {}
  }, 3000);
  driftTimer.unref?.();

  const cleanupAndExit = (code = 0) => {
    if (sidecarShuttingDown) return;
    sidecarShuttingDown = true;
    clearInterval(pillTimer);
    clearInterval(driftTimer);
    stopFloatingPill();
    process.exit(code);
  };
  process.once('SIGTERM', () => cleanupAndExit(0));
  process.once('SIGINT', () => cleanupAndExit(0));
  process.once('exit', () => {
    sidecarShuttingDown = true;
    stopFloatingPill();
  });
}

const args = process.argv.slice(2);
const standaloneIdx = args.indexOf('--standalone');
if (standaloneIdx >= 0) {
  const portIdx = args.indexOf('--port');
  const port = portIdx >= 0 ? Number(args[portIdx + 1] || 0) : 8799;
  await startStandalone(Number.isFinite(port) ? port : 8799);
} else {
  await startSidecarHost();
}
