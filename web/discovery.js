/* AgentBench 1.1.5 — Universal Agent Discovery Settings & Agent Detail Drawer */
(function () {
  'use strict';

  const SOURCE_LABELS = {
    manual: '手动指定',
    msix: 'MSIX / 应用商店',
    registry_uninstall: 'Windows 安装注册表',
    registry_app_paths: 'Windows App Paths',
    running_process: '正在运行的进程',
    default_path: '默认安装目录',
    shortcut_desktop: '桌面快捷方式 (.lnk)',
    shortcut_start_menu: '开始菜单快捷方式 (.lnk)',
    process_path: '进程 PATH',
    registry_user_path: '用户注册表 PATH',
    registry_system_path: '系统注册表 PATH',
    package_manager: '包管理器目录',
    bundled_cli: '桌面端内置 CLI',
    custom_scan_dir: '自定义扫描目录 (便携版)',
    history_cache: '历史发现缓存',
    app_execution_alias: 'Windows 应用执行别名',
  };

  const SOURCE_TOGGLE_KEYS = [
    ['windows_registry', 'Windows 安装注册表与 App Paths'],
    ['msix', 'MSIX / WindowsApps 商店应用'],
    ['desktop_shortcuts', '桌面快捷方式 (.lnk 真实目标解析)'],
    ['start_menu_shortcuts', '开始菜单快捷方式 (.lnk)'],
    ['running_processes', '已运行进程补充发现'],
    ['cli_env_path', '进程 / 用户 / 系统注册表 PATH'],
    ['package_managers', '包管理器目录 (npm / pnpm / yarn / bun / uv / scoop / cargo)'],
    ['default_paths', '默认安装目录'],
    ['history_cache', '历史发现路径缓存 (自动校验文件存在)'],
  ];

  const STATUS_LABELS = {
    verified: '已验证',
    valid_unverified: '已发现（未校验元数据）',
    pending_confirmation: '等待确认',
    missing_runtime: '运行依赖缺失',
    path_invalid: '手动路径失效',
    invalid_file_type: '文件类型无效',
    invalid_executable: '无效可执行文件',
    identity_mismatch: '程序身份不匹配',
    channel_mismatch: '渠道类型不匹配',
    not_found: '未检测到',
  };

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (m) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[m]));

  let discoveryState = null;
  let activeTab = 'overview';
  let activeDetailAgent = null;
  let activeDetailChannel = '';
  let manualChannel = 'all';
  let searchQuery = '';
  let diagRaw = false;
  let lastLegacySyncWarning = '';
  let reqCounter = 0;
  let latestAcceptedSeq = 0;
  let latestAcceptedConfigRev = -1;
  let latestAcceptedResultRev = -1;
  let latestAcceptedGen = -1;

  const SEARCH_ICON_SVG = '<svg class="search-icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>';

  function syncSlidingPill(container, pillSel, btnSel, immediate) {
    if (!container || typeof container.querySelector !== 'function') return;
    const pill = container.querySelector(pillSel);
    const active = container.querySelector(`${btnSel}[aria-selected="true"]`);
    if (!pill || !pill.style || !active || typeof active.getBoundingClientRect !== 'function' || typeof container.getBoundingClientRect !== 'function') return;
    const cRect = container.getBoundingClientRect();
    const bRect = active.getBoundingClientRect();
    if (!bRect.width || !bRect.height) return;
    const x = bRect.left - cRect.left + (container.scrollLeft || 0);
    const y = bRect.top - cRect.top;
    const snap = Boolean(immediate) || container.dataset?.slidingReady !== 'true';
    if (snap) pill.style.transition = 'none';
    pill.style.width = `${bRect.width.toFixed(1)}px`;
    pill.style.height = `${bRect.height.toFixed(1)}px`;
    pill.style.transform = `translate3d(${x.toFixed(1)}px, ${y.toFixed(1)}px, 0)`;
    pill.style.opacity = '1';
    if (container.dataset) container.dataset.slidingReady = 'true';
    if (snap) {
      void pill.offsetWidth;
      pill.style.transition = '';
    }
  }

  function syncDiscoveryPills(immediate) {
    const modal = $('discovery-modal');
    if (!modal || modal.hidden) return;
    const run = () => {
      syncSlidingPill(modal.querySelector?.('.disc-tabs'), '.disc-tabs-pill', '.disc-tab', immediate);
      syncSlidingPill(modal.querySelector?.('.disc-channel-bar'), '.disc-tabs-pill', '.disc-chan-btn', immediate);
    };
    run();
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(run);
  }

  const DIR_STATUS_LABELS = {
    ok: '正常',
    idle: '待扫描',
    disabled: '已停用',
    unavailable: '统计不可用（待刷新）',
    stale: '统计待刷新',
    missing: '目录不存在',
    offline: '磁盘离线',
    network_skipped: '已跳过网络路径',
    cancelled: '已取消',
    error: '读取错误',
  };

  function applyDiscoveryState(nextState, reqSeq) {
    if (!nextState || typeof nextState !== 'object') return false;
    const nextRev = Number(nextState.configRevision ?? nextState.config?.configRevision ?? 0);
    const nextResRev = Number(nextState.resultRevision ?? 0);
    const nextGen = Number(nextState.resultGeneration ?? 0);
    // Always accept explicit configError / rollback / stats-unavailable error states
    if (nextState.configError) {
      latestAcceptedSeq = Math.max(latestAcceptedSeq, reqSeq || 0);
      discoveryState = nextState;
      return true;
    }
    if (nextRev < latestAcceptedConfigRev) return false;
    if (nextRev === latestAcceptedConfigRev && nextResRev < latestAcceptedResultRev && !nextState.snapshotStale) {
      return false;
    }
    if (nextRev === latestAcceptedConfigRev && nextResRev === latestAcceptedResultRev && nextGen < latestAcceptedGen && (reqSeq || 0) < latestAcceptedSeq) {
      return false;
    }
    const isNewerRev = nextRev > latestAcceptedConfigRev || nextResRev > latestAcceptedResultRev;
    latestAcceptedConfigRev = Math.max(latestAcceptedConfigRev, nextRev);
    latestAcceptedResultRev = Math.max(latestAcceptedResultRev, nextResRev);
    latestAcceptedGen = isNewerRev ? nextGen : Math.max(latestAcceptedGen, nextGen);
    latestAcceptedSeq = Math.max(latestAcceptedSeq, reqSeq || 0);
    discoveryState = nextState;
    return true;
  }

  async function apiJson(url, opts) {
    const res = await fetch(url, opts);
    let data = null;
    try { data = await res.json(); } catch (_) { data = {}; }
    if (!res.ok) {
      const err = new Error(data?.errorMessage || data?.detail || data?.error || `HTTP ${res.status}`);
      err.payload = data;
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function toast(msg) {
    if (typeof window.__abToast === 'function') {
      window.__abToast(msg);
      return;
    }
    const bar = $('toast-bar');
    if (!bar) return;
    bar.textContent = msg;
    bar.dataset.open = 'true';
    clearTimeout(bar._t);
    bar._t = setTimeout(() => { bar.dataset.open = 'false'; }, 2800);
  }

  function notifyMutationResult(data, okMsg) {
    const legacyWarn = String((data && data.legacySyncWarning) || '').trim();
    lastLegacySyncWarning = legacyWarn;
    if (data && data.configSaved && data.scanSucceeded === false) {
      const base = data.errorMessage || '设置已保存，但重新扫描失败';
      toast(legacyWarn ? `${base}；${legacyWarn}` : base);
      return;
    }
    if (data && data.scanCompleted && data.scanSucceeded === false) {
      const base = data.errorMessage || '扫描失败，请稍后重试';
      toast(legacyWarn ? `${base}；${legacyWarn}` : base);
      return;
    }
    if (legacyWarn) {
      toast(legacyWarn);
      return;
    }
    if (data && data.duplicate) {
      toast('该扫描目录已存在，已同步配置');
      return;
    }
    toast(okMsg);
  }

  function renderConfigErrorBanner() {
    if (!discoveryState || !discoveryState.configError) return '';
    const code = String(discoveryState.configError || '');
    const msg = String(discoveryState.configErrorMessage || '').trim()
      || '主配置文件 discovery_config.json 损坏或版本冲突，请先修复或恢复有效副本后再操作。';
    return `<div class="disc-alert warn" data-disc-config-error="${esc(code)}"><strong>配置异常（${esc(code)}）：</strong>${esc(msg)}</div>`;
  }

  function renderLegacyWarningBanner() {
    if (!lastLegacySyncWarning) return '';
    return `<div class="disc-alert warn" data-disc-legacy-warning="true">${esc(lastLegacySyncWarning)}</div>`;
  }

  function renderStatsUnavailableBanner() {
    if (!discoveryState || discoveryState.configError || discoveryState.statsAvailable !== false) return '';
    return '<div class="disc-alert warn" data-disc-stats-unavailable="true">最新目录统计暂不可用（待刷新），未知目录数量已显示为「未知」，请点击「强制全量扫描」重建最新统计。</div>';
  }

  function syncModelsPayload(models) {
    if (models && typeof window.__abApplyModels === 'function') {
      window.__abApplyModels(models);
    }
  }

  async function fetchDiscoveryState() {
    const seq = ++reqCounter;
    const data = await apiJson('/api/discovery/state');
    applyDiscoveryState(data, seq);
    return discoveryState;
  }

  function fmtTime(ts) {
    if (!ts) return '—';
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return '—';
    return d.toLocaleTimeString('zh-CN', { hour12: false });
  }

  function sourceLabel(src) {
    return SOURCE_LABELS[src] || src || '—';
  }

  function statusBadge(st) {
    const label = STATUS_LABELS[st] || st || '未知';
    const cls = st === 'verified' ? 'success'
      : (st === 'missing_runtime' || st === 'path_invalid' || st === 'invalid_file_type' || st === 'invalid_executable' || st === 'identity_mismatch' || st === 'channel_mismatch' || st === 'pending_confirmation') ? 'warn'
      : 'muted';
    return `<span class="disc-badge ${cls}">${esc(label)}</span>`;
  }

  function renderTabs(animate) {
    const modal = $('discovery-modal');
    if (!modal) return;
    modal.querySelectorAll('[data-disc-tab]').forEach((btn) => {
      const on = btn.dataset.discTab === activeTab;
      btn.setAttribute('aria-selected', String(on));
      btn.classList.toggle('active', on);
    });
    modal.querySelectorAll('[data-disc-pane]').forEach((pane) => {
      const on = pane.dataset.discPane === activeTab;
      const wasHidden = typeof pane.classList?.contains === 'function' ? pane.classList.contains('hidden') : true;
      pane.classList.toggle('hidden', !on);
      if (on && animate && wasHidden) {
        pane.classList.remove('fp-pane-anim');
        void pane.offsetWidth;
        pane.classList.add('fp-pane-anim');
      }
    });
    if (animate) {
      const body = modal.querySelector?.('.disc-modal-body');
      if (body && typeof body.scrollTop === 'number') body.scrollTop = 0;
    }
    syncDiscoveryPills(!animate);
  }

  function renderOverview() {
    const host = $('disc-pane-overview');
    if (!host || !discoveryState) return;
    const st = discoveryState.stats || {};
    const cfg = discoveryState.config || {};
    const sources = cfg.sources || {};
    const drift = discoveryState.pathDriftWarning || '';
    const cfgErr = discoveryState.configError || '';
    const isStale = Boolean(discoveryState.snapshotStale);

    host.innerHTML = `
      ${renderConfigErrorBanner()}
      ${renderLegacyWarningBanner()}
      ${renderStatsUnavailableBanner()}
      ${(!cfgErr && isStale && discoveryState.statsAvailable !== false) ? '<div class="disc-alert warn" data-disc-stale="true">发现快照已过期（待刷新）：配置、缓存或其它实例已更新，当前显示为旧快照，请点击「强制全量扫描」同步最新结果。</div>' : ''}
      ${drift ? `<div class="disc-alert warn">${esc(drift)}</div>` : ''}
      <div class="disc-kpi-grid">
        <div class="disc-kpi"><span>支持总数</span><strong class="num">${st.supportedCount ?? 0}</strong></div>
        <div class="disc-kpi"><span>已安装</span><strong class="num">${st.installedCount ?? 0}</strong></div>
        <div class="disc-kpi"><span>桌面端</span><strong class="num">${st.hasDesktopCount ?? 0}</strong></div>
        <div class="disc-kpi"><span>CLI</span><strong class="num">${st.hasCliCount ?? 0}</strong></div>
        <div class="disc-kpi"><span>双端可用</span><strong class="num">${st.bothInstalledCount ?? 0}</strong></div>
        <div class="disc-kpi"><span>仅桌面 / 仅 CLI</span><strong class="num">${st.desktopOnlyCount ?? 0} / ${st.cliOnlyCount ?? 0}</strong></div>
        <div class="disc-kpi"><span>便携 / 手动</span><strong class="num">${st.portableCount ?? 0} / ${st.manualOverrideCount ?? 0}</strong></div>
        <div class="disc-kpi"><span>异常项</span><strong class="num">${st.issueCount ?? 0}</strong></div>
      </div>
      <div class="disc-actions-row">
        <button type="button" class="soft-btn primary" data-disc-action="scan-quick">快速刷新发现</button>
        <button type="button" class="soft-btn" data-disc-action="scan-full">强制全量扫描</button>
        <button type="button" class="soft-btn" data-disc-action="clear-cache">清除发现缓存</button>
        <span class="muted-tiny">上次扫描：${esc(fmtTime(discoveryState.scannedAt))} · 耗时 ${esc(discoveryState.durationMs ?? 0)} ms · 缓存命中 ${esc(discoveryState.cacheHits ?? 0)}</span>
      </div>
      <div class="disc-section-title">自动发现来源开关</div>
      <div class="disc-toggles">
        ${SOURCE_TOGGLE_KEYS.map(([key, label]) => `
          <label class="disc-toggle-row">
            <input type="checkbox" data-disc-source="${esc(key)}" ${sources[key] !== false ? 'checked' : ''} />
            <span>${esc(label)}</span>
          </label>
        `).join('')}
      </div>
    `;
  }

  function renderScanDirs() {
    const host = $('disc-pane-scan-dirs');
    if (!host || !discoveryState) return;
    const dirs = (discoveryState.config && discoveryState.config.scanDirs) || [];
    const formatDirMeta = (d) => {
      const stKey = d.status || (d.enabled === false ? 'disabled' : 'idle');
      const stLabel = DIR_STATUS_LABELS[stKey] || stKey;
      const statsKnown = d.statsAvailable !== false
        && d.foundCount !== null
        && d.foundCount !== undefined
        && !['unavailable', 'stale', 'idle', 'disabled'].includes(stKey);
      const countText = statsKnown ? `已发现 ${esc(d.foundCount)} 项` : '已发现 未知';
      const timeText = statsKnown ? esc(fmtTime(d.lastScanned)) : '—';
      return `最大深度 ${esc(d.maxDepth ?? 3)} · 状态：${esc(stLabel)} · ${countText} · 最近扫描 ${timeText}`;
    };
    host.innerHTML = `
      ${renderConfigErrorBanner()}
      ${renderStatsUnavailableBanner()}
      <div class="disc-help">添加存放便携版桌面端或自定义 CLI 的目录（如 <code>D:\\PortableAgents</code>），无需创建联接或修改环境变量即可自动发现。</div>
      <div class="disc-add-row">
        <input id="disc-new-dir-path" type="text" class="fp-input" placeholder="输入本地目录绝对路径，例如 D:\\Tools\\Agents" autocomplete="off" />
        <label class="disc-depth-label">深度
          <select id="disc-new-dir-depth" class="fp-select">
            <option value="2">2</option>
            <option value="3" selected>3</option>
            <option value="4">4</option>
            <option value="5">5</option>
          </select>
        </label>
        <button type="button" class="soft-btn primary" data-disc-action="add-dir">添加目录</button>
      </div>
      <div class="disc-dir-list">
        ${dirs.length === 0
          ? '<div class="muted-label">尚未添加附加扫描目录。</div>'
          : dirs.map((d) => `
            <div class="disc-dir-item">
              <div class="disc-dir-main">
                <label class="disc-toggle-inline">
                  <input type="checkbox" data-dir-toggle="${esc(d.path)}" ${d.enabled ? 'checked' : ''} />
                  <code>${esc(d.path)}</code>
                </label>
                <div class="muted-tiny">
                  ${formatDirMeta(d)}
                </div>
              </div>
              <div class="disc-dir-ops">
                <button type="button" class="soft-btn" data-dir-open="${esc(d.path)}">打开</button>
                <button type="button" class="soft-btn" data-dir-scan="${esc(d.path)}">扫描</button>
                <button type="button" class="soft-btn" data-dir-remove="${esc(d.path)}">移除</button>
              </div>
            </div>
          `).join('')}
      </div>
    `;
  }

  function renderManualPathsList(animate) {
    const listHost = $('disc-manual-list');
    if (!listHost || !discoveryState) return;
    const q = searchQuery.trim().toLowerCase();
    const allAgents = discoveryState.agents || [];
    const cfg = discoveryState.config || {};
    const manualDeskMap = cfg.manualDesktopPaths || {};
    const manualCliMap = cfg.manualCliPaths || {};

    const matchQuery = (a, pathStr) => {
      if (!q) return true;
      return [a.agentId, a.displayName, pathStr].join(' ').toLowerCase().includes(q);
    };

    const sortByRelevance = (items, getFound, getStatus, getManual) => items.slice().sort((x, y) => {
      const score = (item) => {
        const st = getStatus(item);
        if (st && !['verified', 'valid_unverified', 'not_found'].includes(st)) return 0;
        if (getFound(item) || getManual(item)) return 1;
        return 2;
      };
      const diff = score(x) - score(y);
      if (diff !== 0) return diff;
      return String(x.displayName || x.agentId || '').localeCompare(String(y.displayName || y.agentId || ''), 'zh-CN');
    });

    const renderChannelCard = (a, ch) => {
      const isDesk = ch === 'desktop';
      const chLabel = isDesk ? '桌面端' : 'CLI';
      const pathVal = isDesk
        ? (a.desktopExe || (a.hasDesktop ? (a.packageIdentity || 'MSIX') : ''))
        : (a.cliExe || '');
      const srcVal = isDesk ? a.desktopSource : a.cliSource;
      const verVal = isDesk ? a.desktopVersion : a.cliVersion;
      const stVal = isDesk
        ? (a.desktopStatus || (a.hasDesktop ? 'verified' : 'not_found'))
        : (a.cliStatus || (a.hasCli ? 'verified' : 'not_found'));
      const hasManual = Boolean(isDesk ? manualDeskMap[a.agentId] : manualCliMap[a.agentId]);
      return `
        <div class="disc-agent-row disc-channel-card" data-channel="${ch}" data-agent-id="${esc(a.agentId)}">
          <div class="disc-agent-head">
            <div class="disc-agent-meta">
              <strong>${esc(a.displayName)}</strong>
              <span class="muted-tiny">(${esc(a.agentId)})</span>
              <span class="disc-channel-tag" data-channel="${ch}">${chLabel}</span>
              ${statusBadge(stVal)}
              ${verVal ? `<span class="muted-tiny">v${esc(verVal)}</span>` : ''}
              ${hasManual ? '<span class="disc-badge muted">手动</span>' : ''}
              ${isDesk && a.portableInstallation ? '<span class="disc-badge muted">便携</span>' : ''}
            </div>
            <div class="disc-agent-ops">
              <button type="button" class="soft-btn" data-agent-detail="${esc(a.agentId)}" data-agent-channel="${ch}">路径设置</button>
              <button type="button" class="soft-btn" data-agent-redetect="${esc(a.agentId)}">重新检测</button>
            </div>
          </div>
          <div class="disc-agent-paths">
            <div class="disc-agent-path-line">
              <code>${esc(pathVal || '未检测到')}</code>
              ${srcVal ? `<span class="muted-tiny">[${esc(sourceLabel(srcVal))}]</span>` : ''}
            </div>
          </div>
        </div>
      `;
    };

    const deskAgents = sortByRelevance(
      allAgents.filter((a) => matchQuery(a, a.desktopExe || a.packageIdentity || '')),
      (a) => Boolean(a.hasDesktop || a.desktopExe),
      (a) => a.desktopStatus,
      (a) => manualDeskMap[a.agentId],
    );
    const cliAgents = sortByRelevance(
      allAgents.filter((a) => matchQuery(a, a.cliExe || '')),
      (a) => Boolean(a.hasCli || a.cliExe),
      (a) => a.cliStatus,
      (a) => manualCliMap[a.agentId],
    );
    const deskFound = deskAgents.filter((a) => a.hasDesktop || a.desktopExe).length;
    const cliFound = cliAgents.filter((a) => a.hasCli || a.cliExe).length;

    const sections = [];
    if (manualChannel === 'all' || manualChannel === 'desktop') {
      sections.push(`
        <section class="disc-channel-section" data-channel-section="desktop">
          <div class="disc-channel-head">
            <div class="disc-channel-head-left">
              <span class="disc-channel-title">桌面端</span>
              <span class="disc-channel-tag" data-channel="desktop">已发现 ${deskFound} / ${deskAgents.length}</span>
            </div>
          </div>
          <div class="disc-agent-list">
            ${deskAgents.length ? deskAgents.map((a) => renderChannelCard(a, 'desktop')).join('') : '<div class="muted-label">没有匹配的桌面端记录。</div>'}
          </div>
        </section>
      `);
    }
    if (manualChannel === 'all' || manualChannel === 'cli') {
      sections.push(`
        <section class="disc-channel-section" data-channel-section="cli">
          <div class="disc-channel-head">
            <div class="disc-channel-head-left">
              <span class="disc-channel-title">CLI</span>
              <span class="disc-channel-tag" data-channel="cli">已发现 ${cliFound} / ${cliAgents.length}</span>
            </div>
          </div>
          <div class="disc-agent-list">
            ${cliAgents.length ? cliAgents.map((a) => renderChannelCard(a, 'cli')).join('') : '<div class="muted-label">没有匹配的 CLI 记录。</div>'}
          </div>
        </section>
      `);
    }

    listHost.innerHTML = sections.join('');
    if (animate) {
      listHost.classList.remove('fp-pane-anim');
      void listHost.offsetWidth;
      listHost.classList.add('fp-pane-anim');
    }
  }

  function renderManualPaths() {
    const host = $('disc-pane-manual-paths');
    if (!host || !discoveryState) return;
    const allAgents = discoveryState.agents || [];
    const totalDesk = allAgents.filter((a) => a.hasDesktop || a.desktopExe).length;
    const totalCli = allAgents.filter((a) => a.hasCli || a.cliExe).length;

    host.innerHTML = `
      <div class="disc-manual-toolbar">
        <div class="disc-channel-bar" role="tablist" aria-label="渠道筛选">
          <div class="disc-tabs-pill" aria-hidden="true"></div>
          <button type="button" class="disc-chan-btn" role="tab" aria-selected="${String(manualChannel === 'all')}" data-manual-channel="all">全部</button>
          <button type="button" class="disc-chan-btn" role="tab" aria-selected="${String(manualChannel === 'desktop')}" data-manual-channel="desktop">桌面端 (${totalDesk})</button>
          <button type="button" class="disc-chan-btn" role="tab" aria-selected="${String(manualChannel === 'cli')}" data-manual-channel="cli">CLI (${totalCli})</button>
        </div>
        <label class="search-pill">
          ${SEARCH_ICON_SVG}
          <input id="disc-agent-search" type="search" placeholder="筛选 Agent 名称或路径…" aria-label="筛选 Agent 名称或路径" value="${esc(searchQuery)}" autocomplete="off" />
        </label>
      </div>
      <div id="disc-manual-list" class="disc-manual-sections"></div>
    `;
    renderManualPathsList(false);
    syncDiscoveryPills(true);
  }

  async function renderDiagnostics() {
    const host = $('disc-pane-diagnostics');
    if (!host) return;
    host.innerHTML = '<div class="muted-label">正在生成发现诊断报告…</div>';
    try {
      const data = await apiJson(`/api/discovery/diagnostics?raw=${diagRaw ? '1' : '0'}`);
      const jsonText = JSON.stringify(data.report || {}, null, 2);
      host.innerHTML = `
        <div class="disc-actions-row">
          <label class="disc-toggle-inline">
            <input type="checkbox" id="disc-diag-raw" ${diagRaw ? 'checked' : ''} />
            <span>包含完整本机路径（默认脱敏 %USERPROFILE%）</span>
          </label>
          <button type="button" class="soft-btn" data-disc-action="copy-diag">复制 JSON</button>
          <button type="button" class="soft-btn primary" data-disc-action="download-diag">导出报告</button>
        </div>
        <pre id="disc-diag-pre" class="disc-diag-pre">${esc(jsonText)}</pre>
      `;
    } catch (err) {
      host.innerHTML = `<div class="disc-alert warn">获取诊断报告失败：${esc(err.message)}</div>`;
    }
  }

  function renderAllPanes() {
    renderTabs(false);
    renderOverview();
    renderScanDirs();
    renderManualPaths();
    if (activeTab === 'diagnostics') renderDiagnostics();
    syncDiscoveryPills(true);
  }

  async function openDiscoveryModal(tab) {
    const modal = $('discovery-modal');
    if (!modal) return;
    if (tab) activeTab = tab;
    modal.hidden = false;
    renderTabs(false);
    try {
      await fetchDiscoveryState();
      renderAllPanes();
    } catch (err) {
      toast('读取发现配置失败：' + err.message);
    }
  }

  function closeDiscoveryModal() {
    const modal = $('discovery-modal');
    if (modal) modal.hidden = true;
  }

  function renderAgentDetailModal() {
    const modal = $('agent-detail-modal');
    const body = $('agent-detail-body');
    const title = $('agent-detail-title');
    if (!modal || !body || !discoveryState || !activeDetailAgent) return;
    const inst = (discoveryState.agents || []).find((a) => a.agentId === activeDetailAgent);
    if (!inst) {
      body.innerHTML = '<div class="muted-label">未找到该 Agent 的发现记录。</div>';
      return;
    }
    if (title) title.textContent = `${inst.displayName} — 发现与路径管理`;
    const cfg = discoveryState.config || {};
    const curManualDesk = (cfg.manualDesktopPaths || {})[inst.agentId] || '';
    const curManualCli = (cfg.manualCliPaths || {})[inst.agentId] || '';
    const issues = inst.discoveryIssues || [];

    const renderChannelBlock = (ch, label, curPath, src, ver, status, cands, manualVal, rtReq, rtOk) => `
      <div class="disc-detail-card${activeDetailChannel === ch ? ' is-focus-channel' : ''}" data-detail-channel="${ch}">
        <div class="disc-detail-head">
          <strong>${label}</strong>
          ${statusBadge(status)}
          ${ver ? `<span class="muted-tiny">版本 ${esc(ver)}</span>` : ''}
          ${src ? `<span class="muted-tiny">来源：${esc(sourceLabel(src))}</span>` : ''}
        </div>
        <div class="disc-detail-path-row">
          <code>${esc(curPath || '未检测到')}</code>
          ${curPath ? `<button type="button" class="soft-btn" data-detail-copy="${esc(curPath)}">复制</button>` : ''}
          ${curPath ? `<button type="button" class="soft-btn" data-detail-open="${esc(curPath)}">打开目录</button>` : ''}
        </div>
        ${ch === 'cli' && rtReq ? `<div class="muted-tiny">运行依赖：${esc(rtReq)}（${rtOk ? '可用' : '缺失'}）</div>` : ''}
        ${cands && cands.length > 1 ? `
          <div class="disc-pref-row">
            <label class="muted-tiny">多实例切换（共 ${cands.length} 个）：
              <select class="fp-select" data-detail-pref="${ch}">
                ${cands.map((c) => `<option value="${esc(c.path)}" ${c.path === curPath ? 'selected' : ''}>[${esc(sourceLabel(c.source))}] ${esc(c.path)}</option>`).join('')}
              </select>
            </label>
          </div>
        ` : ''}
        <div class="disc-manual-edit">
          <input type="text" class="fp-input" id="disc-manual-${ch}" placeholder="手动指定${label}可执行文件绝对路径" value="${esc(manualVal)}" autocomplete="off" />
          <button type="button" class="soft-btn primary" data-detail-save="${ch}">保存路径</button>
          ${manualVal ? `<button type="button" class="soft-btn" data-detail-clear="${ch}">恢复自动</button>` : ''}
        </div>
      </div>
    `;

    body.innerHTML = `
      ${renderConfigErrorBanner()}
      ${renderLegacyWarningBanner()}
      ${issues.length ? `<div class="disc-alert warn">${issues.map((i) => `<div>• ${esc(i.message)}</div>`).join('')}</div>` : ''}
      ${renderChannelBlock('desktop', '桌面端', inst.desktopExe || (inst.hasDesktop ? inst.packageIdentity : ''), inst.desktopSource, inst.desktopVersion, inst.desktopStatus, inst.desktopCandidates, curManualDesk, '', true)}
      ${renderChannelBlock('cli', 'CLI', inst.cliExe, inst.cliSource, inst.cliVersion, inst.cliStatus, inst.cliCandidates, curManualCli, inst.cliRuntimeRequired, inst.cliRuntimeAvailable)}
      <div class="disc-actions-row">
        <button type="button" class="soft-btn" data-detail-redetect="${esc(inst.agentId)}">重新检测该 Agent</button>
        <span class="muted-tiny">最近验证：${esc(fmtTime(inst.lastVerified))}</span>
      </div>
    `;
    if (activeDetailChannel) {
      const targetCard = body.querySelector?.(`[data-detail-channel="${activeDetailChannel}"]`);
      if (targetCard && typeof targetCard.scrollIntoView === 'function') {
        targetCard.scrollIntoView({ block: 'nearest' });
      }
    }
  }

  async function openAgentDetail(agentId, channel) {
    const modal = $('agent-detail-modal');
    if (!modal || !agentId) return;
    activeDetailAgent = String(agentId).toLowerCase();
    activeDetailChannel = channel === 'desktop' || channel === 'cli' ? channel : '';
    modal.hidden = false;
    try {
      await fetchDiscoveryState();
      renderAgentDetailModal();
    } catch (err) {
      toast('读取 Agent 发现详情失败：' + err.message);
    }
  }

  function closeAgentDetail() {
    const modal = $('agent-detail-modal');
    if (modal) modal.hidden = true;
    activeDetailAgent = null;
    activeDetailChannel = '';
  }

  function bindResizeHandle() {
    const handle = $('discovery-modal-resize');
    const modal = $('discovery-modal');
    const card = modal?.querySelector?.('.disc-modal-card');
    if (!handle || !card || !card.style) return;

    let dragging = false;
    let startY = 0;
    let startH = 0;

    handle.addEventListener('pointerdown', (ev) => {
      if (ev.button !== 0 || typeof card.getBoundingClientRect !== 'function') return;
      ev.preventDefault();
      dragging = true;
      startY = ev.clientY;
      startH = card.getBoundingClientRect().height;
      card.classList.add('is-resizing');
      try { handle.setPointerCapture?.(ev.pointerId); } catch (_) {}
    });

    handle.addEventListener('pointermove', (ev) => {
      if (!dragging) return;
      const vh = (typeof window !== 'undefined' && window.innerHeight) ? window.innerHeight : 900;
      const minH = 440;
      const maxH = Math.max(minH, Math.floor(vh * 0.92));
      const nextH = Math.max(minH, Math.min(maxH, Math.round(startH + (ev.clientY - startY) * 2)));
      card.style.height = `${nextH}px`;
    });

    const stopDrag = (ev) => {
      if (!dragging) return;
      dragging = false;
      card.classList.remove('is-resizing');
      try { if (ev?.pointerId != null) handle.releasePointerCapture?.(ev.pointerId); } catch (_) {}
    };
    handle.addEventListener('pointerup', stopDrag);
    handle.addEventListener('pointercancel', stopDrag);
    handle.addEventListener('dblclick', () => {
      card.style.height = '';
    });
  }

  function bindEvents() {
    const settingsBtn = $('btn-discovery-settings');
    if (settingsBtn) settingsBtn.addEventListener('click', () => openDiscoveryModal('overview'));

    const discClose = $('discovery-modal-close');
    if (discClose) discClose.addEventListener('click', closeDiscoveryModal);
    const discDone = $('discovery-modal-done');
    if (discDone) discDone.addEventListener('click', closeDiscoveryModal);

    const detailClose = $('agent-detail-close');
    if (detailClose) detailClose.addEventListener('click', closeAgentDetail);
    const detailDone = $('agent-detail-done');
    if (detailDone) detailDone.addEventListener('click', closeAgentDetail);

    bindResizeHandle();
    window.addEventListener?.('resize', () => syncDiscoveryPills(true));

    const discModal = $('discovery-modal');
    if (discModal) {
      discModal.addEventListener('click', async (ev) => {
        if (ev.target === discModal) return closeDiscoveryModal();
        const tabBtn = ev.target.closest('[data-disc-tab]');
        if (tabBtn) {
          const nextTab = tabBtn.dataset.discTab;
          if (nextTab === activeTab) return;
          activeTab = nextTab;
          renderTabs(true);
          if (activeTab === 'diagnostics') renderDiagnostics();
          return;
        }
        const chanBtn = ev.target.closest('[data-manual-channel]');
        if (chanBtn) {
          const nextCh = chanBtn.dataset.manualChannel;
          if (nextCh === manualChannel) return;
          manualChannel = nextCh;
          discModal.querySelectorAll('[data-manual-channel]').forEach((btn) => {
            btn.setAttribute('aria-selected', String(btn.dataset.manualChannel === manualChannel));
          });
          syncDiscoveryPills(false);
          renderManualPathsList(true);
          return;
        }
        const actionBtn = ev.target.closest('[data-disc-action]');
        if (actionBtn) {
          const act = actionBtn.dataset.discAction;
          try {
            if (act === 'scan-quick' || act === 'scan-full') {
              actionBtn.disabled = true;
              const seq = ++reqCounter;
              const data = await apiJson('/api/discovery/scan', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ mode: act === 'scan-full' ? 'full' : 'quick' }),
              });
              if (applyDiscoveryState(data.discovery, seq)) {
                syncModelsPayload(data.models);
                renderAllPanes();
              }
              notifyMutationResult(data, act === 'scan-full' ? '强制全量发现已完成' : '快速发现刷新已完成');
            } else if (act === 'clear-cache') {
              const seq = ++reqCounter;
              const data = await apiJson('/api/discovery/cache/clear', { method: 'POST' });
              if (data.discovery && applyDiscoveryState(data.discovery, seq)) {
                renderAllPanes();
              }
              toast('已清除发现缓存（手动路径与扫描目录保持不变）');
            } else if (act === 'add-dir') {
              const p = ($('disc-new-dir-path')?.value || '').trim();
              const d = Number($('disc-new-dir-depth')?.value || 3);
              if (!p) return toast('请输入扫描目录路径');
              actionBtn.disabled = true;
              const seq = ++reqCounter;
              const data = await apiJson('/api/discovery/scan-dirs', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'add', path: p, maxDepth: d, enabled: true }),
              });
              if (applyDiscoveryState(data.discovery, seq)) {
                syncModelsPayload(data.models);
                renderAllPanes();
              }
              notifyMutationResult(data, '已添加并扫描目录');
            } else if (act === 'copy-diag') {
              const txt = $('disc-diag-pre')?.textContent || '';
              await navigator.clipboard.writeText(txt);
              toast('已复制诊断报告 JSON');
            } else if (act === 'download-diag') {
              const txt = $('disc-diag-pre')?.textContent || '{}';
              const blob = new Blob([txt], { type: 'application/json' });
              const a = document.createElement('a');
              a.href = URL.createObjectURL(blob);
              a.download = `agentbench-discovery-diagnostics-${Date.now()}.json`;
              a.click();
              setTimeout(() => URL.revokeObjectURL(a.href), 1000);
            }
          } catch (err) {
            toast(err.message || '操作失败');
          } finally {
            actionBtn.disabled = false;
          }
          return;
        }
        const openBtn = ev.target.closest('[data-dir-open]');
        if (openBtn) {
          apiJson('/api/discovery/open-folder', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ path: openBtn.dataset.dirOpen }),
          }).catch((e) => toast(e.message));
          return;
        }
        const scanBtn = ev.target.closest('[data-dir-scan]');
        if (scanBtn) {
          scanBtn.disabled = true;
          const seq = ++reqCounter;
          apiJson('/api/discovery/scan', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mode: 'quick' }),
          }).then((data) => {
            if (applyDiscoveryState(data.discovery, seq)) {
              syncModelsPayload(data.models);
              renderAllPanes();
            }
            toast('目录扫描完成');
          }).catch((e) => toast(e.message)).finally(() => { scanBtn.disabled = false; });
          return;
        }
        const rmBtn = ev.target.closest('[data-dir-remove]');
        if (rmBtn) {
          const seq = ++reqCounter;
          apiJson('/api/discovery/scan-dirs', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action: 'remove', path: rmBtn.dataset.dirRemove }),
          }).then((data) => {
            if (applyDiscoveryState(data.discovery, seq)) {
              syncModelsPayload(data.models);
              renderAllPanes();
            }
            notifyMutationResult(data, '已移除扫描目录');
          }).catch((e) => toast(e.message));
          return;
        }
        const detailBtn = ev.target.closest('[data-agent-detail]');
        if (detailBtn) {
          openAgentDetail(detailBtn.dataset.agentDetail, detailBtn.dataset.agentChannel);
          return;
        }
        const redetBtn = ev.target.closest('[data-agent-redetect]');
        if (redetBtn) {
          redetBtn.disabled = true;
          const seq = ++reqCounter;
          apiJson('/api/discovery/scan', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mode: 'full', agentId: redetBtn.dataset.agentRedetect }),
          }).then((data) => {
            if (applyDiscoveryState(data.discovery, seq)) {
              syncModelsPayload(data.models);
              renderAllPanes();
            }
            toast('已重新检测');
          }).catch((e) => toast(e.message)).finally(() => { redetBtn.disabled = false; });
        }
      });

      discModal.addEventListener('change', async (ev) => {
        const srcBox = ev.target.closest('[data-disc-source]');
        if (srcBox) {
          const key = srcBox.dataset.discSource;
          const seq = ++reqCounter;
          try {
            const data = await apiJson('/api/discovery/config', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ sources: { [key]: srcBox.checked }, rescan: true }),
            });
            if (applyDiscoveryState(data.discovery, seq)) {
              syncModelsPayload(data.models);
              renderAllPanes();
            }
            notifyMutationResult(data, '发现来源配置已更新');
          } catch (err) { toast(err.message); }
          return;
        }
        const dirBox = ev.target.closest('[data-dir-toggle]');
        if (dirBox) {
          const p = dirBox.dataset.dirToggle;
          const existing = (discoveryState?.config?.scanDirs || []).find((x) => x.path === p);
          const seq = ++reqCounter;
          try {
            const data = await apiJson('/api/discovery/scan-dirs', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ action: 'add', path: p, maxDepth: existing?.maxDepth || 3, enabled: dirBox.checked }),
            });
            if (applyDiscoveryState(data.discovery, seq)) {
              syncModelsPayload(data.models);
              renderAllPanes();
            }
            notifyMutationResult(data, '扫描目录状态已更新');
          } catch (err) { toast(err.message); }
          return;
        }
        if (ev.target.id === 'disc-diag-raw') {
          diagRaw = ev.target.checked;
          renderDiagnostics();
        }
      });

      discModal.addEventListener('input', (ev) => {
        if (ev.target.id === 'disc-agent-search') {
          searchQuery = ev.target.value;
          renderManualPathsList(false);
        }
      });
    }

    const detailModal = $('agent-detail-modal');
    if (detailModal) {
      detailModal.addEventListener('click', async (ev) => {
        if (ev.target === detailModal) return closeAgentDetail();
        const copyBtn = ev.target.closest('[data-detail-copy]');
        if (copyBtn) {
          navigator.clipboard.writeText(copyBtn.dataset.detailCopy).then(() => toast('已复制路径')).catch(() => {});
          return;
        }
        const openBtn = ev.target.closest('[data-detail-open]');
        if (openBtn) {
          apiJson('/api/discovery/open-folder', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ path: openBtn.dataset.detailOpen }),
          }).catch((e) => toast(e.message));
          return;
        }
        const saveBtn = ev.target.closest('[data-detail-save]');
        if (saveBtn && activeDetailAgent) {
          const targetAgent = activeDetailAgent;
          const ch = saveBtn.dataset.detailSave;
          const val = ($(`disc-manual-${ch}`)?.value || '').trim();
          saveBtn.disabled = true;
          const seq = ++reqCounter;
          try {
            const data = await apiJson('/api/discovery/manual-path', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ agentId: targetAgent, channel: ch, path: val }),
            });
            if (applyDiscoveryState(data.discovery, seq)) {
              syncModelsPayload(data.models);
              renderAgentDetailModal();
              if (!$('discovery-modal')?.hidden) renderAllPanes();
            }
            notifyMutationResult(data, val ? '已保存手动路径' : '已清除手动路径');
            renderAgentDetailModal();
            if (!$('discovery-modal')?.hidden) renderAllPanes();
          } catch (err) {
            if (err.payload?.requiresConfirmation) {
              const origFp = String(err.payload?.confirmationFingerprint || '').trim();
              if (!origFp) {
                toast('缺少确认指纹，无法保存，请重试');
                return;
              }
              if (activeDetailAgent !== targetAgent) {
                toast('详情页已切换，已取消本次确认');
                return;
              }
              const confirmed = window.confirm(`${err.message}\n\n是否确认保存该路径？`);
              if (!confirmed) {
                toast('已取消保存');
                return;
              }
              if (activeDetailAgent !== targetAgent) {
                toast('详情页已切换，已取消本次确认');
                return;
              }
              try {
                const confirmSeq = ++reqCounter;
                const data2 = await apiJson('/api/discovery/manual-path', {
                  method: 'POST',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({
                    agentId: targetAgent,
                    channel: ch,
                    path: val,
                    confirm: true,
                    confirmationFingerprint: origFp,
                  }),
                });
                if (applyDiscoveryState(data2.discovery, confirmSeq)) {
                  syncModelsPayload(data2.models);
                  renderAgentDetailModal();
                  if (!$('discovery-modal')?.hidden) renderAllPanes();
                }
                notifyMutationResult(data2, '已确认并保存手动路径');
                return;
              } catch (err2) {
                toast(err2.message || '保存失败');
                return;
              }
            }
            toast(err.message || '路径校验失败');
          }
          finally { saveBtn.disabled = false; }
          return;
        }
        const clrBtn = ev.target.closest('[data-detail-clear]');
        if (clrBtn && activeDetailAgent) {
          const ch = clrBtn.dataset.detailClear;
          clrBtn.disabled = true;
          const seq = ++reqCounter;
          try {
            const data = await apiJson('/api/discovery/manual-path', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ agentId: activeDetailAgent, channel: ch, path: '' }),
            });
            if (applyDiscoveryState(data.discovery, seq)) {
              syncModelsPayload(data.models);
              renderAgentDetailModal();
              if (!$('discovery-modal')?.hidden) renderAllPanes();
            }
            notifyMutationResult(data, '已恢复自动发现');
            renderAgentDetailModal();
            if (!$('discovery-modal')?.hidden) renderAllPanes();
          } catch (err) { toast(err.message); }
          finally { clrBtn.disabled = false; }
          return;
        }
        const redetBtn = ev.target.closest('[data-detail-redetect]');
        if (redetBtn) {
          redetBtn.disabled = true;
          const seq = ++reqCounter;
          try {
            const data = await apiJson('/api/discovery/scan', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ mode: 'full', agentId: redetBtn.dataset.detailRedetect }),
            });
            if (applyDiscoveryState(data.discovery, seq)) {
              syncModelsPayload(data.models);
              renderAgentDetailModal();
              if (!$('discovery-modal')?.hidden) renderAllPanes();
            }
            toast('已重新检测该 Agent');
          } catch (err) { toast(err.message); }
          finally { redetBtn.disabled = false; }
        }
      });

      detailModal.addEventListener('change', async (ev) => {
        const sel = ev.target.closest('[data-detail-pref]');
        if (sel && activeDetailAgent) {
          const seq = ++reqCounter;
          try {
            const data = await apiJson('/api/discovery/preferred-instance', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ agentId: activeDetailAgent, channel: sel.dataset.detailPref, path: sel.value }),
            });
            if (applyDiscoveryState(data.discovery, seq)) {
              syncModelsPayload(data.models);
              renderAgentDetailModal();
            }
            notifyMutationResult(data, '已切换首选实例');
          } catch (err) { toast(err.message); }
        }
      });
    }

    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') {
        if ($('agent-detail-modal') && !$('agent-detail-modal').hidden) closeAgentDetail();
        else if ($('discovery-modal') && !$('discovery-modal').hidden) closeDiscoveryModal();
      }
    });
  }

  window.AgentDiscoveryUI = {
    openSettings: openDiscoveryModal,
    openDetail: openAgentDetail,
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bindEvents);
  } else {
    bindEvents();
  }
})();
