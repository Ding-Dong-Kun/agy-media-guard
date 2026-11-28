#!/usr/bin/env node
/**
 * Real Chrome headless CDP browser E2E test for agy-media-guard Sidecar UI.
 *
 * - Runs the REAL Python hooks (SessionStart, PreToolUse, PreInvocation) to populate
 *   Green, Yellow, and Red conversation states + real image compression + video block + handoff.md.
 * - Launches the REAL Node Sidecar panel server.
 * - Launches REAL Chrome headless, clicks every interactive flow, fails on ANY console/page error,
 *   and saves real PNG screenshots to tests/screenshots/ for visual inspection.
 */

import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(__dirname, '..');
const SCREENSHOTS_DIR = join(__dirname, 'screenshots');
mkdirSync(SCREENSHOTS_DIR, { recursive: true });

const MB = 1024 * 1024;

function findChrome() {
  const candidates = [
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
  ];
  for (const p of candidates) {
    if (existsSync(p)) return p;
  }
  throw new Error('No Chrome/Edge binary found for browser E2E test');
}

function getFreePort() {
  return new Promise((res, rej) => {
    const s = createServer();
    s.listen(0, '127.0.0.1', () => {
      const { port } = s.address();
      s.close(() => res(port));
    });
    s.on('error', rej);
  });
}

function runPythonHook(scriptRel, payload, cacheDir) {
  const env = { ...process.env, PLUGIN_ROOT, AGY_MEDIA_GUARD_CACHE_DIR: cacheDir };
  const out = execFileSync('python', ['-X', 'utf8', join(PLUGIN_ROOT, scriptRel)], {
    input: JSON.stringify(payload),
    encoding: 'utf-8',
    env,
  });
  return JSON.parse(out);
}

function writeSizedPng(filePath, sizeBytes) {
  const buf = Buffer.alloc(sizeBytes);
  Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]).copy(buf, 0);
  writeFileSync(filePath, buf);
}

