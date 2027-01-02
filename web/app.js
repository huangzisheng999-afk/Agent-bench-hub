/* Agent Runtime Monitor · WebView2 Qoder GPU Frontend Controller */
(function () {
  const PAGE_TITLES = {
    monitor: '实时监控',
    agent: 'Agent 监控',
    models: '模型与 Agent',
    fingerprint: '模型指纹',
    personalize: '个性化',
  };

  let minimized=false, reconnectPending=false;
  const suspended=()=>minimized||document.hidden;
  let keyboard=false, themeRevision=0, activeTransition, design={};
  const painted=new Map();
  const snapshotKey={monitor:'monitor',agent:'agentMonitor',models:'models',fingerprint:'fingerprint'};
  function paintIfChanged(page,force=false){
    const data=state[snapshotKey[page]];
    if(!data||(!force && painted.get(page)===data)) return;
    ({monitor:renderMonitor,agent:renderAgentMonitor,models:renderModels,fingerprint:()=>window.BenchFingerprint?.render(state.fingerprint)})[page]();
    painted.set(page,data);
  }

  const state = {
    boot: null,
    page: 'monitor',
    season: 'spring',
    weather: 'snowy',
    snowChristmas: true,
    autoWeather: true,
    geoSyncing: false,
    geoSnapshot: null,
    geoSummary: '',
    monitor: null,
    agentMonitor: null,
    models: null,
    fingerprint: null,
    agentStatusFilter: 'all',
    agentSearch: '',
    agentSortKey: 'updated',
    agentSortDesc: true,
    modelsFilter: 'all',
    modelSearch: '',
    selectedAgent: null,
    taskPage: 0,
    expandSources: false,
    toolMode: 'category',
    selectedTaskKey: null,
    drawerOpen: false,
    refreshing: false,
    persPaused: false,
    persSample: false,
    persWarning: false,
    persShowTokens: false,
    previewMs: 0,
    hasSnapshot: false,
    persPausedFrac: 0.406,
    reducedMotion: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    startupDone: false,
    startupStart: performance.now(),
    startupReady: false,
    startupReadyAt: 0,
    startupStatus: '正在定位本机位置与天气…',
  };

  const brands=window.BenchIcons;
  function installIcons(entries) {
    if (!brands.update(entries)) return;
    state.boot.agentIcons=entries;
    state.boot.logoAgents=Object.keys(entries);
    for(const id of ['scope-select','fp-cli-select','fp-id-cli-select','fp-desk-client']) {
      const select=$(id);
      if (select) window.BenchSelect.refresh(select);
    }
    painted.clear();
  }
  let dials = {};
  let instrumentPreview = {}, windowPaused = false;
  const pairedWeather = () => ['clear-day','cloudy','rainy','snowy'].includes(state.weather);
  const isSnowChristmas = () => state.weather === 'snowy' && state.snowChristmas;
  const motionHeld = () => state.reducedMotion || (pairedWeather() && windowPaused);
  let ws = null;
  let wsHasOpened = false;
  let wsBackoffMs = 1200;
  let toastTimer = null;
  let searchTimer = null;
  let animLoopRunning = false;
  let monitorReqSeq = 0;
  let agentReqSeq = 0;
  let drawerReqSeq = 0;

  const $ = (id) => document.getElementById(id);

  function escHtml(v) {
    return String(v ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  async function fetchJson(url, opts) {
    const res = await fetch(url, opts);
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    return res.json();
  }

  function postHost(msg) {
    try {
      if (window.chrome && window.chrome.webview) {
        window.chrome.webview.postMessage(msg);
      }
    } catch (_) {}
  }

  function showToast(text) {
    const el = $('toast-bar');
    if (!el) return;
    el.textContent = text;
    el.dataset.open = 'true';
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.dataset.open = 'false'; }, 2400);
  }

  function currentTheme() {
    if (!state.boot || !state.boot.themes) return null;
    const s = state.boot.themes[state.season] || state.boot.themes.spring;
    const base = s[state.weather] || s.snowy || Object.values(s)[0];
    if (isSnowChristmas() && window.BenchSnow?.christmasTheme) {
      return window.BenchSnow.christmasTheme(base, state.season);
    }
    return base;
  }

  function mixHex(a, b, weight) {
    const parse = (hex) => {
      const s = String(hex || '').trim().replace(/^#/, '');
      if (s.length !== 6) return null;
      const n = parseInt(s, 16);
      return Number.isNaN(n) ? null : [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    };
    const ca = parse(a), cb = parse(b);
    if (!ca || !cb) return b || a || '';
    const t = Math.max(0, Math.min(1, Number(weight) || 0));
    const ch = (i) => Math.round(ca[i] * t + cb[i] * (1 - t)).toString(16).padStart(2, '0');
    return '#' + ch(0) + ch(1) + ch(2);
  }

  function applyThemeVars(theme) {
    if (!theme) return;
    const r = document.documentElement.style;
    const xmas = isSnowChristmas();
    const instrument = window.BenchInstruments.resolve(state.boot.instruments, state.weather,
      state.cloudVariant, design, instrumentPreview, state.rainIntensity, state.season, xmas);
    const air = instrument?.style?.canvas || '';
    const cardColor = instrument?.style?.speed?.card?.color || air;
    const cardBorder = instrument?.style?.speed?.card?.border || '';
    const tint = (weatherColor, baseColor, w) => (weatherColor && baseColor ? mixHex(weatherColor, baseColor, w) : baseColor);

    const bg = tint(air, theme.bg, 0.64);
    const surface = tint(cardColor, theme.surface, 0.60);
    const surfaceAlt = tint(air, theme.surfaceAlt, 0.50);
    const sidebar = tint(air, theme.sidebar, 0.56);
    const raised = tint(cardColor, theme.raised, 0.60);
    const border = tint(cardBorder, theme.border, 0.52);
    const borderStrong = tint(cardBorder, theme.borderStrong, 0.40);
    const divider = tint(cardBorder, theme.divider, 0.52);
    const primary = tint(air, theme.primary, 0.42);
    const primaryHover = tint(cardBorder, theme.primaryHover, 0.36);
    const primaryActive = tint(cardBorder, theme.primaryActive, 0.36);
    const primarySoft = tint(air, theme.primarySoft, 0.50);
    const primarySubtle = tint(air, theme.primarySubtle, 0.58);
    const navActive = tint(air, theme.navActive, 0.42);
    const navActiveBorder = tint(cardBorder, theme.navActiveBorder, 0.42);
    const navHover = tint(air, theme.navHover, 0.58);
    const sourceSurface = tint(air, theme.sourceSurface, 0.58);
    const sourceChip = tint(cardColor, theme.sourceChip, 0.60);
    const sourceChipHover = tint(cardBorder, theme.sourceChipHover, 0.36);
    const sourceSelected = tint(air, theme.sourceChipSelected, 0.42);
    const sourceSelectedBorder = tint(cardBorder, theme.sourceSelectionBorder, 0.40);
    const sourceCount = tint(air, theme.sourceCountSurface, 0.50);
    const sourceCountSelected = tint(cardColor, theme.sourceCountSelected, 0.60);
    const accentWash = tint(air, theme.accentWash, 0.50);
    const track = tint(cardBorder, theme.track, 0.36);
    const tableHead = tint(air, theme.tableHead, 0.50);
    const selected = tint(air, theme.selected, 0.42);

    const map = {
      '--bg': bg,
      '--surface': surface,
      '--surface-alt': surfaceAlt,
      '--sidebar': sidebar,
      '--raised': raised,
      '--border': border,
      '--border-strong': borderStrong,
      '--divider': divider,
      '--ink': theme.ink,
      '--muted': theme.muted,
      '--faint': theme.faint,
      '--primary': primary,
      '--primary-strong': theme.primaryStrong,
      '--primary-hover': primaryHover,
      '--primary-active': primaryActive,
      '--primary-soft': primarySoft,
      '--primary-subtle': primarySubtle,
      '--on-accent': theme.onAccent,
      '--nav-active': navActive,
      '--nav-active-border': navActiveBorder,
      '--nav-hover': navHover,
      '--source-surface': sourceSurface,
      '--source-chip': sourceChip,
      '--source-chip-hover': sourceChipHover,
      '--source-selected': sourceSelected,
      '--source-selected-border': sourceSelectedBorder,
      '--source-selected-ink': theme.sourceSelectionInk,
      '--source-focus': theme.sourceFocus,
      '--source-count': sourceCount,
      '--source-count-selected': sourceCountSelected,
      '--chip-success-bg': theme.chipSuccessBg,
      '--chip-warning-bg': theme.chipWarningBg,
      '--chip-error-bg': theme.chipErrorBg,
      '--chip-info-bg': surfaceAlt,
      '--success': theme.success,
      '--success-wash': theme.successWash,
      '--warning': design.warning||theme.warning,
      '--warning-wash': theme.warningWash,
      '--error': theme.error,
      '--error-wash': theme.errorWash,
      '--accent': theme.accent,
      '--accent-text': theme.accentText,
      '--accent-wash': accentWash,
      '--track': track,
      '--table-head': tableHead,
      '--selected': selected,
      '--white':theme.white, '--danger-pressed':theme.dangerPressed,
      '--sky':theme.sky, '--source-pressed':theme.sourceChipPressed,
      '--xmas-berry':theme.berry || '#c43c3a',
      '--xmas-berry-deep':theme.berryDeep || '#922423',
      '--xmas-berry-soft':theme.berrySoft || '#faecea',
      '--xmas-berry-border':theme.berryBorder || '#e0b4af',
      '--xmas-gold':theme.gold || '#e6ae3c',
      '--xmas-gold-deep':theme.goldDeep || '#af7617',
      '--xmas-gold-light':theme.goldLight || '#fff4cc',
    };
    for (const [k, v] of Object.entries(map)) {
      if (v) r.setProperty(k, v);
    }
    document.documentElement.toggleAttribute('data-instruments', Boolean(instrument));
    document.documentElement.toggleAttribute('data-card-rain', state.weather === 'rainy' || state.weather === 'snowy');
    document.documentElement.toggleAttribute('data-snow-christmas', xmas);
    if (instrument) {
      r.setProperty('--dial-air', instrument.style.canvas);
      for (const mode of ['speed','context']) {
        const {card} = instrument.style[mode];
        r.setProperty('--dial-'+mode+'-surface', card.color);
        r.setProperty('--dial-'+mode+'-line', card.border);
      }
    }
    for (const d of Object.values(dials)) {
      const fx={...theme.fx};
      for(const k of Object.keys(fx)) if(design[k]) fx[k]=design[k];
      fx.sunCore=design.sunlight||fx.sunCore;
      fx.beam=design.beam??.73;
      d.setTheme({...theme,fx,instrument,arcWidth:design.width,gaugePrimary:design.arc||theme.gaugePrimary,
        warning:design.warning||theme.warning}, state.weather);
    }
    const seasonMeta = (state.boot.seasons || []).find((x) => x.key === state.season);
    const weatherMeta = (state.boot.weathers || []).find((x) => x.key === state.weather);
    const seasonShort = seasonMeta ? (seasonMeta.short || seasonMeta.name.split('·')[0].trim()) : state.season;
    const weatherShort = xmas ? '瑞雪 · 圣诞' : (weatherMeta ? weatherMeta.title.split('·')[0].trim() : state.weather);
    const title = `Agent Bench · ${seasonShort} · ${weatherShort}`;
    document.title = title;
    const themeChipText = $('topbar-theme-text');
    const weatherDot = $('topbar-weather-dot');
    if (themeChipText) themeChipText.textContent = `${seasonShort} · ${weatherShort}`;
    if (weatherDot) weatherDot.style.background = xmas ? (theme.berry || theme.sky) : theme.sky;
    postHost({ type: 'theme', bg, ink: theme.ink, border, title });
  }

  // Qoder QB1 exact 160ms ease-out ViewTransition theme crossfade
  function transitionTheme(season, weather, { animate = true } = {}) {
    const revision=++themeRevision;
    activeTransition?.skipTransition();
    const changed = season !== state.season || weather !== state.weather;
    state.season = season;
    state.weather = weather;
    const theme = currentTheme();
    const doApply = () => {
      if(revision!==themeRevision)return;
      applyThemeVars(theme);
      ensureAnimLoop();
      renderPersonalize();
      renderSparklines();
    };
    if (keyboard || !changed || !animate || state.reducedMotion || !document.startViewTransition || !state.startupDone) {
      doApply();
      return;
    }
    const root = document.documentElement;
    root.dataset.qoderThemeTransition = 'fade';
    const vt = document.startViewTransition(doApply);
    // Chromium rejects ready (not finished) when a newer theme supersedes this one.
    vt.ready.catch(error=>{if(error.name!=='AbortError')showToast('已直接应用主题');});
    activeTransition=vt;
    const cleanup=()=>{if(activeTransition===vt){delete root.dataset.qoderThemeTransition;activeTransition=null;}};
    vt.finished.then(cleanup, cleanup);
  }

  // Qoder .t-tabs-pill sliding indicator helper
  function updateSlidingPill(railEl, { immediate = false } = {}) {
    if (!railEl) return;
    let pill = railEl.querySelector(':scope > .t-tabs-pill');
    if (!pill) {
      pill = document.createElement('span');
      pill.className = 't-tabs-pill';
      pill.setAttribute('aria-hidden', 'true');
      railEl.prepend(pill);
    }
    const activeTab = railEl.querySelector(':scope > .rail-tab[aria-selected="true"]');
    if (!activeTab || !activeTab.offsetWidth) {
      pill.style.opacity = '0';
      return;
    }
    if (immediate || state.reducedMotion) {
      pill.style.transition = 'none';
    } else {
      pill.style.transition = '';
    }
    pill.style.opacity = '1';
    pill.style.width = `${activeTab.offsetWidth}px`;
    pill.style.height = `${activeTab.offsetHeight}px`;
    pill.style.transform = `translate3d(${activeTab.offsetLeft}px, ${activeTab.offsetTop}px, 0)`;
    railEl.dataset.slidingReady = 'true';
    if (railEl.scrollWidth > railEl.clientWidth) {
      const left = activeTab.offsetLeft;
      const right = left + activeTab.offsetWidth;
      if (left < railEl.scrollLeft) {
        railEl.scrollLeft = left;
      } else if (right > railEl.scrollLeft + railEl.clientWidth) {
        railEl.scrollLeft = right - railEl.clientWidth;
      }
    }
    if (immediate) {
      void pill.offsetWidth;
      pill.style.transition = '';
    }
  }

  function updateSidebarPill(immediate = false) {
    const nav = $('sidebar-nav');
    const pill = $('sidebar-pill');
    const active = nav.querySelector(`.nav-item[data-page="${state.page}"]`);
    if (!pill) return;
    if (!active) {
      pill.style.opacity = '0';
      return;
    }
    pill.style.opacity = '1';
    if (immediate || state.reducedMotion) pill.style.transition = 'none';
    pill.style.height = `${active.offsetHeight}px`;
    pill.style.transform = `translate3d(0, ${active.offsetTop}px, 0)`;
    if (nav && nav.scrollHeight > nav.clientHeight) {
      const top = active.offsetTop;
      const bottom = top + active.offsetHeight;
      if (top < nav.scrollTop) nav.scrollTop = top;
      else if (bottom > nav.scrollTop + nav.clientHeight) nav.scrollTop = bottom - nav.clientHeight;
    }
    if (immediate) {
      void pill.offsetHeight;
      pill.style.transition = '';
    } else if (!state.reducedMotion) {
      pill.classList.remove('is-stretching');
      void pill.offsetWidth;
      pill.classList.add('is-stretching');
    }
  }

  function selectPage(key, { immediate = false } = {}) {
    if (!PAGE_TITLES[key]) return;
    if (key === state.page && !immediate) return;
    state.page = key;
    document.querySelectorAll('#sidebar-nav .nav-item').forEach((btn) => {
      btn.setAttribute('aria-selected', String(btn.dataset.page === key));
    });
    updateSidebarPill(immediate);
    document.querySelectorAll('.page-view').forEach((view) => {
      view.inert=view.dataset.page!==key;
      view.dataset.active = String(!view.inert);
    });
    document.documentElement.scrollTop = 0;
    document.body.scrollTop = 0;
    $('topbar-title').textContent = PAGE_TITLES[key];
    $('topbar-clock').textContent='更新于 '+(state.monitor.refreshClock||'—');
    document.body.dataset.activePage = key;
    paintIfChanged(key,immediate);

    ensureAnimLoop();
    // Re-sync sliding pills on newly visible page after frame layout
    requestAnimationFrame(() => {
      if(key!==state.page)return;
      if(key==='monitor'){renderSparklines();updateSlidingPill($('tool-mode'),{immediate:true});}
      if (key === 'monitor') updateSlidingPill($('monitor-source-rail'), { immediate: true });
      if (key === 'agent') {

        updateSlidingPill($('agent-range-rail'), { immediate: true });
        updateSlidingPill($('agent-status-rail'), { immediate: true });
        updateTaskTablePill(true);
        renderSparklines();
      }
      if (key === 'models') updateSlidingPill($('models-filter-rail'), { immediate: true });
      if (key === 'fingerprint') window.BenchFingerprint?.syncPill?.();
    });
  }



  function setSwappedText(el, nextText) {
    if (!el) return;
    const str = String(nextText ?? '');
    if (el.textContent === str) return;
    el.textContent = str;
    if (el.classList.contains('foot-value')) {
      // Fit very large token counts in the real cell; preserve every digit.
      const ems = str.replace(/,/g,'').length*.61 + (str.match(/,/g)||[]).length*.28;
      el.style.setProperty('--stat-ems', Math.max(1,ems));
      el.title=str;
    }
    if (!keyboard && !state.reducedMotion && state.startupDone) {
      if (!el.classList.contains('value-swapped')) {
        el.classList.add('value-swapped');
        el.addEventListener('animationend', () => el.classList.remove('value-swapped'), {once:true});
      }
    }
  }

  function setSlidingRailActive(railEl, activeKey, { immediate = false } = {}) {
    if (!railEl) return;
    railEl.dataset.activeKey = activeKey;
    railEl.querySelectorAll(':scope > .rail-tab').forEach((btn) => {
      btn.setAttribute('aria-selected', String(btn.dataset.key === activeKey));
    });
    if (!immediate) railEl._slideUntil = performance.now() + 320;
    updateSlidingPill(railEl, { immediate });
  }

  function renderSlidingRail(railEl, items, activeKey, onClick, { showDot = false } = {}) {
    if (!railEl) return;
    railEl._onRailSelect = onClick;
    const prevKey = railEl.dataset.activeKey;
    const sig = (showDot?brands.revision+':':'')+items.map((x) => `${x.key}:${x.label}:${x.count ?? ''}:${x.dot ?? ''}`).join('|');
    if (railEl.dataset.sig !== sig) {
      railEl.dataset.sig = sig;
      const existingPill = railEl.querySelector(':scope > .t-tabs-pill');
      const focused = railEl.contains(document.activeElement) ? document.activeElement.dataset.key : null;
      railEl.innerHTML = '';
      if (existingPill) railEl.appendChild(existingPill);
      for (const it of items) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'rail-tab';
        btn.setAttribute('role', 'tab');
        btn.dataset.key = it.key;
        btn.setAttribute('aria-selected', String(it.key === activeKey));
        if (showDot) {
          const mark=brands.image(it.key);
          if (mark) btn.append(mark);
        }
        if (showDot && it.dot) {
          const dot = document.createElement('span');
          dot.className = `status-dot ${it.dot}`;
          btn.appendChild(dot);
        }
        const lbl = document.createElement('span');
        lbl.textContent = it.label;
        btn.appendChild(lbl);
        if (it.count !== undefined && it.count !== null) {
          const cnt = document.createElement('span');
          cnt.className = 'rail-count num';
          cnt.textContent = Number(it.count).toLocaleString();
          btn.appendChild(cnt);
        }
        btn.addEventListener('click', () => {
          if (typeof railEl._onRailSelect === 'function') railEl._onRailSelect(it.key);
        });
        railEl.appendChild(btn);
        if (focused === it.key) btn.focus({preventScroll:true});
      }
      railEl.dataset.activeKey = activeKey;
      requestAnimationFrame(() => updateSlidingPill(railEl, { immediate: !prevKey }));
    } else if (prevKey !== activeKey) {
      setSlidingRailActive(railEl, activeKey, { immediate: false });
    }
  }

  function fmtInt(v) {
    return typeof v === 'number' && Number.isFinite(v) ? Math.round(v).toLocaleString() : '—';
  }

  function fmtDur(sec) {
    if (typeof sec !== 'number' || !Number.isFinite(sec)) return '--:--';
    const s = Math.max(0, Math.floor(sec));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    if (h > 0) {
      return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(rem).padStart(2, '0')}`;
    }
    return `${String(m).padStart(2, '0')}:${String(rem).padStart(2, '0')}`;
  }

  function fmtIdle(sec) {
    if (typeof sec !== 'number' || !Number.isFinite(sec)) return '—';
    const s = Math.max(0, Math.floor(sec));
    if (s < 5) return '刚刚';
    if (s < 60) return `${s} 秒前`;
    if (s < 3600) return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')} 前`;
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return m > 0 ? `${h} 小时 ${m} 分前` : `${h} 小时前`;
  }

  function statusTone(status) {
    if (status === 'tool' || status === 'thinking') return 'success';
    if (status === 'waiting') return 'accent';
    if (status === 'error') return 'error';
    return 'muted';
  }

  // -------------------- PAGE 1: MONITOR --------------------
  function populateSelect(select, items, value) {
    const sig = JSON.stringify(items);
    if (sig !== select.dataset.options) {
      select.replaceChildren(...items.map(([key,label]) => new Option(label,key)));
      select.dataset.options = sig;
    }
    if (select.value !== value) select.value = value;
  }

  async function chooseSource(key, navigate = false) {
    const seq = ++monitorReqSeq;
    try {
      const next = await fetchJson('/api/monitor?source=' + encodeURIComponent(key));
      if (seq !== monitorReqSeq) return;
      state.monitor = next;
      if (navigate && state.page === 'models') selectPage('monitor');
      else renderMonitor();
      if (navigate) $('page-monitor').scrollTop = 0;
    } catch (_) {
      if (seq === monitorReqSeq) showToast('切换数据源失败，请稍后重试');
    }
  }

  function inferMonitorChannelHint(viewOrDetail, agentKey) {
    const raw = String(viewOrDetail?.channel || viewOrDetail?.client_type || viewOrDetail?.kind || '').toLowerCase();
    if (raw === 'desktop' || raw.includes('桌面')) return 'desktop';
    if (raw === 'cli') return 'cli';
    const rows = (state.fingerprint?.rows || []).filter((r) => r && r.agent === agentKey && r.installed !== false);
    if (rows.length === 1 && (rows[0].channel === 'desktop' || rows[0].channel === 'cli')) {
      return rows[0].channel;
    }
    return 'unknown';
  }

  function collectMonitorAnomalies(view) {
    const out = [];
    const deg = view?.degradation || {};
    const health = view?.health || {};
    const ctx = view?.tokens?.context_ratio;
    const toolErrs = Math.max(0, Number(health.tool_failures ?? view?.tools?.failed ?? 0) || 0);
    const rawApiErrs = Math.max(0, Number(health.api_errors || 0) || 0);
    const totalErrs = Math.max(0, Number(health.errors || 0) || 0);
    const modelErrs = rawApiErrs > 0 ? rawApiErrs : Math.max(0, totalErrs - toolErrs);
    if (deg.identityMatched === false) out.push('identity_mismatch');
    if (deg.riskLevel === 'degraded') out.push('degraded_risk');
    else if (deg.riskLevel === 'watch') out.push('watch_risk');
    if (deg.drift?.status === 'drifted') out.push('drift_down');
    if (deg.cusum?.direction === 'up' && deg.cusum?.status === 'drifted') out.push('cusum_up');
    if (ctx != null && ctx >= 0.8) out.push('context_high');
    if (toolErrs > 0) out.push('tool_errors');
    if (modelErrs > 0) out.push('model_errors');
    if (health.stalled) out.push('stalled');
    if (['high', 'suspected', 'confirmed'].includes(health.loop_state)) out.push('loop_suspected');
    return out;
  }

  function buildFallbackMonitorEvent({ sourceType, agentKey, channelHint, view, returnAnchor }) {
    const S = window.BenchFingerprintState;
    const sanitize = (v, max = 160) => (S ? S.sanitizePublicName(v, max) : (v ? String(v).trim().slice(0, max) : null));
    const deg = view?.degradation || {};
    const fp = state.fingerprint || {};
    const allRows = (fp.rows || []).filter((r) => r && r.agent === agentKey && r.installed !== false);
    const exactRows = (channelHint === 'desktop' || channelHint === 'cli')
      ? allRows.filter((r) => r.channel === channelHint)
      : allRows;
    const matchedRows = exactRows.length ? exactRows : allRows;
    const primaryRow = matchedRows[0] || null;
    const observedModel = sanitize(deg.observedModel || view?.model || primaryRow?.observedModel);
    const declaredModel = sanitize(deg.declaredModel || primaryRow?.declaredModel);
    const anomalyKinds = collectMonitorAnomalies(view);
    const now = Date.now();
    const issuedAt = new Date(now).toISOString();
    const expiresAt = new Date(now + 1800 * 1000).toISOString();
    const resolvedChannel = (channelHint === 'desktop' || channelHint === 'cli')
      ? channelHint
      : (matchedRows.length === 1 && (matchedRows[0].channel === 'desktop' || matchedRows[0].channel === 'cli') ? matchedRows[0].channel : 'unknown');
    const eventRef = {
      schema: 'bench-event-ref-1',
      eventId: '',
      agentKey: String(agentKey || '').trim().toLowerCase(),
      channelHint: resolvedChannel,
      sessionRef: null,
      observedAt: issuedAt,
      issuedAt,
      expiresAt,
      ttlSeconds: 1800,
      observedModel,
      declaredModel,
      sourceType: sourceType || 'monitor_health',
      anomalyKinds,
      clues: {
        providerHint: sanitize(primaryRow?.provider, 64),
        protocolHint: ['openai', 'responses', 'anthropic', 'gemini'].includes(primaryRow?.protocol) ? primaryRow.protocol : null,
        effortHint: sanitize(view?.effort || primaryRow?.effort, 32),
        riskLevel: ['normal', 'watch', 'degraded', 'insufficient'].includes(deg.riskLevel || primaryRow?.riskLevel)
          ? (deg.riskLevel || primaryRow?.riskLevel) : null,
        riskScore: Number.isFinite(Number(deg.riskScore ?? primaryRow?.riskScore))
          ? Math.round(Number(deg.riskScore ?? primaryRow?.riskScore)) : null,
        contextWindowSource: sanitize(view?.tokens?.context_window_source, 32),
        activeInstanceCount: matchedRows.length,
      },
    };

    const instances = matchedRows.map((r) => ({
      rowKey: r.rowKey || `${r.agent}:${r.channel || 'cli'}`,
      agent: r.agent,
      channel: r.channel || 'cli',
      sessionRef: null,
      observedModel: sanitize(r.observedModel),
      riskLevel: r.riskLevel || 'insufficient',
      runtimeActive: Boolean(r.runtimeActive),
    }));

    const cliOpt = (fp.cliOptions || []).find((o) => o.key === agentKey && (!fp.useLiveHost || o.installed));
    const deskOpt = (fp.desktopHarvest?.clients || []).find((c) => c.key === agentKey);
    const savedProviders = (fp.customProviders?.profiles || []).map((p) => ({
      id: p.id, name: p.name, revision: p.revision || '',
    }));
    const offlineMode = Boolean(fp.installed && !fp.useLiveHost);
    const channelCandidates = [];
    if (cliOpt) {
      channelCandidates.push({
        mode: 'cli', client: cliOpt.key, label: cliOpt.label || `${agentKey} CLI`,
        supported: !offlineMode, sameOriginProven: true,
        reason: '本机 CLI 宿主直接启动（内部请求数未知）',
      });
    }
    if (deskOpt) {
      channelCandidates.push({
        mode: 'desktop', client: deskOpt.key, label: deskOpt.label || `${agentKey} 桌面端`,
        supported: !offlineMode, sameOriginProven: true,
        reason: offlineMode ? '离线安装模式不支持桌面回采' : '桌面手动回采（Bench 不发请求）',
      });
    }
    channelCandidates.push({
      mode: 'http', providerId: null, label: '自定义 HTTP 服务商（需手动选择）',
      supported: !offlineMode, sameOriginProven: false, requiresExplicitPick: true,
      savedProviders,
      reason: '无法证明与监控会话同一上游，结果仅作独立对照（reference_only）',
    });

    const status = !matchedRows.length ? 'target_missing'
      : (matchedRows.length > 1 && resolvedChannel === 'unknown' ? 'ambiguous' : 'active');
    const observedBits = [];
    if (declaredModel && observedModel && declaredModel !== observedModel) {
      observedBits.push(`请求声明 ${declaredModel}，实际观察到 ${observedModel}`);
    } else if (observedModel) {
      observedBits.push(`观察到模型 ${observedModel}`);
    }
    if (anomalyKinds.length && S?.ANOMALY_LABELS) {
      observedBits.push(`异常信号：${anomalyKinds.map((k) => S.ANOMALY_LABELS[k] || k).join('、')}`);
    }
    const hasL0Base = primaryRow?.tpsMedian != null || (deg.drift?.samples || 0) > 0;
    const resolution = {
      status,
      eventRef,
      summary: {
        observed: observedBits.join(' · ') || '来自监控页的会话健康与模型标识观察',
        baselineOrigin: hasL0Base
          ? '基于本机 L0 历史观测基线 · 尚无同渠道主动评测可信基线'
          : '暂无本机 L0 基线 · 本次仅作单点观测',
        missingEvidence: [
          '尚无同条件主动数值与能力证据',
          '尚未确认与监控会话同一上游渠道',
        ],
      },
      instances,
      channelCandidates,
    };
    return { eventRef, resolution, returnAnchor };
  }

  function buildReturnAnchor(focusId = '') {
    const page = state.page || 'monitor';
    const pageEl = $('page-' + page);
    const mon = state.monitor || {};
    const anchor = {
      page,
      source: mon.source || 'auto',
      sessionId: mon.view?.agent_id || mon.view?.session_id || '',
      scrollTop: pageEl ? Math.round(pageEl.scrollTop || 0) : 0,
      focusId: focusId || '',
      savedAt: Date.now(),
    };
    return window.BenchFingerprintState?.saveReturnAnchor(anchor) || anchor;
  }

  async function handoffToFingerprint({ sourceType, agentKey, channelHint, rawSessionKey, view, focusId }) {
    const key = String(agentKey || '').trim().toLowerCase();
    if (!key) return;
    const anchor = buildReturnAnchor(focusId);
    const hint = channelHint || inferMonitorChannelHint(view, key);
    let payload = null;
    try {
      const res = await fetch('/api/fingerprint/service/event', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Bench-Fingerprint': '1' },
        body: JSON.stringify({
          action: 'issue',
          sourceType: sourceType || 'monitor_health',
          agentKey: key,
          channelHint: hint,
          rawSessionKey: rawSessionKey || '',
        }),
      });
      if (res.ok) {
        const body = await res.json().catch(() => null);
        if (body && body.eventRef) {
          payload = { eventRef: body.eventRef, resolution: body.resolution || null, returnAnchor: anchor };
        }
      }
    } catch (_) {
      /* graceful degradation to sanitized local projection */
    }
    if (!payload) {
      payload = buildFallbackMonitorEvent({ sourceType, agentKey: key, channelHint: hint, view, returnAnchor: anchor });
    }
    if (state.drawerOpen) closeTaskDrawer({ restoreFocus: false });
    // Activate fingerprint page FIRST so layout & sliding pills render in visible state.
    selectPage('fingerprint');
    window.BenchFingerprint?.focusAgent(payload);
  }

  async function returnToMonitor(explicitAnchor) {
    const anchor = explicitAnchor || window.BenchFingerprintState?.loadReturnAnchor() || null;
    const targetPage = anchor?.page && PAGE_TITLES[anchor.page] ? anchor.page : 'monitor';
    selectPage(targetPage);
    if (targetPage === 'monitor' && anchor) {
      const sources = state.monitor?.sources || [];
      if (anchor.source && sources.some((s) => s.key === anchor.source) && state.monitor?.source !== anchor.source) {
        await chooseSource(anchor.source);
      }
      if (anchor.sessionId) {
        const sessions = state.monitor?.sessions || [];
        const hit = sessions.find((s) => s.id === anchor.sessionId || s.session_id === anchor.sessionId);
        if (hit) {
          const curId = state.monitor?.view?.agent_id || state.monitor?.view?.session_id || '';
          if (curId !== hit.id && curId !== hit.session_id) {
            await selectSession(hit.id, 0);
          }
        } else {
          showToast('原会话已结束，已返回监控原数据源位置');
        }
      }
    }
    requestAnimationFrame(() => {
      const pageEl = $('page-' + targetPage);
      if (pageEl && anchor) pageEl.scrollTop = Math.max(0, Number(anchor.scrollTop) || 0);
      const focusTarget = (anchor?.focusId && $(anchor.focusId))
        || (targetPage === 'monitor' ? ($('monitor-source-rail')?.querySelector('button[aria-selected="true"]') || $('topbar-title')) : $('topbar-title'));
      if (focusTarget && typeof focusTarget.focus === 'function') {
        if (focusTarget.tabIndex < 0 && !focusTarget.matches('button,a,input,select,textarea')) focusTarget.tabIndex = -1;
        focusTarget.focus({ preventScroll: true });
      }
    });
  }
  window.BenchMonitorReturn = returnToMonitor;

  function renderAnalysis(view) {
    const tools = view.tools || {};
    renderSlidingRail($('tool-mode'), [{key:'category',label:'分类'}, {key:'name',label:'名称'}], state.toolMode,
      key => { state.toolMode = key; renderAnalysis(state.monitor.view); });
    const list = state.toolMode === 'name' ? tools.by_name : tools.by_category || tools.categories;
    const entries = (list || []).filter(x => x.count > 0).sort((a,b) => b.count-a.count);
    const total = tools.total || entries.reduce((sum,x) => sum+x.count,0);
    const lines = entries.map(item => {
      const ratio = 100 * item.count / total;
      const label = escHtml(item.name || item.label || item.key);
      return `<div class="tool-line"><span title="${label}">${label}</span>
        <div class="capsule-track"><div class="capsule-fill" style="width:${Math.min(100,ratio)}%"></div></div>
        <strong class="num">${fmtInt(item.count)} 次</strong><span class="num">${ratio.toFixed(1)}%</span></div>`;
    }).join('') || '<p class="muted-label">暂无该分组的调用记录</p>';
    const bars = $('mon-tool-bars');
    if (bars._last !== lines) { bars.innerHTML = lines; bars._last = lines; }

    const health = view.health || {};
    const deg = view.degradation || {};
    const ctx = view.tokens?.context_ratio;
    const degAlert = deg.riskLevel === 'degraded' || deg.identityMatched === false;
    const toolErrs = Math.max(0, Number(health.tool_failures ?? tools.failed ?? 0) || 0);
    const rawApiErrs = Math.max(0, Number(health.api_errors || 0) || 0);
    const totalErrs = Math.max(0, Number(health.errors || 0) || 0);
    const modelErrs = rawApiErrs > 0 ? rawApiErrs : Math.max(0, totalErrs - toolErrs);
    const hasErrors = modelErrs > 0 || toolErrs > 0 || totalErrs > 0;
    const errPill = $('source-error-pill');
    if (errPill) {
      errPill.classList.toggle('hidden', !hasErrors);
      const mEl = $('mon-model-errors');
      const tEl = $('mon-tool-errors');
      if (mEl) mEl.textContent = fmtInt(modelErrs);
      if (tEl) tEl.textContent = fmtInt(toolErrs);
      errPill.title = health.last_error
        ? `最近报错：${health.last_error}（点击查看详情）`
        : '点击查看会话报错详情';
    }
    const bannerIssues = [health.stalled && '停滞', ['high','suspected','confirmed'].includes(health.loop_state) && '疑似循环',
      ctx >= .8 && '上下文告警',
      deg.identityMatched === false && '标识不同', deg.riskLevel === 'degraded' && '运行异常'].filter(Boolean);
    const issues = [...bannerIssues, modelErrs > 0 && '模型调用错误', toolErrs > 0 && '工具调用错误'].filter(Boolean);
    const alert=$('health-alert');
    alert.classList.toggle('hidden',!bannerIssues.length);
    alert.querySelector('strong').textContent=bannerIssues.join(' · ')+(ctx>=.8?'  '+(ctx*100).toFixed(1)+'%':'');
    const badge = $('health-badge');
    const known = health.loop_state === 'normal';
    badge.textContent = issues[0] || (known ? '未见异常' : '样本不足');
    badge.className = 'soft-pill ' + (issues.length ? 'warning' : known ? 'success' : '');
    const fpMatchTxt = deg.identityMatched === false ? '标识不同' : (deg.identityMatched === true ? '标识相同' : '—');
    const degTxt = deg.label ? `${deg.label}${deg.riskScore ? ' · ' + deg.riskScore : ''}` : '—';
    const healthCacheRate = deg.metrics?.lastCacheHitRate ?? deg.metrics?.cacheHitRate;
    const phTxt = deg.cusum?.direction === 'up' && deg.cusum?.status === 'drifted' ? '上行漂移' : deg.drift?.status === 'drifted'
      ? `下降漂移 (${deg.drift.stat})`
      : (healthCacheRate != null ? `缓存 ${(healthCacheRate * 100).toFixed(0)}%` : '暂无计量');
    const hi = $('health-info');
    hi.classList.add('health-grid-2col');
    hi.innerHTML = [
      ['无进展时长', health.no_progress_seconds != null ? fmtDur(health.no_progress_seconds) : '—', health.stalled],
      ['错误次数', fmtInt(health.errors), health.errors > 0],
      ['平均工具耗时', Number.isFinite(tools.avg_seconds) ? tools.avg_seconds.toFixed(2)+' s' : '—', false],
      ['请求 / 响应', fpMatchTxt, deg.identityMatched === false],
      ['会话健康', degTxt, degAlert || deg.riskLevel === 'watch'],
      ['缓存 / 变点', phTxt, deg.drift?.status === 'drifted'],
    ].map(([k,v,w]) => `<div class="health-line"><span>${escHtml(k)}</span><strong class="num" data-alert="${Boolean(w)}">${escHtml(v)}</strong></div>`).join('')
    + `<div class="health-deg-bar"><span class="health-deg-summary" title="${escHtml(deg.summary || '')}">${escHtml(deg.summary || '行为与指纹基线监测中')}</span><button type="button" class="health-deg-link" id="btn-health-goto-fp">模型指纹 →</button></div>`;
    const gotoFp = $('btn-health-goto-fp');
    if (gotoFp) gotoFp.onclick = () => {
      handoffToFingerprint({
        sourceType: 'monitor_health',
        agentKey: view.agent,
        channelHint: inferMonitorChannelHint(view, view.agent),
        rawSessionKey: view.session_id || view.agent_id || '',
        view,
        focusId: 'btn-health-goto-fp',
      });
    };
  }

  function renderMonitor() {
    const mon = state.monitor;
    painted.set('monitor',mon);
    if (!mon) return;
    $('topbar-clock').textContent = `更新于 ${mon.refreshClock || '--:--:--'}`;


    const sbDot = $('sidebar-status-dot');
    const sbTxt = $('sidebar-status-text');
    const isLiveHost = Boolean(mon.useLiveHost ?? (state.boot && state.boot.useLiveHost));
    const isInstalledApp = Boolean(state.boot && state.boot.installed) && !isLiveHost;
    if (sbTxt) sbTxt.textContent = isLiveHost ? '本机实时观测' : (isInstalledApp ? '离线就绪' : '演示数据');
    if (sbDot) sbDot.className = `status-dot ${isLiveHost ? 'success' : 'warning'}`;

    $('sidebar-status-text').parentElement.title = sbTxt.textContent;
    const sources = mon.sources || [];
    const quick = sources.filter(s => s.key === 'auto' || s.count || s.key === mon.source);
    const toggle = $('source-toggle');
    toggle.classList.toggle('hidden', quick.length === sources.length);
    toggle.textContent = state.expandSources ? '收起 ▴' : '全部 ' + Math.max(0,sources.length - 1) + ' ▾';
    toggle.setAttribute('aria-expanded',String(state.expandSources));
    renderSlidingRail($('monitor-source-rail'), state.expandSources ? sources : quick, mon.source || 'auto',
      key => chooseSource(key), {showDot:true});

    const view = mon.view;
    const liveContent = $('mon-live-content');
    const emptyState = $('mon-empty-state');
    const topRunChip = $('topbar-run-chip');
    const topRunText = $('topbar-run-text');
    $('monitor-freshness').textContent = mon.lastEventClock
      ? `最近事件 ${mon.lastEventClock}`
      : `轮询 ${mon.refreshClock || '--:--:--'}`;

    if (!view) {
      if ($('source-error-pill')) $('source-error-pill').classList.add('hidden');
      if (liveContent) liveContent.classList.add('hidden');
      if (emptyState) emptyState.classList.remove('hidden');
      if (topRunText) topRunText.textContent = '无运行对话';
      if (topRunChip) {
        const dot = topRunChip.querySelector('.status-dot');
        if (dot) dot.className = 'status-dot muted';
      }
      $('btn-mon-goto-agent').classList.toggle('hidden',Boolean(mon.scanning));
      if (mon.scanning) {
        $('mon-empty-title').textContent = '正在读取本机会话';
        $('mon-empty-pill').textContent = '首次扫描';

        topRunText.textContent = '扫描中';
        return;
      }
      const srcName = mon.source && mon.source !== 'auto'
        ? (mon.sourceLabel || mon.source)
        : '当前';
      const ex = mon.excludedCounts || {};
      const parts = [];
      if (ex.ended) parts.push(`${ex.ended} 个已结束对话`);
      if (ex.abnormal) parts.push(`${ex.abnormal} 个异常对话`);
      if ($('mon-empty-title')) {
        $('mon-empty-title').textContent = `${srcName} 暂无正在运行的对话`;
      }
      if ($('mon-empty-pill')) {
        $('mon-empty-pill').textContent = parts.length ? parts.join(' · ') : '无运行中会话';
      }
      $('mon-empty-pill').classList.toggle('hidden',!parts.length);
      return;
    }

    if (liveContent) liveContent.classList.remove('hidden');
    if (emptyState) emptyState.classList.add('hidden');
    ensureAnimLoop();
    const tone = statusTone(view.status);
    if (topRunText) topRunText.textContent = view.status_text || '空闲';
    if (topRunChip) {
      const dot = topRunChip.querySelector('.status-dot');
      if (dot) dot.className = `status-dot ${tone === 'accent' ? 'success' : tone}`;
    }

    const logo = $('session-logo');
    const logoKey=brands.revision+':'+view.agent;
    if (logo.dataset.agent!==logoKey) {
      logo.dataset.agent=logoKey;
      const mark=brands.image(view.agent,'auto','agent-logo');
      logo.replaceChildren(...(mark?[mark]:[]));
    }
    $('mon-agent-name').textContent = view.agent_name || view.agent_label || view.agent || 'Agent';
    $('mon-model-name').textContent = view.effort ? `${view.model || '—'} · ${view.effort}` : (view.model || '—');
    $('mon-session-title').textContent = view.title || '活跃会话';
    $('mon-session-title').title = view.title || '';
    $('mon-duration').textContent = fmtDur(view.elapsed_seconds);
    $('mon-last-active').textContent = view.last_activity_text || fmtIdle(view.idle_seconds);
    $('mon-cwd').textContent = view.cwd_label || view.cwd || view.project || '—';
    $('mon-cwd').title = view.cwd || $('mon-cwd').textContent;
    $('mon-model-name').title = $('mon-model-name').textContent;
    $('session-detail').disabled = !view.agent_id;
    const pill = $('mon-status-pill');
    pill.textContent = view.status_text || '空闲';
    pill.className = `soft-pill${tone !== 'muted' ? ` ${tone}` : ''}`;

    const sessions = mon.sessions || [];
    const curIdx = Math.max(0, sessions.findIndex((s) => (
      s.id === view.agent_id || (view.session_id && (s.id === view.session_id || s.session_id === view.session_id))
    )));
    $('mon-session-counter').textContent = `会话 ${curIdx + 1}/${Math.max(1, sessions.length)}`;
    if ($('btn-prev-session')) $('btn-prev-session').disabled = sessions.length < 2;
    if ($('btn-next-session')) $('btn-next-session').disabled = sessions.length < 2;

    populateSelect($('session-select'), sessions.map((s,i) => [s.id, (i+1)+' · '+(s.title || s.session_id)]), sessions[curIdx]?.id);
    $('session-select').disabled = sessions.length < 2;

    const spd = view.speed || {};
    const tok = view.tokens || {};
    const spdAvail = Boolean(spd.available && spd.tps != null && Number.isFinite(Number(spd.tps)));
    const spdVal = spdAvail ? Number(spd.tps) : 0;
    const sessionRate = spdAvail && spd.basis === 'session';
    const seconds = spd.generating_seconds;
    const elapsed = Number.isFinite(seconds) && seconds>=0 ? ' '+Math.floor(seconds)+'s' : '';
    const speedStatus = !spdAvail ? (spd.generating ? '等待输出' : '暂无采样') :
      sessionRate ? '会话估算' : spd.generating ? '生成中'+elapsed : '最近一次采样';
    const speedSeriesMax = Array.isArray(mon.speedSeries)
      ? mon.speedSeries.reduce((acc, v) => Math.max(acc, Number(Array.isArray(v) ? v[1] : v) || 0), 0)
      : 0;
    const speedCeiling = window.BenchGauges?.niceSpeedMax
      ? window.BenchGauges.niceSpeedMax(Math.max(spdVal || 0, Number(mon.speedPeak) || 0, speedSeriesMax), 200)
      : 200;
    dials.monSpeed.setData({
      statusText:speedStatus,
      fraction: spdVal / speedCeiling,
      maxValue: speedCeiling,
      valueText: spdAvail ? spdVal.toFixed(1) : '—',
      unitText: 'token/s',
      active:Boolean(spd.generating),
      available: spdAvail,
      warning: false,
    });

    const ctxAvail = Boolean(tok.context_window) && tok.context_ratio != null && Number.isFinite(Number(tok.context_ratio));
    const ctxRatio = ctxAvail ? Number(tok.context_ratio) : 0;
    const ctxSrc = String(tok.context_window_source || '').trim();
    const ctxSemantic = String(tok.context_window_semantic || '').trim();
    const usedTok = (tok.last_input != null && Number.isFinite(Number(tok.last_input))) ? Number(tok.last_input) : 0;
    const peakTok = (tok.observed_peak_input != null && Number.isFinite(Number(tok.observed_peak_input)))
      ? Math.max(Number(tok.observed_peak_input), usedTok)
      : (usedTok > 0 ? usedTok : 0);
    const fmtCompactTok = (n) => {
      const v = Number(n);
      if (!Number.isFinite(v) || v <= 0) return '—';
      if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(v >= 10_000_000 ? 1 : 2)}M`;
      if (v >= 10_000) return `${(v / 1_000).toFixed(1)}K`;
      if (v >= 1_000) return `${(v / 1_000).toFixed(2)}K`;
      return String(Math.round(v));
    };
    const ctxBadgeMap = {
      log: '日志实报',
      runtime: '运行态',
      config: '配置值',
      env: '环境变量',
      error_limit: '报错提取',
      probed: '主动实测',
      user_override: '手动校准',
      endpoint: '目录声明',
      compaction: '推断值',
      derived_ratio: '推断值',
      reported: '日志实报',
    };
    const ctxStatusMap = {
      log: '日志实报上限',
      runtime: '按运行态实读',
      config: '按配置值上限',
      env: '按环境变量设置',
      error_limit: '按超限报错提取',
      probed: '按主动实测上限',
      user_override: '按手动校准上限',
      endpoint: '按目录声明上限',
      compaction: '按压缩推断上限',
      derived_ratio: '按占比推断上限',
      reported: '日志实报上限',
    };
    const unboundedMode = !ctxAvail && !tok.context_window && usedTok > 0;
    dials.monCtx.setData({
      statusText: ctxAvail
        ? (ctxRatio >= .8 ? '高占用 · ≥80%' : (ctxStatusMap[ctxSrc] || '最近一次请求'))
        : (tok.context_window
          ? '暂无采样'
          : (unboundedMode
            ? (peakTok > usedTok ? `上限未知 · 本机 ≥ ${fmtCompactTok(peakTok)}` : '上限未知 · 点击下方校准')
            : '上限未知')),
      fraction: ctxRatio,
      valueText: ctxAvail
        ? `${(ctxRatio * 100).toFixed(1)}%`
        : (tok.context_window ? '—' : (unboundedMode ? fmtCompactTok(usedTok) : '窗口未知')),
      unitText: unboundedMode ? '已用 Token' : '上下文占用',

      available: ctxAvail,
      hasReading: unboundedMode,
      warning: ctxAvail && ctxRatio >= 0.8,
    });

    $('speed-caption').textContent = sessionRate ? '会话平均 Token 速率' : '每秒生成的 Token 数';
    $('speed-heading').title = spd.source || '';
    $('speed-heading').textContent = sessionRate ? '会话吞吐' : '模型输出速度';
    $('mon-speed-peak').textContent = sessionRate ? '估算' : (spdAvail && mon.speedPeak != null && Number(mon.speedPeak) > 0) ? '峰值 ' + mon.speedPeak : '';
    $('speed-badge').textContent = sessionRate ? '估算' : spdAvail ? (spd.generating ? '生成中' : '采样') : '无数据';
    if ($('ctx-trend-caption')) {
      $('ctx-trend-caption').textContent = ctxSemantic === 'compaction' ? '压缩线 80%' : (unboundedMode ? '等待上限校准' : '告警线 80%');
    }
    $('ctx-badge').textContent = ctxAvail
      ? (ctxRatio >= .8 ? '告警' : (ctxBadgeMap[ctxSrc] || '已获取'))
      : (unboundedMode ? '待校准' : '无数据');
    $('ctx-badge').title = (ctxStatusMap[ctxSrc] || '当前客户端未上报或未配置上下文上限') + ' · 点击查看来源或校准';
    $('ctx-badge').className = 'soft-pill ctx-calib-trigger ' + (ctxRatio >= .8 ? 'warning' : 'subtle');
    $('gauge-speed').setAttribute('aria-label', spdAvail ? spdVal.toFixed(1)+' token/s' : '无速度采样');
    $('gauge-speed').setAttribute('aria-description',speedStatus);
    $('gauge-context').dataset.warning=String(ctxAvail && ctxRatio>=.8);
    $('gauge-context').setAttribute('aria-label', ctxAvail
      ? '占用 '+(ctxRatio*100).toFixed(1)+'%'+(ctxRatio>=.8?'，高占用':'')
      : (unboundedMode ? `已用 ${fmtInt(usedTok)} token，上下文上限未上报` : '无占用采样'));
    setSwappedText($('mon-out-tokens'), fmtInt(tok.output_tokens ?? tok.output));
    setSwappedText($('mon-cache-tokens'), fmtInt(tok.cached ?? tok.cache_read_tokens ?? tok.cache_read));
    setSwappedText($('mon-ctx-used'), fmtInt(tok.last_input));
    setSwappedText($('mon-ctx-cap'), tok.context_window ? fmtInt(tok.context_window) : '未知');
    if ($('mon-ctx-calib-hint')) {
      $('mon-ctx-calib-hint').textContent = tok.context_window ? '来源' : '校准';
    }
    const leftTok = (tok.context_window && tok.last_input != null) ? Math.max(0, tok.context_window - tok.last_input) : null;
    if ($('mon-ctx-left-label')) {
      $('mon-ctx-left-label').textContent = (!tok.context_window && peakTok > 0) ? '本机峰值' : '剩余';
    }
    if (!tok.context_window && peakTok > 0) {
      setSwappedText($('mon-ctx-left'), `≥ ${fmtInt(peakTok)}`);
      if ($('mon-ctx-left')?.parentElement) {
        $('mon-ctx-left').parentElement.title = '同模型在本机历史会话中已实测达到的最大安全输入（可作为真实窗口下界参考）';
      }
    } else {
      setSwappedText($('mon-ctx-left'), fmtInt(leftTok));
      if ($('mon-ctx-left')?.parentElement) {
        $('mon-ctx-left').parentElement.title = '';
      }
    }

    const lastCacheRate = tok.last_cache_rate;
    const avgCacheRate = tok.avg_cache_rate ?? (
      tok.cached != null && (tok.input ?? tok.input_tokens) > 0 && tok.cached <= (tok.input ?? tok.input_tokens)
        ? tok.cached / (tok.input ?? tok.input_tokens)
        : null
    );
    const lastCacheTxt = Number.isFinite(lastCacheRate) ? `${(lastCacheRate * 100).toFixed(1)}%` : '—';
    const avgCacheTxt = Number.isFinite(avgCacheRate) ? `平均 ${(avgCacheRate * 100).toFixed(1)}%` : '平均 —';
    setSwappedText($('kpi-last-cache'), lastCacheTxt);
    const avgCacheEl = $('kpi-avg-cache');
    if (avgCacheEl) avgCacheEl.textContent = avgCacheTxt;
    const lastDetail = (tok.last_cached != null && tok.last_cache_input != null)
      ? `最近一次：${fmtInt(tok.last_cached)} / ${fmtInt(tok.last_cache_input)} token`
      : '最近一次缓存暂无计量';
    const avgDetail = Number.isFinite(avgCacheRate)
      ? `平均缓存：${(avgCacheRate * 100).toFixed(1)}%（${fmtInt(tok.cached)} / ${fmtInt(tok.input ?? tok.input_tokens)} token）`
      : '平均缓存暂无计量';
    if ($('kpi-last-cache')?.parentElement) {
      $('kpi-last-cache').parentElement.title = `${lastDetail} · ${avgDetail}`;
    }
    const tc = (view.tools || {}).total ?? 0;
    const finishedTools = (view.tools || {}).finished ?? tc;
    setSwappedText($('kpi-tools'), fmtInt(tc));
    $('kpi-tools-sub').textContent = `${fmtInt(finishedTools)} 次已完成`;
    setSwappedText($('kpi-failures'), fmtInt((view.tools || {}).failed ?? 0));
    setSwappedText($('kpi-pending'), fmtInt((view.tools || {}).pending ?? 0));
    setSwappedText($('kpi-input'), fmtInt(tok.input_tokens ?? tok.input));
    const rate = view.tools?.success_rate;
    setSwappedText($('kpi-rate'), Number.isFinite(rate) ? rate.toFixed(1)+'%' : '—');
    $('kpi-tools').title = $('kpi-tools-sub').textContent;
    $('kpi-failures').dataset.alert = String(view.tools?.failed > 0);
    renderAnalysis(view);
    renderSparklines();
  }

  function renderSparklines() {
    const theme = currentTheme();
    if (!theme) return;
    if (state.page === 'monitor' && state.monitor?.view) {
      const pair = dials.monSpeed.theme?.instrument?.style;
      const ctxWarn = Number(state.monitor.view?.tokens?.context_ratio) >= 0.8;
      const ctxSparkColor = ctxWarn
        ? theme.warning
        : (pair?.context.progress.color || theme.accent);
      window.BenchGauges.drawSparkline($('spark-speed'), state.monitor.speedSeries, pair?.speed.progress.color || theme.gaugePrimary);
      window.BenchGauges.drawSparkline($('spark-ctx'), state.monitor.ctxSeries,
        ctxSparkColor,
        { min: 0, max: 100, refLine: 80, warning: theme.warning });
    }
    if (state.page === 'agent' && state.agentMonitor?.overview && !$('agent-overview').classList.contains('hidden')) {
      const ov = state.agentMonitor.overview;
      const sFirst = ((ov.first_response || {}).series || []).map((p) => p[1]);
      const sTps = ((ov.speed || {}).series || []).map((p) => p[1]);
      const sCost = ((ov.cost || {}).series || []).map((p) => p[1]);
      const sHealth = ((ov.health || {}).series || []).map((p) => p[1]);
      window.BenchGauges.drawSparkline($('ov-spark-first'), sFirst, theme.gaugePrimary);
      window.BenchGauges.drawSparkline($('ov-spark-tps'), sTps, theme.gaugePrimary);
      window.BenchGauges.drawSparkline($('ov-spark-cost'), sCost, theme.gaugeCost || theme.accent);
      window.BenchGauges.drawSparkline($('ov-spark-health'), sHealth, theme.accent);
    }
  }

  // -------------------- PAGE 2: AGENT MONITOR --------------------
  let requestedScope = null;
  async function changeScope(changes, jump = false) {
    const seq = ++agentReqSeq;
    const {scope,range} = requestedScope || state.agentMonitor;
    requestedScope = {scope,range,...changes};
    try {
      const next = await fetchJson('/api/agent-monitor?' + new URLSearchParams(requestedScope));
      if (seq !== agentReqSeq) return;
      state.agentMonitor = next;
      state.taskPage = 0;
      if (jump) {
        resetTaskSearch();
        state.agentStatusFilter = 'all';
        if (state.page === 'monitor') selectPage('agent');
      }
    } catch (_) {
      if (seq === agentReqSeq) showToast('切换观测范围失败');
    } finally {
      if (seq === agentReqSeq) {
        requestedScope = null;
        renderAgentMonitor();
      }
    }
  }

  function renderAgentMonitor() {
    const am = state.agentMonitor;
    painted.set('agent',am);
    if (!am) return;
    const type = 'desktop:all';
    const options = (am.scopeOptions || []).filter(o => o.key.startsWith('desktop:'));
    populateSelect($('scope-select'),options.map(o => [o.key,o.key === type ? '全部 Agent' : o.label.replace(/^本机\s*·\s*/, '')]),am.scope);
    renderSlidingRail($('agent-range-rail'), am.rangeOptions || [], am.range, (range) => {
      setSlidingRailActive($('agent-range-rail'), range);
      changeScope({range});
    });
    if (!am.statusOptions.some(o => o.key === state.agentStatusFilter)) state.agentStatusFilter = 'all';
    renderSlidingRail($('agent-status-rail'), am.statusOptions || [], state.agentStatusFilter, (stKey) => {
      state.taskPage = 0;
      state.agentStatusFilter = stKey;
      setSlidingRailActive($('agent-status-rail'), stKey);
      renderAgentTable();
    });

    const conn = am.connection || { text: '监控就绪', tone: 'muted' };
    $('agent-conn-text').textContent = conn.text;
    $('agent-conn-chip').querySelector('.status-dot').className = `status-dot ${conn.tone}`;

    const ov = am.overview || {};
    const fr = ov.first_response || {};
    const tm = ov.time || {};
    const sp = ov.speed || {};
    const co = ov.cost || {};
    const tl = ov.tools || {};
    const he = ov.health || {};

    setSwappedText($('ov-first'), fr.available && fr.median != null ? `${Number(fr.median).toFixed(2)} s` : '—');
    const frSeries = (fr.series || []).map((p) => p[1]);
    $('ov-first-range').textContent = frSeries.length ? `${Math.min(...frSeries).toFixed(2)} s ~ ${Math.max(...frSeries).toFixed(2)} s` : '—';
    const mRatio = tm.model_available ? Number(tm.model_ratio || 0) : 0;
    const tRatio = tm.tool_available ? Number(tm.tool_ratio || 0) : 0;
    $('ov-model-ratio').textContent = tm.model_available ? `${mRatio.toFixed(1)}%` : '—';
    $('ov-model-bar').style.width = `${Math.min(100, mRatio)}%`;
    $('ov-tool-ratio').textContent = tm.tool_available ? `${tRatio.toFixed(1)}%` : '—';
    $('ov-tool-bar').style.width = `${Math.min(100, tRatio)}%`;

    setSwappedText($('ov-tps'), sp.available && sp.tokens_per_second != null ? Number(sp.tokens_per_second).toFixed(1) : '—');
    setSwappedText($('ov-usd-min'), co.usd_per_minute != null ? `$${Number(co.usd_per_minute).toFixed(4)}` : '—');
    $('ov-cost-total').textContent = co.total != null ? `累计成本 $${Number(co.total).toFixed(4)}` : '累计成本 —';

    setSwappedText($('ov-tool-total'), fmtInt(tl.total));
    $('ov-tool-succ').textContent = tl.success_rate != null ? `${Number(tl.success_rate).toFixed(1)}%` : '—';
    $('ov-tool-fail').textContent = tl.failure_rate != null ? `${Number(tl.failure_rate).toFixed(1)}%` : '—';
    $('ov-tool-rep').textContent = tl.repeat_rate != null ? `${Number(tl.repeat_rate).toFixed(1)}%` : '—';
    $('ov-tool-noeff').textContent = tl.no_effect_rate != null ? `${Number(tl.no_effect_rate).toFixed(1)}%` : '—';
    $('ov-tool-to').textContent = tl.timeout_rate != null ? `${Number(tl.timeout_rate).toFixed(1)}%` : '—';
    const cats = (tl.by_category || []).slice(0, 3).map((c) => `${c.label} ${c.count}`).join(' · ');
    $('ov-tool-cats').textContent = cats || '暂无工具分类';

    $('ov-noprog').textContent = he.no_progress_seconds != null ? `${Number(he.no_progress_seconds).toFixed(0)}s` : '—';
    $('ov-err-rate').textContent = he.error_rate != null ? `${Number(he.error_rate).toFixed(1)}%` : '—';
    $('ov-anom').textContent = fmtInt(he.anomalies);
    $('ov-stalls').textContent = fmtInt(he.stalls)+' / '+fmtInt(he.recoveries);
    const loop = he.loop_state;
    $('ov-loop').textContent = ({normal:'正常',suspected:'疑似',high:'高风险',confirmed:'确认'})[loop] || '—';
    $('ov-inter').textContent = fmtInt(he.interruptions);
    for (const [id,flag,tone] of [
      ['ov-tool-succ',tl.success_rate > 0,'success'],
      ['ov-tool-fail',tl.failure_rate > 0,'error'],
      ['ov-tool-rep',tl.repeat_rate > 0,'warning'],
      ['ov-tool-noeff',tl.no_effect_rate > 0,'warning'],
      ['ov-tool-to',tl.timeout_rate > 0,'warning'],
      ['ov-err-rate',he.error_rate > 0,'error'],
      ['ov-anom',he.anomalies > 0,'error'],
      ['ov-loop',loop==='suspected' || loop==='high' || loop==='confirmed',loop==='suspected'?'warning':'error'],
      ['ov-inter',he.interruptions > 0,'error'],
    ]) $(id).className = 'ov-mid num'+(flag ? ' '+tone : '');
    const hSeries = (he.series || []).map((p) => p[1]);
    $('ov-anom-range').textContent = hSeries.length ? `${Math.min(...hSeries)}次异常 ~ ${Math.max(...hSeries)}次异常` : '暂无趋势';

    renderAgentTable();
    renderSparklines();
  }

  const taskCollator = new Intl.Collator('zh-CN',{numeric:true});
  function renderAgentTable() {
    const am = state.agentMonitor;
    painted.set('agent',am);
    if (!am) return;
    const needle = state.agentSearch.trim().toLowerCase();
    let rows = (am.rows || []).filter((r) => {
      if (state.agentStatusFilter !== 'all' && r.status_group !== state.agentStatusFilter) return false;
      if (needle) {
        const hay = `${r.id || ''} ${r.title || ''} ${r.agent_label || ''}`.toLowerCase();
        if (!hay.includes(needle)) return false;
      }
      return true;
    });

    const key = state.agentSortKey;
    const desc = state.agentSortDesc ? -1 : 1;
    const field = {task:'title',agent:'agent_label',status:'status_text',health:'health_text',
      updated:'updated',first:'first_seconds',tps:'tps',tools:'tool_success_rate'}[key];
    rows.sort((a,b) => {
      const av = a[field], bv = b[field];
      if (av == null || bv == null) return Number(av == null)-Number(bv == null);
      return (typeof av === 'number' ? av-bv : taskCollator.compare(av,bv)) * desc;
    });

    document.querySelectorAll('.task-table th[data-sort]').forEach((th) => {
      const base = th.dataset.label || th.textContent.replace(/[ ▲▼]+$/, '');
      th.dataset.label = base;
      const isActive = th.dataset.sort === state.agentSortKey;
      th.textContent = isActive ? `${base} ${state.agentSortDesc ? '▼' : '▲'}` : base;
      th.setAttribute('aria-sort', isActive ? (state.agentSortDesc ? 'descending' : 'ascending') : 'none');
    });

    const filtered = state.agentStatusFilter !== 'all' || Boolean(needle);
    $('agent-task-count').textContent = filtered
      ? `已筛选 ${rows.length} / ${(am.rows || []).length} 个任务`
      : `${rows.length} 个任务`;
    $('btn-reset-filters').classList.toggle('hidden', !filtered);

    const tbody = $('agent-task-tbody');
    const empty = $('agent-empty-state');
    const pageSize = 40;
    const pages = Math.max(1, Math.ceil(rows.length/pageSize));
    state.taskPage = Math.max(0,Math.min(pages-1,state.taskPage));
    $('agent-pager').classList.toggle('hidden',pages === 1);
    $('page-count').textContent = (state.taskPage+1)+' / '+pages;
    $('page-prev').disabled = state.taskPage === 0;
    $('page-next').disabled = state.taskPage === pages-1;
    rows = rows.slice(state.taskPage*pageSize,(state.taskPage+1)*pageSize);
    empty.textContent = filtered ? '没有匹配的记录，试试重置筛选。' : '该范围暂无记录，请更换 Agent 或扩大时间范围。';
    if (!rows.length) {
      tbody.replaceChildren();
      tbody._last = '';
      empty.classList.remove('hidden');
      updateTaskTablePill(true);
      return;
    }
    empty.classList.add('hidden');
    if (!rows.some((r) => r.key === state.selectedTaskKey)) {
      state.selectedTaskKey = rows[0].key;
    }
    const html = rows.map((r) => {
      const idShort = String(r.id || '').length > 12 ? `${String(r.id).slice(0, 4)}…${String(r.id).slice(-5)}` : (r.id || '');
      const first = r.first_seconds != null ? `${Number(r.first_seconds).toFixed(2)} s` : '—';
      const tps = r.tps != null ? Number(r.tps).toFixed(1) : '—';
      const tools = r.tool_success_rate != null ? `${Number(r.tool_success_rate).toFixed(1)}%` : '—';
      const pillTone = r.status_group === 'failed' ? 'error' : r.status_group === 'running' ? 'success' : r.status_group === 'interrupted' ? 'warning' : '';
      const healthHtml = (r.health_tone === 'error' || r.health_tone === 'warning')
        ? `<span class="${escHtml(r.health_tone)}">${escHtml(r.health_text || '—')}</span>`
        : escHtml(r.health_text || '—');
      return `
        <tr tabindex="0" aria-haspopup="dialog" data-key="${escHtml(r.key)}" data-status="${escHtml(r.status_group || 'other')}" data-selected="${String(r.key === state.selectedTaskKey)}">
          <td><strong>${escHtml(r.title || '未命名')}</strong><span class="task-id" title="${escHtml(r.id)}">${escHtml(idShort)}</span></td>
          <td><span class="brand-name">${brands.html(r.agent,am.scope.startsWith('desktop:')?'auto':'cli')}${escHtml(r.agent_label || '—')}</span></td>
          <td class="center"><span class="soft-pill ${pillTone}">${escHtml(r.status_text || '—')}</span></td>
          <td class="right num">${escHtml(first)}</td>
          <td class="right num">${escHtml(tps)}</td>
          <td class="right num">${escHtml(tools)}</td>
          <td>${healthHtml}</td>
          <td class="right num">${escHtml(r.updated_text || '—')}</td>
        </tr>
      `;
    }).join('');

    if (tbody._last === html) {
      updateTaskTablePill(true);
      return;
    }
    const focused = tbody.contains(document.activeElement) ? document.activeElement.dataset.key : null;
    tbody.innerHTML = html;
    tbody._last = html;
    if (focused) Array.from(tbody.rows).find(r => r.dataset.key === focused)?.focus({preventScroll:true});
    updateTaskTablePill(true);
    requestAnimationFrame(() => updateTaskTablePill(true));
  }

  function updateTaskTablePill(immediate = false) {
    const pill = $('agent-task-pill');
    const tbody = $('agent-task-tbody');
    const wrap = pill?.parentElement;
    if (!pill || !tbody || !wrap) return;
    const active = tbody.querySelector('tr[data-selected="true"]');
    if (!active || wrap.clientHeight === 0) {
      pill.style.opacity = '0';
      return;
    }
    const table = tbody.closest('table');
    const wrapRect = wrap.getBoundingClientRect();
    const rowRect = active.getBoundingClientRect();
    if (!rowRect.height) {
      pill.style.opacity = '0';
      return;
    }
    const padY = 2;
    const top = Math.round(rowRect.top - wrapRect.top - wrap.clientTop + wrap.scrollTop + padY);
    const height = Math.max(24, Math.round(rowRect.height - padY * 2));
    const width = Math.max(0, (table ? table.scrollWidth : wrap.clientWidth) - 8);
    const firstPaint = pill.dataset.positioned !== 'true';
    const snap = immediate || firstPaint || state.reducedMotion;
    if (snap) pill.style.transition = 'none';
    pill.style.opacity = '1';
    pill.style.width = `${width}px`;
    pill.style.height = `${height}px`;
    pill.style.transform = `translate3d(0, ${top}px, 0)`;
    pill.dataset.positioned = 'true';
    if (snap) {
      void pill.offsetHeight;
      pill.style.transition = '';
    }
  }

  function selectTaskRow(taskKey, { immediate = false } = {}) {
    if (!taskKey) return;
    const changed = state.selectedTaskKey !== taskKey;
    state.selectedTaskKey = taskKey;
    const tbody = $('agent-task-tbody');
    if (!tbody) return;
    let found = false;
    Array.from(tbody.rows).forEach((tr) => {
      const isSel = tr.dataset.key === taskKey;
      tr.dataset.selected = String(isSel);
      if (isSel) found = true;
    });
    if (found) {
      tbody._last = tbody.innerHTML;
      updateTaskTablePill(immediate || !changed);
    }
  }

  let drawerOrigin;
  function appendRecords(title, items, format, expanded) {
    if (!items.length) return;
    const section = document.createElement('details');
    section.className = 'drawer-section';
    section.open = expanded;
    section.innerHTML = `<summary>${escHtml(title)}（${items.length}）</summary><div class="drawer-list"></div>`;
    const list = section.lastElementChild;
    const more = document.createElement('button');
    more.className = 'soft-btn';
    let n = 0;
    function add() {
      const batch = items.slice(n,n+20);
      n += batch.length;
      list.insertAdjacentHTML('beforeend',batch.map(format).join(''));
      if (n < items.length) {
        more.textContent = '加载更多 · 剩余 '+(items.length-n);
        list.append(more);
      } else more.remove();
    }
    more.onclick = add;
    add();
    $('drawer-body').append(section);
  }

  const taskDetailCache = new Map();
  const TASK_DETAIL_CACHE_MAX = 60;

  function setTaskDetailCache(key, entry) {
    if (taskDetailCache.has(key)) taskDetailCache.delete(key);
    taskDetailCache.set(key, entry);
    if (taskDetailCache.size > TASK_DETAIL_CACHE_MAX) {
      const oldest = taskDetailCache.keys().next().value;
      if (oldest !== undefined) taskDetailCache.delete(oldest);
    }
  }

  function renderTaskDetailContent(d, issue) {
    const fullId = String(d.display_id || d.run_id || '').trim();
    const agentLabel = String(d.agent_label || '').trim();
    const sub = $('drawer-subtitle');
    sub.replaceChildren();
    if (agentLabel) {
      const labelSpan = document.createElement('span');
      labelSpan.textContent = agentLabel;
      sub.appendChild(labelSpan);
    }
    if (fullId) {
      const copyBtn = document.createElement('button');
      copyBtn.type = 'button';
      copyBtn.className = 'drawer-copy-id-btn';
      copyBtn.title = `复制完整会话 UUID：${fullId}`;
      copyBtn.setAttribute('aria-label', `复制会话 UUID ${fullId}`);
      copyBtn.innerHTML = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="5" width="8.5" height="8.5" rx="1.8"/><path d="M11 5V3.8A1.8 1.8 0 0 0 9.2 2H3.8A1.8 1.8 0 0 0 2 3.8v5.4A1.8 1.8 0 0 0 3.8 11H5"/></svg><span>复制会话 UUID</span>';
      let resetTimer = null;
      copyBtn.addEventListener('click', async () => {
        let ok = false;
        try {
          if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
            await navigator.clipboard.writeText(fullId);
            ok = true;
          }
        } catch (_) {}
        if (!ok) {
          const ta = document.createElement('textarea');
          ta.value = fullId;
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          try { ok = document.execCommand('copy'); } catch (_) {}
          ta.remove();
        }
        if (ok) {
          copyBtn.dataset.copied = 'true';
          const span = copyBtn.querySelector('span');
          if (span) span.textContent = '已复制';
          showToast('已复制会话 UUID');
          clearTimeout(resetTimer);
          resetTimer = setTimeout(() => {
            if (!copyBtn.isConnected) return;
            delete copyBtn.dataset.copied;
            if (span) span.textContent = '复制会话 UUID';
          }, 1600);
        } else {
          showToast('复制失败，请重试');
        }
      });
      sub.appendChild(copyBtn);
    }
    const tokens = d.tokens || {};
    const calls = d.calls || [];
    const drawerAgent = String(d.agent || (state.selectedTaskKey?.startsWith('session:') ? state.monitor?.view?.agent : '') || '').trim().toLowerCase();
    const fpActionHtml = drawerAgent
      ? `<div class="drawer-section drawer-fp-handoff"><button type="button" id="btn-drawer-goto-fp" class="soft-btn primary">前往模型指纹复核 →</button></div>`
      : '';
    $('drawer-body').innerHTML = `
      ${issue?'<strong data-alert="true">'+escHtml(issue)+'</strong>':''}
      <h3>${escHtml(d.title || '任务详情')}</h3>
      ${fpActionHtml}
      <div class="drawer-section">
        <div class="drawer-section-title">运行概览</div>
        <div class="agent-kv-table" style="border:none;padding:0">
          <div class="agent-kv-row"><span class="agent-kv-k">状态</span><span class="agent-kv-v">${escHtml(d.status_label || d.status_text || d.status || '—')}</span></div>
          <div class="agent-kv-row"><span class="agent-kv-k">使用模型</span><span class="agent-kv-v live">${escHtml(d.model || '—')}</span></div>
          <div class="agent-kv-row"><span class="agent-kv-k">运行耗时</span><span class="agent-kv-v num">${d.elapsed_seconds != null ? `${Number(d.elapsed_seconds).toFixed(2)} s` : '—'}</span></div>
        </div>
      </div>
      <div class="drawer-section">
        <div class="drawer-section-title">Token 统计</div>
        <div class="agent-kv-table" style="border:none;padding:0">
          <div class="agent-kv-row"><span class="agent-kv-k">输入 Token</span><span class="agent-kv-v num">${fmtInt(tokens.input)}</span></div>
          <div class="agent-kv-row"><span class="agent-kv-k">输出 Token</span><span class="agent-kv-v num">${fmtInt(tokens.output)}</span></div>
          <div class="agent-kv-row"><span class="agent-kv-k">缓存读取</span><span class="agent-kv-v num">${fmtInt(tokens.cache_read)}</span></div>
        </div>
      </div>
      ${calls.length ? '' : '<div class="muted-label">暂无工具调用明细</div>'}
    `;
    appendRecords('工具调用', calls, c => {
      const tone = c.timeout || ['failed','error','timeout'].includes(c.status);
      const status = ({success:'成功',running:'执行中',failed:'失败',error:'错误',timeout:'超时'})[c.status] || c.status || '未知';
      return `<div class="agent-kv-row"><span>${escHtml(c.name || '工具')}</span>
        <strong data-alert="${tone}">${escHtml(status)}${c.duration == null ? '' : ' · '+Number(c.duration).toFixed(2)+' s'}</strong></div>`;
    },true);
    appendRecords('事件时间线', d.timeline || [], e =>
      `<div class="drawer-event"><span class="num">${fmtDur(e.t)}</span><span data-alert="${e.tone === 'error'}">${escHtml(e.title || e.type)}</span></div>`,true);
    const drawerFpBtn = $('btn-drawer-goto-fp');
    if (drawerFpBtn && drawerAgent) {
      drawerFpBtn.onclick = () => {
        const monView = state.monitor?.view && state.monitor.view.agent === drawerAgent ? state.monitor.view : d;
        handoffToFingerprint({
          sourceType: 'session_drawer',
          agentKey: drawerAgent,
          channelHint: inferMonitorChannelHint(monView, drawerAgent),
          rawSessionKey: d.display_id || d.session_id || d.run_id || monView?.session_id || monView?.agent_id || '',
          view: monView,
          focusId: state.page === 'monitor' ? 'session-detail' : '',
        });
      };
    }
  }

  async function openTaskDrawer(taskKey) {
    const seq = ++drawerReqSeq;
    const alertParts = [];
    if (taskKey.startsWith('session:')) {
      if (!$('health-alert').classList.contains('hidden')) alertParts.push($('health-alert').querySelector('strong').textContent);
      const errPill = $('source-error-pill');
      if (errPill && !errPill.classList.contains('hidden')) {
        const m = $('mon-model-errors')?.textContent || '0';
        const t = $('mon-tool-errors')?.textContent || '0';
        alertParts.push(`模型调用错误 ${m} · 工具调用错误 ${t}`);
      }
    }
    const issue = alertParts.filter(Boolean).join(' · ');
    drawerOrigin = document.activeElement;
    state.drawerOpen = true;
    if (state.page === 'agent') selectTaskRow(taskKey);
    else state.selectedTaskKey = taskKey;
    document.querySelector('.main-shell').inert = true;
    document.querySelector('.sidebar').inert = true;
    $('task-drawer').inert = false;
    $('drawer-body').scrollTop = 0;
    $('btn-drawer-close').focus({preventScroll:true});
    $('drawer-overlay').dataset.state = 'open';
    $('task-drawer').dataset.state = 'open';
    document.querySelector('.drawer-title').textContent = taskKey.startsWith('session:') ? '会话详情' : '任务详情';

    const row = (state.agentMonitor?.rows || []).find((r) => r.key === taskKey) || null;
    const cached = taskDetailCache.get(taskKey);
    if (cached) {
      renderTaskDetailContent(cached.data, issue);
      const isRunning = row?.status_group === 'running' || cached.statusGroup === 'running';
      const rowChanged = Boolean(row && cached.updatedText && row.updated_text !== cached.updatedText);
      const staleRunning = isRunning && (Date.now() - cached.fetchedAt > 15000);
      if (!rowChanged && !staleRunning) return;
    } else {
      $('drawer-body').replaceChildren();
      $('drawer-subtitle').textContent = '正在加载任务详情…';
    }

    let d;
    try {
      d = await fetchJson(`/api/task-detail/${encodeURIComponent(taskKey)}`);
    } catch (_) {
      if (seq !== drawerReqSeq || cached) return;
      $('drawer-subtitle').textContent = '详情读取失败';
      $('drawer-body').innerHTML = '<div class="empty-state">暂未找到该任务详情</div>';
      return;
    }
    if (seq !== drawerReqSeq) return;
    const sig = JSON.stringify([d.status, d.elapsed_seconds, d.tokens, (d.calls || []).length, (d.timeline || []).length]);
    setTaskDetailCache(taskKey, {
      data: d,
      sig,
      fetchedAt: Date.now(),
      updatedText: row?.updated_text || '',
      statusGroup: row?.status_group || d.status_group || '',
    });
    if (!cached || cached.sig !== sig) {
      renderTaskDetailContent(d, issue);
    }
  }

  function openCustomDrawer(title, subtitle, bodyHtml, onReady) {
    ++drawerReqSeq;
    drawerOrigin = document.activeElement;
    state.selectedTaskKey = null;
    state.drawerOpen = true;
    ensureAnimLoop();
    $('drawer-overlay').dataset.state = 'open';
    $('task-drawer').dataset.state = 'open';
    $('task-drawer').inert = false;
    document.querySelector('.main-shell').inert = true;
    document.querySelector('.sidebar').inert = true;
    const heading = document.querySelector('#task-drawer .drawer-title');
    if (heading) heading.textContent = title || '详情';
    $('drawer-subtitle').textContent = subtitle || '';
    $('drawer-body').innerHTML = bodyHtml || '';
    if (typeof onReady === 'function') onReady();
    $('btn-drawer-close').focus({ preventScroll: true });
  }

  function closeTaskDrawer({ restoreFocus = true } = {}) {
    if (!state.drawerOpen) return;
    ++drawerReqSeq;
    const key = state.selectedTaskKey;
    $('task-drawer').inert = true;
    document.querySelector('.main-shell').inert = false;
    document.querySelector('.sidebar').inert = false;
    const heading = document.querySelector('#task-drawer .drawer-title');
    if (heading) heading.textContent = '任务详情';
    if (state.page === 'agent') updateTaskTablePill(true);
    if (restoreFocus) {
      const row = Array.from($('agent-task-tbody').rows).find(r => r.dataset.key === key);
      const target = state.page === 'agent' ? row || $('agent-search-input') : drawerOrigin;
      target?.focus({preventScroll:true});
    }
    state.drawerOpen = false;
    lastFrameMs=performance.now();
    ensureAnimLoop();
    $('drawer-overlay').dataset.state = 'closed';
    $('task-drawer').dataset.state = 'closed';
  }

  // -------------------- PAGE 4: MODELS & AGENTS --------------------
  function renderModels() {
    const m = state.models;
    painted.set('models',m);
    if (!m) return;

    const desktopEntries = [];
    const cliEntries = [];
    const makeChannelEntry = (c, channel) => {
      const isDesk = channel === 'desktop';
      const rtActive = isDesk
        ? ('desktopRuntimeActive' in c ? Boolean(c.desktopRuntimeActive) : Boolean(c.runtimeActive))
        : ('cliRuntimeActive' in c ? Boolean(c.cliRuntimeActive) : Boolean(c.runtimeActive));
      const rtState = isDesk
        ? (c.desktopRuntimeState || (rtActive ? (c.runtimeState || 'running') : 'stopped'))
        : (c.cliRuntimeState || (rtActive ? (c.runtimeState || 'running') : 'stopped'));
      const baseName = String(c.name || '');
      const displayName = isDesk
        ? (c.desktopName || baseName.replace(/\s+cli$/i, '') || baseName)
        : (c.cliName || baseName);
      const displayVersion = isDesk
        ? ('desktopVersion' in c ? (c.desktopVersion || '未获取') : (c.cliVersion || '未获取'))
        : (c.cliVersion || '未获取');
      const entry = {
        ...c,
        name: displayName,
        _channel: channel,
        _entryKey: `${c.agent}:${channel}`,
        _displayVersion: displayVersion,
        runtimeActive: rtActive,
        runtimeState: rtState,
      };
      if (!rtActive) {
        entry.modelSource = c.defaultModel ? 'default' : 'none';
        entry.activeModel = c.defaultModel || '未配置';
        entry.contextRatio = null;
        entry.liveTps = null;
        entry.liveSessions = 0;
      }
      return entry;
    };
    for (const c of (m.cards || [])) {
      const client = brands.resolve(c.agent);
      const hasDesktop = Boolean(client ? client.desktop : (c.installed && c.hasDesktop));
      const hasCli = Boolean(client ? client.cli : (c.installed && c.hasCli));
      if (!c.installed || (!hasDesktop && !hasCli)) continue;
      if (hasDesktop) desktopEntries.push(makeChannelEntry(c, 'desktop'));
      if (hasCli) cliEntries.push(makeChannelEntry(c, 'cli'));
    }
    const runtimeRank = (c) => (
      c.runtimeState === 'running' ? 0 : (c.runtimeState === 'idle_process' ? 1 : 2)
    );
    const byRuntime = (a, b) => runtimeRank(a) - runtimeRank(b);
    desktopEntries.sort(byRuntime);
    cliEntries.sort(byRuntime);
    const allEntries = [...desktopEntries, ...cliEntries];
    const runningEntries = allEntries.filter((c) => c.runtimeActive).length;
    const supportedTotal = Number(m.counts?.supported) || (m.cards || []).length;
    const summaryText = `已安装 ${desktopEntries.length} 个桌面端 · ${cliEntries.length} 个 CLI · ${runningEntries} 运行中（后台支持 ${supportedTotal} 个 Agent）`;
    $('models-summary-note').textContent = m.inflight && (m.cards || []).some(c => !c.hasSnapshot) ? '正在读取模型配置…' : summaryText;

    const opts = [
      { key: 'all', label: '全部', count: allEntries.length },
      { key: 'running', label: '运行中', count: runningEntries },
      { key: 'stopped', label: '未运行', count: allEntries.length - runningEntries },
      { key: 'desktop', label: '桌面端', count: desktopEntries.length },
      { key: 'cli', label: 'CLI', count: cliEntries.length },
    ];
    renderSlidingRail($('models-filter-rail'), opts, state.modelsFilter, (fKey) => {
      state.modelsFilter = fKey;
      renderModels();
    });

    const query = state.modelSearch.trim().toLowerCase();
    const matchesEntry = (c) => {
      const chLabel = c._channel === 'desktop' ? '桌面端 desktop' : 'CLI cli';
      if (query && ![c.name, c.agent, c.activeModel, c.provider, c.protocol, chLabel].join(' ').toLowerCase().includes(query)) return false;
      if (state.modelsFilter === 'running') return c.runtimeActive;
      if (state.modelsFilter === 'stopped') return !c.runtimeActive;
      return true;
    };

    const visibleDesktop = state.modelsFilter === 'cli' ? [] : desktopEntries.filter(matchesEntry);
    const visibleCli = state.modelsFilter === 'desktop' ? [] : cliEntries.filter(matchesEntry);
    const visibleTotal = visibleDesktop.length + visibleCli.length;

    const refreshBtn = $('btn-models-refresh');
    if (refreshBtn) refreshBtn.disabled = Boolean(m.inflight);

    const grid = $('models-card-grid');
    const emptyEl = $('model-empty');
    const emptyText = $('model-empty-text');
    const resetBtn = $('model-reset');
    emptyEl.classList.toggle('hidden', visibleTotal !== 0);
    if (visibleTotal === 0) {
      if (allEntries.length === 0) {
        if (emptyText) emptyText.textContent = '本机暂未检测到已安装的桌面端 Agent 或 CLI。';
        if (resetBtn) resetBtn.classList.add('hidden');
      } else {
        if (emptyText) emptyText.textContent = '未找到匹配项。';
        if (resetBtn) resetBtn.classList.remove('hidden');
      }
    }

    const activeSelected = state.selectedAgent || (state.monitor?.source && state.monitor.source !== 'auto' ? state.monitor.source : null);
    const renderCard = (c) => {
      const rtPill = c.phase === 'loading'
        ? '<span class="soft-pill">读取中</span>'
        : c.runtimeState === 'running'
          ? '<span class="soft-pill success">● 运行中</span>'
          : c.runtimeState === 'idle_process'
            ? '<span class="soft-pill accent">● 在线</span>'
            : '<span class="soft-pill">未运行</span>';
      const srcPill = c.phase === 'loading'
        ? '<span class="soft-pill">同步中</span>'
        : c.phase === 'refreshing'
          ? '<span class="soft-pill accent">刷新中…</span>'
          : c.modelSource === 'live'
            ? '<span class="soft-pill success">实时模型</span>'
            : '<span class="soft-pill">默认模型</span>';
      const isLive = c.modelSource === 'live';
      const logoHtml = brands.html(c.agent, c._channel, 'agent-logo');
      const channelLabel = c._channel === 'desktop' ? '桌面端' : 'CLI';
      const isSelected = activeSelected === c._entryKey || activeSelected === c.agent;
      const cardCtxSourceMap = {
        log: ' · 日志实报',
        runtime: ' · 运行态',
        config: ' · 配置值',
        env: ' · 环境变量',
        error_limit: ' · 报错提取',
        probed: ' · 主动实测',
        user_override: ' · 手动校准',
        endpoint: ' · 目录声明',
        compaction: ' · 压缩推断',
        derived_ratio: ' · 占比推断',
        reported: ' · 日志实报',
      };
      const cardCtxDisplay = c.contextWindow
        ? `${fmtInt(c.contextWindow)}${cardCtxSourceMap[c.contextWindowSource] || ''}${c.contextRatio != null && Number.isFinite(Number(c.contextRatio)) ? ` · ${(Number(c.contextRatio) * 100).toFixed(1)}%` : ''}`
        : (c.lastInputTokens != null && Number(c.lastInputTokens) > 0
          ? `未知 · 已用 ${fmtInt(c.lastInputTokens)}`
          : (c.observedPeakInput ? `未知 · 峰值 ≥ ${fmtInt(c.observedPeakInput)}` : '未知'));
      return `
        <div class="card agent-card" data-agent="${escHtml(c.agent)}" data-channel="${escHtml(c._channel)}" data-entry-key="${escHtml(c._entryKey)}" data-active="${String(c.runtimeActive)}" data-runtime-state="${escHtml(c.runtimeState || 'stopped')}" data-selected="${String(isSelected)}" tabindex="0">
          <div class="agent-card-top">
            ${logoHtml}
            <div>
              <div class="card-title">${escHtml(c.name)}</div>
              <div class="muted-tiny brand-subtitle">${channelLabel} · 版本 ${escHtml(c._displayVersion || c.cliVersion || '未获取')}</div>
            </div>
          </div>
          <div class="agent-card-pills">${rtPill}${c.loading?srcPill:''}</div>
          <div class="agent-kv-table">
            ${!isLive&&!c.defaultModel?'<span class="muted-label">暂无模型信息</span>':`
            <div class="agent-kv-row"><span class="agent-kv-k">${isLive ? '运行模型' : '默认模型'}</span><span class="agent-kv-v ${isLive ? 'live' : ''}">${escHtml(c.activeModel)}</span></div>
            <div class="agent-kv-row"><span class="agent-kv-k">上游</span><span class="agent-kv-v">${escHtml(c.provider)}</span></div>
            <div class="agent-kv-row"><span class="agent-kv-k">接口协议</span><span class="agent-kv-v">${escHtml(c.protocol)}</span></div>
            <div class="agent-kv-row"><span class="agent-kv-k">上下文窗口</span><span class="agent-kv-v num">${cardCtxDisplay}</span></div>
            <div class="agent-kv-row"><span class="agent-kv-k">推理 / 思考</span><span class="agent-kv-v">${escHtml(c.reasoningEffort)}${c.liveTps != null ? ` · ${Number(c.liveTps).toFixed(1)} tok/s` : ''}</span></div>`}
          </div>
          <div class="agent-card-foot">
            ${c.liveSessions > 0 ? `<button class="soft-btn primary" data-monitor-agent="${escHtml(c.agent)}" type="button">监控</button>` : ''}
            <button class="soft-btn" type="button" data-discovery-agent="${escHtml(c.agent)}">路径与详情</button>
            <button class="soft-btn" type="button" data-refresh-agent="${escHtml(c.agent)}" ${c.loading ? 'disabled' : ''}>${c.loading ? '刷新中…' : '重新读取'}</button>
          </div>
        </div>
      `;
    };

    const sections = [];
    if (visibleDesktop.length) {
      sections.push(`
        <div class="models-section" data-models-section="desktop">
          <div class="models-section-head">
            <h3 class="models-section-title">桌面端 Agent</h3>
            <span class="muted-label num">${visibleDesktop.length} 个已安装</span>
          </div>
          <div class="models-grid">${visibleDesktop.map(renderCard).join('')}</div>
        </div>
      `);
    }
    if (visibleCli.length) {
      sections.push(`
        <div class="models-section" data-models-section="cli">
          <div class="models-section-head">
            <h3 class="models-section-title">CLI</h3>
            <span class="muted-label num">${visibleCli.length} 个已安装</span>
          </div>
          <div class="models-grid">${visibleCli.map(renderCard).join('')}</div>
        </div>
      `);
    }
    const html = sections.join('');

    if (html === grid._last) return;
    const focusKey = grid.contains(document.activeElement) ? {...document.activeElement.dataset} : null;
    grid.innerHTML = html;
    grid._last = html;
    if (focusKey) Array.from(grid.querySelectorAll('button')).find(btn =>
      Object.keys(focusKey).some(k => btn.dataset[k] === focusKey[k]))?.focus({preventScroll:true});
  }

  function selectAgentCard(entryKey) {
    if (!entryKey || state.selectedAgent === entryKey) return;
    state.selectedAgent = entryKey;
    const grid = $('models-card-grid');
    if (!grid) return;
    for (const el of grid.querySelectorAll('.agent-card')) {
      el.dataset.selected = String(el.dataset.entryKey === entryKey || el.dataset.agent === entryKey);
    }
  }

  async function modelAction(event) {
    const card = event.target.closest('.agent-card');
    if (card?.dataset.entryKey || card?.dataset.agent) selectAgentCard(card.dataset.entryKey || card.dataset.agent);
    const btn = event.target.closest('button');
    if (!btn) return;
    const {monitorAgent,refreshAgent,openAgent,discoveryAgent} = btn.dataset;
    if (monitorAgent) return chooseSource(monitorAgent,true);
    if (discoveryAgent) return window.AgentDiscoveryUI?.openDetail(discoveryAgent);
    try {
      if (refreshAgent) {
        await fetchJson('/api/models/refresh', {method:'POST', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({agent:refreshAgent})});
      } else if (openAgent) {
        const data = await fetchJson('/api/action/open-config/' + encodeURIComponent(openAgent), {method:'POST'});
        if (!data.ok && data.error) showToast(data.error);
      }
    } catch (_) { showToast(refreshAgent ? '触发重新读取失败' : '打开配置目录失败'); }
  }

  window.__abToast = showToast;
  window.__abApplyModels = (models) => { if (models) { state.models = models; renderModels(); } };

  // -------------------- PAGE 5: PERSONALIZE --------------------
  function renderPersonalize() {
    if (!state.boot) return;
    const sMeta = state.boot.seasons.find((s) => s.key === state.season);
    const wMeta = state.boot.weathers.find((w) => w.key === state.weather);
    const isSnow = state.weather === 'snowy';
    const xmas = isSnowChristmas();
    const wTitle = xmas ? '瑞雪 · 圣诞冬霁' : (wMeta ? wMeta.title : state.weather);
    $('pers-active-title').textContent = `${sMeta ? sMeta.name : state.season} / ${wTitle}`;
    $('pers-xmas-pill')?.classList.toggle('hidden', !xmas);

    $('rain-intensity').classList.toggle('hidden', state.weather !== 'rainy' && !isSnow);
    $('rain-intensity').setAttribute('aria-label', isSnow ? '降雪强度与圣诞装扮' : '降水强度');
    const precipTitle = $('rain-intensity').querySelector('.cloud-layout-title');
    if (precipTitle) precipTitle.textContent = isSnow ? '降雪强度' : '降水强度';
    const precipNames = isSnow ? {light:'小雪',moderate:'中雪',heavy:'大雪'} : {light:'小雨',moderate:'中雨',heavy:'大雨'};
    for (const button of $('rain-intensity').querySelectorAll('[data-rain]')) {
      button.textContent = precipNames[button.dataset.rain] || button.textContent;
      button.setAttribute('aria-pressed', String(button.dataset.rain === state.rainIntensity));
    }
    $('snow-xmas-sep')?.classList.toggle('hidden', !isSnow);
    const xmasBtn = $('btn-snow-christmas');
    if (xmasBtn) {
      xmasBtn.classList.toggle('hidden', !isSnow);
      xmasBtn.setAttribute('aria-pressed', String(state.snowChristmas));
      xmasBtn.title = state.snowChristmas ? '已启用圣诞装扮，点击可取消' : '点击启用雪天圣诞装扮';
    }
    $('cloud-layout').classList.toggle('hidden', state.weather !== 'cloudy');
    for (const button of $('cloud-layout').querySelectorAll('[data-cloud]')) {
      button.setAttribute('aria-pressed', String(button.dataset.cloud === state.cloudVariant));
    }
    $('btn-pers-sample').classList.toggle('hidden', !pairedWeather() || state.reducedMotion);
    $('btn-pers-sample').classList.toggle('active', state.persSample);
    $('btn-pers-sample').setAttribute('aria-pressed',String(state.persSample));
    $('btn-pers-pause').classList.toggle('active', state.persPaused);
    $('btn-pers-warn').classList.toggle('active', state.persWarning);
    $('btn-pers-tokens').classList.toggle('active', state.persShowTokens);

    const modeNote = state.persWarning ? '告警预览' : state.persPaused ? '已暂停' :
      state.reducedMotion ? '静态预览' : pairedWeather() ? (state.persSample ? '固定读数' : '读数 3s 循环') : '3s 循环';
    $('pers-mode-note-1').textContent = modeNote;
    $('pers-mode-note-2').textContent = modeNote;

    const drawer = $('pers-token-drawer');
    drawer.classList.toggle('hidden', !state.persShowTokens);
    if (state.persShowTokens) {
      const th = currentTheme();
      const dialColors = dials.persSpeed.theme?.instrument?.style.speed;
      const swatches = [
        ['画布', th.bg], ['面板', th.surface], ['侧栏', th.sidebar],
        ['边框', th.border], ['强调', th.accent], ['主色', th.primaryStrong],
      ];
      if (dialColors) swatches.push(['仪表',dialColors.card.color],['底轨',dialColors.track.color],['进度',dialColors.progress.color]);
      if (state.weather==='rainy' && dialColors) {
        for (const [label,k] of [['雨丝','streak'],['水膜','film'],['滑珠','bead'],['高光','glint'],['水花','splash'],['滴落','drip']])
          swatches.push([label,dialColors[k].color]);
        swatches.push(['告警',dials.persCtx.theme.instrument.style.context.alert.color]);
      }
      if (state.weather==='snowy' && dialColors) {
        if (xmas) {
          swatches.push(['松绿', th.accent], ['冬青红', th.berry], ['星光金', th.gold], ['雪冠', dialColors.drift.color]);
        } else {
          for (const [label,k] of [['雪粒','flake'],['冰晶','crystal'],['积雪','drift'],['雪影','shade'],['星芒','sparkle'],['高光','glint']])
            swatches.push([label,dialColors[k].color]);
        }
        swatches.push(['告警',dials.persCtx.theme.instrument.style.context.alert.color]);
      }
      while (drawer.childElementCount > swatches.length) drawer.lastChild.remove();
      swatches.forEach(([label,hex],index)=>{
        if(!drawer.children[index]){
          const el=document.createElement('span');
          el.className='token-swatch-item';
          el.innerHTML='<span class="swatch-dot"></span>'+escHtml(label)+' <code class="num"></code>';
          drawer.append(el);
        }
        const el=drawer.children[index];
        el.firstChild.style.background=hex;el.lastChild.textContent=hex;
      });
    }

    // Geo bar
    $('pers-geo-badge').textContent = state.geoSyncing ? '定位同步中…' : state.autoWeather ? '自动跟随中' : '手动模式';
    $('pers-geo-badge').className = `soft-pill ${state.autoWeather || state.geoSyncing ? 'accent' : ''}`;
    $('btn-geo-sync').textContent = state.geoSyncing ? '同步中…' : '重新定位';
    $('btn-geo-toggle').classList.toggle('primary', state.autoWeather);
    $('btn-geo-toggle').disabled=!state.boot.allowGeoSync;
    $('btn-geo-sync').disabled=!state.boot.allowGeoSync||state.geoSyncing;
    $('pers-geo-summary').textContent=!state.boot.allowGeoSync?'离线预览':
      state.geoSyncing?'定位中…':!state.autoWeather?'':state.geoSnapshot?.ok?
      [state.geoSnapshot.location_name,state.geoSnapshot.weather_label,
       state.geoSnapshot.temperature_c!=null?state.geoSnapshot.temperature_c+' °C':''].filter(Boolean).join(' · '):'定位或天气暂不可用';
    $('btn-geo-sync').hidden=!state.autoWeather;
    $('btn-geo-toggle').textContent=state.autoWeather?'停止跟随':'开启定位与天气';
    $('btn-pers-warn').setAttribute('aria-pressed',state.persWarning);
    $('btn-pers-tokens').setAttribute('aria-expanded',state.persShowTokens);
    $('btn-pers-pause').disabled=state.reducedMotion;
    $('btn-pers-pause').textContent=state.reducedMotion?'静态预览':state.persPaused?'继续播放':'暂停';
    if(!$('pers-seasons-grid').childElementCount){
    $('pers-seasons-grid').innerHTML = state.boot.seasons.map((s) => `
      <button class="card theme-card" type="button" data-season="${escHtml(s.key)}" data-selected="${String(s.key === state.season)}">
        <div class="theme-card-head">
          <span class="card-title">${escHtml(s.name)}</span>
          <span class="chosen" aria-hidden="true">✓</span>
        </div>
        <div class="swatch-row">
          ${s.swatches.map((hex) => `<span class="swatch-chip" style="background:${escHtml(hex)}"></span>`).join('')}
        </div>
      </button>
    `).join('');

    $('pers-seasons-grid').querySelectorAll('[data-season]').forEach((card) => {
      card.addEventListener('click', () => applyManualTheme(card.dataset.season, state.weather));
    });

    // Weather cards
    $('pers-weathers-grid').innerHTML = state.boot.weathers.map((w) => `
      <button class="card theme-card" type="button" data-weather="${escHtml(w.key)}" data-selected="${String(w.key === state.weather)}">
        <div class="theme-card-head">
          <span class="card-title">${escHtml(w.title)}</span>
          <span class="chosen" aria-hidden="true">✓</span>
        </div>

      </button>
    `).join('');

    $('pers-weathers-grid').querySelectorAll('[data-weather]').forEach((card) => {
      card.addEventListener('click', () => applyManualTheme(state.season, card.dataset.weather));
    });

    // Fingerprint evidence coverage visualization preference
    const fpVizGrid = $('pers-fp-viz-grid');
    if (fpVizGrid) {
      const fpVizOptions = [
        {
          key: 'radar',
          title: '覆盖雷达图 · 按计划展示',
          preview: '<img class="fp-viz-thumb fp-viz-thumb-radar" src="/static/fp-radar-preview.png" alt="" aria-hidden="true" draggable="false" />',
        },
        {
          key: 'bars',
          title: '覆盖条形图 · 原始计数',
          preview: `<svg class="fp-viz-thumb" viewBox="0 0 48 48" fill="none" aria-hidden="true">
            <rect x="6" y="8" width="36" height="4.5" rx="2.25" fill="var(--border)"/>
            <rect x="6" y="8" width="29" height="4.5" rx="2.25" fill="var(--accent-text)"/>
            <rect x="6" y="15.5" width="36" height="4.5" rx="2.25" fill="var(--border)"/>
            <rect x="6" y="15.5" width="21" height="4.5" rx="2.25" fill="var(--accent)"/>
            <rect x="6" y="23" width="36" height="4.5" rx="2.25" fill="var(--border)"/>
            <rect x="6" y="23" width="33" height="4.5" rx="2.25" fill="var(--accent-text)"/>
            <rect x="6" y="30.5" width="36" height="4.5" rx="2.25" fill="var(--border)"/>
            <rect x="6" y="30.5" width="17" height="4.5" rx="2.25" fill="var(--accent)"/>
            <rect x="6" y="38" width="36" height="4.5" rx="2.25" fill="var(--border)"/>
            <rect x="6" y="38" width="26" height="4.5" rx="2.25" fill="var(--accent-text)" fill-opacity="0.82"/>
          </svg>`,
        },
      ];
      const curFpViz = getFpVizMode();
      fpVizGrid.innerHTML = fpVizOptions.map((opt) => `
        <button class="card theme-card fp-viz-card" type="button" data-fp-viz="${escHtml(opt.key)}" data-selected="${String(opt.key === curFpViz)}">
          <span class="fp-viz-preview">${opt.preview}</span>
          <span class="fp-viz-card-copy">
            <div class="theme-card-head">
              <span class="card-title">${escHtml(opt.title)}</span>
              <span class="chosen" aria-hidden="true">✓</span>
            </div>
          </span>
        </button>
      `).join('');
      fpVizGrid.querySelectorAll('[data-fp-viz]').forEach((card) => {
        card.addEventListener('click', () => setFpVizMode(card.dataset.fpViz));
      });
    }
    }
    const curFpVizMode = getFpVizMode();
    for(const card of document.querySelectorAll('.theme-card')){
      const chosen=card.dataset.season===state.season||card.dataset.weather===state.weather||card.dataset.fpViz===curFpVizMode;
      card.dataset.selected=String(chosen);
      card.setAttribute('aria-pressed',String(chosen));
      if(card.dataset.season){
        const xPal = xmas && window.BenchSnow?.CHRISTMAS_THEMES?.[card.dataset.season];
        const th=state.boot.themes[card.dataset.season][state.weather];
        card.querySelectorAll('.swatch-chip').forEach((chip,i)=>{
          chip.style.background=xPal ? xPal.swatches[i] : th[['surface','sidebar','primary','accent','accentText'][i]];
        });
      }
      if (card.dataset.weather === 'snowy') {
        const titleEl = card.querySelector('.card-title');
        if (titleEl) titleEl.textContent = state.snowChristmas ? '瑞雪 · 圣诞冬霁' : '瑞雪 · 霜蓝冬霁';
      }
    }
  }

  const FP_VIZ_STORAGE_KEY = 'ab_fp_viz_mode';
  function getFpVizMode() {
    try {
      return localStorage.getItem(FP_VIZ_STORAGE_KEY) === 'bars' ? 'bars' : 'radar';
    } catch (_) {
      return 'radar';
    }
  }
  function setFpVizMode(mode) {
    const next = mode === 'bars' ? 'bars' : 'radar';
    try { localStorage.setItem(FP_VIZ_STORAGE_KEY, next); } catch (_) {}
    document.querySelectorAll('#pers-fp-viz-grid [data-fp-viz]').forEach((card) => {
      const chosen = card.dataset.fpViz === next;
      card.dataset.selected = String(chosen);
      card.setAttribute('aria-pressed', String(chosen));
    });
    window.dispatchEvent(new CustomEvent('ab:fp-viz-mode', { detail: { mode: next } }));
  }

  let geoRevision=0,themeSave=Promise.resolve();
  async function applyManualTheme(season, weather) {
    geoRevision++;
    state.autoWeather = state.geoSyncing = false;
    transitionTheme(season, weather, { animate: true });
    window.dispatchEvent(new CustomEvent('ab:theme-changed'));
    try {
      const rev=themeRevision;
      const data=await (themeSave=themeSave.catch(()=>{}).then(()=>fetchJson('/api/theme', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ season, weather, autoSync: false }),
      })));
      if(rev!==themeRevision)return;
      state.geoSummary = data.geoSummary || state.geoSummary;
      renderPersonalize();
    } catch (_) {
      showToast('保存主题设置失败');
    }
  }

  function setRefreshingUi(flag) {
    if(flag&&!state.refreshing&&!keyboard&&!state.reducedMotion){
      document.querySelector('.chip-spin-icon').animate([{transform:'rotate(0deg)'},{transform:'rotate(360deg)'}],{duration:500,easing:'linear'});
    }
    state.refreshing = Boolean(flag);
    const btn = $('btn-topbar-refresh');
    btn.dataset.refreshing = String(state.refreshing);
    btn.querySelector('.action-chip-label').textContent = state.refreshing ? '刷新中…' : '立即刷新';
  }

  // -------------------- STARTUP VEIL & MAIN 60/120FPS LOOP --------------------
  function finishStartupVeil() {
    if (state.startupDone) return;
    state.startupDone = true;
    document.querySelector('.main-shell').inert=false;
    document.querySelector('.sidebar').inert=false;
    window.__benchReady = true;
    const veil = $('startup-veil');
    if (!veil) return;
    veil.dataset.state = 'exit';
    setTimeout(() => { veil.dataset.state = 'done'; }, 280);
  }

  function stepStartup(nowMs) {
    if (state.startupDone) return;
    const elapsed = Math.max(0, nowMs - state.startupStart);
    const minIntro = state.reducedMotion?0:800;
    if(!state.startupReady && elapsed>=8500) {
      // Fail closed: late geolocation must not change the first visible page.
      state.startupReady=true;
      state.startupStatus='定位超时 · 保留当前天气';
      applyManualTheme(state.season,state.weather);
      state.startupReadyAt=nowMs;
    }
    const progress=state.reducedMotion?1:Math.min(state.startupReady?1:.92,elapsed/800);
    if(state.startupReady && elapsed>=minIntro && nowMs-state.startupReadyAt>=(state.reducedMotion?0:100))
      finishStartupVeil();

    $('startup-status').textContent = state.startupStatus;
    $('startup-progress-fill').style.width = `${Math.round(progress * 100)}%`;
    const th = currentTheme() || {};
    const accent = th.sky;
    $('startup-dot').style.background = accent;
    window.BenchGauges.drawStartupRing($('startup-ring'), progress, th, accent);
  }

  let frameDirty = true;
  let monitorVisible = true,previewVisible=true;
  function needsAnimLoop() {
    if (suspended() || !state.boot) return false;
    if (!state.startupDone) return true;
    if (state.drawerOpen) return false;
    if (state.page === 'personalize') return previewVisible && (frameDirty || (!motionHeld() && !state.persPaused));
    if (state.page === 'monitor' && state.monitor?.view && monitorVisible) {
      if (frameDirty) return true;
      if (motionHeld()) return false;
      if (!pairedWeather() || state.weather==='rainy' || state.weather==='snowy') return true;
      return [dials.monSpeed,dials.monCtx].some(d=>d.available &&
        (state.weather==='clear-day' || d.target>0 || d.velocity!==0));
    }
    return false;
  }

  function ensureAnimLoop() {
    frameDirty = true;
    if (!animLoopRunning && needsAnimLoop()) {
      animLoopRunning = true;
      lastFrameMs = performance.now();
      requestAnimationFrame(animationLoop);
    }
  }

  let lastFrameMs = performance.now();
  function animationLoop(nowMs) {
    if (!needsAnimLoop()) {
      animLoopRunning = false;
      return;
    }
    requestAnimationFrame(animationLoop);
    // A fixed reading needs only 12 Hz for the original 20 s sunlight.
    // Cloud drift and moving pointers use the full refresh budget.
    const settled = state.page === 'monitor' &&
      dials.monSpeed.velocity === 0 && dials.monCtx.velocity === 0;
    const fps = ['cloudy','rainy','snowy'].includes(state.weather) ? (dials.monSpeed.theme?.instrument?.style.fps || 60) :
      settled ? (state.weather==='clear-day' ? 12 : 30) : 60;
    if (state.startupDone && !frameDirty && nowMs-lastFrameMs < 1000/fps-2) return;
    frameDirty = false;
    const dt = Math.min(0.1, Math.max(0, (nowMs - lastFrameMs) / 1000));
    lastFrameMs = nowMs;
    const nowSec = nowMs / 1000;

    if (!state.startupDone && state.boot) {
      stepStartup(nowMs);
    }

    // Update Personalize 3s preview loop
    if (state.page === 'personalize') {
      const sample = pairedWeather() && (state.persSample || state.reducedMotion) && !state.persWarning;
      let frac = state.persPausedFrac;
      if (state.persWarning) {
        frac = 0.88;
      } else if (sample) {
        frac = .406;
      } else if (pairedWeather() && windowPaused && !state.reducedMotion && !state.persPaused) {
        frac = dials.persSpeed.target;
      } else if (!state.persPaused && !state.reducedMotion) {
        state.previewMs=(state.previewMs+dt*1000)%3000;
        const u=state.previewMs/3000;
        frac = u <= 0.04 ? 0 : u >= 0.88 ? 1 : (u - 0.04) / 0.84;
      }
      dials.persSpeed.setData({
        statusText:'模拟输出',
        fraction: frac,
        valueText: (frac * 200).toFixed(1),active:true,
        unitText: 'token/s',
        available: true,
        warning: false,
      });
      const occupancy = sample ? .184 : frac;
      dials.persCtx.setData({
        statusText:occupancy>=.8?'高占用 · ≥80%':'模拟请求',
        fraction: occupancy,
        valueText: (occupancy * 100).toFixed(1)+'%',
        unitText: '上下文占用',
        available: true,
        warning: occupancy >= 0.8,
      });
      const still = motionHeld() || state.persPaused;
      dials.persSpeed.step(dt, still,true);
      dials.persCtx.step(dt, still,true);
      dials.persSpeed.draw(nowSec, still);
      dials.persCtx.draw(nowSec, still);
    }

    // Keep Monitor gauges animated only when live content is visible
    if (state.page === 'monitor' && state.monitor && state.monitor.view) {
      dials.monSpeed.step(dt, motionHeld());
      dials.monCtx.step(dt, motionHeld());
      dials.monSpeed.draw(nowSec, state.reducedMotion);
      dials.monCtx.draw(nowSec, state.reducedMotion);
    }
  }

  // -------------------- WEBSOCKET REAL-TIME PUSH --------------------
  function connectionNote(text, offline = false) {
    $('footer-status').textContent = text;
    $('footer-status').dataset.offline = String(offline);
  }

  function applySnapshot(msg) {
    // Never let a stale background scan change the user's scope or pinned session.
    if(!state.hasSnapshot)return;
    if(msg.seq!=null && msg.seq<(state.lastSeq||0))return;
    if(msg.seq!=null)state.lastSeq=msg.seq;
    installIcons(msg.models?.agentIcons || msg.agentIcons);
    if (msg.monitor && Object.hasOwn(msg.monitor,'view') && !msg.monitor.scanning && !msg.monitor.error && Array.isArray(msg.monitor.sources) && msg.monitor.source === state.monitor.source &&
        msg.monitor.selectedSessionId === state.monitor.selectedSessionId) {
      state.monitor = msg.monitor;
      $('topbar-clock').textContent = '更新于 '+(msg.monitor.refreshClock || '--:--:--');
      if (state.page === 'monitor' && !suspended()) renderMonitor();
    }
    if (Array.isArray(msg.agentMonitor?.rows) && !msg.agentMonitor.error && msg.agentMonitor.scope === state.agentMonitor.scope &&
        msg.agentMonitor.range === state.agentMonitor.range) {
      state.agentMonitor = msg.agentMonitor;
      if (state.page === 'agent' && !suspended()) renderAgentMonitor();
    }
    if (Array.isArray(msg.models?.cards) && !msg.models.error) {
      state.models = msg.models;
      if (state.page === 'models' && !suspended()) renderModels();
    }
    if (Array.isArray(msg.fingerprint?.rows)) {
      state.fingerprint = msg.fingerprint;
      if (state.page === 'fingerprint' && !suspended()) window.BenchFingerprint?.render(state.fingerprint);
    }
  }

  function connectWs() {
    if (suspended()){reconnectPending=true;return;}
    reconnectPending=false;
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    ws = new WebSocket(`${proto}//${location.host}/ws`);
    ws.onopen = async () => {
      const reconnected = wsHasOpened;
      wsHasOpened = true;
      if(suspended())ws.send('paused');
      wsBackoffMs = 1200;
      const socket = ws;
      if (reconnected) {
        connectionNote('正在同步…');
        try {
          const boot = await fetchJson('/api/bootstrap');
          if (socket !== ws || socket.readyState !== WebSocket.OPEN) return;
          applySnapshot(boot);
          setRefreshingUi(boot.refreshing);
          window.BenchFingerprint?.onReconnect?.();
        } catch (_) {
          socket.close();
          return;
        }
      }
      connectionNote(state.boot.useLiveHost ? '本机观测 · 已连接' :
        (state.boot.installed ? '离线就绪 · 未加载演示数据' : '演示数据 · 本地连接正常'));
    };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (['refresh_state','snapshot','models','fingerprint'].includes(msg.type)) {
          if (msg.type === 'refresh_state') {
            if(msg.gen<(state.refreshGen||0))return;
            state.refreshGen=msg.gen;
            setRefreshingUi(msg.refreshing);
          }
          applySnapshot(msg);
          if (msg.toast) showToast(msg.toast);
        } else if (msg.type === 'fingerprint_progress' && msg.progress) {
          window.BenchFingerprint?.updateProgress(msg.progress);
        } else if (msg.type === 'geo_weather') {
          if(!state.autoWeather||!msg.autoWeather)return;
          state.geoSyncing = Boolean(msg.syncing);
          state.geoSnapshot = msg.snapshot;
          state.geoSummary = msg.summary || '';
          state.autoWeather = Boolean(msg.autoWeather);
          // Apply theme silently during startup veil, or with Qoder 160ms ViewTransition after startup!
          transitionTheme(msg.season || state.season, msg.weather || state.weather, { animate: state.startupDone });
          if (!state.startupReady) {
            state.startupReady = true;
            state.startupReadyAt = performance.now();
            const snap = msg.snapshot || {};
            const sMeta = state.boot.seasons.find((s) => s.key === state.season);
            const loc = snap.location_name || '本机位置';
            const tempTxt = snap.temperature_c != null ? ` ${Number(snap.temperature_c).toFixed(1)}°C` : '';
            state.startupStatus = snap.ok && snap.weather_label
              ? `${loc} · ${sMeta ? sMeta.short : ''}季 · ${snap.weather_label}${tempTxt}`
              : `${loc} · ${sMeta ? sMeta.short : ''}季`;
          }
        }
      } catch (_) {}
    };
    ws.onerror = () => {
      try { ws.close(); } catch (_) {}
    };
    ws.onclose = () => {
      connectionNote('连接中断 · 正在重连，当前为上次快照',true);
      setRefreshingUi(false);
      const delay = wsBackoffMs;
      wsBackoffMs = Math.min(6000, Math.round(wsBackoffMs * 1.5));
      setTimeout(connectWs, delay);
    };
  }

  // -------------------- CAPTURE HOOK FOR NATIVE WEBVIEW2 HOST --------------------
  window.__benchPrepareCapture = async (target) => {
    finishStartupVeil();
    closeTaskDrawer();
    if (state.boot.isCapture && ['warning','missing','zero','normal','degraded'].includes(target)) {
      state.monitor = await fetchJson('/api/demo/state',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({state:target})});
      selectPage('monitor',{immediate:true});
    } else if (state.boot.isCapture && /^cloud-[abc]$/.test(target)) {
      state.cloudVariant=target.slice(-1);
      transitionTheme('spring','cloudy',{animate:false});
      selectPage('monitor',{immediate:true});
    } else if(state.boot.isCapture && target.startsWith('weather-')){
      transitionTheme('spring',target.slice(8),{animate:false});
      selectPage('monitor',{immediate:true});
    } else if (target === 'monitor') {
      selectPage('monitor', { immediate: true });
    } else if (target === 'monitor-empty') {
      const res = await fetch('/api/monitor?source=claude');
      state.monitor = await res.json();
      renderMonitor();
      selectPage('monitor', { immediate: true });
    } else if (target === 'monitor-expanded') {
      state.expandSources = true;
      state.toolMode = 'name';
      selectPage('monitor',{immediate:true});
    } else if (target === 'agent') {
      selectPage('agent', { immediate: true });
    } else if (target === 'agent-compact') {
      selectPage('agent',{immediate:true});
      if (!$('agent-overview').classList.contains('hidden')) $('overview-toggle').click();
    } else if (target === 'agent-desktop') {
      const range = (state.agentMonitor && state.agentMonitor.range) || '24h';
      const res = await fetch(`/api/agent-monitor?scope=${encodeURIComponent('desktop:all')}&range=${encodeURIComponent(range)}`);
      state.agentMonitor = await res.json();
      state.agentStatusFilter = 'all';
      renderAgentMonitor();
      selectPage('agent', { immediate: true });
    } else if (target === 'agent-drawer') {
      selectPage('agent', { immediate: true });
      const firstRow = state.agentMonitor && state.agentMonitor.rows && state.agentMonitor.rows[0];
      if (firstRow) openTaskDrawer(firstRow.key);
    } else if (target === 'models') {
      selectPage('models', { immediate: true });
    } else if (target.startsWith('fingerprint')) {
      selectPage('fingerprint', { immediate: true });
      await window.BenchFingerprint?.capture(target);
    } else if (state.boot.isCapture && target === 'personalize-sample') {
      selectPage('personalize',{immediate:true});
      if (!state.persSample) $('btn-pers-sample').click();
    } else if (target === 'personalize-pause') {
      selectPage('personalize',{immediate:true});
      if (!state.persPaused) $('btn-pers-pause').click();
    } else if (target === 'personalize') {
      selectPage('personalize', { immediate: true });
    } else if (target === 'personalize-sunny') {
      transitionTheme('spring', 'clear-day', { animate: false });
      selectPage('personalize', { immediate: true });
    }
  };

  // -------------------- EVENTS & BOOTSTRAP --------------------
  function bindWindowChrome() {
    const winMin = $('btn-win-min');
    const winMax = $('btn-win-max');
    const winClose = $('btn-win-close');
    [winMin, winMax, winClose].forEach((btn) => {
      if (!btn) return;
      // Keep native pointer focus; only keyboard modality paints the ring.
      btn.addEventListener('pointerdown', () => cancelPressWave());
    });
    if (winMin) winMin.addEventListener('click', () => { postHost({ type: 'window-action', action: 'minimize' }); });
    if (winMax) winMax.addEventListener('click', () => { postHost({ type: 'window-action', action: 'toggle-maximize' }); });
    if (winClose) winClose.addEventListener('click', () => { postHost({ type: 'window-action', action: 'close' }); });

    const themeChip = $('topbar-theme-chip');
    if (themeChip) themeChip.addEventListener('click', () => selectPage('personalize'));

    document.querySelectorAll('.win-edge[data-resize]').forEach((edge) => {
      edge.addEventListener('mousedown', (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        postHost({ type: 'window-action', action: `resize-${edge.dataset.resize}` });
      });
    });

    document.addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      const dragZone = e.target.closest('[data-window-drag="true"]');
      if (!dragZone) return;
      if (e.target.closest('button, a, input, select, textarea, [data-no-drag="true"], .win-edge')) return;
      e.preventDefault();
      if (e.detail >= 2) {
        postHost({ type: 'window-action', action: 'toggle-maximize' });
      } else {
        postHost({ type: 'window-action', action: 'drag' });
      }
    });

    document.addEventListener('contextmenu', (e) => {
      const dragZone = e.target.closest('[data-window-drag="true"]');
      if (!dragZone) return;
      if (e.target.closest('button, a, input, select, textarea, [data-no-drag="true"]')) return;
      e.preventDefault();
      postHost({ type: 'window-action', action: 'system-menu' });
    });

    try {
      if (window.chrome && window.chrome.webview) {
        window.chrome.webview.addEventListener('message', (ev) => {
          const msg = ev && ev.data;
          if (!msg || msg.type !== 'window-state') return;
          if(minimized!==Boolean(msg.minimized)){
            minimized=Boolean(msg.minimized);visibilityChanged();
          }
          const isMax = Boolean(msg.maximized);
          document.documentElement.classList.toggle('window-maximized', isMax);
          if (winMax) {
            const label = isMax ? '向下还原' : '最大化';
            winMax.title = label;
            winMax.setAttribute('aria-label', label);
          }
        });
      }
    } catch (_) {}
  }

  function resetTaskSearch() {
    clearTimeout(searchTimer);
    state.taskPage = 0;
    state.agentSearch = $('agent-search-input').value = '';
    $('agent-search-clear').classList.add('hidden');
  }

  async function previewDesign(event) {
    const file = event.target.files[0];
    event.target.value = '';
    if (!file) return;
    try {
      const values = await fetchJson('/api/focus/design', {method:'POST',headers:{'x-bench-design':'1'},body:file});
      const root = document.documentElement.style;
      if (values.instruments) {
        instrumentPreview={...instrumentPreview,...values.instruments};
        applyThemeVars(currentTheme());
        renderSparklines();
        renderPersonalize();
        ensureAnimLoop();
        const names=Object.keys(values.instruments).map(k=>k==='snowy'?'雪天':k==='rainy'?'雨天':k==='cloudy'?'多云':'晴天').join('、');
        showToast('已载入'+names+'仪表样式 · 仅当前窗口');
        return;
      }
      const prefix = values.controls ? '--ui-' : '--focus-';
      const styles = values.controls || values;
      for (const key of Array.from(root)) if (key.startsWith(prefix)) root.removeProperty(key);
      for (const [key,value] of Object.entries(styles)) root.setProperty(prefix+key,value);
      if (!values.controls) {
        design=values; instrumentPreview={}; applyThemeVars(currentTheme());renderSparklines();ensureAnimLoop();
      }
      showToast('已预览 '+Object.keys(styles).length+' 项设计更改 · 仅当前窗口');
    } catch (_) { showToast('请使用本版监控台的标准 Penpot 导出文件'); }
  }

  function visibilityChanged(){
    const pause=suspended();
    if (pause) cancelPressWave();
    if(ws?.readyState===WebSocket.OPEN)ws.send(pause?'paused':'visible');
    if(pause||!state.boot)return;
    lastFrameMs=performance.now();
    if(reconnectPending) connectWs();
    paintIfChanged(state.page);
    ensureAnimLoop();
  }

  // Unified Soft Tactile press & multi-ripple engine (Scheme A).
  // Does not alter any slide/toggle/page/theme switching animations.
  const PRESS_SELECTOR = [
    'button:enabled:not(.win-ctrl-btn,[aria-disabled="true"])',
    'a.sidebar-btn',
    '.session-picker:not([data-disabled="true"])',
    '.agent-card',
    '.theme-card',
    '.fp-group-model-row',
    '.fp-spec-check-row:not(:has(input:disabled))',
    '.uninstall-check-row:not(:has(input:disabled))',
    '.disc-toggle-row:not(:has(input:disabled))',
    '.disc-toggle-inline:not(:has(input:disabled))',
    '.task-table tbody tr',
    '.task-table th',
    '.fp-matrix-wrap tbody tr',
    '.drawer-body summary'
  ].join(', ');
  const NO_RIPPLE_SELECTOR = '.drawer-close-btn, .fp-modal-close, .search-clear, tr, th, summary';

  const activeRipples = new WeakMap();
  let pressedTargets = new Set();

  function clearRippleNodes(el) {
    const list = activeRipples.get(el);
    if (list) {
      list.forEach(({ wave, anim }) => {
        try { anim?.cancel(); } catch (_) {}
        wave.remove();
      });
      activeRipples.delete(el);
    }
    el.querySelector(':scope > .press-ripple-layer')?.remove();
  }

  function releaseRipples(el) {
    const list = activeRipples.get(el);
    if (!list || !list.length) return;
    activeRipples.set(el, []);
    list.forEach(({ wave }) => {
      const startOpacity = parseFloat(getComputedStyle(wave).opacity);
      const fade = wave.animate([
        { opacity: Number.isFinite(startOpacity) ? startOpacity : 1 },
        { opacity: 0 }
      ], { duration: 240, easing: 'ease-out', fill: 'forwards' });
      const cleanup = () => {
        wave.remove();
        const layer = el.querySelector(':scope > .press-ripple-layer');
        if (layer && !layer.childElementCount) layer.remove();
      };
      fade.onfinish = fade.oncancel = cleanup;
    });
  }

  function cancelPressWave() {
    pressedTargets.forEach((el) => {
      el.classList.remove('is-pressing');
      clearRippleNodes(el);
    });
    pressedTargets.clear();
  }

  function releasePress() {
    if (!pressedTargets.size) return;
    pressedTargets.forEach((el) => {
      el.classList.remove('is-pressing');
      releaseRipples(el);
    });
    pressedTargets.clear();
  }

  function spawnRipple(target, e) {
    if (target.matches(NO_RIPPLE_SELECTOR)) return;
    let layer = target.querySelector(':scope > .press-ripple-layer');
    if (!layer) {
      layer = document.createElement('span');
      layer.className = 'press-ripple-layer';
      layer.setAttribute('aria-hidden', 'true');
      target.insertBefore(layer, target.firstChild);
    }
    const box = target.getBoundingClientRect();
    const x = e.clientX - box.left;
    const y = e.clientY - box.top;
    const reach = Math.hypot(Math.max(x, box.width - x), Math.max(y, box.height - y));
    const size = Math.max(reach * 2, 24);
    const isLight = target.matches('button.soft-btn.primary, #health-alert');
    const isDanger = target.matches('.uninstall-check-row');
    const isCard = target.matches('.agent-card, .theme-card, .fp-group-model-row');

    const wave = document.createElement('span');
    wave.className = 'press-ripple';
    wave.style.left = `${x}px`;
    wave.style.top = `${y}px`;
    wave.style.width = `${size}px`;
    wave.style.height = `${size}px`;

    if (isLight) {
      wave.style.background = 'radial-gradient(circle, rgba(255,255,255,0.24) 0%, rgba(255,255,255,0.09) 70%, transparent 100%)';
    } else if (isDanger) {
      wave.style.background = 'radial-gradient(circle, color-mix(in srgb, var(--error) 14%, transparent) 0%, color-mix(in srgb, var(--error) 5%, transparent) 72%, transparent 100%)';
    } else if (isCard) {
      wave.style.background = 'radial-gradient(circle, color-mix(in srgb, var(--accent-text) 9%, transparent) 0%, color-mix(in srgb, var(--accent-text) 3%, transparent) 72%, transparent 100%)';
    } else {
      wave.style.background = 'radial-gradient(circle, color-mix(in srgb, var(--accent-text) 14%, transparent) 0%, color-mix(in srgb, var(--accent-text) 5%, transparent) 72%, transparent 100%)';
    }

    layer.appendChild(wave);
    const anim = wave.animate([
      { transform: 'translate(-50%, -50%) scale(0.08)', opacity: 0.9 },
      { transform: 'translate(-50%, -50%) scale(1)', opacity: 1 }
    ], { duration: 340, easing: 'cubic-bezier(0.2, 0.75, 0.3, 1)', fill: 'forwards' });

    const list = activeRipples.get(target) || [];
    list.push({ wave, anim });
    activeRipples.set(target, list);
  }

  function paintPress(e) {
    if (e.button !== 0 || !e.isPrimary || state.reducedMotion || suspended()) return;
    const target = e.target.closest?.(PRESS_SELECTOR);
    if (!target) return;
    target.classList.add('is-pressing');
    pressedTargets.add(target);
    spawnRipple(target, e);
  }

  function bindEvents() {
    const inputMode=key=>{
      if(key===keyboard)return;
      keyboard=key;
      document.documentElement.classList.toggle('keyboard',key);
      if(key)activeTransition?.skipTransition();
    };
    window.addEventListener('pointerdown',e=>{ inputMode(false); paintPress(e); },true);
    window.addEventListener('pointerup',releasePress,true);
    window.addEventListener('pointercancel',cancelPressWave,true);
    window.addEventListener('blur',()=>{
      cancelPressWave();
      inputMode(false);
      if (document.activeElement?.closest?.('.window-controls')) document.activeElement.blur();
      windowPaused=true;
      if (pairedWeather()) ensureAnimLoop();
    });
    window.addEventListener('focus',()=>{
      windowPaused=false;
      if (state.boot?.useLiveHost) {
        const revision=brands.revision;
        fetchJson('/api/agent-icons').then(entries=>{
          if (revision!==brands.revision) return;
          installIcons(entries);
          if (revision!==brands.revision) {
            paintIfChanged(state.page,true);
            renderSparklines();
          }
        }).catch(()=>{}); // A failed rescan must not erase the previous good snapshot.
      }
      if (pairedWeather()) {lastFrameMs=performance.now();ensureAnimLoop();}
    });
    const KEYBOARD_NAV_KEYS = new Set([
      'Tab', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Home', 'End', 'PageUp', 'PageDown',
    ]);
    window.addEventListener('keydown',e=>{
      cancelPressWave();
      const inEditable = Boolean(e.target?.closest?.('input, textarea, select, [contenteditable="true"]'));
      if (e.altKey && !e.ctrlKey && !e.metaKey && e.key === 'ArrowLeft' && !inEditable && state.page === 'fingerprint') {
        const anchor = window.BenchFingerprintState?.loadReturnAnchor?.();
        const modalOpen = Boolean($('sa-dialog')?.open || ($('fp-provider-modal') && !$('fp-provider-modal').hidden));
        if (anchor && !modalOpen) {
          e.preventDefault();
          returnToMonitor(anchor);
          return;
        }
      }
      const isNavKey = !e.ctrlKey && !e.altKey && !e.metaKey && KEYBOARD_NAV_KEYS.has(e.key)
        && (!inEditable || e.key === 'Tab');
      if (isNavKey) inputMode(true);
      if(!e.key.startsWith('Arrow')||!e.target.matches('.nav-item,.rail-tab,.theme-card,.disc-tab,.disc-chan-btn'))return;
      const group=[...e.target.parentElement.querySelectorAll('button:enabled')];
      const delta=['ArrowRight','ArrowDown'].includes(e.key)?1:-1;
      const next=group[(group.indexOf(e.target)+group.length+delta)%group.length];
      e.preventDefault();next.focus({preventScroll:true});next.click();
    },true);
    const openMonitorDetail = () => {
      if (state.monitor?.view?.agent_id) $('session-detail').click();
      else $('health-info').focus();
    };
    $('health-alert').onclick = openMonitorDetail;
    if ($('source-error-pill')) $('source-error-pill').onclick = openMonitorDetail;
    $('health-info').tabIndex=-1;
    $('overview-toggle').onclick = () => {
      const hidden = $('agent-overview').classList.toggle('hidden');
      $('overview-toggle').textContent = hidden ? '展开概览' : '收起概览';
      $('overview-toggle').setAttribute('aria-expanded',String(!hidden));
      if (!hidden) renderSparklines();
    };
    $('startup-retry').onclick = () => location.reload();
    $('btn-installer').title = '检查更新';
    $('btn-installer').setAttribute('aria-label', '检查更新');
    $('btn-desktop-shortcut').title = '在当前用户桌面创建快捷方式';
    $('btn-desktop-shortcut').setAttribute('aria-label','创建桌面快捷方式');
    $('btn-open-data').title = '打开数据目录';
    $('btn-open-data').setAttribute('aria-label','打开数据目录');
    $('scope-select').onchange = event => changeScope({scope:event.target.value});
    $('session-select').onchange = event => {
      const nextId = event.target.value;
      const mon = state.monitor;
      const sessions = mon?.sessions || [];
      const curId = mon?.view?.agent_id || mon?.view?.session_id || '';
      const curIdx = sessions.findIndex((s) => s.id === curId || s.session_id === curId);
      const nextIdx = sessions.findIndex((s) => s.id === nextId || s.session_id === nextId);
      const dir = (curIdx >= 0 && nextIdx >= 0 && nextIdx !== curIdx) ? (nextIdx > curIdx ? 1 : -1) : 1;
      selectSession(nextId, dir);
    };
    $('session-detail').onclick = () => openTaskDrawer('session:'+state.monitor.view.agent_id);
    $('source-toggle').onclick = () => {
      state.expandSources = !state.expandSources;
      renderMonitor();
    };
    $('models-card-grid').onclick = modelAction;
    $('model-search').oninput = event => {
      state.modelSearch = event.target.value;
      renderModels();
    };
    $('model-reset').onclick = () => {
      state.modelSearch = $('model-search').value = '';
      state.modelsFilter = 'all';
      renderModels();
      $('model-search').focus();
    };
    for (const direction of [-1,1]) {
      $(direction < 0 ? 'page-prev' : 'page-next').onclick = () => {
        state.taskPage += direction;
        renderAgentTable();
        const page = $('page-agent');
        page.scrollTop += page.querySelector('.task-board-card').getBoundingClientRect().top - page.getBoundingClientRect().top;
        $('agent-task-tbody').rows[0]?.focus({preventScroll:true});
      };
    }
    const taskWrap = $('agent-task-pill')?.parentElement;
    if (taskWrap && typeof ResizeObserver !== 'undefined') {
      new ResizeObserver(() => updateTaskTablePill(true)).observe(taskWrap);
    }
    $('agent-task-tbody').onclick = event => {
      const row = event.target.closest('tr');
      if (row) openTaskDrawer(row.dataset.key);
    };
    document.addEventListener('visibilitychange',visibilityChanged);
    new IntersectionObserver(([entry]) => {
      monitorVisible = entry.isIntersecting;
      ensureAnimLoop();
    }).observe(document.querySelector('.dual-gauge-grid'));
    new IntersectionObserver(([entry])=>{
      previewVisible=entry.isIntersecting;ensureAnimLoop();
    }).observe(document.querySelector('.hero-stage-right'));
    $('focus-file').onchange = previewDesign;
    $('rain-intensity').addEventListener('click', async e => {
      if (e.target.closest('#btn-snow-christmas')) {
        state.snowChristmas = !state.snowChristmas;
        const applyToggle = () => {
          applyThemeVars(currentTheme());
          renderPersonalize();
          renderSparklines();
          ensureAnimLoop();
          window.dispatchEvent(new CustomEvent('ab:theme-changed'));
        };
        if (!keyboard && !state.reducedMotion && document.startViewTransition && state.startupDone) {
          const root = document.documentElement;
          root.dataset.qoderThemeTransition = 'fade';
          const vt = document.startViewTransition(applyToggle);
          vt.ready.catch(() => {});
          vt.finished.finally(() => { delete root.dataset.qoderThemeTransition; });
        } else {
          applyToggle();
        }
        try {
          const snowChristmas = state.snowChristmas;
          await (themeSave=themeSave.catch(()=>{}).then(()=>fetchJson('/api/theme', {
            method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({snowChristmas})
          })));
        } catch (_) { showToast('圣诞装扮仅在当前窗口生效'); }
        return;
      }
      const rainIntensity=e.target.closest('[data-rain]')?.dataset.rain;
      if (!rainIntensity || rainIntensity === state.rainIntensity) return;
      state.rainIntensity=rainIntensity;
      applyThemeVars(currentTheme());
      renderPersonalize();
      ensureAnimLoop();
      try {
        await (themeSave=themeSave.catch(()=>{}).then(()=>fetchJson('/api/theme', {
          method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({rainIntensity})
        })));
      } catch (_) { showToast('降水强度仅在当前窗口生效'); }
    });
    $('cloud-layout').addEventListener('click', async e => {
      const variant=e.target.closest('[data-cloud]')?.dataset.cloud;
      if (!variant || variant === state.cloudVariant) return;
      state.cloudVariant=variant;
      applyThemeVars(currentTheme());
      renderPersonalize();
      ensureAnimLoop();
      try {
        await (themeSave=themeSave.catch(()=>{}).then(()=>fetchJson('/api/theme', {
          method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({cloudVariant:variant})
        })));
      } catch (_) { showToast('云朵排列仅在当前窗口生效'); }
    });
    bindWindowChrome();
    const motionMq = window.matchMedia('(prefers-reduced-motion: reduce)');
    if (typeof motionMq.addEventListener === 'function') {
      motionMq.addEventListener('change', (ev) => {
        state.reducedMotion = ev.matches;
        if (ev.matches) cancelPressWave();
        renderPersonalize(); ensureAnimLoop();
      });
    }
    document.querySelectorAll('#sidebar-nav .nav-item').forEach((btn) => {
      btn.title = PAGE_TITLES[btn.dataset.page];
      btn.setAttribute('aria-label',btn.title);
      btn.addEventListener('click', () => selectPage(btn.dataset.page));
    });
    $('btn-topbar-refresh').onclick=async()=>{
      if(state.refreshing)return;
      taskDetailCache.clear();
      setRefreshingUi(true);
      try{
        if(!ws||ws.readyState!==WebSocket.OPEN)throw Error();
        if(state.page==='models')$('btn-models-refresh').click();
        await fetchJson('/api/refresh',{method:'POST'});
      }catch(_){setRefreshingUi(false);showToast('刷新失败');}
    };
    $('btn-installer')?.addEventListener('click', () => { checkForUpdates({ manual: true }); });
    $('btn-update-download')?.addEventListener('click', () => { downloadLatestUpdate(); });
    $('btn-desktop-shortcut')?.addEventListener('click', async () => {
      try {
        const data = await fetchJson('/api/installer/shortcut', { method: 'POST' });
        if (data.ok) showToast('已创建桌面快捷方式');
        else showToast(data.error || '创建桌面快捷方式失败');
      } catch (_) {
        showToast('创建桌面快捷方式失败');
      }
    });
    $('btn-open-data').addEventListener('click', async () => {
      try {
        const data = await fetchJson('/api/action/open-data', { method: 'POST' });
        if (!data.ok && data.error) showToast(data.error);
      } catch (_) {
        showToast('打开数据目录失败');
      }
    });

    // Uninstall modal & flow
    const uninstallModal = $('uninstall-modal');
    const uninstallCloseBtn = $('uninstall-modal-close');
    const uninstallCancelBtn = $('uninstall-cancel-btn');
    const uninstallConfirmBtn = $('uninstall-confirm-btn');
    const uninstallRemoveDataCb = $('uninstall-remove-data');
    const uninstallBlockedEl = $('uninstall-blocked');
    const uninstallInstallDirEl = $('uninstall-install-dir');
    const uninstallShortcutEl = $('uninstall-shortcut-path');
    const uninstallDataDirEl = $('uninstall-data-dir');
    const uninstallNoteEl = $('uninstall-note');
    let uninstallBusy = false;

    function closeUninstallModal() {
      if (!uninstallModal || uninstallBusy) return;
      uninstallModal.hidden = true;
    }

    function syncUninstallNote() {
      if (!uninstallNoteEl || !uninstallRemoveDataCb) return;
      uninstallNoteEl.textContent = uninstallRemoveDataCb.checked
        ? '已勾选同时删除本地数据目录，卸载后历史评测与本地配置将无法恢复。'
        : '默认仅卸载应用本体，保留历史评测与本地配置数据。';
    }

    async function openUninstallModal() {
      if (!uninstallModal) return;
      uninstallBusy = false;
      if (uninstallRemoveDataCb) {
        uninstallRemoveDataCb.checked = false;
        uninstallRemoveDataCb.disabled = true;
      }
      syncUninstallNote();
      if (uninstallBlockedEl) {
        uninstallBlockedEl.textContent = '';
        uninstallBlockedEl.classList.add('hidden');
      }
      if (uninstallInstallDirEl) uninstallInstallDirEl.textContent = '正在检查…';
      if (uninstallShortcutEl) uninstallShortcutEl.textContent = '正在检查…';
      if (uninstallDataDirEl) uninstallDataDirEl.textContent = '正在检查…';
      if (uninstallConfirmBtn) {
        uninstallConfirmBtn.disabled = true;
        uninstallConfirmBtn.textContent = '确认卸载';
      }
      uninstallModal.hidden = false;
      try {
        const info = await fetchJson('/api/installer/uninstall-info');
        if (uninstallInstallDirEl) uninstallInstallDirEl.textContent = info.installDir || '—';
        if (uninstallShortcutEl) {
          uninstallShortcutEl.textContent = info.shortcutExists
            ? (info.shortcutPath || '桌面快捷方式')
            : `${info.shortcutPath || '桌面快捷方式'}（当前不存在）`;
        }
        if (uninstallDataDirEl) uninstallDataDirEl.textContent = info.dataDir || '—';
        if (info.canUninstall) {
          if (uninstallBlockedEl) uninstallBlockedEl.classList.add('hidden');
          if (uninstallRemoveDataCb) uninstallRemoveDataCb.disabled = !info.dataDir;
          if (uninstallConfirmBtn) uninstallConfirmBtn.disabled = false;
        } else {
          if (uninstallBlockedEl) {
            uninstallBlockedEl.textContent = info.reason || '当前运行环境不支持应用内卸载。';
            uninstallBlockedEl.classList.remove('hidden');
          }
          if (uninstallRemoveDataCb) uninstallRemoveDataCb.disabled = true;
          if (uninstallConfirmBtn) uninstallConfirmBtn.disabled = true;
        }
      } catch (_) {
        if (uninstallBlockedEl) {
          uninstallBlockedEl.textContent = '无法读取卸载信息，请稍后重试。';
          uninstallBlockedEl.classList.remove('hidden');
        }
        if (uninstallConfirmBtn) uninstallConfirmBtn.disabled = true;
      }
    }

    $('btn-uninstall-app')?.addEventListener('click', openUninstallModal);
    uninstallCloseBtn?.addEventListener('click', closeUninstallModal);
    uninstallCancelBtn?.addEventListener('click', closeUninstallModal);
    uninstallRemoveDataCb?.addEventListener('change', syncUninstallNote);
    uninstallModal?.addEventListener('click', (e) => {
      if (e.target === uninstallModal) closeUninstallModal();
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && uninstallModal && !uninstallModal.hidden) closeUninstallModal();
    });
    uninstallConfirmBtn?.addEventListener('click', async () => {
      if (uninstallBusy || uninstallConfirmBtn.disabled) return;
      uninstallBusy = true;
      uninstallConfirmBtn.disabled = true;
      uninstallConfirmBtn.textContent = '正在卸载…';
      if (uninstallCancelBtn) uninstallCancelBtn.disabled = true;
      if (uninstallCloseBtn) uninstallCloseBtn.disabled = true;
      try {
        const res = await fetch('/api/installer/uninstall', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ removeData: !!(uninstallRemoveDataCb && uninstallRemoveDataCb.checked) }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) {
          throw new Error(data.error || '卸载启动失败');
        }
        showToast('正在卸载并退出…');
        setTimeout(() => {
          postHost({ type: 'window-action', action: 'close' });
          try { window.close(); } catch (_) {}
        }, 120);
      } catch (err) {
        uninstallBusy = false;
        uninstallConfirmBtn.disabled = false;
        uninstallConfirmBtn.textContent = '确认卸载';
        if (uninstallCancelBtn) uninstallCancelBtn.disabled = false;
        if (uninstallCloseBtn) uninstallCloseBtn.disabled = false;
        showToast(err?.message || '卸载启动失败');
      }
    });
    $('btn-models-refresh').addEventListener('click', () => {
      fetchJson('/api/models/refresh', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
        .catch(() => showToast('检查 Agent 失败'));
    });
    $('btn-models-catalog').addEventListener('click', async () => {
      try {
        await Promise.all([
          fetchJson('/api/refresh', { method: 'POST' }),
          fetchJson('/api/models/refresh', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }),
        ]);
        showToast('已请求同步会话与模型');
      } catch (_) {
        showToast('同步模型目录失败');
      }
    });

    $('btn-drawer-close').addEventListener('click', closeTaskDrawer);
    $('drawer-overlay').addEventListener('click', closeTaskDrawer);

    $('agent-search-input').addEventListener('input', (e) => {
      const val = e.target.value;
      $('agent-search-clear').classList.toggle('hidden', !val);
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.taskPage = 0;
        state.agentSearch = val;
        renderAgentTable();
      }, 160);
    });
    $('agent-search-clear').addEventListener('click', () => {
      resetTaskSearch();
      renderAgentTable();
      $('agent-search-input').focus();
    });
    $('btn-reset-filters').addEventListener('click', () => {
      state.agentStatusFilter = 'all';
      resetTaskSearch();
      renderAgentMonitor();
    });
    document.querySelectorAll('.task-table th[data-sort]').forEach((th) => {
      th.tabIndex = 0;
      th.addEventListener('click', () => {
        state.taskPage = 0;
        const k = th.dataset.sort;
        if (state.agentSortKey === k) state.agentSortDesc = !state.agentSortDesc;
        else { state.agentSortKey = k; state.agentSortDesc = true; }
        renderAgentTable();
      });
    });

    $('btn-prev-session').addEventListener('click', () => cycleSession(-1));
    $('btn-next-session').addEventListener('click', () => cycleSession(1));
    for (const scroller of [document.querySelector('.source-bar-card')]) {
      if (!scroller) continue;
      scroller.addEventListener('wheel', (e) => {
        if (Math.abs(e.deltaY) > Math.abs(e.deltaX) && scroller.scrollWidth > scroller.clientWidth) {
          scroller.scrollLeft += e.deltaY;
          e.preventDefault();
        }
      }, { passive: false });
    }
    $('btn-mon-goto-agent').onclick = () => {
      const src = state.monitor.source;
      changeScope({scope:src && src !== 'auto' ? 'desktop:'+src : 'desktop:all'},true);
    };

    $('btn-pers-pause').addEventListener('click', () => {
      state.persPaused = !state.persPaused;
      if (state.persPaused) {
        state.persPausedFrac = dials.persSpeed.target;
      } else {
        state.persWarning = false;
        state.previewMs=(.04+.84*state.persPausedFrac)*3000;
      }
      ensureAnimLoop();
      renderPersonalize();
    });
    $('btn-pers-sample').addEventListener('click', () => {
      state.persSample = !state.persSample;
      state.persWarning = false;
      ensureAnimLoop();
      renderPersonalize();
    });
    $('btn-pers-warn').addEventListener('click', () => {
      state.persWarning = !state.persWarning;
      state.persSample = false;
      if (!state.persWarning && !state.persPaused) state.previewMs=0;
      ensureAnimLoop();
      renderPersonalize();
    });
    $('btn-pers-tokens').addEventListener('click', () => {
      state.persShowTokens = !state.persShowTokens;
      renderPersonalize();
    });
    async function setGeo(enabled,refresh=false){
      const rev=++geoRevision, previous=state.autoWeather;
      state.autoWeather=state.geoSyncing=enabled;
      renderPersonalize();
      try{
        const request=()=>fetchJson(refresh?'/api/geo/sync':'/api/geo/toggle',{
          method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({enabled})
        });
        const data=await (themeSave=themeSave.catch(()=>{}).then(request));
        if(rev!==geoRevision)return;
        state.autoWeather=data.autoWeather;
        state.geoSyncing=state.geoSyncing&&Boolean(data.syncing);
      }catch(_){
        if(rev!==geoRevision)return;
        state.autoWeather=previous;state.geoSyncing=false;showToast('天气同步失败');
      }
      renderPersonalize();
    }
    $('btn-geo-sync').onclick=()=>setGeo(true,true);
    $('btn-geo-toggle').onclick=()=>setGeo(!state.autoWeather);

    // Context window provenance & calibration modal
    let ctxCalibState = null;
    function setCtxCalibFeedback(msg, isError = false) {
      const el = $('ctx-calib-feedback');
      if (!el) return;
      el.textContent = msg || '';
      el.classList.toggle('is-error', Boolean(isError));
    }
    function closeCtxCalibModal() {
      const modal = $('ctx-calib-modal');
      if (modal) modal.hidden = true;
    }
    function renderCtxCalibModal(prov) {
      ctxCalibState = prov;
      const sum = $('ctx-calib-summary');
      const layersEl = $('ctx-calib-layers');
      const inputEl = $('ctx-calib-input');
      const noteEl = $('ctx-calib-note');
      const clearBtn = $('ctx-calib-clear-btn');
      const detectBtn = $('ctx-calib-detect-btn');
      if (!prov || !sum || !layersEl) return;
      const curCap = prov.resolvedWindow
        ? `${fmtInt(prov.resolvedWindow)} · ${prov.resolvedLabel || prov.resolvedSource}`
        : '未上报';
      const peakTxt = prov.observedPeakInput ? `≥ ${fmtInt(prov.observedPeakInput)}` : '暂无';
      sum.innerHTML = `
        <div class="ctx-calib-stat"><span class="ctx-calib-stat-k">Agent / 模型</span><span class="ctx-calib-stat-v" title="${escHtml((prov.agentLabel || prov.agent || '—') + ' · ' + (prov.model || '—'))}">${escHtml(prov.agentLabel || prov.agent || '—')} · ${escHtml(prov.model || '—')}</span></div>
        <div class="ctx-calib-stat"><span class="ctx-calib-stat-k">当前生效上限</span><span class="ctx-calib-stat-v num">${escHtml(curCap)}</span></div>
        <div class="ctx-calib-stat"><span class="ctx-calib-stat-k">本机历史实测峰值</span><span class="ctx-calib-stat-v num">${escHtml(peakTxt)}</span></div>
      `;
      layersEl.innerHTML = (prov.layers || []).map((layer) => `
        <div class="ctx-calib-layer${layer.active ? ' is-active' : ''}">
          <span class="ctx-calib-layer-name">${escHtml(layer.label)}</span>
          <span class="ctx-calib-layer-detail">${escHtml(layer.detail || '')}</span>
          <span class="ctx-calib-layer-val num${layer.matched ? '' : ' muted'}">${layer.matched ? (fmtInt(layer.value) + (layer.active ? ' · 生效' : '')) : '未命中'}</span>
        </div>
      `).join('');
      if (inputEl) inputEl.value = prov.overrideWindow ? String(prov.overrideWindow) : '';
      if (noteEl) noteEl.value = prov.overrideNote || '';
      if (clearBtn) clearBtn.disabled = !prov.overrideWindow;
      if (detectBtn) {
        detectBtn.disabled = !prov.agent;
        detectBtn.title = prov.canFetchEndpoint
          ? '扫描历史会话压缩/超限记录、检查本地运行态并尝试拉取接口 /models 元数据（0 推理费用）'
          : '扫描历史会话压缩/超限记录并检查本机运行态参数（0 费用）';
      }
    }
    async function openCtxCalibModal() {
      const modal = $('ctx-calib-modal');
      if (!modal) return;
      const view = state.monitor?.view;
      if (!view || !view.agent) {
        showToast('当前没有选中的活跃会话');
        return;
      }
      modal.hidden = false;
      setCtxCalibFeedback('正在读取各层来源…');
      const params = new URLSearchParams();
      if (view.agent) params.set('agent', view.agent);
      if (view.model && view.model !== '—') params.set('model', view.model);
      if (view.agent_id) params.set('session_id', view.agent_id);
      try {
        const prov = await fetchJson('/api/monitor/context-window?' + params.toString());
        renderCtxCalibModal(prov);
        setCtxCalibFeedback('');
      } catch (_) {
        setCtxCalibFeedback('读取来源失败，请稍后重试', true);
      }
    }
    async function runCtxCalibDetect() {
      const btn = $('ctx-calib-detect-btn');
      if (!ctxCalibState?.agent) return;
      if (btn) btn.disabled = true;
      setCtxCalibFeedback('正在扫描历史会话、进程参数与本地运行态…');
      try {
        const res = await fetch('/api/monitor/context-window/detect', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Bench-Fingerprint': '1' },
          body: JSON.stringify({
            agent: ctxCalibState.agent,
            model: ctxCalibState.model,
            sessionId: state.monitor?.view?.agent_id || null,
            includeHistoryScan: true,
            includeLocalRuntime: true,
            includeEndpointCatalog: Boolean(ctxCalibState.canFetchEndpoint),
          }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        if (data.provenance) renderCtxCalibModal(data.provenance);
        if (data.monitor) { state.monitor = data.monitor; if (state.page === 'monitor') renderMonitor(); }
        if (data.models) { state.models = data.models; if (state.page === 'models') renderModels(); }
        const sc = data.scan || {};
        const msg = data.provenance?.resolvedWindow
          ? `已扫描 ${sc.historyScanned || 0} 个历史会话，当前生效上限 ${fmtInt(data.provenance.resolvedWindow)}（${data.provenance.resolvedLabel}）`
          : `已扫描 ${sc.historyScanned || 0} 个历史会话，暂未观测到硬上限或压缩事件` + (data.provenance?.observedPeakInput ? `（历史峰值 ≥ ${fmtInt(data.provenance.observedPeakInput)}）` : '');
        setCtxCalibFeedback(msg);
      } catch (err) {
        setCtxCalibFeedback('检测失败：' + (err.message || '请求异常'), true);
      } finally {
        if (btn) btn.disabled = false;
      }
    }
    async function saveCtxCalibOverride(clear = false) {
      if (!ctxCalibState?.agent || !ctxCalibState?.model) {
        setCtxCalibFeedback('当前会话未识别到有效模型名，无法保存校准', true);
        return;
      }
      let winVal = null;
      if (!clear) {
        const raw = String($('ctx-calib-input')?.value || '').trim();
        const parsed = Number(raw);
        if (!Number.isInteger(parsed) || parsed < 4096 || parsed > 10_000_000) {
          setCtxCalibFeedback('请输入 4,096 到 10,000,000 之间的整数 Token 容量', true);
          return;
        }
        winVal = parsed;
      }
      setCtxCalibFeedback(clear ? '正在清除手动校准…' : '正在保存校准…');
      try {
        const res = await fetch('/api/monitor/context-window/override', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Bench-Fingerprint': '1' },
          body: JSON.stringify({
            agent: ctxCalibState.agent,
            model: ctxCalibState.model,
            contextWindow: winVal,
            note: clear ? '' : String($('ctx-calib-note')?.value || '').trim(),
            sessionId: state.monitor?.view?.agent_id || null,
          }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        if (data.provenance) renderCtxCalibModal(data.provenance);
        if (data.monitor) { state.monitor = data.monitor; if (state.page === 'monitor') renderMonitor(); }
        if (data.models) { state.models = data.models; if (state.page === 'models') renderModels(); }
        setCtxCalibFeedback(clear ? '已清除手动校准' : `已保存手动校准 ${fmtInt(winVal)}`);
        showToast(clear ? '已清除上下文手动校准' : `已校准上下文容量：${fmtInt(winVal)}`);
      } catch (err) {
        setCtxCalibFeedback('保存失败：' + (err.message || '请求异常'), true);
      }
    }
    if ($('ctx-badge')) $('ctx-badge').onclick = () => openCtxCalibModal();
    if ($('mon-ctx-cap-btn')) $('mon-ctx-cap-btn').onclick = () => openCtxCalibModal();
    if ($('ctx-calib-close')) $('ctx-calib-close').onclick = () => closeCtxCalibModal();
    if ($('ctx-calib-cancel-btn')) $('ctx-calib-cancel-btn').onclick = () => closeCtxCalibModal();
    if ($('ctx-calib-detect-btn')) $('ctx-calib-detect-btn').onclick = () => runCtxCalibDetect();
    if ($('ctx-calib-save-btn')) $('ctx-calib-save-btn').onclick = () => saveCtxCalibOverride(false);
    if ($('ctx-calib-clear-btn')) $('ctx-calib-clear-btn').onclick = () => saveCtxCalibOverride(true);
    if ($('ctx-calib-modal')) {
      $('ctx-calib-modal').addEventListener('click', (e) => {
        if (e.target === $('ctx-calib-modal')) closeCtxCalibModal();
      });
      $('ctx-calib-modal').querySelectorAll('[data-ctx-preset]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const v = btn.getAttribute('data-ctx-preset');
          if ($('ctx-calib-input') && v) $('ctx-calib-input').value = v;
        });
      });
    }

    window.addEventListener('resize', () => {
      ensureAnimLoop();
      updateSidebarPill(true);
      ['monitor-source-rail', 'agent-range-rail', 'agent-status-rail', 'models-filter-rail']
        .forEach((id) => updateSlidingPill($(id), { immediate: true }));
      renderSparklines();
    });

    if (typeof ResizeObserver === 'function') {
      const railObserver = new ResizeObserver((entries) => {
        const now = performance.now();
        for (const entry of entries) {
          const sliding = now < (entry.target._slideUntil || 0);
          updateSlidingPill(entry.target, { immediate: !sliding });
        }
      });
      ['monitor-source-rail', 'agent-range-rail', 'agent-status-rail', 'models-filter-rail']
        .forEach((id) => {
          const el = $(id);
          if (el) railObserver.observe(el);
        });
    }

    // Keyboard shortcuts (Esc closes drawer/calibration modal; demo fixtures gated to demo mode; ignored while typing)
    window.addEventListener('keydown', async (e) => {
      if (e.key === 'Escape') {
        if ($('ctx-calib-modal') && !$('ctx-calib-modal').hidden) {
          closeCtxCalibModal();
          return;
        }
        if (state.drawerOpen) closeTaskDrawer();
        return;
      }
      if (e.isComposing || e.defaultPrevented || !state.boot) return;
      if (state.drawerOpen) {
        if (e.key === 'Tab') {
          const items = Array.from($('task-drawer').querySelectorAll('summary,button')).filter(el => el.offsetWidth);
          const index = items.indexOf(document.activeElement);
          e.preventDefault();
          items[(index + (e.shiftKey ? -1 : 1) + items.length) % items.length]?.focus();
        }
        return;
      }
      const tgt = e.target;
      if (tgt && tgt.closest && tgt.closest('input, textarea, select, [contenteditable="true"]')) return;
      if (tgt.matches('#agent-task-tbody tr') && ['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(e.key)) {
        const rows = Array.from($('agent-task-tbody')?.rows || []);
        const idx = rows.indexOf(tgt);
        if (idx >= 0 && rows.length) {
          const nextRow = e.key === 'Home' ? rows[0] : e.key === 'End' ? rows[rows.length - 1] : rows[(idx + (e.key === 'ArrowUp' ? -1 : 1) + rows.length) % rows.length];
          e.preventDefault();
          nextRow.focus({ preventScroll: true });
          selectTaskRow(nextRow.dataset.key);
          return;
        }
      }
      if ((e.key === 'Enter' || e.key === ' ') && tgt.matches('#page-agent th[data-sort],#agent-task-tbody tr')) {
        e.preventDefault();
        tgt.click();
        return;
      }
      if (!e.ctrlKey && !e.metaKey && !e.altKey) {
        if (e.key === '/' && ['agent','models','fingerprint'].includes(state.page)) {
          e.preventDefault();
          const fpTarget = !$('sa-history')?.hidden ? 'sa-f-model'
            : (!$('sa-passive')?.hidden ? 'fp-search-input'
            : (!$('sa-library')?.hidden ? 'sa-registry-q' : 'fp-id-model'));
          const map = { agent: 'agent-search-input', models: 'model-search', fingerprint: fpTarget };
          const inputEl = $(map[state.page]);
          inputEl?.focus();
          inputEl?.select?.();
          return;
        }
        if (!e.shiftKey && (!state.boot.useLiveHost || ['monitor','personalize'].includes(state.page)) && ['F8','F9'].includes(e.key)) {
          e.preventDefault();
          if (!e.repeat) applyManualTheme(state.season, e.key==='F8'?'cloudy':'clear-day');
          return;
        }
        if (e.key === 'F4') {
          e.preventDefault();
          $('focus-file').click();
          return;
        }
      }
      const isLive = Boolean(state.boot && state.boot.useLiveHost);
      if (isLive) {
        if (e.key === 'F5') {
          e.preventDefault();
          fetchJson('/api/refresh', { method: 'POST' }).catch(() => showToast('刷新失败'));
        }
        return;
      }
      if (e.key === 'F1' && e.shiftKey) {
        e.preventDefault();
        fetch('/api/demo/state', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ state: 'toggle_codex' }) }).catch(() => {});
      } else if (['F1', 'F2', 'F3', 'F5', 'F6'].includes(e.key)) {
        e.preventDefault();
        const map = { F1: 'normal', F2: 'zero', F3: 'missing', F5: 'warning', F6: 'degraded' };
        try {
          const seq=++monitorReqSeq;
          const next=await fetchJson('/api/demo/state', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ state: map[e.key] }) });
          if(seq!==monitorReqSeq)return;
          state.monitor=next;
          if(state.page==='monitor')renderMonitor();else selectPage('monitor');
        } catch (_) {}
      } else if (e.key === 'F10') { e.preventDefault(); applyManualTheme(state.season, 'rainy'); }
      else if (e.key === 'F12' && e.shiftKey) { e.preventDefault(); applyManualTheme(state.season, 'snowy'); }
    });
  }

  function getSessionSlideEls() {
    return [$('session-top-stage'), $('session-meta-stage')].filter(Boolean);
  }

  function cancelSessionSlideAnims() {
    for (const el of [...getSessionSlideEls(), $('mon-session-counter')]) {
      if (el?.getAnimations) el.getAnimations().forEach((a) => { try { a.cancel(); } catch (_) {} });
    }
  }

  function animateSessionOut(dir) {
    if (!dir || keyboard || state.reducedMotion) return Promise.resolve();
    const stages = getSessionSlideEls();
    const counter = $('mon-session-counter');
    if (!stages.length) return Promise.resolve();
    cancelSessionSlideAnims();
    const d = dir >= 0 ? 1 : -1;
    const outAnims = stages.map((el) => el.animate([
      { transform: 'translateX(0)', opacity: 1 },
      { transform: `translateX(${-d * 34}px)`, opacity: 0 }
    ], { duration: 130, easing: 'cubic-bezier(0.4, 0, 1, 1)', fill: 'forwards' }));
    if (counter) {
      counter.animate([
        { transform: 'translateX(0)', opacity: 1 },
        { transform: `translateX(${-d * 12}px)`, opacity: 0 }
      ], { duration: 130, easing: 'cubic-bezier(0.4, 0, 1, 1)', fill: 'forwards' });
    }
    return outAnims[0].finished.catch(() => {});
  }

  function animateSessionIn(dir) {
    if (!dir || keyboard || state.reducedMotion) return;
    const stages = getSessionSlideEls();
    const counter = $('mon-session-counter');
    if (!stages.length) return;
    cancelSessionSlideAnims();
    const d = dir >= 0 ? 1 : -1;
    stages.forEach((el) => el.animate([
      { transform: `translateX(${d * 34}px)`, opacity: 0 },
      { transform: 'translateX(0)', opacity: 1 }
    ], { duration: 230, easing: 'cubic-bezier(0.22, 1, 0.36, 1)', fill: 'both' }));
    if (counter) {
      counter.animate([
        { transform: `translateX(${d * 12}px)`, opacity: 0 },
        { transform: 'translateX(0)', opacity: 1 }
      ], { duration: 230, easing: 'cubic-bezier(0.22, 1, 0.36, 1)', fill: 'both' });
    }
  }

  async function cycleSession(delta) {
    const mon = state.monitor;
    if (!mon || !mon.sessions || mon.sessions.length < 2) return;
    const curAgentId = (mon.view && mon.view.agent_id) || '';
    const curSessionId = (mon.view && mon.view.session_id) || '';
    const idx = Math.max(0, mon.sessions.findIndex((s) => (
      s.id === curAgentId || (curSessionId && (s.id === curSessionId || s.session_id === curSessionId))
    )));
    const next = mon.sessions[(idx + delta + mon.sessions.length) % mon.sessions.length];
    return selectSession(next.id, delta);
  }

  async function selectSession(id, dir = 0) {
    const seq = ++monitorReqSeq;
    const outPromise = animateSessionOut(dir);
    try {
      const [nextMon] = await Promise.all([
        fetchJson(`/api/monitor?session_id=${encodeURIComponent(id)}`),
        outPromise,
      ]);
      if (seq !== monitorReqSeq) { cancelSessionSlideAnims(); return; }
      state.monitor = nextMon;
      renderMonitor();
      animateSessionIn(dir);
    } catch (_) {
      cancelSessionSlideAnims();
      if (seq === monitorReqSeq) { renderMonitor(); showToast('切换会话失败'); }
    }
  }

  async function init() {
    dials = {
      monSpeed: new window.BenchGauges.WeatherDial($('gauge-speed'), { mode: 'speed' }),
      monCtx: new window.BenchGauges.WeatherDial($('gauge-context'), { mode: 'context' }),
      persSpeed: new window.BenchGauges.WeatherDial($('pers-gauge-speed'), { mode: 'speed' }),
      persCtx: new window.BenchGauges.WeatherDial($('pers-gauge-context'), { mode: 'context' }),
    };

    document.querySelector('.main-shell').inert=true;
    document.querySelector('.sidebar').inert=true;
    bindEvents();
    let boot;
    try {
      boot = await fetchJson('/api/bootstrap', {signal:AbortSignal.timeout(15000)});
    } catch (_) {
      $('startup-status').textContent = '监控数据载入失败';
      $('startup-retry').classList.remove('hidden');
      $('startup-retry').focus();
      return;
    }
    state.boot = boot;
    state.hasSnapshot=true;
    state.startupStart=performance.now();
    installIcons(boot.agentIcons);
    state.season = boot.season;
    state.weather = boot.weather;
    state.rainIntensity = boot.rainIntensity || 'moderate';
    state.cloudVariant = boot.cloudVariant || 'c';
    state.snowChristmas = boot.snowChristmas !== false;
    state.autoWeather = boot.autoWeather;
    state.geoSyncing = boot.geoSyncing;
    state.geoSnapshot = boot.geoSnapshot;
    state.geoSummary = boot.geoSummary;
    state.monitor = boot.monitor;
    state.agentMonitor = boot.agentMonitor;
    state.models = boot.models;
    state.fingerprint = boot.fingerprint;
    window.BenchFingerprint?.bind({ onToast: showToast, onReturnMonitor: returnToMonitor });
    window.BenchFingerprint?.render(state.fingerprint);

    applyThemeVars(currentTheme());
    renderPersonalize();
    selectPage('monitor', { immediate: true });

    const waitingGeo = Boolean(boot.allowGeoSync && boot.autoWeather && !boot.geoSnapshot);
    state.startupReady = !waitingGeo;
    if (boot.isCapture || (state.reducedMotion&&!waitingGeo)) {
      finishStartupVeil();
    } else if (!waitingGeo) {
      const sMeta = boot.seasons.find((s) => s.key === state.season);
      const wMeta = boot.weathers.find((w) => w.key === state.weather);
      state.startupStatus = `运行监控 · ${sMeta ? sMeta.short : ''}季 · ${wMeta ? wMeta.title.split('·')[0].trim() : ''}`;
    }

    applyUpdateUi(null);
    connectWs();
    ensureAnimLoop();
    if (canAutoCheckUpdates() && !autoUpdateCheckScheduled) {
      autoUpdateCheckScheduled = true;
      setTimeout(() => { checkForUpdates({ manual: false }); }, 600);
    }
  }

  let updateChecking = false;
  let updateDownloading = false;
  let autoUpdateCheckScheduled = false;
  let autoUpdateCheckDone = false;
  function canCheckUpdates() {
    return Boolean(
      state.boot
      && state.boot.allowUpdateCheck === true
      && !state.boot.isCapture
      && !state.boot.isSmoke
    );
  }
  function canAutoCheckUpdates() {
    return Boolean(canCheckUpdates() && state.boot.allowAutoUpdateCheck === true);
  }
  function hideInstallerFallback() {
    const fallback = $('installer-fallback-link');
    if (!fallback) return;
    fallback.classList.add('hidden');
    fallback.removeAttribute('href');
    fallback.dataset.ready = 'false';
  }
  function showInstallerFallback(href, text) {
    const fallback = $('installer-fallback-link');
    if (!fallback || !href) return;
    fallback.href = href;
    fallback.textContent = text || '打开安装包下载页';
    fallback.dataset.ready = 'true';
    fallback.classList.remove('hidden');
  }
  function applyUpdateUi(info) {
    const checkBtn = $('btn-installer');
    const dlBtn = $('btn-update-download');
    if (!checkBtn || !dlBtn) return;
    if (!canCheckUpdates()) {
      dlBtn.classList.add('hidden');
      dlBtn.setAttribute('aria-hidden', 'true');
      dlBtn.disabled = true;
      delete dlBtn.dataset.version;
      hideInstallerFallback();
      const offlineTip = '检查更新（离线演示模式不联网；请切换至实时模式 --live 或安装版）';
      checkBtn.title = offlineTip;
      checkBtn.setAttribute('aria-label', offlineTip);
      return;
    }
    if (info && info.ok && info.hasUpdate) {
      const ver = info.latestVersion ? `v${info.latestVersion}` : '新版本';
      const cur = info.currentVersion ? `v${info.currentVersion}` : '';
      const tip = info.assetName ? `下载新版本 ${ver}（${info.assetName}）` : `下载新版本 ${ver}`;
      dlBtn.title = tip;
      dlBtn.setAttribute('aria-label', tip);
      dlBtn.removeAttribute('aria-hidden');
      dlBtn.disabled = false;
      dlBtn.dataset.version = info.latestVersion || '';
      dlBtn.classList.remove('hidden');
      const checkTip = cur ? `检查更新（当前 ${cur}，发现新版本 ${ver}）` : `检查更新（发现新版本 ${ver}）`;
      checkBtn.title = checkTip;
      checkBtn.setAttribute('aria-label', checkTip);
    } else {
      dlBtn.classList.add('hidden');
      dlBtn.setAttribute('aria-hidden', 'true');
      dlBtn.disabled = true;
      delete dlBtn.dataset.version;
      hideInstallerFallback();
      const checkTip = (info && info.ok && info.currentVersion)
        ? `检查更新（当前 v${info.currentVersion}，已是最新）`
        : '检查更新';
      checkBtn.title = checkTip;
      checkBtn.setAttribute('aria-label', checkTip);
    }
  }
  async function checkForUpdates({ manual = false } = {}) {
    if (!canCheckUpdates()) {
      state.updateInfo = null;
      applyUpdateUi(null);
      if (manual) {
        showToast('离线演示模式不联网检查更新；请切换到实时模式（--live）或安装版后再试');
      }
      return;
    }
    if (!manual && autoUpdateCheckDone) return;
    if (updateChecking) return;
    updateChecking = true;
    if (!manual) autoUpdateCheckDone = true;
    const checkBtn = $('btn-installer');
    if (manual && checkBtn) {
      checkBtn.disabled = true;
      checkBtn.textContent = '检查中…';
    }
    try {
      const data = await fetchJson(manual ? '/api/update/check?force=1' : '/api/update/check');
      if (data && data.offline) {
        state.updateInfo = null;
        applyUpdateUi(null);
        if (manual) showToast(data.error || '离线演示模式不联网；请切换到实时模式（--live）或安装版');
        return;
      }
      state.updateInfo = data;
      applyUpdateUi(data);
      if (data && data.ok) {
        if (data.hasUpdate) {
          if (manual) showToast(`发现新版本 v${data.latestVersion}，可点击右侧下载图标下载`);
        } else if (manual) {
          showToast(`当前已是最新版本（v${data.currentVersion}）`);
        }
      } else if (manual) {
        showToast((data && data.error) || '检查更新失败，请稍后重试');
      }
    } catch (_) {
      state.updateInfo = null;
      applyUpdateUi(null);
      if (manual) showToast('检查更新失败，请检查网络或稍后重试');
    } finally {
      updateChecking = false;
      if (manual && checkBtn) {
        checkBtn.disabled = false;
        checkBtn.textContent = '检查更新';
      }
    }
  }
  async function downloadLatestUpdate() {
    if (!canCheckUpdates()) {
      showToast('离线演示模式不联网；请切换到实时模式（--live）或安装版');
      return;
    }
    if (updateDownloading) return;
    const info = state.updateInfo;
    const targetUrl = (info && (info.downloadUrl || info.releaseUrl)) || '';
    if (!targetUrl) {
      showToast('暂未获取到新版本下载地址，请先检查更新');
      return;
    }
    updateDownloading = true;
    let data = null;
    try {
      const res = await fetch('/api/action/open-installer-release', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: targetUrl }),
      });
      try { data = await res.json(); } catch (_) { data = null; }
      if (!res.ok || !data || !data.ok) {
        const fallbackUrl = (data && (data.downloadUrl || data.url)) || targetUrl;
        showInstallerFallback(fallbackUrl, '浏览器未能自动打开，点击手动下载');
        showToast((data && data.error) || '无法自动开始下载，请使用手动下载链接');
        return;
      }
    } catch (_) {
      showInstallerFallback(targetUrl, '浏览器未能自动打开，点击手动下载');
      showToast('无法自动开始下载，请使用手动下载链接');
      return;
    } finally {
      updateDownloading = false;
    }
    hideInstallerFallback();
    if (info && info.directInstaller && info.latestVersion) {
      showToast(`开始下载 v${info.latestVersion} 安装包`);
    } else {
      showToast('已打开新版本下载页');
    }
  }

  init();
})();
