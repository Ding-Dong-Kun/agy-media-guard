(function () {
  const MB = 1024 * 1024;
  const hostConvId = (window.sidecar && window.sidecar.conversationId) || '';

  let selectedConvId = hostConvId;
  let activeFilter = 'all';
  let paused = false;
  let lastSeenLogTs = '';
  let latestSnapshot = null;
  let toastTimer = null;

  const $ = (id) => document.getElementById(id);

  function apiFetch(url, options) {
    if (window.sidecar && typeof window.sidecar.fetch === 'function') {
      return window.sidecar.fetch(url, options);
    }
    return fetch(url, options);
  }

  function showToast(msg) {
    const el = $('toast');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2400);
  }

  function fmtMb(bytes) {
    return ((Number(bytes) || 0) / MB).toFixed(2);
  }

  function fmtTime(iso) {
    if (!iso) return '--:--:--';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '--:--:--';
    return d.toLocaleTimeString('zh-CN', { hour12: false });
  }

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function eventLabel(ev) {
    const map = {
      session_start: '就位',
      green_check: '绿灯',
      green_progress: '水位',
      yellow_warn: '黄灯',
      yellow_check: '黄灯',
      red_stop: '红灯停',
      safe_model_bypass: '安全放行',
      force_bypass: '强行放行',
      image_compressed: '压图',
      video_compressed: '压视频',
      audio_compressed: '压音频',
      frames_extracted: '抽帧',
      video_sliced: '切视频',
      image_raw_bypass: '原图',
      video_denied: '拦视频',
      audio_denied: '拦音频',
      pdf_denied: '拦PDF',
      budget_denied: '防爆拦',
      text_denied: '拦大文本',
    };
    return map[ev] || ev || '事件';
  }

  function matchesFilter(log) {
    if (activeFilter === 'all') return true;
    if (activeFilter === 'action') {
      return ['image_compressed', 'video_compressed', 'audio_compressed', 'frames_extracted', 'video_sliced', 'video_denied', 'audio_denied', 'pdf_denied', 'budget_denied', 'text_denied'].includes(log.event);
    }
    if (activeFilter === 'alert') {
      return log.level === 'yellow' || log.level === 'red' || ['yellow_warn', 'red_stop', 'safe_model_bypass', 'force_bypass'].includes(log.event);
    }
    return true;
  }

  function renderConvSelect(convs, curId) {
    const sel = $('conv-select');
    const items = Array.isArray(convs) ? convs : [];
    const options = [];
    if (hostConvId && !items.some((c) => c.conversationId === hostConvId)) {
      options.push({ conversationId: hostConvId, level: 'green', wire_bytes: 0 });
    }
    options.push(...items);

    const html = options.length
      ? options.map((c) => {
          const dot = c.level === 'red' ? '🔴' : c.level === 'yellow' ? '🟡' : '🟢';
          const isCur = c.conversationId && c.conversationId === hostConvId;
          const label = isCur ? '当前' : (c.conversationId || '默认').slice(0, 8);
          return `<option value="${escapeHtml(c.conversationId)}">${dot} ${escapeHtml(label)} · ${fmtMb(c.wire_bytes)}M</option>`;
        }).join('')
      : '<option value="">当前对话</option>';

    if (sel.innerHTML !== html) {
      sel.innerHTML = html;
    }
    if (curId && [...sel.options].some((o) => o.value === curId)) {
      sel.value = curId;
    }
  }

  function renderSnapshot(snap) {
    latestSnapshot = snap;
    const sel = snap.selected || {};
    const cfg = snap.config || {};
    const stats = snap.stats || {};

    const yellowMb = Number(sel.yellow_mb || cfg.yellow_mb || 14);
    const redMb = Number(sel.red_mb || cfg.red_mb || 20);
    const wireBytes = Number(sel.wire_bytes || 0);
    const rawBytes = Number(sel.raw_bytes || 0);
    const wireMb = wireBytes / MB;
    const remainMb = Math.max(0, redMb - wireMb);
    const level = sel.level || (wireMb >= redMb ? 'red' : wireMb >= yellowMb ? 'yellow' : 'green');

    $('app').setAttribute('data-level', level);

    const pillText = level === 'red'
      ? '红灯 · 已熔断叫停'
      : level === 'yellow'
        ? '黄灯 · 建议交接新开'
        : '绿灯 · 安全运行';
    $('status-pill').textContent = pillText;
    $('wire-mb-num').textContent = wireMb.toFixed(2);
    $('red-cap-label').textContent = `/ ${redMb} MB 传输折算`;
    $('raw-mb-num').textContent = `${fmtMb(rawBytes)} MB`;
    $('remain-mb-num').textContent = `${remainMb.toFixed(2)} MB`;
    $('model-tag').textContent = sel.model || '待命';
    $('latency-chip').textContent = sel.last_elapsed_ms != null ? `${sel.last_elapsed_ms} ms` : '实时';

    const pct = Math.max(0, Math.min(100, (wireMb / Math.max(1, redMb)) * 100));
    const yellowPct = Math.max(5, Math.min(95, (yellowMb / Math.max(1, redMb)) * 100));
    $('gauge-fill').style.width = `${pct.toFixed(1)}%`;
    $('gauge-marker-yellow').style.left = `${yellowPct.toFixed(1)}%`;
    $('gauge-wrap').setAttribute('aria-valuemax', String(redMb));
    $('gauge-wrap').setAttribute('aria-valuenow', wireMb.toFixed(2));
    $('scale-yellow').textContent = `黄灯 ${yellowMb} MB`;
    $('scale-red').textContent = `红灯 ${redMb} MB`;

    // Stats
    $('stat-checks').textContent = String(stats.checks || 0);
    $('stat-saved').textContent = `${fmtMb(stats.bytes_saved || 0)} MB`;
    $('stat-blocked').textContent = String(stats.videos_blocked || 0);
    $('stat-red').textContent = String(stats.red_stops || 0);

    // Conversation selector
    renderConvSelect(snap.conversations, sel.conversationId || selectedConvId);

    // Top media
    const top = Array.isArray(sel.top_items) ? sel.top_items : [];
    $('media-count-meta').textContent = `${sel.media_count || top.length} 项媒体`;
    if (!top.length) {
      $('media-list').innerHTML = '<div class="empty-hint">当前对话暂无大媒体记录（0 污染）</div>';
    } else {
      $('media-list').innerHTML = top.map((it) => {
        const isUp = String(it.source || '').includes('upload');
        const ratio = Math.min(100, Math.max(4, ((it.wire_bytes || 0) / (redMb * MB)) * 100));
        return `
          <div class="media-row">
            <div class="media-row-top">
              <span class="src-badge ${isUp ? 'upload' : ''}">${isUp ? '上传' : '读取'}</span>
              <span class="media-name" title="${escapeHtml(it.path)}">${escapeHtml(it.name)}</span>
              <span class="media-size">${fmtMb(it.raw_bytes)} → ${fmtMb(it.wire_bytes)}M</span>
            </div>
            <div class="media-bar"><i style="width:${ratio.toFixed(1)}%"></i></div>
          </div>`;
      }).join('');
    }

    // Handoff dock
    const handoffs = Array.isArray(snap.handoffs) ? snap.handoffs : [];
    const latestHandoff = handoffs[0] || (sel.latest_relay_prompt ? {
      name: '最新交接卡',
      updated_at: sel.updated_at,
      relay_prompt: sel.latest_relay_prompt,
    } : null);

    if (latestHandoff) {
      const metaEl = $('handoff-meta');
      metaEl.textContent = `${fmtTime(latestHandoff.updated_at)} · ${latestHandoff.name}`;
      metaEl.title = latestHandoff.name;
      $('handoff-body').innerHTML = `
        <div class="handoff-box">
          <div class="handoff-prompt" id="handoff-prompt-text">${escapeHtml(latestHandoff.relay_prompt)}</div>
          <div class="handoff-actions">
            <button type="button" class="btn-secondary" id="btn-copy-handoff">复制接力口令</button>
            <button type="button" class="btn-primary" id="btn-new-handoff-conv">一键新建接力对话</button>
          </div>
        </div>`;
      $('btn-copy-handoff').addEventListener('click', () => copyRelay(latestHandoff.relay_prompt));
      $('btn-new-handoff-conv').addEventListener('click', () => startHandoffConversation(latestHandoff.relay_prompt));
    } else {
      $('handoff-meta').textContent = '待命';
      $('handoff-body').innerHTML = '<div class="empty-hint">撞红灯时自动秒出交接卡；平时在聊天框说「帮我交接开新对话」也会生成。</div>';
    }

    // Logs
    renderLogs(snap.logs || []);

    // Floating pill visibility button sync
    const pillBtn = $('btn-pill-toggle');
    if (pillBtn) {
      const pill = snap.pill || {};
      const isVisible = Boolean(pill.visible);
      pillBtn.textContent = isVisible ? '隐藏浮条' : '召回浮条';
      pillBtn.classList.toggle('is-recall', !isVisible);
      pillBtn.title = isVisible
        ? '点击把桌面迷你浮条隐藏到右下角系统托盘'
        : '点击立刻在桌面重新显示迷你浮条';
    }

    // Footer
    $('footer-strip').innerHTML = `
      <span>黄 ${yellowMb} MB · 红 ${redMb} MB · 压图 &gt;${cfg.max_image_mb || 1.5} MB · 拦视频 &gt;${cfg.max_video_mb || 3} MB · ${cfg.cache_retention_days || 7}天清缓存</span>
      <span class="footer-sub">安全逃生模型：${escapeHtml((cfg.safe_escape_models || ['argon', 'flash']).join(' / '))} · 暗号：${escapeHtml(cfg.force_bypass_keyword || '[强制放行]')}</span>`;
  }

  function renderLogs(logs) {
    const filtered = logs.filter(matchesFilter);
    const stream = $('log-stream');
    if (!filtered.length) {
      stream.innerHTML = '<div class="empty-hint">暂无匹配日志记录</div>';
      return;
    }
    const newestTs = filtered[0]?.ts || '';
    const isFresh = Boolean(lastSeenLogTs && newestTs && newestTs !== lastSeenLogTs);
    if (newestTs) lastSeenLogTs = newestTs;

    stream.innerHTML = filtered.slice(0, 80).map((log, idx) => {
      const lv = log.level === 'red' ? 'level-red' : log.level === 'yellow' ? 'level-yellow' : 'level-green';
      const animClass = (isFresh && idx === 0) ? 'fresh' : '';
      const ms = log.elapsed_ms != null ? `${log.elapsed_ms}ms` : '';
      return `
        <div class="log-item ${lv} ${animClass}">
          <span class="log-time">${fmtTime(log.ts)}</span>
          <span class="log-tag">${escapeHtml(eventLabel(log.event))}</span>
          <span class="log-text">${escapeHtml(log.summary || '')}</span>
          <span class="log-ms">${escapeHtml(ms)}</span>
        </div>`;
    }).join('');
  }

  async function copyRelay(text) {
    let copied = false;
    // Try synchronous execCommand first while user click activation is active
    // (reliable inside Electron/AGY sidecar iframes where Clipboard API permissions may be restricted)
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.top = '0';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      copied = Boolean(document.execCommand('copy'));
      ta.remove();
    } catch {
      copied = false;
    }
    if (!copied && navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        copied = true;
      } catch {
        copied = false;
      }
    }
    showToast(copied ? '已复制接力口令 ✓' : '请手动选中上方口令复制');
  }

  async function startHandoffConversation(relayPrompt) {
    if (!window.sidecar || !window.sidecar.agent || typeof window.sidecar.agent.startConversation !== 'function') {
      showToast('当前环境不支持一键建房，已为你复制口令');
      await copyRelay(relayPrompt);
      return;
    }
    try {
      showToast('正在创建接力新对话…');
      await window.sidecar.agent.startConversation(relayPrompt, '接力对话（媒体护盾）');
      showToast('新对话已创建，请在左侧列表切换进入 ✓');
    } catch (err) {
      showToast(`新建失败：${err?.message || err}`);
    }
  }

  async function poll(manual = false) {
    if (paused && !manual) return;
    if (manual) {
      const btn = $('btn-refresh');
      btn.classList.remove('spinning');
      void btn.offsetWidth;
      btn.classList.add('spinning');
    }
    try {
      const qs = selectedConvId ? `?conversationId=${encodeURIComponent(selectedConvId)}` : '';
      const res = await apiFetch(`/api/snapshot${qs}`, { method: 'GET' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const snap = await res.json();
      renderSnapshot(snap);
    } catch (err) {
      $('live-status-text').textContent = `连接重试中 (${err?.message || 'err'})`;
    }
  }

  $('conv-select').addEventListener('change', (e) => {
    selectedConvId = e.target.value;
    void poll(true);
  });

  $('btn-refresh').addEventListener('click', () => {
    void poll(true);
  });

  $('btn-pill-toggle').addEventListener('click', async () => {
    const isCurrentlyVisible = Boolean(latestSnapshot?.pill?.visible);
    const nextAction = isCurrentlyVisible ? 'hide' : 'show';
    try {
      const res = await apiFetch('/api/pill/visibility', {
        method: 'POST',
        body: JSON.stringify({ action: nextAction }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      const shown = data?.action === 'show';
      showToast(shown ? '已召回桌面浮条 ✓' : '浮条已隐藏到右下角托盘');
      await poll(true);
    } catch {
      showToast('切换桌面浮条失败');
    }
  });

  $('btn-pause').addEventListener('click', () => {
    paused = !paused;
    const btn = $('btn-pause');
    btn.setAttribute('aria-pressed', String(paused));
    btn.textContent = paused ? '恢复' : '暂停';
    $('heartbeat-dot').classList.toggle('paused', paused);
    $('live-status-text').textContent = paused ? '已暂停刷新' : '运行中 · 实时监测';
  });

  $('btn-clear').addEventListener('click', async () => {
    try {
      await apiFetch('/api/clear-logs', { method: 'POST', body: '{}' });
      showToast('前台日志已清空');
      await poll(true);
    } catch {
      showToast('清空日志失败');
    }
  });

  document.querySelectorAll('.filter-pill').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.filter-pill').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      activeFilter = btn.getAttribute('data-filter') || 'all';
      if (latestSnapshot) renderLogs(latestSnapshot.logs || []);
    });
  });

  void poll(false);
  setInterval(() => {
    if (!document.hidden) void poll(false);
  }, 1500);
})();