function makeRealNoisyPng(filePath) {
  execFileSync('python', ['-X', 'utf8', '-c', `
import os
from PIL import Image
im = Image.frombytes('RGB', (1200, 900), os.urandom(1200*900*3))
im.save(r'''${filePath}''', format='PNG', compress_level=1)
`]);
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

class CdpClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.seq = 0;
    this.pending = new Map();
    this.consoleErrors = [];
    this.pageErrors = [];
    this.ready = new Promise((resolveReady, rejectReady) => {
      this.ws.addEventListener('open', resolveReady);
      this.ws.addEventListener('error', rejectReady);
    });
    this.ws.addEventListener('message', (ev) => {
      const msg = JSON.parse(String(ev.data));
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve: res, reject: rej } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) rej(new Error(msg.error.message || JSON.stringify(msg.error)));
        else res(msg.result);
      } else if (msg.method === 'Runtime.exceptionThrown') {
        const text = msg.params?.exceptionDetails?.exception?.description || msg.params?.exceptionDetails?.text || 'Uncaught exception';
        this.pageErrors.push(text);
      } else if (msg.method === 'Runtime.consoleAPICalled' && msg.params?.type === 'error') {
        const txt = (msg.params.args || []).map((a) => a.value ?? a.description ?? '').join(' ');
        this.consoleErrors.push(txt);
      } else if (msg.method === 'Log.entryAdded' && msg.params?.entry?.level === 'error') {
        this.consoleErrors.push(msg.params.entry.text || 'Log error');
      }
    });
  }

  send(method, params = {}) {
    const id = ++this.seq;
    return new Promise((resolveReq, rejectReq) => {
      this.pending.set(id, { resolve: resolveReq, reject: rejectReq });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async eval(expression, userGesture = false) {
    const res = await this.send('Runtime.evaluate', {
      expression,
      awaitPromise: true,
      returnByValue: true,
      userGesture,
    });
    if (res.exceptionDetails) {
      throw new Error(`Eval error: ${res.exceptionDetails.text}`);
    }
    return res.result?.value;
  }

  async waitFor(predicateExpr, timeoutMs = 8000) {
    const end = Date.now() + timeoutMs;
    while (Date.now() < end) {
      const ok = await this.eval(`Boolean(${predicateExpr})`);
      if (ok) return;
      await sleep(120);
    }
    throw new Error(`Timed out waiting for: ${predicateExpr}`);
  }

  async screenshot(outFile) {
    const { data } = await this.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
    writeFileSync(outFile, Buffer.from(data, 'base64'));
  }

  close() {
    try { this.ws.close(); } catch {}
  }
}

async function main() {
  const tmpRoot = mkdtempSync(join(tmpdir(), 'agy_mg_ui_'));
  const cacheDir = join(tmpRoot, 'cache');
  const fixtures = join(tmpRoot, 'fixtures');
  const chromeProfile = join(tmpRoot, 'chrome-profile');
  mkdirSync(cacheDir, { recursive: true });
  mkdirSync(fixtures, { recursive: true });

  // Build real Green, Yellow, and Red conversations by running the REAL Python hooks!
  const convs = {};
  for (const tag of ['conv_green_01', 'conv_yellow_02', 'conv_red_03']) {
    const brain = join(tmpRoot, 'brain', tag);
    const uu = join(brain, '.user_uploaded');
    const tp = join(brain, '.system_generated', 'logs', 'transcript.jsonl');
    mkdirSync(uu, { recursive: true });
    mkdirSync(dirname(tp), { recursive: true });
    convs[tag] = { cid: tag, brain, uu, tp };
  }

  // 1) Green conversation: SessionStart + real PNG compression + real video deny + 3.47 MB green progress
  const realPng = join(fixtures, 'ui_mockup_4k.png');
  makeRealNoisyPng(realPng);
  const bigVid = join(fixtures, 'screen_recording.mp4');
  writeSizedPng(bigVid, Math.round(6.5 * MB));

  runPythonHook('scripts/session_start.py', {
    conversationId: convs.conv_green_01.cid,
    transcriptPath: convs.conv_green_01.tp,
    artifactDirectoryPath: convs.conv_green_01.brain,
    modelName: 'gemini-4-neon-xhigh',
  }, cacheDir);

  writeFileSync(convs.conv_green_01.tp, '', 'utf-8');
  runPythonHook('scripts/pre_tool_use.py', {
    conversationId: convs.conv_green_01.cid,
    transcriptPath: convs.conv_green_01.tp,
    artifactDirectoryPath: convs.conv_green_01.brain,
    modelName: 'gemini-4-neon-xhigh',
    lastUserInput: '帮我看下这张大图',
    toolCall: { id: 't1', name: 'read_file', args: { Path: realPng } },
  }, cacheDir);

  runPythonHook('scripts/pre_tool_use.py', {
    conversationId: convs.conv_green_01.cid,
    transcriptPath: convs.conv_green_01.tp,
    artifactDirectoryPath: convs.conv_green_01.brain,
    modelName: 'gemini-4-neon-xhigh',
    lastUserInput: '帮我看录屏',
    toolCall: { id: 't2', name: 'read_file', args: { Path: bigVid } },
  }, cacheDir);

  const greenImg = join(convs.conv_green_01.uu, 'design_preview.png');
  writeSizedPng(greenImg, Math.round(2.7 * MB));
  writeFileSync(convs.conv_green_01.tp, JSON.stringify({
    step_index: '0', type: 'USER_INPUT', status: 'DONE',
    content: '<USER_REQUEST>检查设计图</USER_REQUEST>',
    media: [{ mime_type: 'image/png', uri: greenImg }],
  }) + '\n', 'utf-8');
  runPythonHook('scripts/pre_invocation.py', {
    conversationId: convs.conv_green_01.cid,
    transcriptPath: convs.conv_green_01.tp,
    artifactDirectoryPath: convs.conv_green_01.brain,
    modelName: 'gemini-4-neon-xhigh',
    lastUserInput: '检查设计图',
  }, cacheDir);

  // 2) Yellow conversation: 11.4 MB raw -> 15.20 MB wire
  const y1 = join(convs.conv_yellow_02.uu, 'dashboard_full.png');
  const y2 = join(convs.conv_yellow_02.uu, 'mobile_capture.png');
  writeSizedPng(y1, Math.round(7.4 * MB));
  writeSizedPng(y2, Math.round(4.0 * MB));
  writeFileSync(convs.conv_yellow_02.tp, [
    { step_index: '0', type: 'USER_INPUT', status: 'DONE', content: '<USER_REQUEST>优化看板样式</USER_REQUEST>', media: [{ mime_type: 'image/png', uri: y1 }] },
    { step_index: '2', type: 'USER_INPUT', status: 'DONE', content: '<USER_REQUEST>补一张手机端截图</USER_REQUEST>', media: [{ mime_type: 'image/png', uri: y2 }] },
  ].map((r) => JSON.stringify(r)).join('\n') + '\n', 'utf-8');
  runPythonHook('scripts/pre_invocation.py', {
    conversationId: convs.conv_yellow_02.cid,
    transcriptPath: convs.conv_yellow_02.tp,
    artifactDirectoryPath: convs.conv_yellow_02.brain,
    modelName: 'gemini-4-neon-xhigh',
    lastUserInput: '补一张手机端截图',
  }, cacheDir);

  // 3) Red conversation: 16.0 MB raw -> 21.33 MB wire + real zero-LLM handoff card
  const r1 = join(convs.conv_red_03.uu, 'gameplay_clip_part1.png');
  const r2 = join(convs.conv_red_03.uu, 'gameplay_clip_part2.png');
  writeSizedPng(r1, Math.round(9.0 * MB));
  writeSizedPng(r2, Math.round(7.0 * MB));
  writeFileSync(convs.conv_red_03.tp, [
    { step_index: '0', type: 'USER_INPUT', status: 'DONE', content: '<USER_REQUEST>修复模型卡死在 Working 的架构问题</USER_REQUEST>', media: [{ mime_type: 'image/png', uri: r1 }] },
    { step_index: '1', type: 'PLANNER_RESPONSE', status: 'DONE', tool_calls: [{ name: 'edit_file', args: { Path: 'C:/proj/guard.py' } }] },
    { step_index: '2', type: 'GENERIC', status: 'DONE', content: 'ok' },
    { step_index: '3', type: 'USER_INPUT', status: 'DONE', content: '<USER_REQUEST>再传第二张大截图</USER_REQUEST>', media: [{ mime_type: 'image/png', uri: r2 }] },
  ].map((r) => JSON.stringify(r)).join('\n') + '\n', 'utf-8');
  runPythonHook('scripts/pre_invocation.py', {
    conversationId: convs.conv_red_03.cid,
    transcriptPath: convs.conv_red_03.tp,
    artifactDirectoryPath: convs.conv_red_03.brain,
    workspacePaths: ['C:/proj'],
    modelName: 'gemini-4-neon-xhigh',
    lastUserInput: '再传第二张大截图',
  }, cacheDir);

  // Start real Sidecar server in standalone mode
  const webPort = await getFreePort();
  const cdpPort = await getFreePort();
  const serverProc = spawn('node', [join(PLUGIN_ROOT, 'sidecars', 'panel', 'main.mjs'), '--standalone', '--port', String(webPort)], {
    env: { ...process.env, AGY_MEDIA_GUARD_CACHE_DIR: cacheDir },
    stdio: ['ignore', 'pipe', 'pipe'],
  });

  await new Promise((resolveReady, rejectReady) => {
    const timer = setTimeout(() => rejectReady(new Error('Sidecar server startup timeout')), 6000);
    serverProc.stdout.on('data', (chunk) => {
      if (String(chunk).includes('listening on')) {
        clearTimeout(timer);
        resolveReady();
      }
    });
    serverProc.on('exit', (code) => {
      clearTimeout(timer);
      rejectReady(new Error(`Sidecar server exited early with code ${code}`));
    });
  });

  const chromeBin = findChrome();
  const chromeProc = spawn(chromeBin, [
    '--headless=new',
    '--disable-gpu',
    '--no-sandbox',
    `--remote-debugging-port=${cdpPort}`,
    `--user-data-dir=${chromeProfile}`,
    '--window-size=420,900',
    'about:blank',
  ], { stdio: 'ignore' });

  let cdp = null;
  try {
    // Wait for CDP endpoint
    let target = null;
    for (let i = 0; i < 40; i++) {
      try {
        const list = await fetch(`http://127.0.0.1:${cdpPort}/json/list`).then((r) => r.json());
        target = list.find((t) => t.type === 'page' && t.webSocketDebuggerUrl);
        if (target) break;
      } catch {}
      await sleep(150);
    }
    assert.ok(target, 'Failed to connect to headless Chrome CDP');

    cdp = new CdpClient(target.webSocketDebuggerUrl);
    await cdp.ready;
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Log.enable');
    await cdp.send('Page.bringToFront');
    try {
      await cdp.send('Browser.grantPermissions', {
        origin: `http://127.0.0.1:${webPort}`,
        permissions: ['clipboardReadWrite', 'clipboardSanitizedWrite'],
      });
    } catch {}
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: 420, height: 900, deviceScaleFactor: 2, mobile: false,
    });

    // Step 1: Open Green conversation
    await cdp.send('Page.navigate', { url: `http://127.0.0.1:${webPort}/?conversationId=${convs.conv_green_01.cid}` });
    await cdp.waitFor(`document.getElementById('wire-mb-num')?.textContent === '3.60'`);
    const lv1 = await cdp.eval(`document.getElementById('app').getAttribute('data-level')`);
    assert.equal(lv1, 'green', `Expected green level, got ${lv1}`);
    const savedText = await cdp.eval(`document.getElementById('stat-saved').textContent`);
    assert.notEqual(savedText, '0.00 MB', 'Expected real compressed image byte savings');
    const blockedCount = await cdp.eval(`document.getElementById('stat-blocked').textContent`);
    assert.equal(blockedCount, '1', 'Expected 1 blocked video');
    const topbarGeom = await cdp.eval(`(() => {
      const hero = document.getElementById('hero-card').getBoundingClientRect();
      const topbar = document.querySelector('.topbar').getBoundingClientRect();
      const refresh = document.getElementById('btn-refresh').getBoundingClientRect();
      return {
        scrollOverflow: document.documentElement.scrollWidth - window.innerWidth,
        topbarRightDiff: Math.round(topbar.right - hero.right),
        rightDiff: Math.round(refresh.right - hero.right),
      };
    })()`);
    assert.ok(topbarGeom.scrollOverflow <= 0, `Horizontal overflow detected: ${JSON.stringify(topbarGeom)}`);
    assert.ok(topbarGeom.topbarRightDiff <= 1 && topbarGeom.rightDiff <= 1, `Topbar refresh button overflows hero card right edge: ${JSON.stringify(topbarGeom)}`);
    await sleep(300);
    const shot1 = join(SCREENSHOTS_DIR, 'panel_01_green.png');
    await cdp.screenshot(shot1);

    // Step 2: Switch to Yellow conversation via dropdown
    await cdp.eval(`(() => {
      const sel = document.getElementById('conv-select');
      sel.value = '${convs.conv_yellow_02.cid}';
      sel.dispatchEvent(new Event('change', { bubbles: true }));
    })()`);
    await cdp.waitFor(`document.getElementById('app').getAttribute('data-level') === 'yellow'`);
    const pillYellow = await cdp.eval(`document.getElementById('status-pill').textContent`);
    assert.ok(pillYellow.includes('黄灯'), `Expected yellow pill, got ${pillYellow}`);
    await sleep(450);
    const shot2 = join(SCREENSHOTS_DIR, 'panel_02_yellow.png');
    await cdp.screenshot(shot2);

    // Step 3: Switch to Red conversation, filter logs, click Copy Relay button
    await cdp.eval(`(() => {
      const sel = document.getElementById('conv-select');
      sel.value = '${convs.conv_red_03.cid}';
      sel.dispatchEvent(new Event('change', { bubbles: true }));
    })()`);
    await cdp.waitFor(`document.getElementById('app').getAttribute('data-level') === 'red'`);
    const pillRed = await cdp.eval(`document.getElementById('status-pill').textContent`);
    assert.ok(pillRed.includes('红灯'), `Expected red pill, got ${pillRed}`);
    const handoffText = await cdp.eval(`document.getElementById('handoff-prompt-text')?.textContent || ''`);
    assert.ok(handoffText.includes('handoff_'), `Expected real handoff prompt, got ${handoffText}`);

    // Click filter pill "拦截与压图"
    await cdp.eval(`document.querySelector('.filter-pill[data-filter="action"]').click()`);
    const actionCount = await cdp.eval(`document.querySelectorAll('#log-stream .log-item').length`);
    assert.ok(actionCount >= 2, `Expected >=2 action logs (image_compressed + video_denied), got ${actionCount}`);

    // Switch back to "全部" and click Copy Relay button (with real userGesture)
    await cdp.eval(`document.querySelector('.filter-pill[data-filter="all"]').click()`, true);
    await cdp.eval(`document.getElementById('btn-copy-handoff').click()`, true);
    await cdp.waitFor(`document.getElementById('toast').classList.contains('show')`);
    const toastTxt = await cdp.eval(`document.getElementById('toast').textContent`);
    assert.equal(toastTxt, '已复制接力口令 ✓', `Expected successful copy toast, got: ${toastTxt}`);
    await sleep(400);
    const shot3 = join(SCREENSHOTS_DIR, 'panel_03_red_handoff.png');
    await cdp.screenshot(shot3);

    // Step 4: Click Pill Toggle button ("召回浮条") -> verify API writes pill_control.json + toast
    const pillBtnTxt = await cdp.eval(`document.getElementById('btn-pill-toggle')?.textContent?.trim()`);
    assert.ok(pillBtnTxt === '召回浮条' || pillBtnTxt === '隐藏浮条', `Unexpected pill toggle label: ${pillBtnTxt}`);
    await cdp.eval(`document.getElementById('btn-pill-toggle').click()`, true);
    await cdp.waitFor(`document.getElementById('toast').textContent.includes('浮条')`);
    const ctrlPath = join(cacheDir, 'pill_control.json');
    assert.ok(existsSync(ctrlPath), 'Expected pill_control.json after clicking pill toggle button');
    const ctrl = JSON.parse(readFileSync(ctrlPath, 'utf-8'));
    assert.ok(ctrl.seq >= 1 && (ctrl.action === 'show' || ctrl.action === 'hide'));

    // Step 5: Click Pause, then Clear Logs -> verify logs cleared cleanly
    await cdp.eval(`document.getElementById('btn-pause').click()`);
    const pausedAttr = await cdp.eval(`document.getElementById('btn-pause').getAttribute('aria-pressed')`);
    assert.equal(pausedAttr, 'true');
    await cdp.eval(`document.getElementById('btn-clear').click()`);
    await cdp.waitFor(`document.querySelectorAll('#log-stream .log-item').length === 0`);
    await sleep(300);
    const shot4 = join(SCREENSHOTS_DIR, 'panel_04_cleared.png');
    await cdp.screenshot(shot4);

    // Zero console/page errors assertion (prove-it strict bar!)
    assert.deepEqual(cdp.pageErrors, [], `Uncaught page errors: ${JSON.stringify(cdp.pageErrors)}`);
    assert.deepEqual(cdp.consoleErrors, [], `Console errors: ${JSON.stringify(cdp.consoleErrors)}`);

    console.log(JSON.stringify({
      ok: true,
      passed: 4,
      failed: 0,
      console_errors: 0,
      page_errors: 0,
      screenshots: [shot1, shot2, shot3, shot4],
    }, null, 2));
  } finally {
    if (cdp) cdp.close();
    chromeProc.kill();
    serverProc.kill();
    await sleep(250);
    rmSync(tmpRoot, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error('BROWSER E2E FAILED:', err);
  process.exit(1);
});
