/* Model Fingerprint, Blind Attribution (HTTP / CLI / Desktop Harvest) & Degradation Controller */
(function () {
  const $ = (id) => document.getElementById(id);

  function esc(v) {
    return String(v ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtDur(sec) {
    const s = Math.max(1, Math.round(Number(sec) || 0));
    if (s < 60) return `${s} 秒`;
    const m = Math.floor(s / 60);
    const r = s % 60;
    return r ? `${m} 分 ${String(r).padStart(2, '0')} 秒` : `${m} 分钟`;
  }

  function fmtFinishClock(offsetSec) {
    const dt = new Date(Date.now() + Math.max(0, Number(offsetSec) || 0) * 1000);
    const hh = String(dt.getHours()).padStart(2, '0');
    const mm = String(dt.getMinutes()).padStart(2, '0');
    const ss = String(dt.getSeconds()).padStart(2, '0');
    return `${hh}:${mm}:${ss}`;
  }

  const copyTimers = new WeakMap();

  async function copyText(text, label, button) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        try {
          ta.select();
          if (!document.execCommand('copy')) throw new Error('Copy unavailable');
        } finally {
          ta.remove();
          button.focus({ preventScroll: true });
        }
      }
      const original = button.dataset.label || button.textContent;
      clearTimeout(copyTimers.get(button));
      button.dataset.label = original;
      button.textContent = '已复制';
      copyTimers.set(button, setTimeout(() => {
        button.textContent = original;
        delete button.dataset.label;
        copyTimers.delete(button);
      }, 1500));
      local.onToast(`已复制${label}`);
    } catch {
      local.onToast(`复制${label}失败，请手动全选文本框复制`);
    }
  }

  const local = {
    data: null,
    providers: [],
    activeProviderId: '',
    providerModels: {},
    providerBusy: false,
    providerModalOpen: false,
    providerModalOrigin: null,
    providerUnlocked: false,
    editingProviderId: '',
    clearKeyFlag: false,
    activeTab: 'identify', // 'identify' | 'probe' | 'specific'
    bankOpen: false,
    bankQuery: '',
    bankItems: [],
    bankTotalMatched: 0,
    filter: 'all',
    search: '',
    selectedAgent: null,
    selectedRunId: null,
    selectedIdentId: null,
    selectedSpecificId: null,
    selectedGroupId: '',
    selectedGroupModelId: '',
    selectedGroupByChannel: {},
    selectedModelByChannel: {},
    groupDrawerOpen: false,
    enrollOpen: false,
    // L1 Blind Identification form state
    identMode: 'http', // 'http' | 'cli' | 'desktop'
    identEngine: 'dubias', // 'dubias' | 'pamela'
    six: false, version: false, proofId:null,
    identProfile: 'standard',
    identProtocol: 'openai',
    identCli: 'codex',
    identSim: 'ds1214_match',
    identRunning: false,
    // L1 Model-Specific & Context Pollution form state
    specificMode: 'http', // 'http' | 'cli' | 'desktop'
    specificProtocol: 'responses',
    specificCli: 'codex',
    specificSim: 'astra63_native_clean',
    specificRunning: false,
    specPackBusy: false,
    specModelDrawerOpen: false,
    specModelDrawerCloseTimer: 0,
    specModelActiveIdx: -1,
    specModelItems: [],
    specModelComposing: false,
    // Desktop Harvest state
    deskClient: 'antigravity',
    deskPackMode: 'dubias',
    deskBusy: false,
    // L1 Degradation probe form state
    probeMode: 'http',
    probeSuite: 'quick',
    probeProtocol: 'openai',
    probeCli: 'codex',
    probeRuns: 1,
    probeSim: 'verified',
    running: false,
    // Real-time progress from backend
    progress: { active: false },
    // Fetched /v1/models lists per workbench tab
    fetchedModels: { identify: [], probe: [], specific: [] },
    fetchingModels: false,
    onToast: () => {},
    onReturnMonitor: null,
  };

  function riskTone(level) {
    if (level === 'degraded') return 'alert';
    if (level === 'watch') return 'warn';
    if (level === 'normal') return 'ok';
    return 'muted';
  }

  function identityTone(st) {
    if (st === 'mismatch') return 'alert';
    if (st === 'multi' || st === 'override') return 'accent';
    if (st === 'matched') return 'ok';
    return 'muted';
  }

  function authTone(auth) {
    if (auth === 'verified') return 'ok';
    if (auth === 'watch') return 'warn';
    if (auth === 'suspicious' || auth === 'mismatch') return 'alert';
    return 'muted';
  }

  function fmtPct(v) {
    return v == null || !Number.isFinite(Number(v)) ? '—' : `${(Number(v) * 100).toFixed(1)}%`;
  }

  function fmtNum(v, suffix = '') {
    return v == null || !Number.isFinite(Number(v)) ? '—' : `${Number(v).toFixed(1)}${suffix}`;
  }

  // ---- ETA & Estimated Finish Clock calculators (aligned with backend) ----
  function etaMarkup(total, minS, maxS, typS, extra) {
    return `<div class="fp-time-grid">
      <span>预计步骤<strong>${total} 步</strong></span>
      <span>预估耗时<strong>${fmtDur(minS)} – ${fmtDur(maxS)}</strong></span>
      <span>预计结束<strong>${fmtFinishClock(typS)}</strong></span>
    </div>${extra ? `<div class="fp-time-note">${extra}</div>` : ''}`;
  }

  function computeIdentEta() {
    if (local.identMode === 'desktop') {
      if (local.deskPackMode === 'dubias') {
        return '开 3 个新对话发送 Dubias 挑战（或粘贴 1–3 条回答），即可识别 <strong>ds1214 / 1017 / 6.3-astra / 5.6</strong> 等 89 旗舰，免 API Key。';
      }
      const profMap = { quick: [4, 5], standard: [8, 5], deep: [8, 10] };
      const [cells, samples] = profMap[local.identProfile] || [8, 5];
      return `建议用 4–5 个新对话或子代理采集 <strong>${cells} 组 · ${cells * samples} 条</strong>，无需 API Key。`;
    }
    const useTok = local.identMode === 'http' && ($('fp-id-tok-select')?.value || 'on') === 'on';
    if (local.version && local.identMode === 'http' && local.identEngine === 'dubias') {
      const n = Number($('fp-version-budget').value);
      const refill = Math.min(12, Math.ceil(.4*n));
      $('fp-refill-cap').textContent = String(refill);
      const extra = Number($('fp-version-knowledge').checked) + ($('fp-version-refill').checked ? refill : 0);
      const unit = $('fp-audit-unit').valueAsNumber;
      $('fp-audit-estimate').textContent = !local.data?.useLiveHost ? '离线不计费' :
        '本轮最多 '+(n+extra)+' 次 · '+(Number.isFinite(unit) && unit >= 0 ?
          '满额估算 '+(unit*(n+extra)).toFixed(3)+'（非账单）' : '未提供单价，费用未知');
      if (!local.data?.useLiveHost && !local.data?.installed)
        return '<strong>版本精鉴 · 离线回放</strong><div class="fp-time-note">仅有 2 批固定样本，不重复计分，不发送请求。</div>';
      return '<strong>' + (n >= 30 ? '路由审计' : '版本精鉴') + ' · 最多 ' + (n+extra) +
        ' 次请求</strong><div class="fp-time-note">每批 3 次，可能产生费用。' +
        (n >= 30 ? '连续采集，分别判断主要版本与混用风险。' : '两批起判，可能提前结束。排查混用建议选路由审计。') + '</div>';
    }
    if(local.six && local.identMode==='http' && local.identEngine==='dubias'){
      return '<strong>五项联检 · 最多 '+(useTok?37:26)+' 次请求</strong><div class="fp-time-note">两批数值、8 道推理、6 次模拟工具选择。匹配参考时加测知识。仅手动启动。</div>';
    }
    const tokCalls = useTok ? 12 : 0;
    const cli = $('fp-id-cli-select')?.value || local.identCli;
    if (local.identEngine === 'dubias') {
      const total = 3 + tokCalls;
      const minS = local.identMode === 'http' ? (useTok ? 7 : 4) : (cli === 'ollama' ? 6 : 12);
      const maxS = local.identMode === 'http' ? (useTok ? 18 : 11) : (cli === 'ollama' ? 14 : 28);
      const typS = Math.round((minS + maxS) / 2);
      const extra = local.identMode === 'cli'
        ? 'Dubias 2026-12（3 题并发 · 含 ds1214 / 6.3-astra）'
        : 'Dubias 2026-12（每批 3 题 · 支持 ds1214 vs 1017 批次分辨）';
      return etaMarkup(total, minS, maxS, typS, extra);
    }
    const profMap = { quick: [4, 5], standard: [8, 5], deep: [8, 10] };
    const [cells, samples] = profMap[local.identProfile] || [8, 5];
    const behCalls = cells * samples;
    const total = behCalls + tokCalls;
    const workers = local.identMode === 'http' ? 4 : 3;
    const perMin = local.identMode === 'http' ? 0.7 : (cli === 'ollama' ? 2.0 : 4.5);
    const perMax = local.identMode === 'http' ? 1.8 : (cli === 'ollama' ? 5.0 : 11.0);
    const batches = behCalls / workers + (tokCalls ? tokCalls / 4 : 0);
    const minS = Math.max(3, Math.round(batches * perMin));
    const maxS = Math.max(minS + 4, Math.round(batches * perMax));
    const typS = Math.round((minS + maxS) / 2);
    const extra = local.identMode === 'cli' ? '3 路并发 · Codex 使用 --ephemeral 隔离会话' : '';
    return etaMarkup(total, minS, maxS, typS, extra);
  }

  function computeProbeEta() {
    const isCli = local.probeMode === 'cli';
    const isFull = local.probeSuite === 'full';
    const runs = isCli ? 1 : Number($('fp-runs-select')?.value || local.probeRuns || 2);
    const baseSteps = 3 * runs + 4;
    const tokSamples = isFull ? (isCli ? 12 : 18) : 0;
    const cli = $('fp-cli-select')?.value || local.probeCli;
    const total = isFull ? baseSteps + tokSamples + 1 + (!isCli || cli === 'codex' ? 2 : 0) : baseSteps;
    const serial = total - tokSamples;
    const workers = isCli ? (cli === 'ollama' ? 2 : 3) : 3;
    const perMin = !isCli ? 0.7 : (cli === 'ollama' ? 2.0 : 4.5);
    const perMax = !isCli ? 1.8 : (cli === 'ollama' ? 5.0 : 11.0);
    const batches = serial + (tokSamples ? tokSamples / workers : 0);
    const minS = Math.max(2, Math.round(batches * perMin));
    const maxS = Math.max(minS + 3, Math.round(batches * perMax));
    const typS = Math.round((minS + maxS) / 2);
    const extra = isCli && isFull ? `单 Token ${workers} 路并发` : (!isCli && !isFull ? '固定当前模型，每批采样预算 120 秒' : '');
    return etaMarkup(total, minS, maxS, typS, extra);
  }

  function computeSpecificEta() {
    if (local.specificMode === 'desktop') {
      return '导出本地微媒体测试包（PNG / WAV / MP4 / PDF），打开目录单独拖入媒体文件发送后粘贴 JSON 回复即可离线判卷，免 API Key。';
    }
    const incMm = Boolean($('fp-spec-inc-mm')?.checked ?? true);
    const incPoll = Boolean($('fp-spec-inc-poll')?.checked ?? true);
    const incNeg = Boolean($('fp-spec-neg-boundary')?.checked);
    const isCli = local.specificMode === 'cli';
    const mmSteps = incMm ? (isCli ? 3 : (4 + (incNeg ? 1 : 0))) : 0;
    const pollSteps = incPoll ? (isCli ? 2 : 7) : 0;
    const total = Math.max(1, mmSteps + pollSteps);
    const minS = Math.max(2, total * (isCli ? 5 : 2));
    const maxS = Math.max(minS + 4, total * (isCli ? 11 : 4));
    const typS = Math.round((minS + maxS) / 2);
    const extra = !incMm && incPoll
      ? '仅上下文污染快检（纯文本极速低成本）'
      : (isCli ? '宿主链路模式 · 自动豁免 CLI 合法系统提示词与工具开销' : '零越狱侧信道 · 400 协议拒收绝不误判换模');
    return etaMarkup(total, minS, maxS, typS, extra);
  }

  function renderEtaBanners() {
    const idEta = $('fp-id-eta-bar');
    if (idEta) idEta.innerHTML = computeIdentEta();
    const pEta = $('fp-probe-eta-bar');
    if (pEta) pEta.innerHTML = computeProbeEta();
    const sEta = $('fp-spec-eta-bar');
    if (sEta) sEta.innerHTML = computeSpecificEta();
  }

  function renderProgressBox() {
    const prog = local.progress || { active: false };
    const idBox = $('fp-id-progress-box');
    const pBox = $('fp-probe-progress-box');
    const sBox = $('fp-spec-progress-box');
    const showId = Boolean(prog.active && prog.kind === 'identify') || local.identRunning;
    const showProbe = Boolean(prog.active && prog.kind === 'probe') || local.running;
    const showSpec = Boolean(prog.active && prog.kind === 'specific') || local.specificRunning;

    const buildHtml = (p) => {
      const done = Number(p.completed || 0);
      const tot = Math.max(1, Number(p.total || 1));
      const pct = Math.max(0, Math.min(100, Number(p.pct ?? Math.round(done / tot * 100))));
      const elapsed = p.elapsedSec > 0 ? fmtDur(p.elapsedSec) : '0 秒';
      const remaining = p.etaSec == null ? '计算中' : (p.etaSec > 0 ? fmtDur(p.etaSec) : '0 秒');
      const finish = p.estimatedFinishClock || (p.etaSec != null ? fmtFinishClock(p.etaSec) : '计算中');
      return `
        <div class="fp-progress-top num">
          <strong>${esc(p.stage || '探针采样中')}</strong>
          <span>${done} / ${tot} 步 · <strong>${pct}%</strong></span>
        </div>
        <div class="fp-progress-track" role="progressbar" aria-label="采样进度" aria-valuenow="${pct}">
          <div class="fp-progress-fill" style="width:${pct}%"></div>
        </div>
        <div class="fp-progress-times"><span>已耗时 ${elapsed}</span><span>预估剩余 ${remaining}</span><span>预计结束 <strong>${esc(finish)}</strong></span></div>
      `;
    };

    $('fp-id-eta-bar')?.classList.toggle('hidden', showId);
    $('fp-probe-eta-bar')?.classList.toggle('hidden', showProbe);
    $('fp-spec-eta-bar')?.classList.toggle('hidden', showSpec);
    if (idBox) {
      idBox.classList.toggle('hidden', !showId);
      if (showId) idBox.innerHTML = buildHtml(prog.active && prog.kind === 'identify' ? prog : { stage: '正在启动盲测…', completed: 0, total: 1 });
    }
    if (pBox) {
      pBox.classList.toggle('hidden', !showProbe);
      if (showProbe) pBox.innerHTML = buildHtml(prog.active && prog.kind === 'probe' ? prog : { stage: '正在启动微探针…', completed: 0, total: 1 });
    }
    if (sBox) {
      sBox.classList.toggle('hidden', !showSpec);
      if (showSpec) sBox.innerHTML = buildHtml(prog.active && prog.kind === 'specific' ? prog : { stage: '正在执行专项核验…', completed: 0, total: 1 });
    }
    $('fp-id-cancel-btn')?.classList.toggle('hidden', !local.identRunning);
    $('fp-probe-cancel-btn')?.classList.toggle('hidden', !local.running);
    $('fp-spec-cancel-btn')?.classList.toggle('hidden', !local.specificRunning);
  }

  function rowKey(r) {
    if (!r) return '';
    return r.rowKey || (r.channel ? `${r.agent}:${r.channel}` : String(r.agent || ''));
  }

  function installedL0Rows(rows) {
    return (rows || []).filter((r) => {
      if (!r || r.installed === false) return false;
      if ('hasDesktop' in r || 'hasCli' in r) {
        return Boolean(r.hasDesktop || r.hasCli);
      }
      return true;
    });
  }

  function filteredRows(rows) {
    const q = local.search.trim().toLowerCase();
    return installedL0Rows(rows).filter((r) => {
      if (local.filter === 'alerts') {
        if (r.riskLevel !== 'degraded' && r.riskLevel !== 'watch' && r.identityState !== 'mismatch') return false;
      } else if (local.filter === 'running') {
        if (!r.runtimeActive && !r.sessionCount) return false;
      }
      if (q) {
        const hay = [r.name, r.agent, r.kind, r.channel, r.declaredModel, r.observedModel, r.provider, r.protocol].join(' ').toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function renderKpis(summary, ident) {
    const s = summary || {};
    const bank = ident?.bank || {};
    const mm = $('fp-kpi-mismatch');
    mm.textContent = String(s.mismatchCount ?? 0);
    mm.dataset.tone = (s.mismatchCount || 0) > 0 ? 'error' : 'success';

    const deg = $('fp-kpi-degraded');
    deg.textContent = `${s.degradedCount ?? 0} 告警 · ${s.watchCount ?? 0} 关注`;
    deg.dataset.tone = (s.degradedCount || 0) > 0 ? 'error' : ((s.watchCount || 0) > 0 ? 'warning' : 'success');

    const dubiasCnt = bank.dubiasModels ?? s.bankDubias ?? 89;
    const pamelaCnt = bank.pamelaModels ?? s.bankPamela ?? 161;
    const totalBeh = bank.totalBehavioralModels ?? s.bankBehavioral ?? (dubiasCnt + pamelaCnt);
    const tokCand = bank.tokenizerCandidates ?? s.bankTokenizerCandidates ?? 280;
    const customCnt = bank.customModels ?? s.customEnrolled ?? 0;
    $('fp-kpi-baselines').textContent = `${totalBeh} 型号 · ${tokCand} 分词`;
    const bankSub = $('fp-kpi-bank-sub');
    if (bankSub) {
      bankSub.textContent = customCnt > 0
        ? `Dubias ${dubiasCnt} 旗舰 + Pamela ${pamelaCnt} + 自收录 ${customCnt}`
        : `Dubias 2026-12 + Pamela ${pamelaCnt}`;
    }
  }

  function activeProvider() {
    return local.providers.find((p) => p.id === local.activeProviderId) || null;
  }

  function normalizeGroupChannel(ch) {
    const s = String(ch || '').trim().toLowerCase();
    if (!s) return 'http:custom';
    if (s.startsWith('http:') || s.startsWith('cli:') || s.startsWith('desktop:')) return s;
    return `http:${s}`;
  }

  function activeChannel() {
    let mode = 'http';
    if (local.activeTab === 'identify') mode = local.identMode;
    else if (local.activeTab === 'probe') mode = local.probeMode;
    else if (local.activeTab === 'specific') mode = local.specificMode;
    if (mode === 'cli') {
      const sel = local.activeTab === 'probe' ? $('fp-cli-select') : (local.activeTab === 'specific' ? $('fp-spec-cli-select') : $('fp-id-cli-select'));
      const cli = (sel?.value || (local.activeTab === 'probe' ? local.probeCli : (local.activeTab === 'specific' ? local.specificCli : local.identCli)) || 'codex').trim().toLowerCase();
      const optText = sel?.selectedOptions?.[0]?.textContent?.replace(/\s*\([^)]*\)\s*$/, '').trim();
      return { key: `cli:${cli}`, label: `CLI · ${optText || cli}` };
    }
    if (mode === 'desktop') {
      const sel = $('fp-desk-client');
      const client = (sel?.value || local.deskClient || 'antigravity').trim().toLowerCase();
      const optText = sel?.selectedOptions?.[0]?.textContent?.trim();
      return { key: `desktop:${client}`, label: `桌面端 · ${optText || client}` };
    }
    const cur = activeProvider();
    if (cur) return { key: `http:custom:${cur.id}`, label: cur.name };
    return { key: 'http:custom', label: '未配置接口' };
  }

  function channelGroups(ident = local.data?.identification) {
    const ch = activeChannel().key;
    return (ident?.groups || []).filter((g) => normalizeGroupChannel(g.channel) === ch);
  }

  function currentGroupModel() {
    const ch = activeChannel().key;
    const groups = channelGroups();
    const savedGid = local.selectedGroupByChannel[ch] || '';
    const grp = groups.find((g) => g.id === savedGid) || groups[0] || null;
    const models = grp?.models || [];
    const savedMid = local.selectedModelByChannel[`${ch}::${grp?.id || ''}`] || '';
    const mdl = models.find((m) => m.id === savedMid) || models[0] || null;
    return { ch, groups, grp, mdl };
  }

  function applyGroupModelInputs(mdl) {
    if (!mdl || !mdl.name) return;
    if ($('fp-id-model')) $('fp-id-model').value = mdl.name;
    if ($('fp-model-input')) $('fp-model-input').value = mdl.name;
    if ($('fp-spec-model')) {
      $('fp-spec-model').value = mdl.name;
      renderSpecificProfileBanner();
    }
  }

  function syncChannelView() {
    if (window.BenchService) return window.BenchService.providerChanged(activeProvider(), local.providers);
    syncGroupControls(local.data?.identification);
    if (local.data) {
      renderIdentResult(local.data.identification);
      renderProbeResult(local.data.probeRuns, local.data.probeBaselines);
      renderSpecificResult(local.data.identification);
    }
  }

  function syncGroupControls(ident) {
    const { key: ch, label: chLabel } = activeChannel();
    const groups = channelGroups(ident);
    let gid = local.selectedGroupByChannel[ch] || '';
    if (!groups.some((g) => g.id === gid)) {
      gid = groups[0]?.id || '';
    }
    local.selectedGroupByChannel[ch] = gid;
    local.selectedGroupId = gid;

    const activeGrp = groups.find((g) => g.id === gid) || null;
    const models = activeGrp?.models || [];
    const mMemKey = `${ch}::${gid}`;
    let mid = local.selectedModelByChannel[mMemKey] || '';
    if (!models.some((m) => m.id === mid)) {
      mid = models[0]?.id || '';
    }
    local.selectedModelByChannel[mMemKey] = mid;
    local.selectedGroupModelId = mid;
    const activeMdl = models.find((m) => m.id === mid) || null;

    const gSel = $('fp-group-select');
    if (gSel) {
      const gSig = `${ch}::` + groups.map((g) => `${g.id}:${g.name}:${(g.models || []).length}`).join('|');
      if (gSel.dataset.sig !== gSig) {
        gSel.dataset.sig = gSig;
        gSel.innerHTML = groups.length
          ? groups.map((g) => `<option value="${esc(g.id)}">${esc(g.name)} (${(g.models || []).length})</option>`).join('')
          : '<option value="">暂无分组</option>';
      }
      gSel.disabled = !groups.length;
      gSel.value = gid || '';
      window.BenchSelect?.refresh(gSel);
    }

    const mSel = $('fp-group-model-select');
    if (mSel) {
      const mSig = `${ch}::${gid}::` + models.map((m) => `${m.id}:${m.name}:${Boolean(m.snapshot)}`).join('|');
      if (mSel.dataset.sig !== mSig) {
        mSel.dataset.sig = mSig;
        mSel.innerHTML = models.length
          ? models.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}${m.snapshot ? ' · 快照' : ''}</option>`).join('')
          : '<option value="">暂无模型</option>';
      }
      mSel.disabled = !models.length;
      mSel.value = mid || '';
      window.BenchSelect?.refresh(mSel);
    }

    const snapTotal = groups.reduce((acc, g) => acc + (g.models || []).filter((m) => m.snapshot).length, 0);
    const togBtn = $('fp-group-toggle-btn');
    if (togBtn) {
      togBtn.textContent = snapTotal > 0 ? `分组快照 (${snapTotal})` : '分组快照';
      togBtn.setAttribute('aria-expanded', String(local.groupDrawerOpen));
    }
    const chBadge = $('fp-group-channel-badge');
    if (chBadge) chBadge.textContent = chLabel;
    const newGroupInput = $('fp-new-group-input');
    if (newGroupInput) {
      newGroupInput.placeholder = `在「${chLabel}」下新增分组（如 官方订阅 / 主力组）`;
    }
    const drawer = $('fp-group-drawer');
    if (drawer) drawer.classList.toggle('hidden', !local.groupDrawerOpen);

    const newModelBtn = $('fp-new-model-submit');
    if (newModelBtn) newModelBtn.disabled = !activeGrp;
    const newModelInput = $('fp-new-model-input');
    if (newModelInput) {
      newModelInput.disabled = !activeGrp;
      newModelInput.placeholder = activeGrp
        ? `在「${activeGrp.name}」下新增模型（如 deepseek-v4.1-flash-1214）`
        : `请先在「${chLabel}」下创建分组后再新增模型`;
    }

    const listEl = $('fp-group-list');
    if (listEl) {
      listEl.innerHTML = groups.length ? groups.map((g) => {
        const isCurG = g.id === activeGrp?.id;
        const mHtml = (g.models || []).map((m) => {
          const isCurM = isCurG && m.id === activeMdl?.id;
          const snap = m.snapshot;
          const base = m.probeBaseline;
          const snapBadge = snap
            ? `<span class="fp-badge" data-tone="ok" title="${esc(snap.savedAt || snap.timestamp || '')}">快照：${esc(snap.top1Model || snap.claimedModel || '已存')}</span>`
            : '<span class="fp-badge" data-tone="muted">暂无快照</span>';
          const baseBadge = base
            ? `<span class="fp-badge" data-tone="accent">基线 ${base.capabilityScore ?? '—'} 分</span>`
            : '';
          return `
            <div class="fp-group-model-row" data-group-id="${esc(g.id)}" data-group-model-id="${esc(m.id)}" data-active="${String(isCurM)}" tabindex="0">
              <div class="fp-group-model-meta">
                <span class="fp-group-model-name" title="${esc(m.name)}">${esc(m.name)}</span>
                <div class="fp-row-actions">${snapBadge}${baseBadge}</div>
              </div>
              <button type="button" class="fp-mini-btn" data-del-group-id="${esc(g.id)}" data-del-model-id="${esc(m.id)}">移除</button>
            </div>`;
        }).join('') || '<span class="muted-label">该分组下暂无模型，可在上方新增</span>';
        return `
          <div class="fp-group-card" data-active="${String(isCurG)}">
            <div class="fp-group-card-head">
              <strong>${esc(g.name)} <span class="muted-label">(${(g.models || []).length} 模型)</span></strong>
              <button type="button" class="fp-mini-btn" data-del-group="${esc(g.id)}">删除分组</button>
            </div>
            <div class="fp-group-models">${mHtml}</div>
          </div>`;
      }).join('') : `<span class="muted-label">当前渠道「${esc(chLabel)}」尚未创建分组，请点击「+ 新增分组」创建分组及模型。</span>`;
    }
  }

  function buildThreeQuestionData(row) {
    const S = fpState();
    const ev = S?.getState?.().activeEvent || null;
    const res = ev?.resolution || null;
    const rk = rowKey(row);
    const evMatchesRow = Boolean(
      ev?.eventRef && (
        ev.eventRef.agentKey === row.agent
        && (ev.eventRef.channelHint === 'unknown' || ev.eventRef.channelHint === row.channel)
      )
    );
    const summary = (evMatchesRow && res?.summary) ? res.summary : null;
    const observed = summary?.observed || (() => {
      const parts = [];
      if (row.observedModel && row.observedModel !== '未上报') {
        if (row.declaredModel && row.declaredModel !== '未配置' && row.declaredModel !== row.observedModel) {
          parts.push(`声明 ${row.declaredModel}，实际观察到 ${row.observedModel}`);
        } else {
          parts.push(`观察到模型 ${row.observedModel}`);
        }
      } else {
        parts.push('当前暂无模型上报记录');
      }
      if (row.identityState === 'mismatch') parts.push('标识不一致');
      if (row.drift?.status === 'drifted') parts.push(`吞吐下降漂移 (PH ${row.drift.stat})`);
      else if (row.riskLevel === 'degraded' || row.riskLevel === 'watch') parts.push(`${row.riskLabel}（风险 ${row.riskScore}）`);
      return parts.join(' · ');
    })();
    const hasL0Base = row.tpsMedian != null || (row.drift?.samples || 0) > 0;
    const baselineOrigin = summary?.baselineOrigin || (
      hasL0Base
        ? `基于本机 L0 历史观测基线（中位 ${fmtNum(row.tpsMedian, ' tok/s')}）· 尚无同渠道主动评测可信基线`
        : '暂无本机 L0 基线 · 本次仅作单点观测'
    );
    const missingEvidence = Array.isArray(summary?.missingEvidence) && summary.missingEvidence.length
      ? summary.missingEvidence
      : [
          '尚无同条件主动数值与能力证据（被动日志仅提供 L0 观测线索）',
          '尚未确认与监控会话同一上游渠道',
        ];
    const instances = (evMatchesRow && Array.isArray(res?.instances) && res.instances.length > 1) ? res.instances : [];
    return { observed, baselineOrigin, missingEvidence, instances, activeRowKey: rk, eventStatus: evMatchesRow ? (res?.status || 'active') : null };
  }

  function renderDetail(row) {
    const panel = $('fp-detail-panel');
    if (!panel) return;
    if (!row) {
      panel.classList.add('hidden');
      return;
    }
    panel.classList.remove('hidden');
    const signalsHtml = (row.signals || []).map((sig) => `
      <div class="fp-signal-box" data-status="${esc(sig.status)}">
        <span class="fp-signal-k">${esc(sig.label)}</span>
        <span class="fp-signal-v num">${esc(sig.value)}</span>
        <span class="fp-signal-d">${esc(sig.detail)}</span>
      </div>
    `).join('') || '<p class="muted-label">该 Agent 当前暂无活跃会话日志，仅显示配置摘要。</p>';

    const threeQ = buildThreeQuestionData(row);
    const instancesHtml = threeQ.instances.length ? `
      <div class="sa-passive-instances" role="group" aria-label="切换同 Agent 候选实例">
        <span class="muted-label">检测到多个实例，请确认核查对象：</span>
        ${threeQ.instances.map((inst) => `
          <button type="button" class="fp-mini-btn sa-instance-chip" data-fp-pick-instance="${esc(inst.rowKey)}" aria-pressed="${String(inst.rowKey === threeQ.activeRowKey)}">
            ${esc(inst.channel === 'desktop' ? '桌面端' : 'CLI')}${inst.observedModel ? ' · ' + esc(inst.observedModel) : ''}${inst.runtimeActive ? ' · 运行中' : ''}
          </button>
        `).join('')}
      </div>
    ` : '';
    const threeQHtml = `
      <div class="sa-passive-3q" aria-label="异常三问摘要">
        <div class="sa-passive-q">
          <span class="sa-passive-q-label">观察到什么</span>
          <p>${esc(threeQ.observed)}</p>
        </div>
        <div class="sa-passive-q">
          <span class="sa-passive-q-label">对照来自哪里</span>
          <p>${esc(threeQ.baselineOrigin)}</p>
        </div>
        <div class="sa-passive-q">
          <span class="sa-passive-q-label">还缺什么</span>
          <ul>${threeQ.missingEvidence.map((item) => `<li>${esc(item)}</li>`).join('')}</ul>
        </div>
      </div>
    `;

    const kindTag = row.kind ? ` (${esc(row.kind)})` : '';
    const offlineDis = isOfflineInstalled() ? ' disabled title="离线安装模式不发起主动采样"' : '';
    panel.innerHTML = `
      <div class="fp-detail-head">
        <div>
          <strong>${esc(row.name)}${kindTag} · L0 监测</strong>
        </div>
        <div class="fp-row-actions">
          <span class="fp-badge" data-tone="${riskTone(row.riskLevel)}">${esc(row.riskLabel)} · 风险 ${row.riskScore}</span>
          <button type="button" class="soft-btn primary sa-compact-btn" data-fp-confirm-target="${esc(row.agent)}" data-fp-channel="${esc(row.channel || '')}"${offlineDis}>确认检测对象 →</button>
        </div>
      </div>
      ${instancesHtml}
      ${threeQHtml}
      <div class="fp-signal-grid">${signalsHtml}</div>
    `;
    panel.querySelectorAll('[data-fp-pick-instance]').forEach((btn) => {
      btn.addEventListener('click', () => selectMatrixRow(btn.dataset.fpPickInstance));
    });
  }

  function fpState() {
    return window.BenchFingerprintState || null;
  }

  function clearPassiveFilter() {
    local.filter = 'all';
    local.search = '';
    document.querySelectorAll('#fp-filter-bar [data-fp-filter]').forEach((b) => {
      b.setAttribute('aria-selected', String(b.dataset.fpFilter === 'all'));
    });
    const searchEl = $('fp-search-input');
    if (searchEl) searchEl.value = '';
    updateSegPill($('fp-filter-bar'), false);
    if (local.data) renderMatrix(local.data.rows);
  }

  function renderPassiveFilterHint(sel) {
    let box = $('fp-passive-filter-hint');
    if (!box) {
      const wrap = $('fp-matrix-pill')?.parentElement;
      if (wrap?.parentElement) {
        box = document.createElement('div');
        box.id = 'fp-passive-filter-hint';
        box.className = 'sa-passive-filter-hint';
        box.setAttribute('role', 'status');
        box.setAttribute('aria-live', 'polite');
        wrap.parentElement.insertBefore(box, wrap);
      }
    }
    if (!box) return;
    if (!sel?.hiddenByFilter) {
      box.hidden = true;
      box.replaceChildren();
      return;
    }
    const label = sel.hiddenRow?.name
      ? `${sel.hiddenRow.name}${sel.hiddenRow.kind ? ' (' + sel.hiddenRow.kind + ')' : ''}`
      : (sel.targetKey || '目标对象');
    box.hidden = false;
    box.innerHTML = `
      <span>目标对象 <strong>${esc(label)}</strong> 已被当前筛选条件隐藏，未自动切换至其他行。</span>
      <button type="button" id="fp-clear-passive-filter" class="fp-mini-btn">一键清除筛选定位</button>
    `;
    const btn = $('fp-clear-passive-filter');
    if (btn) btn.onclick = () => clearPassiveFilter();
  }

  function renderMatrix(rows) {
    const tbody = $('fp-l0-tbody');
    if (!tbody) return;
    const S = fpState();
    const installedRows = S ? S.installedL0Rows(rows) : installedL0Rows(rows);
    const list = S ? S.filterPassiveRows(rows, local.filter, local.search) : filteredRows(rows);
    const countEl = $('fp-l0-count');
    if (countEl) countEl.textContent = `${list.length} / ${installedRows.length} 个已安装`;

    const st = S ? S.getState() : null;
    const target = st?.selectedPassiveRowKey || st?.activeEvent || local.selectedAgent || null;
    let sel;
    if (S) {
      sel = S.resolvePassiveRowSelection(rows, local.filter, local.search, target);
      if (sel.found) {
        local.selectedAgent = sel.rowKey;
        if (st?.selectedPassiveRowKey !== sel.rowKey) S.setSelectedPassiveRowKey(sel.rowKey);
      }
      renderPassiveFilterHint(sel);
    } else {
      const matchesSelected = (r) => rowKey(r) === local.selectedAgent || r.agent === local.selectedAgent;
      if (!local.selectedAgent) {
        local.selectedAgent = (list[0] && rowKey(list[0])) || null;
      } else if (list.some(matchesSelected) && !list.some((r) => rowKey(r) === local.selectedAgent)) {
        const matched = list.find(matchesSelected);
        if (matched) local.selectedAgent = rowKey(matched);
      }
      const hidden = Boolean(local.selectedAgent && !list.some(matchesSelected) && installedRows.some(matchesSelected));
      sel = {
        found: Boolean(local.selectedAgent && list.some((r) => rowKey(r) === local.selectedAgent)),
        rowKey: local.selectedAgent,
        row: list.find((r) => rowKey(r) === local.selectedAgent) || null,
        hiddenByFilter: hidden,
        targetKey: local.selectedAgent,
      };
      renderPassiveFilterHint(sel);
    }

    const activeRowKey = sel.found ? sel.rowKey : null;
    const emptyMsg = installedRows.length === 0
      ? '本机暂未检测到已安装的桌面端 Agent 或 CLI'
      : '当前筛选范围内暂无匹配项';

    tbody.innerHTML = list.map((r) => {
      const rk = rowKey(r);
      const isSelected = Boolean(activeRowKey && rk === activeRowKey);
      const phTxt = r.drift && r.drift.status === 'drifted'
        ? `下降漂移 (PH ${r.drift.stat})`
        : (r.tps != null ? `${Number(r.tps).toFixed(1)} tok/s` : '—');
      const lastCacheVal = r.lastCacheHitRate ?? r.cacheHitRate;
      const cacheTxt = lastCacheVal != null ? `缓存 ${fmtPct(lastCacheVal)}` : '缓存 —';
      const cacheTitle = lastCacheVal != null
        ? `最近一次调用缓存 ${fmtPct(lastCacheVal)}` + (r.avgCacheHitRate != null ? ` · 会话平均 ${fmtPct(r.avgCacheHitRate)}` : '')
        : '暂无缓存统计';
      const effortTxt = r.effort && r.effort !== '未配置' ? `档位 ${r.effort}` : '档位 —';
      const brandHtml = window.BenchIcons?.html(r.agent, r.channel || 'auto') || '';
      const kindLabel = r.channel === 'desktop' ? '桌面端' : (r.channel === 'cli' ? 'CLI' : (r.kind || 'CLI'));
      return `
        <tr data-fp-agent="${esc(r.agent)}" data-fp-row="${esc(rk)}" data-fp-channel="${esc(r.channel || '')}" data-selected="${String(isSelected)}" tabindex="0">
          <td>
            <div class="fp-model-main"><span class="brand-name">${brandHtml}${esc(r.name)}</span></div>
            <div class="fp-model-sub">${esc(kindLabel)} · ${r.sessionCount} 会话</div>
          </td>
          <td>
            <div class="fp-model-pair">
              <span class="fp-model-main" title="${esc(r.observedModel)}">${esc(r.observedModel)}</span>
              <span class="fp-model-sub" title="声明：${esc(r.declaredModel)} · 上游：${esc(r.provider)}">声明 ${esc(r.declaredModel)} · ${esc(r.provider)}</span>
            </div>
          </td>
          <td><span class="fp-badge" data-tone="${identityTone(r.identityState)}">${esc(r.identityLabel)}</span></td>
          <td class="num">
            <div title="${esc(cacheTitle)}">${esc(cacheTxt)}</div>
            <div class="fp-model-sub">${esc(effortTxt)}</div>
          </td>
          <td class="num">
            <div>${esc(phTxt)}</div>
            <div class="fp-model-sub">基线中位 ${fmtNum(r.tpsMedian, ' tok/s')}</div>
          </td>
          <td><span class="fp-badge" data-tone="${riskTone(r.riskLevel)}">${esc(r.riskLabel)} (${r.riskScore})</span></td>
          <td>
            <div class="fp-row-actions">
              <button type="button" class="fp-mini-btn" data-fp-fill="${esc(r.agent)}" data-fp-channel="${esc(r.channel || '')}">带入检测</button>
            </div>
          </td>
        </tr>
      `;
    }).join('') || `<tr><td colspan="7" class="muted-label" style="text-align:center;padding:18px">${emptyMsg}</td></tr>`;

    const selectedRow = sel.found ? (sel.row || list.find((r) => rowKey(r) === activeRowKey) || null) : null;
    renderDetail(selectedRow);
    updateMatrixPill(true);
    requestAnimationFrame(() => updateMatrixPill(true));
  }

  function updateMatrixPill(immediate = false) {
    const pill = $('fp-matrix-pill');
    const tbody = $('fp-l0-tbody');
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
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
    const firstPaint = pill.dataset.positioned !== 'true';
    const snap = immediate || firstPaint || reduced;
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

  function selectMatrixRow(rk) {
    if (!rk) return;
    const changed = local.selectedAgent !== rk;
    local.selectedAgent = rk;
    fpState()?.setSelectedPassiveRowKey(rk);
    renderPassiveFilterHint(null);
    const tbody = $('fp-l0-tbody');
    if (tbody) {
      let targetRow = null;
      tbody.querySelectorAll('tr[data-fp-agent]').forEach((tr) => {
        const key = tr.dataset.fpRow || tr.dataset.fpAgent;
        const isSel = key === rk;
        tr.dataset.selected = String(isSel);
        if (isSel) targetRow = tr;
      });
      if (targetRow) {
        updateMatrixPill(!changed);
        const wrap = tbody.closest('.fp-matrix-wrap');
        const thead = tbody.closest('table')?.querySelector('thead');
        if (wrap && wrap.scrollHeight > wrap.clientHeight) {
          const headH = thead ? thead.offsetHeight : 0;
          const wrapRect = wrap.getBoundingClientRect();
          const rowRect = targetRow.getBoundingClientRect();
          const top = rowRect.top - wrapRect.top - wrap.clientTop + wrap.scrollTop;
          const bottom = top + rowRect.height;
          if (top < wrap.scrollTop + headH) {
            wrap.scrollTop = Math.max(0, top - headH);
          } else if (bottom > wrap.scrollTop + wrap.clientHeight) {
            wrap.scrollTop = bottom - wrap.clientHeight;
          }
        }
      }
    }
    const rows = Array.isArray(local.data?.rows) ? local.data.rows : [];
    const selectedRow = rows.find((r) => rowKey(r) === rk) || null;
    renderDetail(selectedRow);
  }

  function isOfflineInstalled() {
    return Boolean(local.data?.installed && !local.data?.useLiveHost);
  }

  function renderDesktopHarvestPanel(desk) {
    if (!desk) return;
    const installedMode = isOfflineInstalled();
    const sel = $('fp-desk-client');
    if (sel && Array.isArray(desk.clients)) {
      const sig = desk.clients.map((c) => c.key).join('|');
      if (sel.dataset.sig !== sig) {
        sel.dataset.sig = sig;
        sel.innerHTML = desk.clients.map((c) => `<option value="${esc(c.key)}">${esc(c.label)}</option>`).join('');
      }
      if (desk.clients.some((c) => c.key === local.deskClient)) sel.value = local.deskClient;
    }
    const badge = $('fp-desk-session-badge');
    if (badge) {
      badge.textContent = installedMode
        ? '安装版离线 · 桌面回采不可用'
        : `会话 #${desk.sessionCode || '—'} · ${desk.roundsHarvested || 0} 轮 / ${desk.totalSamples || 0} 样本`;
    }
    const pbox = $('fp-desk-prompt-box');
    const pack = desk.promptPack || {};
    if ($('fp-desk-pack-mode')) $('fp-desk-pack-mode').value = local.deskPackMode;
    if (pbox) {
      if (installedMode) {
        pbox.value = '';
      } else if (local.deskPackMode === 'dubias') {
        pbox.value = pack.dubiasAllPrompt || pack.dubiasPrompt || '';
      } else if (local.deskPackMode === 'batch') {
        pbox.value = pack.batchPrompt || '';
      } else {
        pbox.value = pack.singleTurnPrompt || '';
      }
    }
  }



  function setProviderOpen(open, restore = false) {
    const toggle = $('fp-provider-toggle');
    const bar = $('fp-provider-bar');
    const drawer = $('fp-provider-drawer');
    if (!toggle || !drawer) return;
    if (open && !local.providers.length) {
      openProviderModal('');
      return;
    }
    toggle.setAttribute('aria-expanded', String(open));
    if (bar) bar.dataset.open = String(open);
    drawer.hidden = !open;
    if (open) {
      drawer.scrollTop = 0;
      $('fp-provider-card').scrollIntoView({block:'nearest', behavior:'instant'});
      (drawer.querySelector('[aria-pressed=true]') || drawer.querySelector('button'))?.focus();
    } else if (restore) {
      toggle.focus({ preventScroll: true });
    }
  }

  function syncProviderLock() {
    const busy = local.fetchingModels || local.running || local.identRunning || local.specificRunning || local.progress.active || local.providerBusy;
    if (busy && $('fp-provider-drawer') && !$('fp-provider-drawer').hidden) setProviderOpen(false);
    if ($('fp-provider-toggle')) $('fp-provider-toggle').disabled = !!busy;
    if ($('fp-provider-chevron-btn')) $('fp-provider-chevron-btn').disabled = !!busy;
    if ($('fp-provider-settings-btn')) $('fp-provider-settings-btn').disabled = !!busy;
    if ($('fp-set-save')) $('fp-set-save').disabled = !!local.providerBusy || !($('fp-set-endpoint')?.value || '').trim();
    if ($('fp-set-delete')) $('fp-set-delete').disabled = !!local.providerBusy;
  }

  function setProviderUnlockedVisual(unlocked) {
    local.providerUnlocked = Boolean(unlocked);
    renderProviderUI();
  }

  function renderProviderUI() {
    const cur = local.providerUnlocked ? null : activeProvider();
    const nameEl = $('fp-provider-name');
    const subEl = $('fp-provider-sub');
    const toggle = $('fp-provider-toggle');
    const drawer = $('fp-provider-drawer');
    if (local.providerUnlocked) {
      if (nameEl) nameEl.textContent = '请选择本次检测渠道（未锁定）';
      if (subEl) {
        subEl.textContent = '请先显式选定渠道，不自动沿用上次账号';
        subEl.title = '';
      }
      if (toggle) toggle.setAttribute('aria-label', '请选择本次检测渠道（当前未锁定）');
    } else {
      if (nameEl) nameEl.textContent = cur ? cur.name : '未配置接口';
      if (subEl) {
        const subText = cur ? `${cur.endpoint}${cur.hasKey ? ' · 已配 Key' : ''}` : '点击右侧设置添加';
        subEl.textContent = subText;
        subEl.title = cur ? cur.endpoint : '';
      }
      if (toggle) {
        toggle.setAttribute('aria-label', cur ? `切换自定义 API 配置，当前 ${cur.name}` : '未配置自定义 API，点击设置添加');
      }
    }
    if (drawer) {
      const checkSvg = '<svg aria-hidden="true" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m3 8 3.5 3.5 6.5-7"/></svg>';
      const rows = local.providers.map((p) => (
        `<button type="button" data-provider-id="${esc(p.id)}" aria-pressed="${String(!local.providerUnlocked && p.id === local.activeProviderId)}" title="${esc(p.endpoint)}">${esc(p.name)}${checkSvg}</button>`
      )).join('');
      drawer.innerHTML = `${rows}<button type="button" class="fp-provider-add-row" data-provider-action="new">+ 新增 / 管理接口</button>`;
    }
    syncProviderLock();
  }

  function applyCustomProvidersPayload(payload) {
    if (!payload || typeof payload !== 'object') return;
    local.providers = Array.isArray(payload.profiles) ? payload.profiles : [];
    const nextActive = String(payload.activeId || '');
    local.activeProviderId = local.providers.some((p) => p.id === nextActive)
      ? nextActive
      : '';
    renderProviderUI();
  }

  function httpConfig() {
    if (local.providerBusy) throw new Error('正在保存自定义配置，请稍候');
    const cur = activeProvider();
    if (!cur) {
      if (local.data?.useLiveHost) {
        openProviderModal('');
        throw new Error('请先设置自定义接口地址与 Key');
      }
      return { providerId: '' };
    }
    return { providerId: cur.id };
  }

  function populateProviderModalForm() {
    const editing = local.providers.find((p) => p.id === local.editingProviderId) || null;
    if (!local.providerBusy) local.editingRevision = editing?.revision || '';
    const tabsEl = $('fp-set-tabs');
    if (tabsEl) {
      const pills = local.providers.map((p) => (
        `<button type="button" class="fp-set-tab" role="tab" data-edit-id="${esc(p.id)}" aria-selected="${String(p.id === local.editingProviderId)}">${esc(p.name)}</button>`
      )).join('');
      tabsEl.innerHTML = `${pills}<button type="button" class="fp-set-tab fp-set-tab-new" role="tab" data-edit-id="" aria-selected="${String(!editing)}">+ 新建配置</button>`;
    }
    if ($('fp-set-name')) $('fp-set-name').value = editing ? editing.name : '';
    if ($('fp-set-endpoint')) $('fp-set-endpoint').value = editing ? editing.endpoint : '';
    if ($('fp-set-key')) {
      $('fp-set-key').value = '';
      $('fp-set-key').placeholder = (editing && editing.hasKey && !local.clearKeyFlag)
        ? '地址不变可留空；换地址或端口须重填或清除密钥'
        : '无需密钥时可留空';
    }
    const clearBtn = $('fp-set-clear-key');
    if (clearBtn) {
      const showClear = Boolean(editing && editing.hasKey && !local.clearKeyFlag);
      clearBtn.classList.toggle('hidden', !showClear);
    }
    if ($('fp-set-delete')) $('fp-set-delete').classList.toggle('hidden', !editing);
    if ($('fp-set-note')) {
      $('fp-set-note').textContent = local.providerBusy
        ? '正在保存…'
        : local.clearKeyFlag
          ? '保存后将清除该配置已存的 API Key'
          : local.data?.useLiveHost
            ? '配置名称与地址保存至本机，API Key 安全存入 Windows 凭据管理器'
            : '离线演示模式：配置仅在当前会话生效';
    }
    syncProviderLock();
  }

  function openProviderModal(editId) {
    if ($('fp-provider-drawer') && !$('fp-provider-drawer').hidden) setProviderOpen(false);
    local.providerModalOrigin = document.activeElement;
    local.providerModalOpen = true;
    local.clearKeyFlag = false;
    local.editingProviderId = editId !== undefined ? editId : (local.activeProviderId || '');
    populateProviderModalForm();
    const modal = $('fp-provider-modal');
    if (modal) modal.hidden = false;
    ($('fp-set-endpoint') || $('fp-set-name'))?.focus({ preventScroll: true });
  }

  function closeProviderModal() {
    local.providerModalOpen = false;
    local.clearKeyFlag = false;
    const modal = $('fp-provider-modal');
    if (modal) modal.hidden = true;
    if ($('fp-set-key')) $('fp-set-key').value = '';
    const origin = local.providerModalOrigin;
    local.providerModalOrigin = null;
    if (origin && origin.isConnected && typeof origin.focus === 'function') origin.focus({ preventScroll: true });
    else $('fp-provider-settings-btn')?.focus({ preventScroll: true });
  }

  function resetFetchedModelPickers() {
    for (const [scope, prefix] of [['identify', 'fp-id'], ['probe', 'fp-probe']]) {
      local.fetchedModels[scope] = [];
      $(prefix + '-model-picker')?.replaceChildren();
      if ($(prefix + '-models-count')) $(prefix + '-models-count').textContent = '';
    }
  }

  async function saveProviderModal() {
    if (local.providerBusy) return;
    const endpoint = ($('fp-set-endpoint')?.value || '').trim();
    if (!endpoint) {
      local.onToast('请填写接口地址或端口号');
      $('fp-set-endpoint')?.focus();
      return;
    }
    const name = ($('fp-set-name')?.value || '').trim();
    const apiKey = ($('fp-set-key')?.value || '').trim();
    local.providerBusy = true;
    populateProviderModalForm();
    try {
      const body = await apiPost('/api/fingerprint/custom', {
        action: 'save',
        id: local.editingProviderId,
        expectedRevision: local.editingRevision,
        name,
        endpoint,
        apiKey,
        clearKey: local.clearKeyFlag,
      });
      local.providerUnlocked = false;
      applyCustomProvidersPayload(body);
      resetFetchedModelPickers();
      closeProviderModal();
      syncFormVisibility();
      syncChannelView();
      local.onToast(`已保存并启用「${body.profile?.name || '自定义接口'}」`);
    } catch (e) {
      local.onToast(e.message);
    } finally {
      local.providerBusy = false;
      if (local.providerModalOpen) populateProviderModalForm();
      syncProviderLock();
    }
  }

  async function deleteProviderModal() {
    if (local.providerBusy || !local.editingProviderId) return;
    local.providerBusy = true;
    populateProviderModalForm();
    try {
      const body = await apiPost('/api/fingerprint/custom', {
        action: 'delete',
        id: local.editingProviderId,
        expectedRevision: local.editingRevision,
      });
      applyCustomProvidersPayload(body);
      resetFetchedModelPickers();
      local.editingProviderId = local.activeProviderId || '';
      local.clearKeyFlag = false;
      syncFormVisibility();
      syncChannelView();
      local.onToast('已删除该自定义配置');
      if (local.providers.length) populateProviderModalForm();
      else closeProviderModal();
    } catch (e) {
      local.onToast(e.message);
    } finally {
      local.providerBusy = false;
      if (local.providerModalOpen) populateProviderModalForm();
      syncProviderLock();
    }
  }

  async function selectProviderById(nextId) {
    if ($('fp-provider-toggle')?.disabled || local.providerBusy) return;
    local.providerUnlocked = false;
    const prevId = local.activeProviderId;
    if (prevId !== nextId) {
      for (const [scope, field, mode] of [
        ['identify', 'fp-id-model', local.identMode],
        ['probe', 'fp-model-input', local.probeMode],
      ]) {
        const input = $(field);
        if (input && mode === 'http') {
          if (prevId) {
            local.providerModels[prevId] = local.providerModels[prevId] || {};
            local.providerModels[prevId][scope] = input.value;
          }
          input.value = local.providerModels[nextId]?.[scope] ?? (local.data?.useLiveHost ? '' : input.defaultValue);
        }
      }
      resetFetchedModelPickers();
      local.providerBusy = true;
      syncProviderLock();
      try {
        const selected = local.providers.find(p => p.id === nextId);
        const body = await apiPost('/api/fingerprint/custom', {
          action: 'select', id: nextId, expectedRevision: selected?.revision || '',
        });
        applyCustomProvidersPayload(body);
      } catch (e) {
        local.onToast(e.message);
      } finally {
        local.providerBusy = false;
        syncProviderLock();
      }
    }
    setProviderOpen(false, true);
    syncFormVisibility();
    syncChannelView();
  }

  function bindProvider() {
    const card = $('fp-provider-card');
    const drawer = $('fp-provider-drawer');
    const toggleDrawer = () => setProviderOpen(drawer.hidden);
    $('fp-provider-toggle')?.addEventListener('click', toggleDrawer);
    $('fp-provider-chevron-btn')?.addEventListener('click', toggleDrawer);
    $('fp-provider-settings-btn')?.addEventListener('click', (ev) => {
      ev.stopPropagation();
      openProviderModal();
    });
    drawer?.addEventListener('click', (ev) => {
      const addBtn = ev.target.closest('[data-provider-action=new]');
      if (addBtn) {
        openProviderModal('');
        return;
      }
      const row = ev.target.closest('[data-provider-id]');
      if (row) selectProviderById(row.dataset.providerId);
    });
    card?.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape' && !drawer.hidden) {
        ev.preventDefault();
        ev.stopPropagation();
        setProviderOpen(false, true);
      } else if (['ArrowDown', 'ArrowUp'].includes(ev.key)) {
        ev.preventDefault();
        if (drawer.hidden) setProviderOpen(true);
        else {
          const options = Array.from(drawer.querySelectorAll('button'));
          if (!options.length) return;
          const step = ev.key === 'ArrowDown' ? 1 : -1;
          options[(options.indexOf(document.activeElement) + step + options.length) % options.length].focus({ preventScroll: true });
        }
      }
    });
    const outside = (ev) => {
      if (drawer && !drawer.hidden && card && !card.contains(ev.target)) setProviderOpen(false);
    };
    document.addEventListener('pointerdown', outside, true);
    document.addEventListener('focusin', outside);

    // Settings modal events
    $('fp-set-tabs')?.addEventListener('click', (ev) => {
      const tab = ev.target.closest('[data-edit-id]');
      if (!tab) return;
      local.editingProviderId = tab.dataset.editId || '';
      local.clearKeyFlag = false;
      populateProviderModalForm();
    });
    $('fp-set-endpoint')?.addEventListener('input', () => syncProviderLock());
    $('fp-set-key')?.addEventListener('input', () => {
      if ($('fp-set-key').value.trim()) local.clearKeyFlag = false;
    });
    $('fp-set-clear-key')?.addEventListener('click', () => {
      local.clearKeyFlag = true;
      if ($('fp-set-key')) $('fp-set-key').value = '';
      populateProviderModalForm();
    });
    $('fp-set-save')?.addEventListener('click', saveProviderModal);
    $('fp-set-delete')?.addEventListener('click', deleteProviderModal);
    $('fp-set-cancel')?.addEventListener('click', closeProviderModal);
    $('fp-set-close')?.addEventListener('click', closeProviderModal);
    $('fp-provider-modal')?.addEventListener('click', (ev) => {
      if (ev.target === $('fp-provider-modal')) closeProviderModal();
    });
    $('fp-provider-modal')?.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') {
        ev.preventDefault();
        ev.stopPropagation();
        closeProviderModal();
      } else if (ev.key === 'Enter' && ev.target.matches('input')) {
        ev.preventDefault();
        saveProviderModal();
      }
    });
  }

  function updateSegPill(bar, immediate = false) {
    if (!bar) return;
    let pill = bar.querySelector(':scope > .fp-seg-pill');
    if (!pill) {
      pill = document.createElement('div');
      pill.className = 'fp-seg-pill';
      pill.setAttribute('aria-hidden', 'true');
      bar.prepend(pill);
    }
    const active = bar.querySelector('.fp-seg-btn[aria-selected="true"]');
    if (!active || bar.clientWidth === 0 || active.offsetWidth === 0) {
      pill.style.opacity = '0';
      return;
    }
    bar.dataset.slidingReady = 'true';
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
    const firstPaint = pill.dataset.positioned !== 'true';
    const snap = immediate || firstPaint || reduced;
    if (snap) pill.style.transition = 'none';
    pill.style.opacity = '1';
    pill.style.width = `${active.offsetWidth}px`;
    pill.style.height = `${active.offsetHeight}px`;
    pill.style.transform = `translate3d(${active.offsetLeft}px, ${active.offsetTop}px, 0)`;
    pill.dataset.positioned = 'true';
    if (snap) {
      void pill.offsetWidth;
      pill.style.transition = '';
    }
  }

  function syncAllSegPills(immediate = false) {
    const page = $('page-fingerprint');
    if (!page) return;
    page.querySelectorAll('.fp-seg-bar').forEach((bar) => updateSegPill(bar, immediate));
  }

  function setPaneVisible(el, visible) {
    if (!el) return;
    const wasHidden = el.classList.contains('hidden');
    el.classList.toggle('hidden', !visible);
    if (visible && wasHidden) {
      el.classList.remove('fp-pane-anim');
      void el.offsetWidth;
      el.classList.add('fp-pane-anim');
    }
  }

  function syncFormVisibility() {
    if (window.BenchService) return;
    syncProviderLock();
    const isLive = Boolean(local.data && local.data.useLiveHost);
    const installedMode = isOfflineInstalled();
    const fixtureMode = !isLive && !installedMode;
    const isIdentTab = local.activeTab === 'identify';
    const isProbeTab = local.activeTab === 'probe';
    const isSpecificTab = local.activeTab === 'specific';
    if (installedMode && local.identMode === 'desktop') local.identMode = 'http';
    if (installedMode && local.specificMode === 'desktop') local.specificMode = 'http';

    $('fp-tab-identify')?.setAttribute('aria-selected', String(isIdentTab));
    $('fp-tab-probe')?.setAttribute('aria-selected', String(isProbeTab));
    $('fp-tab-specific')?.setAttribute('aria-selected', String(isSpecificTab));
    setPaneVisible($('fp-pane-identify'), isIdentTab);
    setPaneVisible($('fp-pane-probe'), isProbeTab);
    setPaneVisible($('fp-pane-specific'), isSpecificTab);
    $('fp-bank-toggle-btn')?.setAttribute('aria-expanded', String(local.bankOpen));
    $('fp-bank-drawer')?.classList.toggle('hidden', !local.bankOpen);

    // Blind Identification controls
    const idHttp = local.identMode === 'http';
    const idCli = local.identMode === 'cli';
    const idDesk = local.identMode === 'desktop';
    const isDubias = local.identEngine === 'dubias';
    const showProfile = idDesk ? (local.deskPackMode !== 'dubias') : !isDubias;
    setPaneVisible($('fp-id-engine-field'), !idDesk);
    setPaneVisible($('fp-id-profile-field'), showProfile);
    $('fp-id-eng-dubias')?.setAttribute('aria-selected', String(isDubias));
    $('fp-id-eng-pamela')?.setAttribute('aria-selected', String(!isDubias));
    setPaneVisible($('fp-id-http-fields'), idHttp);
    setPaneVisible($('fp-id-cli-fields'), idCli);
    setPaneVisible($('fp-id-desktop-fields'), idDesk);
    $('fp-id-fetch-models')?.classList.toggle('hidden', !idHttp);
    $('fp-id-model-picker-wrap')?.classList.toggle('hidden', !idHttp || !local.fetchedModels.identify.length);
    $('fp-id-demo-wrap')?.classList.toggle('hidden', !fixtureMode || idDesk);
    $('fp-id-actions-default')?.classList.toggle('hidden', idDesk);
    $('fp-id-actions-desktop')?.classList.toggle('hidden', !idDesk);
    $('fp-id-mode-http')?.setAttribute('aria-selected', String(idHttp));
    $('fp-id-mode-cli')?.setAttribute('aria-selected', String(idCli));
    $('fp-id-mode-desktop')?.setAttribute('aria-selected', String(idDesk));
    const deskModeBtn = $('fp-id-mode-desktop');
    if (deskModeBtn) {
      deskModeBtn.disabled = installedMode;
      deskModeBtn.setAttribute('aria-disabled', String(installedMode));
      deskModeBtn.title = installedMode ? '安装版离线模式不执行桌面回采；请显式使用 --live 或 --demo' : '';
    }
    $('fp-id-prof-quick')?.setAttribute('aria-selected', String(local.identProfile === 'quick'));
    $('fp-id-prof-standard')?.setAttribute('aria-selected', String(local.identProfile === 'standard'));
    $('fp-id-prof-deep')?.setAttribute('aria-selected', String(local.identProfile === 'deep'));

    const canSix = isDubias && idHttp;
    const version = canSix && local.version;
    const splitFixture = $('fp-id-sim-select')?.querySelector('option[value="ds1214_split"]');
    if (splitFixture) {
      splitFixture.disabled = !(version || (canSix && local.six));
      splitFixture.hidden = splitFixture.disabled;
      if (splitFixture.disabled && splitFixture.selected) {
        $('fp-id-sim-select').value = local.identSim = 'ds1214_match';
      }
    }
    setPaneVisible($('fp-version-options'), version);
    setPaneVisible($('fp-id-tok-select')?.closest('.fp-field'), !version);
    $('fp-check-version')?.setAttribute('aria-selected', String(version));
    $('fp-check-field')?.classList.toggle('hidden', !canSix);
    const pair = $('fp-pair-ref');
    const showPair = canSix && local.six;
    setPaneVisible($('fp-pair-wrap'), showPair);
    setPaneVisible($('fp-six-extra-wrap'), showPair);
    if (showPair && pair) {
      const oldValue = pair.value;
      const choices = (local.data?.identification?.runs || []).filter(r =>
        r.profile==='six' && r.audit?.taskVersion && r.simulated===fixtureMode);
      const optionKey = choices.map(r=>r.id).join('/') + String(fixtureMode);
      if (pair.dataset.key !== optionKey) {
        pair.replaceChildren(new Option(fixtureMode?'使用离线样题':'使用新题',''));
        for (const r of choices) {
          pair.add(new Option([r.timestamp,r.claimedModel,r.protocol,r.id.slice(-5)].join(' · '),r.id));
        }
        pair.dataset.key = optionKey;
        if (choices.some(r=>r.id===oldValue)) pair.value = oldValue;
      }
      pair.disabled = local.identRunning || !choices.length;
    }
    $('fp-check-short')?.setAttribute('aria-selected',String(!local.six && !version));
    $('fp-check-six')?.setAttribute('aria-selected',String(local.six));
    const idBtn = $('fp-id-run-btn');
    if (idBtn) {
      idBtn.disabled = local.identRunning;
      idBtn.setAttribute('aria-busy', String(local.identRunning));
      idBtn.textContent = local.identRunning ? '采样与归因中…' : version ?
        (Number($('fp-version-budget').value) >= 30 ? '开始路由审计' : '开始版本精鉴') :
        (canSix && local.six ? '开始五项联检' : '执行模型身份盲测');
    }
    const deskHint = '安装版离线模式不执行桌面回采；请显式使用 --live 或 --demo';
    for (const id of ['fp-desk-client', 'fp-desk-pack-mode', 'fp-desk-prompt-box', 'fp-desk-copy-btn', 'fp-desk-reset-btn', 'fp-desk-paste-input', 'fp-desk-paste-btn']) {
      const el = $(id);
      if (!el) continue;
      el.disabled = installedMode;
      el.title = installedMode ? deskHint : '';
    }
    const deskHarvBtn = $('fp-desk-harvest-btn');
    if (deskHarvBtn) {
      deskHarvBtn.disabled = installedMode || local.deskBusy;
      deskHarvBtn.textContent = installedMode ? '安装版离线不可回采' : (local.deskBusy ? '正在回采…' : (fixtureMode ? '模拟日志回采' : '从日志回采'));
      deskHarvBtn.title = installedMode ? deskHint : '';
    }
    const deskBadge = $('fp-desk-session-badge');
    if (deskBadge && installedMode) deskBadge.textContent = '安装版离线 · 桌面回采不可用';

    // Degradation Probe controls
    const isHttp = local.probeMode === 'http';
    setPaneVisible($('fp-http-fields'), isHttp);
    setPaneVisible($('fp-cli-fields'), !isHttp);
    $('fp-probe-fetch-models')?.classList.toggle('hidden', !isHttp);
    $('fp-probe-model-picker-wrap')?.classList.toggle('hidden', !isHttp || !local.fetchedModels.probe.length);
    $('fp-demo-sim-wrap')?.classList.toggle('hidden', !fixtureMode);
    $('fp-mode-http')?.setAttribute('aria-selected', String(isHttp));
    $('fp-mode-cli')?.setAttribute('aria-selected', String(!isHttp));
    $('fp-suite-quick')?.setAttribute('aria-selected', String(local.probeSuite === 'quick'));
    $('fp-suite-full')?.setAttribute('aria-selected', String(local.probeSuite === 'full'));
    const pBtn = $('fp-run-btn');
    if (pBtn) {
      pBtn.disabled = local.running;
      pBtn.setAttribute('aria-busy', String(local.running));
      pBtn.textContent = local.running ? '探针执行中…' : '执行探针';
    }

    // Specific Verification Tab controls
    const spHttp = local.specificMode === 'http';
    const spCli = local.specificMode === 'cli';
    const spDesk = local.specificMode === 'desktop';
    setPaneVisible($('fp-spec-http-fields'), spHttp);
    setPaneVisible($('fp-spec-cli-fields'), spCli);
    setPaneVisible($('fp-spec-desktop-fields'), spDesk);
    $('fp-spec-options-wrap')?.classList.toggle('hidden', spDesk);
    $('fp-spec-actions-default')?.classList.toggle('hidden', spDesk);
    $('fp-spec-fetch-models')?.classList.toggle('hidden', !spHttp);
    $('fp-spec-model-picker-wrap')?.classList.toggle('hidden', !spHttp || !(local.fetchedModels.specific || []).length);
    $('fp-spec-sim-wrap')?.classList.toggle('hidden', !fixtureMode || spDesk);
    $('fp-spec-mode-http')?.setAttribute('aria-selected', String(spHttp));
    $('fp-spec-mode-cli')?.setAttribute('aria-selected', String(spCli));
    $('fp-spec-mode-desktop')?.setAttribute('aria-selected', String(spDesk));
    const spDeskBtn = $('fp-spec-mode-desktop');
    if (spDeskBtn) {
      spDeskBtn.disabled = installedMode;
      spDeskBtn.setAttribute('aria-disabled', String(installedMode));
    }
    const incMmOn = Boolean($('fp-spec-inc-mm')?.checked ?? true);
    const incPollOn = Boolean($('fp-spec-inc-poll')?.checked ?? true);
    setPaneVisible($('fp-spec-mm-sub'), incMmOn && !spCli);
    setPaneVisible($('fp-spec-poll-sub'), incPollOn && !spCli);
    const spBtn = $('fp-spec-run-btn');
    if (spBtn) {
      spBtn.disabled = local.specificRunning || (!incMmOn && !incPollOn);
      spBtn.setAttribute('aria-busy', String(local.specificRunning));
      spBtn.textContent = local.specificRunning ? '专项核验执行中…' : '执行专项核验';
    }
    renderSpecificProfileBanner();

    renderEtaBanners();
    renderProgressBox();
    syncGroupControls(local.data?.identification);
    syncAllSegPills(false);
  }

  function renderCliOptions(opts) {
    if (!Array.isArray(opts)) return;
    const sig = opts.map((o) => `${o.key}:${o.installed}`).join('|');
    const html = opts.map((o) => (
      `<option value="${esc(o.key)}">${esc(o.label)} (${o.installed ? '已安装' : '未检测到'})</option>`
    )).join('');

    for (const [selId, stateKey] of [['fp-cli-select', 'probeCli'], ['fp-id-cli-select', 'identCli'], ['fp-spec-cli-select', 'specificCli']]) {
      const sel = $(selId);
      if (!sel || sel.dataset.sig === sig) continue;
      const prev = sel.value || local[stateKey];
      sel.dataset.sig = sig;
      sel.innerHTML = html;
      if (opts.some((o) => o.key === prev)) sel.value = prev;
      local[stateKey] = sel.value;
    }
  }

  function renderBankDrawer() {
    const listEl = $('fp-bank-list');
    const metaEl = $('fp-bank-drawer-meta');
    if (!listEl) return;
    const ident = local.data?.identification || {};
    const summary = ident.bank || {};
    const status = ident.bankStatus || summary.dubiasStatus || {};
    if (metaEl) {
      metaEl.textContent = `Dubias 2026-12 (${summary.dubiasModels ?? 89} 旗舰) + Pamela ${summary.pamelaModels ?? 161} · 自收录 ${summary.customModels ?? 0} · 命中 ${local.bankTotalMatched} 项`;
    }
    const statusChip = $('fp-bank-status-chip');
    if (statusChip) {
      const src = status.sourceLabel || '内置官方库 (2026-12-22)';
      const sha = status.shortSha ? ` · SHA ${status.shortSha}` : '';
      const cnt = status.modelsCount ?? summary.dubiasModels ?? 89;
      statusChip.textContent = `Dubias 官方库：${src} · ${cnt} 旗舰${sha}`;
    }
    const rbBtn = $('fp-bank-rollback-btn');
    if (rbBtn) {
      rbBtn.classList.toggle('hidden', !status.canRollback);
      if (status.previousLabel) rbBtn.title = `回退至 ${status.previousLabel}`;
    }
    listEl.innerHTML = (local.bankItems || []).map((item) => {
      const tone = item.source === 'custom' ? 'accent' : (item.source === 'dubias' ? 'ok' : 'muted');
      const label = item.source === 'custom' ? '自收录' : (item.source === 'dubias' ? 'Dubias 12-14' : item.vendorName);
      return `
      <div class="fp-bank-item">
        <span class="fp-bank-item-name" title="${esc(item.id)}">${esc(item.id)}</span>
        <div class="fp-row-actions">
          <span class="fp-badge" data-tone="${tone}">${esc(label)}</span>
          ${item.removable ? `<button type="button" class="fp-mini-btn" data-fp-del-model="${esc(item.id)}">移除</button>` : ''}
        </div>
      </div>`;
    }).join('') || '<span class="muted-label">没有匹配的参考库型号</span>';
  }

  async function refreshBankList() {
    try {
      const q = encodeURIComponent(local.bankQuery.trim());
      const res = await fetch(`/api/fingerprint/bank?q=${q}&limit=90`);
      if (!res.ok) return;
      const body = await res.json();
      local.bankItems = body.items || [];
      local.bankTotalMatched = body.totalMatched ?? local.bankItems.length;
      renderBankDrawer();
    } catch {
      // Ignore transient read errors
    }
  }

  function _runTopPct(run) {
    const top1 = (run?.topMatches || [])[0];
    if (!top1) return 0;
    const isDubias = run.metricMode === 'prob' || run.engine === 'dubias';
    const raw = isDubias ? Number(top1.probabilityPct ?? top1.probPct ?? 0) : Number(top1.similarityPct ?? 0);
    return Math.max(0, Math.min(100, Number.isFinite(raw) ? raw : 0));
  }

  function _toneColorVar(tone) {
    if (tone === 'alert' || tone === 'error') return 'var(--error)';
    if (tone === 'warn') return 'var(--warning)';
    if (tone === 'ok') return 'var(--success)';
    return 'var(--accent)';
  }

  function _isInvalidRun(run) {
    if (!run) return true;
    const v = String(run.verdict || '').toUpperCase();
    const lbl = String(run.verdictLabel || '');
    return ['INCONCLUSIVE', 'INVALID_PROMPT', 'ERROR', 'NOT_MODEL_OUTPUT'].includes(v)
      || lbl.includes('无效') || lbl.includes('无法归因') || lbl.includes('样本不足') || lbl.includes('数列重复');
  }

  function _radarMetrics(run) {
    if (!run) return null;
    const checks = run.checks || [];
    const byName = (kw) => checks.find((c) => String(c.name || '').includes(kw));
    const isUntestedCheck = (c) => {
      if (!c) return true;
      const val = String(c.value || '');
      const lvl = String(c.level || '');
      return lvl === '未测' || val === '未测';
    };
    const isAnomalyCheck = (c) => {
      if (!c) return false;
      const val = String(c.value || '');
      const lvl = String(c.level || '');
      return lvl === '异常' || val.includes('缺测') || val.includes('参考不足') || val.includes('无法确认') || val.includes('复测不完整');
    };
    // Keep an old report readable without synthesizing a routing/identity percentage.
    const fpState = _isInvalidRun(run) ? 'anomaly' : 'untested';
    const fpReason = '库内排名不能作为身份概率';
    const fpVal = null;
    const fpMeasured = false;

    // 2. Tokenizer consistency (0..1) — baselineDrift, instability, or unknown verdict is anomaly, not fake 45%
    const tok = run.tokenizer || {};
    let tokState = 'untested';
    let tokReason = '';
    let tokVal = null;
    if (!tok.supported) {
      const rsn = String(tok.reason || '');
      if (rsn && !/未启用|未开启/.test(rsn)) {
        tokState = 'anomaly';
        tokReason = rsn;
      }
    } else {
      const tokKind = tok.verdict?.kind;
      const tokUnknown = tokKind ? tokKind === 'unknown' : (tok.unknown === true || Number(tok.unknown || 0) >= 0.5);
      const tokBaselinesIncomplete = (tok.baselines || []).length < 2;
      if (tok.baselineDrift || tok.repeatChanges || tok.repeatIncomplete || tokBaselinesIncomplete || tokUnknown) {
        tokState = 'anomaly';
        tokReason = tok.baselineDrift
          ? `基线漂移${tok.baselineDriftDelta ? ` +${tok.baselineDriftDelta} tok` : ''}`
          : tok.repeatChanges
            ? `同题复测计数变化（${tok.repeatChanges} 题）`
            : tok.repeatIncomplete
              ? '复测不完整'
              : tokBaselinesIncomplete
                ? '基线不完整'
                : '词表未识别';
      } else {
        tokState = 'measured';
        const tc = tok.verdict?.claim;
        if (tc && Number.isFinite(Number(tc.probability))) {
          tokVal = Number(tc.probability);
        } else {
          const top = tok.topClasses?.[0];
          tokVal = top?.total ?? top?.exact ?? null;
          if (!Number.isFinite(tokVal)) tokState = 'untested';
        }
      }
    }
    const tokMeasured = tokState === 'measured';

    const graded = (label, items = []) => {
      const known = items.filter(t => typeof t.passed === 'boolean');
      return { label, v: known.length ? known.filter(t => t.passed).length / known.length : null,
        measured: !!known.length, state: known.length ? 'measured' : 'untested',
        reason: known.length + '/' + items.length + ' 可判分' };
    };
    return [
      {label:'指纹', v:fpVal, measured:fpMeasured, state:fpState, reason:fpReason},
      {label:'词表', v:tokVal, measured:tokMeasured, state:tokState, reason:tokReason},
      {label:'路由', v:null, measured:false, state:'untested', reason:'未校准，不量化纯度'},
      graded('工具', run.audit?.tools), graded('推理', run.audit?.tasks),
    ];
  }

  function _getFpVizMode() {
    try {
      return localStorage.getItem('ab_fp_viz_mode') === 'bars' ? 'bars' : 'radar';
    } catch (_) {
      return 'radar';
    }
  }

  function _needsRetest(run) {
    if (_isInvalidRun(run) || run?.degradedSamples) return true;
    const lbl = String(run?.verdictLabel || '');
    if (/部分样本异常|批间结果待复核|待复核|待复测/.test(lbl)) return true;
    const checks = run?.checks || [];
    return checks.some((c) => /待复测|待复核|复测不完整|同题计数变化|疑似混切|疑似替代|缺测/.test(String(c?.value || '')));
  }

  function _dimTone(d) {
    if (!d) return 'muted';
    if (d.state === 'anomaly') return 'warn';
    if (!d.measured) return 'muted';
    if (d.v >= 0.85) return 'ok';
    if (d.v >= 0.5) return 'warn';
    return 'alert';
  }

  function buildConfidenceRingSvg(pct, tone, invalid = false, needsRetest = false, metric='库内权重') {
    const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
    const hasVal = clamped > 0;
    const label = !hasVal ? '—' : (clamped >= 10 ? `${clamped.toFixed(0)}%` : `${clamped.toFixed(1)}%`);
    const suggestRetest = invalid || needsRetest;
    const subLabel = !hasVal ? '未确认' : (suggestRetest ? '建议复测' : metric);
    const title = suggestRetest
      ? `本轮存在样本异常或分布分歧，建议复测确认（当前参考 ${label}）`
      : `首选候选的${metric} ${label}，不是身份真实性概率`;
    // Independent confidence tone: never force red from an unrelated check
    const selfTone = !hasVal || invalid ? 'muted' : (clamped >= 80 && !needsRetest ? 'ok' : 'accent');
    const barCol = selfTone === 'muted'
      ? 'color-mix(in srgb, var(--muted) 72%, var(--bg))'
      : _toneColorVar(selfTone);
    return `
      <div class="fp-score-badge" data-tone="${esc(selfTone)}" data-retest="${String(suggestRetest && hasVal)}" title="${esc(title)}">
        <strong class="fp-score-val num">${label}</strong>
        <span class="fp-score-sub">${subLabel}</span>
        <div class="fp-score-bar" aria-hidden="true"><i style="width:${clamped.toFixed(1)}%;background:${barCol}"></i></div>
      </div>`;
  }

  function buildStackedDistBar(topMatches, isDubias, run) {
    if (!topMatches.length) return '';
    const invalid = _isInvalidRun(run);
    // Keep distribution bar neutral accent/muted so unrelated alerts do not paint it red
    const primaryTone = invalid ? 'muted' : 'accent';
    const primaryCol = primaryTone === 'muted'
      ? 'color-mix(in srgb, var(--muted) 72%, var(--bg))'
      : _toneColorVar(primaryTone);
    const palette = [
      primaryCol,
      'color-mix(in srgb, var(--muted) 46%, var(--bg))',
      'color-mix(in srgb, var(--muted) 28%, var(--bg))',
      'color-mix(in srgb, var(--muted) 18%, var(--bg))',
    ];
    const segs = [];
    let used = 0;
    const items = topMatches.slice(0, 3);
    if (isDubias) {
      items.forEach((m, i) => {
        const p = Math.max(0, Math.min(100, Number(m.probabilityPct ?? m.probPct ?? 0)));
        if (p > 0.05) {
          segs.push({ name: m.model.split('/').pop(), full: m.model, pct: p, color: palette[i], score: m.score });
          used += p;
        }
      });
      const rest = Math.max(0, 100 - used);
      if (rest >= 0.4) segs.push({ name: '其余候选', full: '其余候选模型合计', pct: rest, color: palette[3], score: null });
    } else {
      const sum = items.reduce((acc, m) => acc + Math.max(0, Number(m.similarityPct || 0)), 0) || 1;
      items.forEach((m, i) => {
        const raw = Math.max(0, Number(m.similarityPct || 0));
        const share = (raw / sum) * 100;
        segs.push({ name: m.model.split('/').pop(), full: m.model, pct: share, rawPct: raw, color: palette[i] });
      });
    }
    if (!segs.length) return '';
    const barHtml = segs.map((s) => {
      const tip = isDubias
        ? `${s.full} · ${s.pct.toFixed(1)}%${s.score != null ? ` (得分 ${Number(s.score).toFixed(2)})` : ''}`
        : `${s.full} · 相似度 ${(s.rawPct ?? s.pct).toFixed(0)}%`;
      return `<span class="fp-stack-seg" style="width:${s.pct.toFixed(2)}%;background:${s.color}" title="${esc(tip)}"></span>`;
    }).join('');
    const legendHtml = segs.slice(0, 4).map((s) => {
      const valTxt = isDubias ? `${s.pct >= 10 ? s.pct.toFixed(0) : s.pct.toFixed(1)}%` : `${(s.rawPct ?? s.pct).toFixed(0)}%`;
      return `<span class="fp-stack-leg"><i style="background:${s.color}"></i><span class="fp-stack-leg-name" title="${esc(s.full)}">${esc(s.name)}</span><b class="num">${valTxt}</b></span>`;
    }).join('');
    return `
      <div class="fp-stack-wrap" aria-label="候选权重分布">
        <div class="fp-stack-bar">${barHtml}</div>
        <div class="fp-stack-legend">${legendHtml}</div>
      </div>`;
  }

  function buildTaskPills(items, fallbackValue) {
    if (Array.isArray(items) && items.length) {
      const pills = items.map((t, idx) => {
        const st = t.passed === true ? 'pass' : (t.passed === false ? 'fail' : 'skip');
        const stText = st === 'pass' ? '✓ 通过' : (st === 'fail' ? '× 未通过' : '— 缺测');
        const tip = `${t.test || `项 #${idx + 1}`} · ${stText}`;
        return `<i class="fp-seg-pill" data-st="${st}" title="${esc(tip)}"></i>`;
      }).join('');
      return `<div class="fp-seg-pills" aria-label="逐题通过分布">${pills}</div>`;
    }
    const m = String(fallbackValue || '').match(/(\d+)\s*\/\s*(\d+)/);
    if (m && Number(m[2]) > 0 && Number(m[2]) <= 16) {
      const passed = Number(m[1]), total = Number(m[2]);
      let pills = '';
      for (let i = 0; i < total; i++) {
        const st = i < passed ? 'pass' : 'fail';
        pills += `<i class="fp-seg-pill" data-st="${st}" title="第 ${i + 1} 题 · ${st === 'pass' ? '通过' : '未通过'}"></i>`;
      }
      return `<div class="fp-seg-pills">${pills}</div>`;
    }
    return '';
  }

  function buildRadarSvg(run, prevRun) {
    const cur = _radarMetrics(run);
    if (!cur) return '';
    const prev = prevRun ? _radarMetrics(prevRun) : null;
    const anomalyCount = cur.filter((d) => d.state === 'anomaly').length;
    const untestedCount = cur.filter((d) => d.state === 'untested').length;
    const unmeasuredCount = cur.filter((d) => !d.measured).length;
    const barTone = unmeasuredCount >= 4 ? 'muted' : 'accent';
    const stateText = (d, pct) => (d.state === 'measured' ? `${pct}%` : (d.state === 'anomaly' ? '异常' : '未测'));
    const stateTip = (d, pct, pItem) => {
      if (d.state === 'measured') {
        return `${d.label}：${pct}%${pItem && pItem.measured ? `（上次 ${Math.round(pItem.v * 100)}%）` : ''}`;
      }
      if (d.state === 'anomaly') {
        return `${d.label}：异常${d.reason ? `（${d.reason}）` : '（样本或计量异常）'}`;
      }
      return `${d.label}：未测`;
    };
    if (_getFpVizMode() === 'bars') {
      const rowsHtml = cur.map((d, i) => {
        const pct = Math.round(d.v * 100);
        const pItem = prev ? prev[i] : null;
        const rowTone = _dimTone(d);
        const rowColor = rowTone === 'muted'
          ? 'color-mix(in srgb, var(--muted) 72%, var(--bg))'
          : _toneColorVar(rowTone);
        const prevMark = (pItem && pItem.measured && d.measured && Math.abs(pItem.v - d.v) >= 0.04)
          ? `<i class="fp-prof-prev" style="left:${Math.round(pItem.v * 100)}%" title="上次 ${Math.round(pItem.v * 100)}%"></i>`
          : '';
        const valText = stateText(d, pct);
        const tip = stateTip(d, pct, pItem);
        return `
          <div class="fp-prof-row" data-measured="${d.measured}" data-state="${esc(d.state)}" title="${esc(tip)}">
            <div class="fp-prof-meta">
              <span class="fp-prof-name">${esc(d.label)}</span>
              <strong class="fp-prof-val num">${valText}</strong>
            </div>
            <div class="fp-prof-track">
              ${d.measured ? `<div class="fp-prof-fill" style="width:${pct}%;background:${rowColor}"></div>` : ''}
              ${prevMark}
            </div>
          </div>`;
      }).join('');
      const titleText = prev ? '五维画像 · 竖线为上次' : '五维特征画像';
      return `
        <div class="fp-profile-card" aria-label="五维特征画像">
          <div class="fp-profile-head">${titleText}</div>
          <div class="fp-profile-list">${rowsHtml}</div>
        </div>`;
    }
    const payload = JSON.stringify({ cur, prev, tone: barTone });
    const lblHtml = cur.map((d, i) => {
      const pct = Math.round(d.v * 100);
      const pItem = prev ? prev[i] : null;
      const valText = stateText(d, pct);
      const tip = stateTip(d, pct, pItem);
      return `<div class="fp-radar-lbl fp-radar-lbl-${i}" data-measured="${d.measured}" data-state="${esc(d.state)}" title="${esc(tip)}"><span>${esc(d.label)}</span><b class="num">${valText}</b></div>`;
    }).join('');
    const titleText = prev ? '五维特征雷达 · 虚线为上次' : '五维特征雷达';
    const footText = (anomalyCount > 0 && untestedCount > 0)
      ? '实点实测 · 橙圈异常 · 灰圈未测'
      : (anomalyCount > 0 ? '实点实测 · 橙圈异常' : (untestedCount > 0 ? '实点实测 · 灰圈未测' : '五维综合特征轮廓'));
    return `
      <div class="fp-radar-card" aria-label="五维特征雷达">
        <div class="fp-profile-head">${titleText}</div>
        <div class="fp-radar-stage">
          <canvas class="fp-radar-canvas" width="236" height="186" data-radar="${esc(payload)}"></canvas>
          ${lblHtml}
        </div>
        <div class="fp-radar-foot">${footText}</div>
      </div>`;
  }

  function paintRadarCanvases(root) {
    if (!root) return;
    const canvases = root.querySelectorAll('canvas.fp-radar-canvas[data-radar]');
    canvases.forEach((cv) => {
      let spec = null;
      try { spec = JSON.parse(cv.dataset.radar || ''); } catch (_) { return; }
      const cur = spec?.cur || [];
      if (cur.length !== 5) return;
      const prev = spec?.prev || null;
      const tone = spec?.tone || 'accent';
      const cssW = 236;
      const cssH = 186;
      const dpr = Math.max(window.devicePixelRatio || 1, 2);
      cv.width = Math.round(cssW * dpr);
      cv.height = Math.round(cssH * dpr);
      const ctx = cv.getContext('2d');
      if (!ctx) return;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, cssW, cssH);

      const cs = getComputedStyle(cv);
      const readVar = (name, fb) => (cs.getPropertyValue(name) || '').trim() || fb;
      const toneVarMap = { ok: '--success', warn: '--warning', alert: '--error', muted: '--muted', accent: '--accent' };
      const mainCol = readVar(toneVarMap[tone] || '--accent', '#3a6b7c');
      const mutedCol = readVar('--muted', '#64748b');
      const dividerCol = readVar('--divider', 'rgba(100,116,139,0.22)');
      const surfaceCol = readVar('--surface', '#ffffff');

      const cx = cssW / 2;
      const cy = 96;
      const R = 52;
      const pt = (idx, ratio) => {
        const ang = (-90 + idx * 72) * Math.PI / 180;
        return [cx + Math.cos(ang) * R * ratio, cy + Math.sin(ang) * R * ratio];
      };

      // 4 concentric pentagons + 5 spokes
      ctx.lineWidth = 1;
      ctx.strokeStyle = dividerCol;
      [0.25, 0.5, 0.75, 1].forEach((lv) => {
        ctx.beginPath();
        for (let i = 0; i < 5; i++) {
          const [x, y] = pt(i, lv);
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.closePath();
        ctx.stroke();
      });
      for (let i = 0; i < 5; i++) {
        const [x, y] = pt(i, 1);
        ctx.beginPath();
        ctx.moveTo(cx, cy);
        ctx.lineTo(x, y);
        ctx.stroke();
      }

      // Previous run dashed outline
      if (Array.isArray(prev) && prev.length === 5) {
        ctx.save();
        ctx.beginPath();
        prev.forEach((d, i) => {
          const [x, y] = pt(i, d.measured ? Math.max(0.12, d.v) : 0.14);
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        });
        ctx.closePath();
        ctx.setLineDash([4, 3]);
        ctx.lineWidth = 1.25;
        ctx.strokeStyle = mutedCol;
        ctx.globalAlpha = 0.55;
        ctx.stroke();
        ctx.restore();
      }

      // Current polygon fill + crisp stroke
      ctx.save();
      ctx.beginPath();
      cur.forEach((d, i) => {
        const [x, y] = pt(i, d.measured ? Math.max(0.12, d.v) : 0.14);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.closePath();
      ctx.fillStyle = mainCol;
      ctx.globalAlpha = 0.16;
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.lineWidth = 2;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.strokeStyle = mainCol;
      ctx.stroke();
      ctx.restore();

      // Vertex dots: each dimension colored independently by its own score
      const okCol = readVar('--success', '#2f6f4e');
      const warnCol = readVar('--warning', '#b45309');
      const errCol = readVar('--error', '#b91c1c');
      cur.forEach((d, i) => {
        const [x, y] = pt(i, d.measured ? Math.max(0.12, d.v) : 0.14);
        ctx.beginPath();
        ctx.arc(x, y, 4.4, 0, Math.PI * 2);
        if (d.measured) {
          ctx.fillStyle = d.v >= 0.85 ? okCol : (d.v >= 0.5 ? warnCol : errCol);
          ctx.fill();
          ctx.lineWidth = 1.6;
          ctx.strokeStyle = surfaceCol;
          ctx.stroke();
        } else if (d.state === 'anomaly') {
          ctx.fillStyle = surfaceCol;
          ctx.fill();
          ctx.lineWidth = 2;
          ctx.strokeStyle = warnCol;
          ctx.stroke();
        } else {
          ctx.fillStyle = surfaceCol;
          ctx.fill();
          ctx.lineWidth = 1.8;
          ctx.strokeStyle = mutedCol;
          ctx.stroke();
        }
      });
    });
  }

  function buildTrendSparklineSvg(runs, currentRun) {
    const series = (runs || [])
      .filter((r) => !currentRun.channel || !r.channel || r.channel === currentRun.channel)
      .slice(0, 8)
      .reverse();
    if (series.length < 2) return '';
    const barsHtml = series.map((r) => {
      const pct = Math.max(8, Math.round(_runTopPct(r)));
      const isCur = r.id === currentRun.id;
      const topModel = (r.topMatches?.[0]?.model || '—').split('/').pop();
      const col = _isInvalidRun(r) ? 'var(--muted)' : _toneColorVar(r.tone);
      return `<i class="fp-spark-col" data-cur="${isCur}" style="height:${pct}%;background:${col}" title="${esc(r.timestamp || '')} · ${esc(topModel)} (${Math.round(_runTopPct(r))}%)"></i>`;
    }).join('');
    return `
      <div class="fp-spark-wrap" title="近 ${series.length} 次首选指标 · 仅同引擎同设置可比">
        <div class="fp-spark-cols" aria-label="历次盲测趋势">${barsHtml}</div>
        <span class="fp-spark-label num">近 ${series.length} 次</span>
      </div>`;
  }

  function auditPanel(doc) {
    const {risk:r, coverage:c, trend:t, rounds} = doc, row = rounds.at(-1), alt = r.alternatives[0];
    const patterns = {stable:'主要版本稳定', insufficient:'待积累', replacement:'疑似主要模型替换',
      possible_shift:'版本变化待复测', recovered:'恢复历史版本', intermittent:'间歇切换'};
    const label = doc.session ? '本地会话 '+doc.session.slice(-6) : doc.source==='simulation' ? '离线演示' : '临时回放';
    const capture = c.captures[0], warn = row.warnings.join(' · ');
    const change = t.changes.at(-1);
    const signal = row.eligible ? (alt ? alt.model+' · 强 '+alt.strong+' / 弱 '+alt.weak : '无反向候选') : row.reason;
    return `<section class="fp-audit" aria-label="跨轮审计">
      <div class="fp-audit-heading"><strong>跨轮审计</strong><span>${esc(label)} · ${rounds.length} 轮</span></div>
      <div class="fp-version-axes">
        <div><span>主要版本 · 本轮</span><strong>${esc(row.identity || '暂不能确认')}</strong>
          <span>支持批次 ${row.votes} · 去重有效 ${row.independent} / ${row.planned}</span></div>
        <div data-route="${r.alarm?'suspected':''}"><span>混用风险 · ${r.alarm?'正式门槛已达到':'未达正式门槛'}</span>
          <strong>${esc(r.label)}</strong><span>${esc(signal)}${r.multiple?' · 多来源线索':''}</span></div>
        <div><span>时间趋势</span><strong>${esc(patterns[t.pattern])}</strong>
          <span>${t.dayNight?'昼夜差异 · ':t.timeDependent?'分时差异 · ':''}${t.rising?'异常频次上行 · ':''}${t.rebaseline?'建议重建基线':'仅比较数值身份'}</span></div>
      </div>
      ${change?`<div>${esc(change.before)} → ${esc(change.after)} · ${change.beforeN} / ${change.afterN} 条<br>${esc(change.interval.join(' 至 '))}</div>`:''}
      ${warn?`<div class="fp-audit-warn">${esc(warn)}</div>`:''}
      <div class="fp-audit-heading"><strong>采样覆盖 · ${c.n} / ${c.target}</strong><span>${c.reached?'累计目标已达':'还差 '+c.remaining+' 条'} · 本会话共 ${doc.total} 条</span></div>
      <progress value="${Math.min(c.target,c.n)}" max="${c.target}" aria-label="当前分段有效样本"></progress>
      <div>假设独立路由 ${c.rate}% · 至少采到 1 次约 ${(capture.chance*100).toFixed(1)}% · 达 95% 还需 ${capture.more} 条</div>
      <div>条件检出能力尚未校准；不能排除 ${c.rate}% 或更低混用。异常数不是流量占比。</div>
      <div>数值计划 ${row.planned} · 实发 ${doc.source==='simulation'?0:row.requested} · ${doc.source==='simulation'?'回放':'返回'} ${row.returned} · 有效 ${row.valid} · 补采 ${row.refills} · 总上限 ${row.cap} 次</div>
    </section>`;
  }

  function auditProof(doc) {
    const {risk:r, coverage:c, rounds} = doc;
    const row = rounds.at(-1);
    const fmt = v => Number(v).toFixed(2);
    return `<div class="fp-audit-proof">
      <strong>序贯依据 · 第 ${r.epoch} 段</strong>
      <div>参考留组估计仅供筛查，缺少独立纯渠道校准。V2 批次筛查与 V3 连续报警分开。重复请求或回答不累计，去重不能保证统计独立。</div>
      <div>${esc(c.captures.map(x=>'至少 '+x.k+' 次需 '+x.need95+' 条').join(' · '))}（采到概率 ≥95%，非检出承诺）</div>
      <div>累计强 ${r.strong} · 弱 ${r.weak} · 本轮输入/输出 Token 记录 ${row.inputTokens} / ${row.outputTokens} · 请求耗时合计 ${fmt(row.elapsedMs/1000)} 秒</div>
      ${r.alternatives.map(a=>`<div>${esc(a.model)} · ${a.rounds} 轮有强证据 · 强 ${a.strong}（极强 ${a.extreme}）/ 弱 ${a.weak} · log E ${fmt(a.logE)} / ${fmt(a.threshold)} · 参考 ${esc(a.reference.groups.join('/'))} 组，几何反向 ${a.reference.reversals} · 噪声假设 ${fmt(100*a.reference.noise)}% / ${fmt(100*a.reference.tailNoise)}%</div>`).join('')}
      <strong>时间趋势 · 本地测试时间</strong>
      <ol class="fp-audit-history">${rounds.map(x=>`<li>${esc(x.at.slice(0,16).replace('T',' '))} · ${esc(x.identity || '未确认')} · +${x.eligible?x.independent:0}
        ${Object.entries(x.alternatives).map(([m,a])=>esc(m)+' 强 '+a.strong+' / 弱 '+a.weak).join('、')}</li>`).join('')}</ol>
      <div>服务端隐藏的模板、采样及部署变动仍可能干扰；时段相关不证明峰值降级。</div>
    </div>`;
  }

  async function auditManage(action, session='', button=null) {
    const box = $('fp-audit-sessions');
    if (action==='clear' && !window.confirm('清空这段累计证据与去重记录？单次测试历史及已导出的副本会保留。')) return;
    if (button) button.disabled=true;
    try {
      const doc = await apiPost('/api/fingerprint/version-audit', {action, session});
      if (action==='list') {
        box.innerHTML = doc.sessions.map(s=>`<div class="fp-audit-item">
          <strong>${esc(s.current||'未确认')} · ${esc(s.session.slice(-6))}</strong>
          <span>${esc(s.at.slice(0,16).replace('T',' '))} · ${s.rounds} 轮 / ${s.n} 条 ${s.archived?'· 已归档':''}</span>
          <div class="fp-row-actions">${[['view','查看'],['export','导出'],['archive','归档'],['clear','清空']]
            .filter(([a])=>!s.archived || a!=='archive')
            .map(([a,label])=>`<button type="button" class="fp-mini-btn" data-audit-action="${a}" data-session="${esc(s.session)}">${label}</button>`).join('')}</div>
          <div class="fp-audit-preview"></div></div>`).join('') || '暂无正式审计会话';
      } else if (action==='view') {
        const node=button.closest('.fp-audit-item').querySelector('.fp-audit-preview');
        node.innerHTML = node.childElementCount ? '' : auditPanel(doc)+auditProof(doc);
      } else if (action==='export') {
        const a=document.createElement('a');
        a.href=URL.createObjectURL(new Blob([JSON.stringify(doc)],{type:'application/json'}));
        a.download='bench-audit-'+session+'.json';
        a.click();
        setTimeout(()=>URL.revokeObjectURL(a.href),30000);
      } else {
        await auditManage('list');
      }
    } catch (e) { local.onToast('审计会话：'+e.message); }
    finally { if(button) button.disabled=false; }
  }

  function versionPanel(run, open, evidence) {
    const v = run.versionReview, kb = v.knowledge, s = run.sampling;
    const cards = v.pair.map((mid,i) => {
      const wins = v.batches.filter(b => b?.top === mid).length;
      return `<div class="fp-version-card"><span>候选 ${i ? 'B' : 'A'}</span>
        <strong>${esc(mid)}</strong><span>批次首选 ${wins} / ${v.batches.length}</span></div>`;
    }).join('');
    const refs = v.references.map((r,i)=>evidence('参考 '+(i?'B':'A'),
      '留一组命中 '+r.looWins+'/'+r.groups+' · 距离界限 '+r.radius.toFixed(4)+' · 最小距离差 '+r.gapFloor.toFixed(4))).join('');
    const details = v.batches.map((b,i)=>evidence('第 '+(i+1)+' 批',b ?
      b.top+' · 重排分差 '+b.margin.toFixed(3)+' · A / B 距离 '+b.distances.map(x=>x.toFixed(4)).join(' / ')+
        (b.outsiders?.length ? ' · 其他单题首选 '+b.outsiders.join('、') : '') :
      '样本不足，不计入版本支持')).join('');
    const route = v.routing;
    const title = run.simulated ? '离线回放 · 仅有两批样本' :
      (s.numericBudget>=30 ? '路由审计' : '版本精鉴')+' · 数值请求 '+(s.numericRequests ?? s.numericUsed)+'/'+(s.numericBudget+(s.refillLimit || 0))+
      (s.refillLimit ? ' · 含补采 '+s.refillUsed+' 次' : '');
    const judgments = route ? `<div class="fp-version-axes">
        <div><span>主要版本</span><strong>${esc(v.identity.model || '暂不能确认')}</strong></div>
        <div data-route="${esc(route.status)}"><span>混用检测</span><strong>${esc(route.label)}</strong></div>
      </div><div class="fp-tok-note">${esc(route.reason)}</div>` : '';
    const routeProof = route && route.count ? evidence('混用筛查',
      (route.challenger ? '反向候选 '+route.challenger+' · 一致信号 '+route.hits+'/'+route.count : '无一致反向候选')+
      ' · 双来源增益 '+route.gain.toFixed(2)+' / 门槛 '+route.penalty.toFixed(2)+
      '。单题信号需重复，整批分歧另判；不是概率或混用比例。') : '';
    return `<section class="six-report" aria-label="版本鉴别依据">
      <header><strong>${esc(title)}</strong>
        <button type="button" class="fp-mini-btn" data-six="proof" aria-expanded="${open}" aria-controls="six-why">${open?'收起依据 ↑':'查看依据 ↓'}</button></header>
      ${run.versionAudit ? auditPanel(run.versionAudit) : judgments}
      ${run.versionAudit && route ? `<div class="fp-tok-note">V2 本轮筛查：${esc(route.label)} · ${esc(route.reason)}。与跨轮正式报警分开。</div>` : ''}
      <div class="fp-version-pair">${cards}</div>
      <div class="fp-tok-note">知识差异：${esc(kb.status)}${kb.matches?' · A / B 命中 '+esc(kb.matches.join(' / ')):''}。批次首选不表示流量比例。</div>
      <div id="six-why" class="six-why" ${open?'':'hidden'}>
        ${evidence('方法','全库初排 → 前四重排 → 候选成对复核。距离越小越相似；留一组命中不是线上准确率。')}
        ${run.versionAudit ? judgments+auditProof(run.versionAudit) : ''}
        ${routeProof}${refs}${details}
        ${evidence('判读范围','下方权重仅对应第 '+v.displayBatch+' 批，不代表真实身份概率。未校准库外错误率。')}
        ${evidence('证据摘要',run.evidenceDigest)}
        <button type="button" class="fp-mini-btn" data-six="copy">复制脱敏记录</button>
      </div></section>`;
  }

  function checkPanel(run, prevRun = null) {
    const checks = run.checks || [];
    if (!checks.length) return '<div class="fp-diff-banner">历史结果 · 未采集五项证据</div>';
    const a = run.audit, tok = run.tokenizer || {}, kb = a?.knowledge, mix = run.mixScreen;
    const open = local.proofId === run.id;
    const paired = run.pairedComparison;
    const stats = part => part.pairs+' 组可比 · 新通过 '+part.gained+' · 退步 '+part.lost+' · 缺测 '+part.unpaired;
    const card = x => {
      const name = String(x.name || '');
      let vizBar = '';
      if (name.includes('推理')) {
        vizBar = buildTaskPills(a?.tasks, x.value, x.tone);
      } else if (name.includes('工具')) {
        vizBar = buildTaskPills(a?.tools, x.value, x.tone);
      }
      return `<div class="six-item" data-tone="${esc(x.tone)}">
        <div class="six-key"><i></i>${esc(x.name)}<small>${esc(x.level)}</small></div>
        <b>${esc(x.value)}</b>
        ${vizBar}
        <span>${esc(x.note)}</span></div>`;
    };
    const evidence = (k,v) => `<div class="six-line"><b>${esc(k)}</b><span>${esc(v)}</span></div>`;
    if (run.versionReview) return versionPanel(run, open, evidence);
    const signed = x => x==null ? '—' : (x>=0?'+':'') + Number(x).toFixed(3);
    const seq = (run.challengeEvidence || []).map(r=>evidence(
      '第 '+(r.index<3?'一':'二')+'批 · '+(r.index%3+1),
      r.winner ? r.winner+' · 声明分差 '+signed(r.claimGap)+' · 近邻距离 '+Number(r.distance).toFixed(3)+(r.shapeOk?'':' · 形态异常')+(r.raw_out_of_range_count?' · 存在越界数值':'') : '有效数字不足')).join('');
    const grouped = data => (data||[]).map(i=>i.test+(i.passed==null?'缺测':'\u00a0'+(i.passed?'✓':'×'))).join(' / ');
    const total = a ? (run.simulated?'离线回放 · ':'本轮 ') + a.requests + ' 步' : '快速归因';
    const radarHtml = buildRadarSvg(run, prevRun);
    const gridChecks = checks;
    const extraChecksHtml = Array.isArray(run.extraChecks) && run.extraChecks.length
      ? `<div class="fp-spec-extra-grid">${run.extraChecks.map(card).join('')}</div>`
      : '';
    const confounderText = String(run.confounderWarning || '').replace(/，当前端点并非干净原生 API——不仅影响日常对话质量与缓存计费，也可能干扰 Dubias\/Pamela 行为分布与多模态探针结果。?/g, '');
    const confounderHtml = confounderText
      ? `<div class="fp-spec-confounder"><strong>前置污染警示：</strong>${esc(confounderText)}</div>`
      : '';
    return `<section class="six-report" aria-label="五项核验">
      <header><strong>五项核验</strong><span>${esc(total)}</span>
        <button type="button" class="fp-mini-btn" data-six="proof" aria-expanded="${open}" aria-controls="six-why">${open?'收起依据 ↑':'查看依据 ↓'}</button></header>
      ${confounderHtml}
      <div class="six-viz-layout">
        <div class="six-grid">${gridChecks.map(card).join('')}</div>
        ${radarHtml}
      </div>
      ${extraChecksHtml}
      <div id="six-why" class="six-why" ${open?'':'hidden'}>
       ${evidence('参考来源',(run.referenceSource || '—')+' · '+(run.simulated?(a?'数值回放，其他项为模拟':'离线演示'):'当前采样')+' · '+(run.claimedRef || '声明未覆盖'))}
       ${a ? evidence('分批首选',a.batchTops.map(x=>x||'缺测').join(' → ')) : ''}
       ${a?.batches ? evidence('两批分差',a.batches.map(x=>signed(x.margin)).join('  /  ')+' · 各批第一名减第二名') : ''}
       ${seq}
       ${seq?evidence('判读范围','分差为声明减最强其他候选。近邻距离仅作参考，未校准库外阈值。'):''}
       ${mix?evidence('混合筛查',mix.gain==null?'缺少可比参考或样本':('对最佳单模型的对数似然增益 '+signed(mix.gain)+' · '+mix.candidates+' 个候选取平均后 '+signed(mix.pooledGain)+' · 仅筛查，不估比例')):''}
       ${tok.repeatCounts?evidence('词表复测',tok.repeatCounts.map((x,i)=>'AB'[i]+' '+x.map(v=>v??'—').join(' → ')).join('  /  ')):''}
       ${a?evidence('知识参考',kb?(kb.valid?'KBF 短版 '+kb.match+'/'+kb.valid+' 相符 · 共 '+kb.total+' 项 · 仅辅助，未复用原阈值':'KBF 缺少可判分的回答'):'未覆盖当前精确版本，已跳过 KBF'):''}
       ${a?evidence('推理第一组',grouped(a.tasks.slice(0,4)))+evidence('推理第二组',grouped(a.tasks.slice(4)))+evidence('工具判分',grouped(a.tools))+
              evidence('采集情况',a.observations.filter(x=>x.status!=='ok').length+' 项异常'+(a.stopped?' · 达到停止条件':'')+' · 未执行真实工具'):''}
       ${a?.identifiers ? evidence('响应标识','模型名 '+a.identifiers.models+' 种 · 环境标识 '+(a.identifiers.fingerprints?a.identifiers.fingerprints+' 种':'未提供')+' · 仅供核对') : ''}
       ${paired?evidence('同题对照',(paired.sameEndpoint?'同一地址':'不同地址')+' · 参考 '+paired.referenceId.slice(-5)+' · 参考来源由使用者核实')+
         evidence('推理变化',stats(paired.tasks))+evidence('工具变化',stats(paired.tools)):''}
       ${evidence('证据摘要',run.evidenceDigest)}
       <button type="button" class="fp-mini-btn" data-six="copy">复制脱敏记录</button>
      </div>
    </section>`;
  }

  function renderIdentResult(ident) {
    const box = $('fp-ident-result');
    const samplesHost = $('fp-ident-samples-host');
    if (!box) return;
    const runs = ident?.runs || [];
    if (!runs.length) {
      box.innerHTML = '<div class="muted-label" style="padding:18px 4px">尚未执行模型身份盲测。可在左侧选择 HTTP API、本机 CLI 或桌面端回采，比对内置 161 模型行为指纹库与 280 模型分词器词表库。</div>';
      if (samplesHost) { samplesHost.innerHTML = ''; samplesHost.classList.add('hidden'); }
      return;
    }
    if (!local.selectedIdentId || !runs.some((r) => r.id === local.selectedIdentId)) {
      local.selectedIdentId = runs[0].id;
    }
    const runIdx = Math.max(0, runs.findIndex((r) => r.id === local.selectedIdentId));
    const run = runs[runIdx] || runs[0];
    const prevRun = runs.slice(runIdx + 1).find((r) => !run.channel || !r.channel || r.channel === run.channel) || null;
    const isDubias = run.metricMode === 'prob' || run.engine === 'dubias';
    const topMatches = run.topMatches || [];
    const top1 = topMatches[0] || null;
    const top2 = topMatches[1] || null;
    const threshold = run.threshold==null ? null : Number(run.threshold);
    const thLabel = threshold==null ? '阈值不适用' : '阈值 ≤ '+threshold.toFixed(3);
    const customList = ident?.bank?.customList || [];
    const alreadyEnrolled = customList.some((c) => c.sourceRunId === run.id);
    const snapshots = ident?.snapshots || {};
    const { ch: curCh, grp: curGroupObj, mdl: curGroupModelObj } = currentGroupModel();
    const curSnap = curGroupModelObj
      ? curGroupModelObj.snapshot
      : (!curGroupObj && (!run.channel || normalizeGroupChannel(run.channel) === curCh) && run.channelKey ? snapshots[run.channelKey] : null);
    const isPinnedSnapshot = Boolean(curSnap && curSnap.runId === run.id);
    const snapTargetHint = curGroupObj && curGroupModelObj
      ? `将快照存放在「${curGroupObj.name} / ${curGroupModelObj.name}」下`
      : `当前渠道暂无选中模型，将自动在「${activeChannel().label}」下创建默认分组存放`;

    const vr = run.versionReview;
    const headlineModel = vr ? (vr.status === 'supported' ? vr.pair[0] : '无法确认主要版本') :
      run.verdict === 'INCONCLUSIVE' ? '无法归因' : top1?.model || '无法归因';
    const source = `${run.mode === 'desktop' ? '桌面端回采' : (run.mode || '').toUpperCase()} · ${isDubias ? 'Dubias 2026-12' : 'Pamela 老/小模型'}`;
    const enrollPlaceholder = run.claimedModel || (top1 ? top1.model : 'custom/my-model');
    const enrollBarHtml = local.enrollOpen ? `
      <div class="fp-enroll-bar">
        <span class="fp-enroll-warn">安全提示：仅限官方直连端点或自托管权重收录；第三方中转站请改用「设为信道快照」追踪跨时间漂移，切勿误录为官方指纹。</span>
        <input id="fp-enroll-model-input" aria-label="官方模型标识" class="fp-input" type="text" value="${esc(enrollPlaceholder)}" placeholder="输入官方模型标识（如 openai/gpt-6-luna）" autocomplete="off">
        <button type="button" id="fp-enroll-submit-btn" class="soft-btn primary" data-run-id="${esc(run.id)}">确认收录进本机库</button>
        <button type="button" id="fp-enroll-cancel-btn" class="fp-mini-btn">取消</button>
      </div>
    ` : '';

    // Hero KPI telemetry metrics (unified semantic tone, plain-language copy)
    const isInvalid = _isInvalidRun(run);
    const top1Pct = _runTopPct(run);
    const top2Pct = top2 ? (isDubias ? Number(top2.probabilityPct ?? top2.probPct ?? 0) : Number(top2.similarityPct ?? 0)) : 0;
    const marginVal = top1 && top2 ? Math.max(0, top1Pct - top2Pct) : 0;
    const marginTone = (isInvalid || run.openSetRejected) ? 'muted' : (marginVal >= 45 ? 'ok' : (marginVal >= 15 ? 'warn' : 'alert'));
    let heroMetricHtml = '';
    if (!vr && run.verdict !== 'INCONCLUSIVE' && top1 && top2) {
      const marginStr = marginVal.toFixed(1);
      const isClose = marginVal < 15;
      const heroMetricText = run.openSetRejected
        ? `虽领先第二名 ${marginStr} 个百分点，但疑似未收录模型`
        : isInvalid
          ? (isClose ? `首批仅领先第二名 ${marginStr} 个百分点` : `首批领先第二名 ${marginStr} 个百分点`)
          : (isClose ? `仅领先第二名 ${marginStr} 个百分点` : `领先第二名 ${marginStr} 个百分点`);
      const top1Short = (top1.model || '').split('/').pop();
      const top2Short = (top2.model || '').split('/').pop();
      const scoreDetail = (isDubias && top1.score != null && top2.score != null)
        ? `；原始特征分比第二名高 ${(Number(top1.score) - Number(top2.score)).toFixed(2)}`
        : '';
      const stateDetail = run.openSetRejected
        ? '。整体相似度未达库内判定线，疑似新模型或未收录模型。'
        : (isInvalid ? '。本轮未凑齐两批有效样本，仅作首批参考，暂不作最终定论。' : '。');
      const heroMetricTitle = `第一名 ${top1Short}（${top1Pct.toFixed(1)}%）比第二名 ${top2Short}（${top2Pct.toFixed(1)}%）高 ${marginStr} 个百分点${scoreDetail}${stateDetail}`;
      heroMetricHtml = `<span class="fp-hero-metric num" data-tone="${marginTone}" title="${esc(heroMetricTitle)}">${esc(heroMetricText)}</span>`;
    }
    const tok = run.tokenizer || {};
    const respModel = (run.responseModels || [])[0] || '';
    const claimedShort = (run.claimedModel || '').split('/').pop().toLowerCase();
    const respShort = respModel.split('/').pop().toLowerCase();
    const idAligned = Boolean(claimedShort && respShort && (claimedShort === respShort || respShort.includes(claimedShort) || claimedShort.includes(respShort)));
    const respChipVal = !respModel ? '未回传标识' : (idAligned ? '响应标识一致' : `响应 ${respModel.split('/').pop()}`);
    const respChipTone = !respModel ? 'muted' : (idAligned ? 'ok' : 'warn');

    const maxScore = Math.max(0.01, ...topMatches.map((m) => Math.max(0, Number(m.score ?? 0))));
    const renderRank = (m, conflict = false) => {
      const claimed = run.claimedRef === m.model;
      const vendor = m.source === 'custom' ? '本机自收录' : m.vendorName;
      if (isDubias) {
        const pct = Math.max(0, Math.min(100, Number(m.probabilityPct ?? m.probPct ?? 0)));
        const over = conflict ? true : Boolean(run.openSetRejected);
        const note = conflict ? '声明批次 · 未居首位' : (claimed ? '声明型号' : vendor);
        const scoreNum = m.score != null && Number.isFinite(Number(m.score)) ? Number(m.score) : null;
        const scoreVal = scoreNum != null ? scoreNum.toFixed(2) : '—';
        const scoreRatio = scoreNum != null ? Math.max(4, Math.min(100, (scoreNum / maxScore) * 100)) : 0;
        const pctTxt = m.probability == null ? '未标定' : pct >= 10 || pct === 0 ? `${pct.toFixed(0)}%` : `${pct.toFixed(1)}%`;
        return `
          <div class="fp-rank-row" data-top="${m === top1 && !over && run.tone==='ok'}" data-claimed="${claimed}" data-conflict="${conflict}">
            <span class="fp-rank-num num">#${m.rank}</span>
            <div class="fp-rank-name">
              <span class="fp-rank-id" title="${esc(m.model)}">${esc(m.model)}</span>
              <span class="fp-badge" data-tone="${conflict ? 'alert' : (claimed ? 'accent' : 'muted')}">${esc(note)}</span>
            </div>
            <div class="fp-rank-bar-wrap">
              <div class="fp-rank-bars-dual">
                <div class="fp-rank-bar"><div class="fp-rank-bar-fill" style="width:${pct}%"></div></div>
                ${scoreNum != null ? `<div class="fp-rank-score-bar" title="相对特征得分 ${scoreVal}"><i style="width:${scoreRatio.toFixed(1)}%"></i></div>` : ''}
              </div>
              <span class="num">${pctTxt}</span>
            </div>
            <span class="fp-rank-jsd num" data-over="${over}" title="Dubias 原始排名分差前的特征得分">${scoreVal}</span>
          </div>`;
      }
      const over = threshold!=null && Number(m.meanJsd) > threshold;
      const pct = Math.max(0, Math.min(100, Number(m.similarityPct || 0)));
      const note = conflict ? (over ? '声明参考 · 严重偏离' : '声明参考 · 排名靠后') : (claimed ? '声明型号' : vendor);
      return `
        <div class="fp-rank-row" data-top="${m === top1 && !over && run.tone==='ok'}" data-claimed="${claimed}" data-conflict="${conflict}">
          <span class="fp-rank-num num">#${m.rank}</span>
          <div class="fp-rank-name">
            <span class="fp-rank-id" title="${esc(m.model)}">${esc(m.model)}</span>
            <span class="fp-badge" data-tone="${conflict && over ? 'alert' : (claimed ? 'accent' : 'muted')}">${esc(note)}</span>
          </div>
          <div class="fp-rank-bar-wrap">
            <div class="fp-rank-bar"><div class="fp-rank-bar-fill" style="width:${pct}%"></div></div>
            <span class="num">${pct.toFixed(0)}%</span>
          </div>
          <span class="fp-rank-jsd num" data-over="${over}" title="均值 Base-2 JSD（${thLabel}）">${Number(m.meanJsd ?? 0).toFixed(3)}</span>
        </div>`;
    };
    const rankRows = topMatches.map(m => renderRank(m)).join('');
    const claimedOutsideTop5 = run.claimedMatch && !topMatches.some(m => m.model === run.claimedMatch.model);
    const claimedConflictRow = claimedOutsideTop5 ? renderRank(run.claimedMatch, true) : '';

    let tokHtml = '';
    if (tok.supported) {
      const tv = tok.verdict || {};
      const tc = tv.claim;
      const claimChip = tv.kind==='unknown' || tok.baselineDrift || tok.repeatChanges || tok.repeatIncomplete || (tok.baselines||[]).length<2
        ? '<span class="fp-badge" data-tone="warn">词表未知或计量不稳</span>' : tc ? (
        tc.status === 'consistent'
          ? `<span class="fp-badge" data-tone="ok">声明 ${esc(tc.vendor)} 兼容 (${(tc.probability * 100).toFixed(1)}%)</span>`
          : tc.status === 'inconsistent'
            ? `<span class="fp-badge" data-tone="alert">与声明 ${esc(tc.vendor)} 冲突 (${(tc.probability * 100).toFixed(1)}%)</span>`
            : `<span class="fp-badge" data-tone="warn">声明 ${esc(tc.vendor)} 待核 (${(tc.probability * 100).toFixed(1)}%)</span>`
      ) : '';
      const driftChip = tok.baselineDrift
        ? `<span class="fp-badge" data-tone="alert">基线漂移 +${tok.baselineDriftDelta} tok</span>`
        : (tok.baselines||[]).length<2 ? '<span class="fp-badge">基线不完整</span>' : `<span class="fp-badge" data-tone="ok">基线稳定 (${(tok.baselines || []).join('→')} tok)</span>`;

      const barItems = [];
      if (Number(tok.unknown || 0) >= 0.15) {
        barItems.push({
          label: '未公开闭源 / 库外分词器 (Unknown)',
          pct: Number(tok.unknown || 0) * 100,
        });
      }
      for (const cls of (tok.topClasses || []).slice(0, 3)) {
        const p = Number(cls.total || cls.exact || 0) * 100;
        if (p < 0.2 && barItems.length >= 2) continue;
        barItems.push({
          label: `${cls.labName} · ${cls.id} (${cls.series})`,
          pct: p,
        });
      }
      const barsHtml = barItems.slice(0, 3).map((b) => `
        <div class="fp-tok-row">
          <span class="fp-tok-label" title="${esc(b.label)}">${esc(b.label)}</span>
          <div class="fp-rank-bar"><div class="fp-rank-bar-fill" style="width:${Math.max(0, Math.min(100, b.pct))}%"></div></div>
          <span class="fp-tok-pct num">${b.pct.toFixed(1)}%</span>
        </div>
      `).join('');

      const idBadge = `<span class="fp-badge" data-tone="${respChipTone}" title="声明 ${esc(run.claimedModel || '未指定')} / 响应 ${esc(respModel || '未回传')}">${esc(respChipVal)}</span>`;
      tokHtml = `
        <div class="fp-tok-card">
          <div class="fp-tok-head">
            <strong>分词器后验与标识核验（280 词表 · ${tok.answered || 0} 探针）</strong>
            <div class="fp-row-actions">${idBadge}${claimChip}${driftChip}</div>
          </div>
          <div class="fp-tok-bars">${barsHtml}</div>
          ${run.crossCheck ? `<div class="fp-tok-note">交叉印证：${esc(run.crossCheck.note)}</div>` : ''}
        </div>
      `;
    } else {
      const idBadge = `<span class="fp-badge" data-tone="${respChipTone}">${esc(respChipVal)}</span>`;
      tokHtml = `
        <div class="fp-tok-card">
          <div class="fp-tok-head"><strong>分词器后验与标识核验</strong><div class="fp-row-actions">${idBadge}<span class="fp-badge" data-tone="muted">词表已跳过</span></div></div>
          <div class="fp-tok-note">${esc(tok.reason || '当前通道未启用分词器后验。')}</div>
        </div>
      `;
    }

    // Render challenge/sample cells cleanly into left rail below the blind-test form
    const cellsList = run.cells || [];
    if (samplesHost) {
      if (cellsList.length) {
        const sampleItems = cellsList.map((c) => {
          const cid = String(c.id || '');
          const label = cid.startsWith('dubias-ch')
            ? `挑战 #${cid.slice('dubias-ch'.length)}`
            : cid.replace(/^challenge-/i, '挑战 #').replace('-random', '').replace('|', ' · ');
          const ok = Number(c.valid || 0) >= Number(c.requested || 1) && !/失败|异常|不足/.test(String(c.mode || ''));
          return `
            <div class="fp-sample-item" title="${esc(cid)} · ${esc(c.mode)} · 有效 ${c.valid}/${c.requested}">
              <span class="fp-sample-name"><i class="fp-hist-dot" style="background:${ok ? 'var(--success)' : 'var(--warning)'}"></i>${esc(label)}</span>
              <strong class="fp-sample-mode" data-ok="${ok}" dir="auto">${esc(c.mode)}</strong>
              <span class="fp-sample-ratio num">${c.valid}/${c.requested}</span>
            </div>`;
        }).join('');
        samplesHost.innerHTML = `
          <div class="fp-samples-head">
            <strong>本轮采样探针</strong>
            <span class="fp-badge num" data-tone="${run.samplesValid >= run.samplesRequested ? 'ok' : 'warn'}">有效 ${run.samplesValid}/${run.samplesRequested}</span>
          </div>
          <div class="fp-samples-list">${sampleItems}</div>`;
        samplesHost.classList.remove('hidden');
      } else {
        samplesHost.innerHTML = '';
        samplesHost.classList.add('hidden');
      }
    }

    const histHtml = runs.slice(0, 6).map((r) => {
      const rTop1 = r.topMatches?.[0];
      const topShort = (rTop1?.model || '—').split('/').pop();
      const topDisp = (rTop1?.displayName || '').trim();
      const tag = r.mode === 'desktop' ? '桌面' : (r.openSetRejected ? '拒识' : (r.verdictLabel || '盲测').replace('模型真身', '').split(' / ')[0]);
      const hasTopInTag = topShort !== '—' && (
        tag.toLowerCase().includes(topShort.toLowerCase()) ||
        (topDisp && tag.toLowerCase().includes(topDisp.toLowerCase()))
      );
      const chipText = hasTopInTag ? tag : `${tag} · ${topShort}`;
      return `
        <button type="button" class="fp-hist-chip" data-fp-ident="${esc(r.id)}" aria-selected="${String(r.id === run.id)}">
          <i class="fp-hist-dot" style="background:${_toneColorVar(r.tone)}"></i>${esc(chipText)}${r.simulated ? ' · 模拟' : ''}
        </button>
      `;
    }).join('');

    const metaRight = isDubias
      ? `Dubias v2 · ${run.totalBankCompared ?? 89} 旗舰 · 有效 ${run.samplesValid}/${run.samplesRequested}`
      : `${thLabel}${run.eerPct==null?"":" · EER "+run.eerPct+"%"} · 样本 ${run.samplesValid}/${run.samplesRequested}`;
    const rankHeading = isDubias
      ? `Top-5 · ${vr?'第 '+vr.displayBatch+' 批重排 ':run.audit?'首批 ':''}Dubias 闭集（${run.totalBankCompared ?? 89}）`
      : `Top-5 · Pamela 分布（${run.totalBankCompared ?? 161}）`;
    const rankHeadCols = isDubias
      ? '<span>排名</span><span>候选模型</span><span>权重 / 得分</span><span>得分</span>'
      : '<span>排名</span><span>候选模型</span><span>相似度</span><span>JSD</span>';
    const dc = run.driftCompare || null;
    const driftTone = dc ? (dc.status === 'alert' ? 'alert' : (dc.status === 'warn' ? 'warn' : 'ok')) : 'muted';
    const driftBadgeLabel = dc ? (dc.status === 'alert' ? '跨时间异动' : (dc.status === 'warn' ? '指标波动' : '首选未变')) : '';
    const sparkHtml = buildTrendSparklineSvg(runs, run);
    const driftHtml = (dc || sparkHtml) ? `
      <div class="fp-drift-card fp-drift-viz" data-status="${esc(dc?.status || 'stable')}">
        <div class="fp-drift-main">
          ${dc ? `<span><span class="fp-badge" data-tone="${driftTone}">${esc(driftBadgeLabel)}</span> ${esc(dc.summary)}</span>`
            : `<span class="muted-label">历次候选指标</span>`}
          ${dc?.latencyDeltaPct != null ? `<span class="fp-delta-pill num">耗时 ${dc.latencyDeltaPct >= 0 ? '+' : ''}${dc.latencyDeltaPct}%</span>` : ''}
        </div>
        ${sparkHtml}
      </div>
    ` : '';
    const enrollBtnHtml = isDubias ? '' : `
      <button type="button" class="soft-btn" id="fp-enroll-toggle-btn" ${(!run.canEnroll || alreadyEnrolled) ? 'disabled' : ''} title="仅限官方直连或自托管权重；第三方中转站请改用「设为信道快照」">
        ${alreadyEnrolled ? '已收录至本机库' : '仅官方直连收录'}
      </button>
    `;

    const needsRetest = _needsRetest(run);
    const routeCheck = (run.checks || []).find((c) => String(c.name || '').includes('混合路由')) || null;
    const summaryText = vr ? vr.reason : routeCheck
      ? `混合路由 · ${routeCheck.value}：${routeCheck.note}`
      : (run.summary || '');
    const summaryTitle = routeCheck && run.summary ? `原判定说明：${run.summary}` : '';
    const summaryAlert = routeCheck ? routeCheck.tone === 'alert' : run.verdict === 'SUSPECTED_ROUTING';
    const summaryTone = summaryAlert ? 'alert' : (routeCheck?.tone === 'warn' ? 'warn' : '');
    box.innerHTML = `
      <div class="fp-viz-hero" data-tone="accent">
        <div class="fp-hero-top">
          ${vr ? '' : buildConfidenceRingSvg(top1Pct, 'accent', isInvalid, needsRetest, isDubias?'库内权重':'相似度')}
          <div class="fp-result-title">
            <div class="fp-ident-caption">
              <span class="fp-badge" data-tone="${esc(run.tone || 'muted')}">${run.versionAudit?'本轮 · ':''}${esc(run.verdictLabel)}</span>
              <span>${esc(source)}${run.simulated ? ' · 离线演示' : ''}</span>
              ${run.groupName && run.groupModelName ? `<span class="fp-badge" data-tone="accent">${esc(run.groupName)} / ${esc(run.groupModelName)}</span>` : ''}
            </div>
            <div class="fp-ident-anchor">
              <span>${vr ? '版本精鉴' : run.openSetRejected ? '最接近候选' : isInvalid ? '首批最像' : '首选模型'}</span>
              <strong class="fp-ident-model">${esc(headlineModel)}</strong>
              ${heroMetricHtml}
            </div>
          </div>
          <div class="fp-row-actions">
            <button type="button" class="soft-btn" id="fp-ident-snapshot-btn" data-run-id="${esc(run.id)}" ${isPinnedSnapshot || run.canSnapshot === false ? 'disabled' : ''} title="${esc(snapTargetHint)}">
              ${isPinnedSnapshot ? '已存为信道快照' : '设为信道快照'}
            </button>
            ${enrollBtnHtml}
          </div>
        </div>
        ${vr ? '' : buildStackedDistBar(topMatches, isDubias, run)}
        <div class="fp-viz-summary" data-alert="${String(summaryAlert)}" data-tone="${esc(summaryTone)}" title="${esc(summaryTitle)}">
          <span>${esc(summaryText)}</span>
          <span class="num muted-label">${esc(metaRight)}</span>
        </div>
      </div>
      ${enrollBarHtml}
      ${checkPanel(run, prevRun)}
      ${vr ? '' : driftHtml}
      <div class="fp-evidence-split">
        <div class="fp-evidence-col">
          <div class="fp-sub-heading">
            <strong>${esc(rankHeading)}</strong>
            <span>声明 ${esc((run.claimedModel || '未指定').split('/').pop())}</span>
          </div>
          <div class="fp-rank-head">${rankHeadCols}</div>
          <div class="fp-rank-list">${rankRows}${claimedConflictRow}</div>
        </div>
        <div class="fp-evidence-col fp-evidence-side">
          ${tokHtml}
        </div>
      </div>
      <div class="fp-history-bar"><span class="muted-label" style="font-size:13px">最近盲测：</span>${histHtml}</div>
    `;
    paintRadarCanvases(box);
  }

  function resultStatus(name,status,kind) {
    const [label,tone] = ({normal:['未见异常','ok'],anomaly:['有异常','alert']})[status] || ['无法判断','muted'];
    return `<div class="check-status" data-check="${kind}" data-state="${esc(status || 'unknown')}">
      <strong>${name}</strong><span class="fp-badge" data-tone="${tone}">${label}</span>
    </div>`;
  }

  function renderProbeResult(runs, baselines) {
    const box = $('fp-result-panel');
    if (!box) return;
    const list = runs || [];
    if (!list.length) {
      box.innerHTML = '<div class="muted-label" style="padding:18px 4px">尚未执行 L1 主动探针。可在左侧选择 HTTP API 端点或本机 CLI 手动发起一次低成本体检。</div>';
      return;
    }
    if (!local.selectedRunId || !list.some((r) => r.id === local.selectedRunId)) {
      local.selectedRunId = list[0].id;
    }
    const run = list.find((r) => r.id === local.selectedRunId) || list[0];
    const isSavedBase = (baselines || []).some((b) => b.runId === run.id);

    const diff = run.baselineDiff;
    const diffBanner = diff ? `
      <div class="fp-diff-banner" data-alert="${String(diff.tokenizerMatched === false)}">
        <span>同题复测 · ${diff.pairs} 对 · 对→错 ${diff.lost} · 错→对 ${diff.gained} · 单侧精确 p = ${Number(diff.p).toFixed(3)}<br>
        分词向量${diff.tokenizerMatched == null ? '不可比' : diff.tokenizerMatched ? '相同' : '变化'} · 样本有限，不判定长期退化。</span>
      </div>` : '';
    const cmp = run.snapshotCompare;
    const { grp: activeGrp, mdl: activeMdl } = currentGroupModel();
    const cmpHtml = cmp ? `
      <div class="fp-snap-compare" data-status="${esc(cmp.status || 'ok')}">
        <div class="fp-snap-compare-head">
          <div class="fp-row-actions">
            <span class="fp-badge" data-tone="${cmp.status === 'alert' ? 'alert' : (cmp.status === 'warn' ? 'warn' : 'ok')}">${esc(cmp.statusLabel || '快照比对')}</span>
            <strong>${esc(cmp.groupName)} / ${esc(cmp.modelName)}</strong>
          </div>
          <span class="muted-label num">快照于 ${esc(cmp.snapshotSavedAt || '—')}</span>
        </div>
        <div class="fp-snap-compare-summary">${esc(cmp.summary)}</div>
        <div class="fp-snap-grid">
          ${(cmp.items || []).map((it) => `
            <div class="fp-snap-cell" data-tone="${esc(it.tone || 'muted')}">
              <strong>${esc(it.label)}</strong>
              <span class="muted-label">快照：${esc(it.snapshot)}</span>
              <span>本次：${esc(it.current)}</span>
            </div>
          `).join('')}
        </div>
      </div>` : (activeGrp && activeMdl && !activeMdl.snapshot ? `
      <div class="fp-probe-item-detail">当前分组模型「${esc(activeGrp.name)} / ${esc(activeMdl.name)}」暂无信道快照；可在模型身份盲测中点击「设为信道快照」后直接比对。</div>` : '');
    const number = n => n == null ? '—' : Number(n).toLocaleString('en-US');
    const audit = run.budgetAudit;
    const exceeded = audit?.over || [];
    const failures = run.transportFailures || [];
    const budgetState = exceeded.length ? 'anomaly' : !audit?.checked || audit.unavailable || failures.length ? 'unknown' : 'normal';
    const checks = (run.mode === 'http' && audit) ? `<section class="check-results" aria-label="测试结果">
       ${resultStatus('输出上限',budgetState,'budget')}
    </section>` : '';
    const interrupt = failures.length ? `<div class="fp-probe-item-detail" role="status">采样中断，部分请求未发送。重测前请核对已发请求的费用。</div>` : '';

    const probesHtml = (run.probes || []).map((p) => {
      const tone = p.status === 'info' ? 'muted' : p.status === 'pass' ? 'ok' : (p.status === 'warn' ? 'warn' : 'alert');
      return `
        <div class="fp-probe-item">
          <div class="fp-probe-item-top">
            <strong>${esc(p.name)}</strong>
            <div class="fp-row-actions">
              <span class="num muted-label">${esc(p.metric)}</span>
              <span class="fp-badge" data-tone="${tone}">${p.key === 'capability_ladder' && p.score != null ? p.score + ' 分' : p.status === 'info' ? '观察' : p.status === 'pass' ? '记录' : '复核'}</span>
            </div>
          </div>
          <div class="fp-probe-item-detail">${esc(p.detail)}</div>
        </div>
      `;
    }).join('');

    const histHtml = list.slice(0, 6).map((r) => `
      <button type="button" class="fp-hist-chip" data-fp-run="${esc(r.id)}" aria-selected="${String(r.id === run.id)}">
        ${esc(r.mode.toUpperCase())}${r.groupLabel ? ' / '+esc(r.groupLabel) : ''} · ${esc(r.declaredModel)} · 能力 ${r.capabilityScore ?? '—'}${r.simulated ? ' · 模拟' : ''}
      </button>
    `).join('');

    box.innerHTML = `
      <div class="fp-result-top">
        <div class="fp-result-title">
          <span class="fp-score-big num">能力 ${run.capabilityScore ?? '—'}</span>
          <span class="fp-badge" data-tone="${authTone(run.authenticity)}">${esc(run.verdictLabel)}</span>
          ${run.groupName && run.groupModelName ? `<span class="fp-badge" data-tone="accent">${esc(run.groupName)} / ${esc(run.groupModelName)}</span>` : ''}
          ${run.simulated ? '<span class="fp-badge" data-tone="accent">离线演示</span>' : ''}
          ${run.safetyBuffering ? '<span class="fp-badge" data-tone="warn">触发安全缓冲</span>' : ''}
        </div>
        <div class="fp-row-actions ${exceeded.length || failures.length || run.timeoutCount || Object.values(run.items || {}).includes(null) ? 'hidden' : ''}">
          <button type="button" class="soft-btn" id="fp-save-baseline" data-run-id="${esc(run.id)}" ${isSavedBase ? 'disabled' : ''}>
            ${isSavedBase ? '已设为参考基线' : '设为参考基线'}
          </button>
        </div>
      </div>
      <div class="fp-meta-strip">
        <div class="fp-meta-cell"><span>响应标识</span><strong>${esc(run.identityLabel || '—')}</strong></div>
        <div class="fp-meta-cell"><span>分词 EN/ZH/MIX</span><strong>${esc((run.tokenizerVector || []).join(' / ') || '—')}</strong></div>
        <div class="fp-meta-cell"><span>单 Token JSD</span><strong>${run.jsd != null ? Number(run.jsd).toFixed(3) : '—'}</strong></div>
        <div class="fp-meta-cell"><span>总耗时</span><strong>${run.simulated ? '模拟' : number(run.durationSeconds) + ' s'}</strong></div>
      </div>
      ${cmpHtml}
      ${checks}
      ${interrupt}
      ${diffBanner}
      <div class="fp-probe-list">${probesHtml}</div>
      <div class="fp-history-bar"><span class="muted-label" style="font-size:13px">最近探针：</span>${histHtml}</div>
    `;
  }

  function getSpecModelCatalog() {
    const raw = local.data?.modelProfiles?.catalog;
    return Array.isArray(raw) ? raw : [];
  }

  function querySpecModelGroups(rawQuery, { expandSiblingSeries = false } = {}) {
    const catalog = getSpecModelCatalog();
    const q = String(rawQuery || '').trim().toLowerCase();
    const qNorm = q.replace(/[_\s]+/g, '-');
    const fetched = Array.isArray(local.fetchedModels?.specific) ? local.fetchedModels.specific : [];

    const groupEntries = (entries) => {
      const map = new Map();
      for (const item of entries) {
        const key = item.family || 'other';
        if (!map.has(key)) {
          map.set(key, {
            family: key,
            label: item.seriesLabel || item.vendorName || key.toUpperCase(),
            items: [],
          });
        }
        map.get(key).items.push(item);
      }
      return Array.from(map.values());
    };

    if (!q) {
      if (!expandSiblingSeries) return [];
      // Empty + explicit ArrowDown: show top flagship models per major series
      const perFam = new Map();
      const picks = [];
      for (const item of catalog) {
        const cnt = perFam.get(item.family) || 0;
        if (cnt < 2) {
          perFam.set(item.family, cnt + 1);
          picks.push(item);
        }
        if (picks.length >= 16) break;
      }
      return groupEntries(picks);
    }

    if (expandSiblingSeries) {
      const exact = catalog.find((it) => it.id.toLowerCase() === qNorm || (it.aliases || []).some((a) => a.toLowerCase() === qNorm));
      if (exact) {
        return groupEntries(catalog.filter((it) => it.family === exact.family));
      }
    }

    // 1. Check exact series keyword match (e.g. "gpt", "ds", "claude", "gemini", "qwen", "glm", "kimi", "hy", "智谱", "千问")
    const exactSeries = catalog.filter((it) => {
      const kws = Array.isArray(it.keywords) ? it.keywords : [];
      return kws.some((kw) => kw.toLowerCase() === q) || String(it.family || '').toLowerCase() === q;
    });

    let matched = [];
    if (exactSeries.length) {
      matched = exactSeries;
    } else {
      const seen = new Set();
      const pushUnique = (list) => {
        for (const it of list) {
          if (!seen.has(it.id)) {
            seen.add(it.id);
            matched.push(it);
          }
        }
      };
      // 2. Prefix matches on model ID, aliases, or series keywords (e.g. "gpt-6", "claude-op", "deep", "gem")
      pushUnique(catalog.filter((it) => {
        const idLow = it.id.toLowerCase();
        const kws = Array.isArray(it.keywords) ? it.keywords : [];
        const aliases = Array.isArray(it.aliases) ? it.aliases : [];
        return idLow.startsWith(qNorm)
          || aliases.some((a) => a.toLowerCase().startsWith(qNorm))
          || kws.some((kw) => kw.toLowerCase().startsWith(q));
      }));
      // 3. Substring matches on model ID, displayName, seriesLabel, vendorName, or aliases (e.g. "5.5", "astra", "opus", "flash")
      pushUnique(catalog.filter((it) => {
        const idLow = it.id.toLowerCase();
        const dispLow = String(it.displayName || '').toLowerCase();
        const labelLow = String(it.seriesLabel || '').toLowerCase();
        const vendorLow = String(it.vendorName || '').toLowerCase();
        const aliases = Array.isArray(it.aliases) ? it.aliases : [];
        return idLow.includes(qNorm)
          || dispLow.includes(q)
          || labelLow.includes(q)
          || vendorLow.includes(q)
          || aliases.some((a) => a.toLowerCase().includes(qNorm));
      }));
    }

    const groups = groupEntries(matched);
    // Merge matching endpoint-fetched models not already in catalog
    if (fetched.length) {
      const existing = new Set(matched.map((it) => it.id.toLowerCase()));
      const extra = fetched
        .filter((fid) => {
          const fl = String(fid || '').toLowerCase();
          return fl && !existing.has(fl) && (fl.includes(qNorm) || fl.includes(q));
        })
        .slice(0, 12)
        .map((fid) => ({
          id: fid,
          displayName: fid,
          family: '_fetched',
          seriesLabel: '当前接口拉取',
          capTag: '',
          capTone: 'muted',
          aliases: [],
        }));
      if (extra.length) {
        groups.push({ family: '_fetched', label: '当前接口拉取', items: extra });
      }
    }
    return groups;
  }

  function closeSpecModelDrawer({ immediate = false } = {}) {
    const drawer = $('fp-spec-model-drawer');
    const input = $('fp-spec-model');
    clearTimeout(local.specModelDrawerCloseTimer);
    local.specModelDrawerCloseTimer = 0;
    const wasOpen = local.specModelDrawerOpen || (drawer && !drawer.hidden);
    local.specModelDrawerOpen = false;
    local.specModelActiveIdx = -1;
    local.specModelItems = [];
    if (input) input.setAttribute('aria-expanded', 'false');
    if (!drawer) return;
    drawer.dataset.open = 'false';
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
    if (immediate || reduced || !wasOpen) {
      drawer.hidden = true;
      drawer.innerHTML = '';
      return;
    }
    local.specModelDrawerCloseTimer = setTimeout(() => {
      if (!local.specModelDrawerOpen && drawer) {
        drawer.hidden = true;
        drawer.innerHTML = '';
      }
      local.specModelDrawerCloseTimer = 0;
    }, 200);
  }

  function syncSpecModelDrawerActive() {
    const drawer = $('fp-spec-model-drawer');
    if (!drawer) return;
    const opts = drawer.querySelectorAll('.fp-spec-model-opt');
    opts.forEach((btn, idx) => {
      const isAct = idx === local.specModelActiveIdx;
      btn.classList.toggle('is-active', isAct);
      if (isAct) btn.scrollIntoView({ block: 'nearest' });
    });
  }

  function openSpecModelDrawer({ expandSiblingSeries = false } = {}) {
    const input = $('fp-spec-model');
    const drawer = $('fp-spec-model-drawer');
    if (!input || !drawer) return;
    const rawVal = input.value || '';
    const curLow = rawVal.trim().toLowerCase();
    const groups = querySpecModelGroups(rawVal, { expandSiblingSeries });
    if (!groups.length) {
      closeSpecModelDrawer();
      return;
    }
    const flatItems = [];
    const checkSvg = '<svg class="fp-spec-model-opt-check" aria-hidden="true" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="m3 8 3.5 3.5 6.5-7"/></svg>';
    const html = groups.map((grp) => {
      const head = `<div class="fp-spec-model-group-head"><span>${esc(grp.label)}</span><span class="num">${grp.items.length}</span></div>`;
      const rows = grp.items.map((item) => {
        const idx = flatItems.length;
        flatItems.push(item.id);
        const isSel = item.id.toLowerCase() === curLow;
        const normId = item.id.toLowerCase().replace(/[^a-z0-9]/g, '');
        const normDisp = String(item.displayName || '').toLowerCase().replace(/[^a-z0-9]/g, '');
        const subBits = [];
        if (item.displayName && normDisp && normDisp !== normId) subBits.push(item.displayName);
        if (Array.isArray(item.aliases) && item.aliases.length) {
          const shortAlias = item.aliases.find((a) => a.length <= 10);
          if (shortAlias) subBits.push(`简称 ${shortAlias}`);
        }
        const subHtml = subBits.length ? `<span class="fp-spec-model-opt-sub">${esc(subBits.join(' · '))}</span>` : '';
        const capHtml = item.capTag ? `<span class="fp-badge" data-tone="${esc(item.capTone || 'muted')}">${esc(item.capTag)}</span>` : '';
        return `
          <button type="button" class="fp-spec-model-opt" role="option" data-spec-model-pick="${esc(item.id)}" data-spec-model-idx="${idx}" aria-selected="${String(isSel)}">
            <span class="fp-spec-model-opt-main">
              <span class="fp-spec-model-opt-id">${esc(item.id)}</span>
              ${subHtml}
            </span>
            <span class="fp-spec-model-opt-side">${capHtml}${isSel ? checkSvg : ''}</span>
          </button>`;
      }).join('');
      return head + rows;
    }).join('');
    clearTimeout(local.specModelDrawerCloseTimer);
    local.specModelDrawerCloseTimer = 0;
    const wasVisible = !drawer.hidden && drawer.dataset.open === 'true';
    local.specModelItems = flatItems;
    const selectedIdx = flatItems.findIndex((id) => id.toLowerCase() === curLow);
    local.specModelActiveIdx = selectedIdx >= 0 ? selectedIdx : 0;
    local.specModelDrawerOpen = true;
    drawer.innerHTML = html;
    drawer.hidden = false;
    if (!wasVisible) {
      drawer.dataset.open = 'false';
      void drawer.offsetHeight;
    }
    drawer.dataset.open = 'true';
    input.setAttribute('aria-expanded', 'true');
    syncSpecModelDrawerActive();
  }

  function selectSpecModelFromDrawer(modelId, optBtn = null) {
    const input = $('fp-spec-model');
    const drawer = $('fp-spec-model-drawer');
    if (drawer && optBtn) {
      drawer.querySelectorAll('.fp-spec-model-opt[aria-selected="true"]').forEach((b) => b.setAttribute('aria-selected', 'false'));
      optBtn.setAttribute('aria-selected', 'true');
    }
    if (input) input.value = modelId;
    renderSpecificProfileBanner();
    renderEtaBanners();
    closeSpecModelDrawer();
  }

  function matchLocalProfile(claimedModel) {
    const reg = local.data?.modelProfiles;
    const list = Array.isArray(reg?.profiles) ? reg.profiles : [];
    const raw = String(claimedModel || '').trim().toLowerCase();
    const tail = raw.split('/').pop().split(':')[0].replace(/_/g, '-');
    if (tail) {
      for (const p of list) {
        if (String(p.id || '').toLowerCase() === tail) return p;
      }
      for (const p of list) {
        for (const pat of (p.patterns || [])) {
          try {
            if (new RegExp(pat, 'i').test(tail)) return p;
          } catch (_) {}
        }
      }
    }
    return null;
  }

  function renderSpecificProfileBanner() {
    const box = $('fp-spec-profile-banner');
    if (!box) return;
    const modelVal = ($('fp-spec-model')?.value || '').trim();
    const proto = $('fp-spec-protocol')?.value || local.specificProtocol || 'openai';
    const prof = matchLocalProfile(modelVal);
    if (!prof) {
      box.innerHTML = `
        <div class="fp-spec-profile-head">
          <strong>通用专项画像</strong>
          <span class="fp-badge" data-tone="muted">未精确建档</span>
        </div>
        <span class="muted-label">输入常见旗舰（如 gpt-6.3-astra / gemini-4-neon / claude-opus-5.5 / ds1214 / qwen4-max）可自动匹配多模态能力分水岭与干净开销基线。</span>`;
      return;
    }
    const labels = { image: '图', audio: '音', video: '视', av_sync: '音画同步', pdf: 'PDF' };
    const caps = prof.capabilities || {};
    const capPills = Object.entries(labels).map(([k, lbl]) => {
      const lv = caps[k] || 'protocol_dependent';
      const tone = lv === 'native' ? 'ok' : (lv === 'none' ? 'muted' : 'accent');
      const txt = lv === 'native' ? `${lbl} 原生` : (lv === 'none' ? `${lbl} 无` : `${lbl} 协议依赖`);
      return `<span class="fp-badge" data-tone="${tone}">${txt}</span>`;
    }).join('');
    const suggestFiles = prof.id === 'gpt-6.3-astra' && proto === 'responses' && local.specificMode === 'http';
    const prefProto = (prof.preferredProtocols || [])[0] || '';
    const protoHint = local.specificMode === 'http' && prefProto && !(prof.preferredProtocols || []).includes(proto)
      ? `<span class="fp-badge" data-tone="warn">推荐协议：${esc(prefProto.toUpperCase())}</span>`
      : '';
    box.innerHTML = `
      <div class="fp-spec-profile-head">
        <strong>${esc(prof.displayName)}</strong>
        <div class="fp-row-actions">
          <span class="fp-badge" data-tone="accent">${esc(prof.vendorName || prof.family)}</span>
          ${protoHint}
          ${suggestFiles ? '<span class="fp-badge" data-tone="ok">推荐开启 Files API</span>' : ''}
        </div>
      </div>
      <div class="fp-spec-cap-pills">${capPills}</div>`;
  }

  function buildBlackHoleSlot(destroyed) {
    return `<span class="fp-bh-slot" data-destroyed="${String(Boolean(destroyed))}" aria-hidden="true"><img class="fp-bh-fallback" src="/static/blackhole-gargantua.png" alt=""></span>`;
  }

  function renderDesktopSpecificPack(desk) {
    const box = $('fp-spec-pack-info');
    if (!box) return;
    const pack = desk?.specificPack;
    if (!pack) {
      window.BenchBlackHole?.unmount?.();
      box.innerHTML = '点击上方按钮将在桌面生成带黑洞图标的隔离测试包（PNG/WAV/MP4/PDF + 提示词）；打开目录单独拖入媒体文件发送并判卷，完成后自动销毁，或直接删除桌面黑洞文件夹同步销毁。';
      return;
    }
    const destroyed = Boolean(pack.destroyed);
    const reqCnt = Number(pack.requiredCount ?? (pack.files || []).length);
    const gradedCnt = Number(pack.gradedCount ?? 0);
    const allClientUnsup = !destroyed && reqCnt > 0 && gradedCnt >= reqCnt
      && (pack.files || []).every((f) => (pack.grades || {})[f.id]?.status === 'unsupported_by_client');
    const reasonMap = {
      graded_complete: { text: '全部判卷完成 · 已自动销毁桌面黑洞包', tone: 'ok' },
      deleted_from_desktop: { text: '桌面黑洞文件已删除 · 会话已同步销毁', tone: 'warn' },
      manual_destroy: { text: '已手动销毁桌面黑洞包', tone: 'muted' },
      app_shutdown: { text: '应用退出已自动销毁', tone: 'muted' },
    };
    const statusInfo = destroyed
      ? (reasonMap[pack.destroyedReason] || { text: '已销毁', tone: 'muted' })
      : (allClientUnsup
        ? { text: `已填 ${gradedCnt}/${reqCnt} · 均为客户端未支持（已保留测试包供重测）`, tone: 'warn' }
        : { text: `运行中 · 已判 ${gradedCnt}/${reqCnt}（完成后自动销毁）`, tone: 'accent' });
    const filesHtml = (pack.files || []).map((f) => {
      const g = (pack.grades || {})[f.id];
      const badge = g
        ? `<span class="fp-badge" data-tone="${esc(g.tone || 'muted')}" title="${esc(g.detail || '')}">${esc(g.statusLabel || g.status)}</span>`
        : `<span class="fp-badge" data-tone="muted">${destroyed ? '未回填' : '待回填'}</span>`;
      const copyBtn = destroyed ? '' : `<button type="button" class="fp-mini-btn" data-spec-pack-copy="${esc(f.id)}">复制提示词</button>`;
      const detailLine = (g && g.detail && (g.status === 'unsupported_by_client' || g.tone === 'alert' || g.tone === 'warn'))
        ? `<div class="muted-label" style="font-size:11.5px;margin-top:-2px">${esc(g.detail)}</div>`
        : '';
      return `<div class="fp-desk-meta-row"><span><strong>${esc(f.filename)}</strong> (${Math.round((f.sizeBytes || 0) / 1024 * 10) / 10} KB)</span><div class="fp-row-actions">${copyBtn}${badge}</div></div>${detailLine}`;
    }).join('');
    const c5g = (pack.grades || {}).c5_canary;
    const c5Html = c5g
      ? `<div class="fp-desk-meta-row"><span><strong>C5 金丝雀</strong></span><span class="fp-badge" data-tone="${esc(c5g.tone || 'muted')}">${esc(c5g.detail || c5g.status)}</span></div>`
      : '';
    const locLabel = pack.onDesktop ? `桌面 / ${pack.folderName || ''}` : (pack.packDir || '');
    const actionBtns = destroyed ? '' : `
      <div class="fp-row-actions">
        <button type="button" class="fp-mini-btn fp-bh-copy-primary" data-spec-pack-action="open">打开目录</button>
        <button type="button" class="fp-mini-btn fp-bh-copy-primary" data-spec-pack-action="copy-batch">复制整包提示词</button>
        <button type="button" class="fp-mini-btn fp-danger-btn" data-spec-pack-action="destroy">立即销毁</button>
      </div>`;
    const guideTip = destroyed ? '' : `
      <div class="fp-bh-tip">
        <strong>防误判提示：</strong>请勿直接拖入整个文件夹（多数桌面端如 Codex Desktop 拖文件夹仅传路径文本，不附带媒体内容）；请先点「打开目录」全选或逐个拖入具体媒体文件，再点「复制整包提示词」或各文件「复制提示词」一起发送。若桌面端禁工具时不直传 MP4/PDF，返回 unsupported 将标为「客户端未支持」，不会误判为模型降代。
      </div>`;
    const gradeBtn = $('fp-spec-pack-grade-btn');
    if (gradeBtn) gradeBtn.disabled = destroyed;
    box.innerHTML = `
      <div class="fp-bh-head">
        ${buildBlackHoleSlot(destroyed)}
        <div class="fp-bh-head-meta">
          <div class="fp-desk-meta-row">
            <strong>黑洞测试包 #${esc(pack.sessionCode)}</strong>
            <span class="fp-badge" data-tone="accent">${esc(pack.profileName || '')}</span>
          </div>
          <span class="fp-badge" data-tone="${esc(statusInfo.tone)}" style="align-self:flex-start">${esc(statusInfo.text)}</span>
        </div>
      </div>
      <div class="fp-desk-meta-row">
        <span class="muted-label" style="font-family:var(--fp-mono);font-size:12px" title="${esc(pack.packDir || '')}">${destroyed ? '原位置：' : '位置：'}${esc(locLabel)}</span>
        ${actionBtns}
      </div>
      ${guideTip}
      ${filesHtml}
      ${c5Html}
      ${destroyed ? '' : `<div class="muted-label">直接删除桌面该黑洞文件夹亦可立即销毁本轮会话 · 提示词文件：${esc(pack.promptSheetPath || '')}</div>`}`;
    const bhSlot = box.querySelector('.fp-bh-slot');
    if (bhSlot && window.BenchBlackHole) {
      window.BenchBlackHole.mount(bhSlot, pack);
    }
  }

  function renderSpecificResult(ident) {
    const box = $('fp-specific-result');
    if (!box) return;
    const runs = ident?.specificRuns || [];
    if (!runs.length) {
      box.innerHTML = '<div class="muted-label" style="padding:18px 4px">尚未执行专项核验。可在左侧同时运行「特定模型多模态（M1–M5/M6）」与「上下文污染检测（C1–C6）」，或单独执行上下文污染快检。</div>';
      return;
    }
    if (!local.selectedSpecificId || !runs.some((r) => r.id === local.selectedSpecificId)) {
      local.selectedSpecificId = runs[0].id;
    }
    const run = runs.find((r) => r.id === local.selectedSpecificId) || runs[0];
    const pol = run.pollution || {};
    const mods = run.modalities || [];
    const prim = run.primitives;
    const { grp: curGrp, mdl: curMdl } = currentGroupModel();
    const isPinned = Boolean(curMdl?.specificSnapshot?.runId === run.id);

    const confounderText = String(run.confounderWarning || '').replace(/，当前端点并非干净原生 API——不仅影响日常对话质量与缓存计费，也可能干扰 Dubias\/Pamela 行为分布与多模态探针结果。?/g, '');
    const confounderHtml = confounderText
      ? `<div class="fp-spec-confounder"><strong>前置上下文污染警示：</strong>${esc(confounderText)}</div>`
      : '';
    const comboHtml = run.comboDiagnosis
      ? `<div class="fp-spec-combo"><strong>组合诊断：</strong>${esc(run.comboDiagnosis)}</div>`
      : '';
    const snapCmp = run.snapshotCompare;
    const snapCmpHtml = snapCmp
      ? `<div class="fp-drift-card" data-status="${esc(snapCmp.status || 'ok')}"><span class="fp-badge" data-tone="${snapCmp.status === 'alert' ? 'alert' : 'ok'}">${esc(snapCmp.statusLabel)}</span> ${esc(snapCmp.summary)}</div>`
      : '';

    const modCardsHtml = mods.map((m) => {
      const metaBits = [];
      if (m.mediaDroppedSuspected) metaBits.push('疑似静默丢弃媒体');
      if (m.filesApiCleanup) {
        metaBits.push(m.filesApiCleanup.deleted ? 'Files API 已清理 DELETE' : (m.filesApiCleanup.uploaded ? 'Files API 清理待核' : 'Files API 未上传'));
      }
      if (m.httpStatus) metaBits.push(`HTTP ${m.httpStatus}`);
      const modDetailText = String(m.detail || '').replace(
        /(不支持该模态字段\/格式)（[^）]*）(?:（且\s*\/v1\/files\s*上传被网关拒收，无法走官方\s*file_id\s*视频链路）)?(?=，属协议\/网关未透传)/g,
        '$1',
      );
      return `
        <div class="fp-spec-item" data-tone="${esc(m.tone || 'muted')}">
          <div class="fp-spec-item-top">
            <strong>${esc(m.name || m.id)}</strong>
            <span class="fp-badge" data-tone="${esc(m.tone || 'muted')}">${esc(m.statusLabel || m.status)}</span>
          </div>
          <div class="fp-spec-item-detail">${esc(modDetailText)}</div>
          ${metaBits.length ? `<div class="fp-spec-item-meta num">${metaBits.map((b) => `<span>${esc(b)}</span>`).join('')}</div>` : ''}
        </div>`;
    }).join('');

    const primHtml = prim && Array.isArray(prim.signals) && prim.signals.length ? `
      <div class="fp-spec-item fp-spec-item-wide" data-tone="${esc(prim.tone || 'muted')}">
        <div class="fp-spec-item-top">
          <strong>${esc(prim.name || 'M5 原生原语')}</strong>
          <span class="fp-badge" data-tone="${esc(prim.tone || 'muted')}">${esc((prim.protocol || '').toUpperCase())}</span>
        </div>
        <div class="fp-spec-prim-grid">
          ${prim.signals.map((s) => `
            <div class="fp-spec-prim-item" data-tone="${esc(s.tone || 'muted')}">
              <span class="fp-spec-prim-label">${esc(s.label)}</span>
              <span class="fp-badge fp-spec-prim-val" data-tone="${esc(s.tone || 'muted')}">${esc(s.value)}</span>
            </div>`).join('')}
        </div>
      </div>` : '';

    const mmSectionHtml = (mods.length || primHtml) ? `
      <section class="fp-spec-section" aria-label="特定模型多模态能力矩阵">
        <div class="fp-spec-section-head">
          <strong>特定模型多模态能力矩阵</strong>
          <span class="fp-badge" data-tone="${esc(run.capabilityTone || 'muted')}">${esc(run.capabilityLabel || '已核验')}</span>
        </div>
        <div class="fp-spec-grid">${modCardsHtml}${primHtml}</div>
      </section>` : '';

    const pollItems = pol.items || [];
    const pollCardsHtml = pollItems.map((it) => {
      const metaBits = [];
      if (it.measuredPromptTokens != null) metaBits.push(`实测 ${it.measuredPromptTokens} tok`);
      if (Array.isArray(it.expectedRange)) metaBits.push(`干净参考 ${it.expectedRange[0]}–${it.expectedRange[1]} tok`);
      if (it.estimatedInjectedTokens != null && it.estimatedInjectedTokens > 0) metaBits.push(`估算注入 +${it.estimatedInjectedTokens} tok`);
      if (it.protocolProof) metaBits.push('协议层铁证');
      if (Array.isArray(it.unrequestedToolNames) && it.unrequestedToolNames.length) metaBits.push(`未请求工具: ${it.unrequestedToolNames.join(', ')}`);
      if (it.hits) metaBits.push(`头${it.hits.head ? '✓' : '✗'} 中${it.hits.mid ? '✓' : '✗'} 尾${it.hits.tail ? '✓' : '✗'}`);
      const detailText = String(it.detail || '')
        .replace(/（注：不排除零副作用的极短温和前缀）/g, '')
        .replace(/（超出干净上限约\s*\+\d+\s*tok(?:，[^）]+)?）/g, '');
      return `
        <div class="fp-spec-item" data-tone="${esc(it.tone || 'muted')}">
          <div class="fp-spec-item-top">
            <strong>${esc(it.name || it.id)}</strong>
            <span class="fp-badge" data-tone="${esc(it.tone || 'muted')}">${esc(it.status)}</span>
          </div>
          <div class="fp-spec-item-detail">${esc(detailText)}</div>
          ${metaBits.length ? `<div class="fp-spec-item-meta num">${metaBits.map((b) => `<span>${esc(b)}</span>`).join('')}</div>` : ''}
        </div>`;
    }).join('');

    const pollSummaryText = String(pol.summary || '').replace(/；不排除零副作用的极短温和前缀/g, '');
    const pollSectionHtml = pollItems.length ? `
      <section class="fp-spec-section" aria-label="上下文纯净度体检卡">
        <div class="fp-spec-section-head">
          <strong>上下文纯净度体检卡（C1–C6 · 零越狱双轨）</strong>
          <span class="fp-badge" data-tone="${esc(pol.tone || 'muted')}">${esc(pol.verdictLabel || '已核验')}</span>
        </div>
        <div class="muted-label">${esc(pollSummaryText)}</div>
        <div class="fp-spec-grid">${pollCardsHtml}</div>
      </section>` : '';

    const histHtml = runs.slice(0, 6).map((r) => `
      <button type="button" class="fp-hist-chip" data-fp-spec="${esc(r.id)}" aria-selected="${String(r.id === run.id)}">
        <i class="fp-hist-dot" style="background:${_toneColorVar(r.tone)}"></i>${esc((r.claimedModel || '未指定').split('/').pop())} · ${esc((r.verdictLabel || '').split(' · ')[0])}${r.simulated ? ' · 模拟' : ''}
      </button>
    `).join('');

    box.innerHTML = `
      <div class="fp-result-top">
        <div class="fp-result-title">
          <span class="fp-badge" data-tone="${esc(run.tone || 'muted')}">${esc(run.verdictLabel || '专项完成')}</span>
          <strong>${esc(run.claimedModel || '未指定模型')}</strong>
          <span class="fp-badge" data-tone="accent">${esc((run.protocol || run.mode || '').toUpperCase())}</span>
          ${run.hostMediated ? '<span class="fp-badge" data-tone="muted">宿主链路</span>' : ''}
          ${run.simulated ? '<span class="fp-badge" data-tone="accent">离线演示</span>' : ''}
        </div>
        <div class="fp-row-actions">
          <button type="button" class="soft-btn" id="fp-spec-snapshot-btn" data-run-id="${esc(run.id)}" ${isPinned ? 'disabled' : ''}>
            ${isPinned ? '已存为专项快照' : '存为分组专项快照'}
          </button>
          <button type="button" class="fp-mini-btn" data-spec="copy">复制脱敏证据</button>
        </div>
      </div>
      <div class="fp-viz-summary" data-tone="${esc(run.tone || '')}">
        <span>${esc(run.summary || '')}</span>
        <span class="num muted-label">${esc(run.profile?.displayName || '')} · ${run.requests || 0} 步</span>
      </div>
      ${confounderHtml}
      ${comboHtml}
      ${snapCmpHtml}
      ${mmSectionHtml}
      ${pollSectionHtml}
      <div class="fp-history-bar"><span class="muted-label">最近专项：</span>${histHtml}</div>
    `;
  }

  function render(data) {
    if (!data) return;
    if (window.BenchService) {
      local.data = data;
      if (data.customProviders) applyCustomProvidersPayload(data.customProviders);
      renderMatrix(data.rows);
      window.BenchService.render(data, activeProvider());
      return;
    }
    if (!local.data && data.useLiveHost) {
      // Do not suggest a fixture model for a live provider.
      for (const field of ['fp-id-model','fp-model-input']) {
        const input = $(field);
        if (input.value===input.defaultValue) input.value='';
      }
    }
    local.data = data;
    if (data.customProviders) applyCustomProvidersPayload(data.customProviders);
    else renderProviderUI();
    if (data.progress) local.progress = data.progress;
    syncGroupControls(data.identification);
    renderKpis(data.summary, data.identification);
    renderCliOptions(data.cliOptions);
    renderMatrix(data.rows);
    renderIdentResult(data.identification);
    renderProbeResult(data.probeRuns, data.probeBaselines);
    renderSpecificResult(data.identification);
    renderDesktopHarvestPanel(data.desktopHarvest);
    renderDesktopSpecificPack(data.desktopHarvest);
    syncFormVisibility();
    if (local.bankOpen) refreshBankList();
  }

  function fillProbeFromAgent(agentKey, channel = '') {
    if (window.BenchService) return window.BenchService.fill(agentKey, channel);
    const rows = local.data?.rows || [];
    const row = rows.find((r) => r.agent === agentKey && (!channel || r.channel === channel))
      || rows.find((r) => r.agent === agentKey);
    if (!row) return;
    const isCliOpt = (local.data?.cliOptions || []).some((o) => o.key === agentKey);
    const isDeskOpt = (local.data?.desktopHarvest?.clients || []).some((c) => c.key === agentKey);
    if (channel === 'desktop' && isDeskOpt && !isOfflineInstalled()) {
      local.identMode = 'desktop';
      local.deskClient = agentKey;
      if ($('fp-desk-client')) $('fp-desk-client').value = agentKey;
      local.probeMode = 'http';
    } else if (isCliOpt && channel !== 'desktop') {
      local.probeMode = 'cli';
      local.probeCli = agentKey;
      local.identMode = 'cli';
      local.identCli = agentKey;
      if ($('fp-cli-select')) $('fp-cli-select').value = agentKey;
      if ($('fp-id-cli-select')) $('fp-id-cli-select').value = agentKey;
    } else if (isDeskOpt && !isOfflineInstalled()) {
      local.identMode = 'desktop';
      local.deskClient = agentKey;
      if ($('fp-desk-client')) $('fp-desk-client').value = agentKey;
      local.probeMode = 'http';
    } else if (isCliOpt) {
      local.probeMode = 'cli';
      local.probeCli = agentKey;
      local.identMode = 'cli';
      local.identCli = agentKey;
      if ($('fp-cli-select')) $('fp-cli-select').value = agentKey;
      if ($('fp-id-cli-select')) $('fp-id-cli-select').value = agentKey;
    } else {
      local.probeMode = 'http';
      local.identMode = 'http';
    }
    const modelName = row.observedModel && row.observedModel !== '未上报' ? row.observedModel : '';
    if (modelName) {
      if ($('fp-model-input')) $('fp-model-input').value = modelName;
      if ($('fp-id-model')) $('fp-id-model').value = modelName;
    }
    const lowM = (modelName || '').toLowerCase();
    if (agentKey === 'dsh' || /deepseek|1214|1017|6\.3|gemini-4|opus-5|qwen4|glm-5\.4/.test(lowM)) {
      local.identEngine = 'dubias';
      local.deskPackMode = 'dubias';
    }
    local.activeTab = 'identify';
    syncFormVisibility();
    $('fp-l1-heading')?.closest('section')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    local.onToast(`已将 ${row.name} 带入 L1 盲测工作台`);
  }

  async function apiPost(url, bodyObj, signal) {
    const res = await fetch(url, {
      signal, method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Bench-Fingerprint': '1' },
      body: JSON.stringify(bodyObj || {}),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(body.detail || `HTTP ${res.status}`);
      err.status = res.status;
      err.body = body;
      if (body.code !== undefined) err.code = body.code;
      if (body.reasonCodes !== undefined) err.reasonCodes = body.reasonCodes;
      if (body.planDiff !== undefined) err.planDiff = body.planDiff;
      if (body.progress !== undefined) err.progress = body.progress;
      if (body.reportId !== undefined) err.reportId = body.reportId;
      if (body.rootId !== undefined) err.rootId = body.rootId;
      throw err;
    }
    return body;
  }

  async function executeIdentify() {
    if (local.identRunning) return;
    if (isOfflineInstalled() && local.identMode === 'desktop') {
      local.onToast('安装版离线模式不执行桌面回采；请显式使用 --live 或 --demo');
      return;
    }
    local.identRunning = true;
    local.enrollOpen = false;
    syncFormVisibility();
    try {
      const { ch, grp, mdl } = currentGroupModel();
      const body = await apiPost('/api/fingerprint/identify', {
        mode: local.identMode,
        engine: local.identEngine,
        channel: ch,
        groupId: grp?.id || '',
        groupModelId: mdl?.id || '',
        pairRunId: local.six ? ($('fp-pair-ref')?.value || '') : '',
        sixChecks: local.six && local.identMode==='http' && local.identEngine==='dubias',
        versionCheck: local.version && local.identMode==='http' && local.identEngine==='dubias',
        versionBudget: Number($('fp-version-budget').value),
        auditTarget: Number($('fp-audit-target').value),
        auditRate: Number($('fp-audit-rate').value),
        auditDeployment: $('fp-audit-deployment').value.trim(),
        versionKnowledge: Boolean($('fp-version-knowledge').checked),
        versionRefill: local.version && Boolean($('fp-version-refill').checked),
        includeSpecific: local.six && Boolean($('fp-six-inc-specific')?.checked),
        includePollution: local.six && Boolean($('fp-six-inc-pollution')?.checked),
        profile: local.identProfile,
        protocol: $('fp-id-protocol')?.value || local.identProtocol,
        includeTokenizer: ($('fp-id-tok-select')?.value || 'on') === 'on',
        ...(local.identMode === 'http' ? httpConfig() : {}),
        cliAgent: $('fp-id-cli-select')?.value || local.identCli,
        model: $('fp-id-model')?.value || '',
        ...(local.data?.installed ? {} : { simScenario: $('fp-id-sim-select')?.value || local.identSim }),
      });
      if (body.run && body.run.id) local.selectedIdentId = body.run.id;
      if (body.overview) render(body.overview);
      const top1 = body.run?.verdict === 'INCONCLUSIVE' ? '—' : body.run?.topMatches?.[0]?.model || '—';
      local.onToast(body.run?.versionReview ? '版本精鉴：'+body.run.verdictLabel :
        `盲测完成：${body.run?.verdictLabel || '已完成'}（Top-1: ${top1}）`);
    } catch (err) {
      local.onToast(`盲测失败：${err.message}`);
    } finally {
      local.identRunning = false;
      local.progress = { active: false };
      syncFormVisibility();
    }
  }

  async function fetchEndpointModels(scope) {
    if (local.fetchingModels) {
      if (scope === local.fetchScope) local.modelController?.abort();
      return;
    }
    const isIdent = scope === 'identify';
    const isSpec = scope === 'specific';
    const btn = $(isIdent ? 'fp-id-fetch-models' : (isSpec ? 'fp-spec-fetch-models' : 'fp-probe-fetch-models'));
    const protocol = $(isIdent ? 'fp-id-protocol' : (isSpec ? 'fp-spec-protocol' : 'fp-protocol-select'))?.value || 'openai';
    const provider = local.provider;
    const controller = new AbortController();
    local.modelController = controller;
    local.fetchScope = scope;
    let expired = false;
    const timer = setTimeout(() => { expired = true; controller.abort(); }, 11000);
    local.fetchingModels = true;
    syncProviderLock();
    if (btn) {
      btn.textContent = '取消拉取';
    }
    try {
      const body = await apiPost('/api/fingerprint/models', { protocol, ...httpConfig() }, controller.signal);
      if (controller.signal.aborted) throw new DOMException('Cancelled','AbortError');
      const curProtoEl = $(isIdent ? 'fp-id-protocol' : (isSpec ? 'fp-spec-protocol' : 'fp-protocol-select'));
      if (provider !== local.provider || (curProtoEl && protocol !== curProtoEl.value)) return;
      const models = Array.isArray(body.models) ? body.models : [];
      local.fetchedModels[scope] = models;
      const picker = $(isIdent ? 'fp-id-model-picker' : (isSpec ? 'fp-spec-model-picker' : 'fp-probe-model-picker'));
      const cntEl = $(isIdent ? 'fp-id-models-count' : (isSpec ? 'fp-spec-models-count' : 'fp-probe-models-count'));
      const modelInput = $(isIdent ? 'fp-id-model' : (isSpec ? 'fp-spec-model' : 'fp-model-input'));
      if (cntEl) cntEl.textContent = `（共 ${models.length} 个${body.simulated ? ' · 离线演示' : ''}）`;
      if (picker) {
        picker.innerHTML = `<option value="">请选择该站可用模型（${models.length} 个）…</option>`
          + models.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join('');
        const cur = (modelInput?.value || '').trim();
        if (cur && models.includes(cur)) picker.value = cur;
      }
      syncFormVisibility();
      if (!models.length) {
        local.onToast(`当前配置未返回可用模型`);
      } else {
        local.onToast(`已拉取 ${models.length} 个可用模型`);
      }
    } catch (err) {
      local.onToast(controller.signal.aborted
        ? (expired ? '拉取超时，请检查接口后重试' : '已取消拉取')
        : '拉取模型失败：' + err.message);
    } finally {
      clearTimeout(timer);
      local.modelController = null;
      local.fetchScope = null;
      local.fetchingModels = false;
      syncProviderLock();
      if (btn) {
        btn.disabled = false;
        btn.textContent = '拉取模型';
      }
    }
  }

  async function cancelActive() {
    try {
      await apiPost('/api/fingerprint/cancel', {});
      local.onToast('已发送取消指令，正在中止当前步骤…');
    } catch (err) {
      local.onToast(`取消失败：${err.message}`);
    }
  }

  async function desktopReset() {
    if (isOfflineInstalled()) {
      local.onToast('安装版离线模式不执行桌面回采；请显式使用 --live 或 --demo');
      return;
    }
    try {
      const body = await apiPost('/api/fingerprint/desktop/reset', {
        client: $('fp-desk-client')?.value || local.deskClient,
        profile: local.identProfile === 'quick' ? 'quick' : 'standard',
        model: $('fp-id-model')?.value || '',
      });
      if ($('fp-desk-paste-input')) $('fp-desk-paste-input').value = '';
      if (body.overview) render(body.overview);
      local.onToast('已重置桌面端回采会话并生成新会话码');
    } catch (err) {
      local.onToast(`重置失败：${err.message}`);
    }
  }

  async function desktopHarvestLogs() {
    if (isOfflineInstalled()) {
      local.onToast('安装版离线模式不执行桌面回采；请显式使用 --live 或 --demo');
      return;
    }
    if (local.deskBusy) return;
    local.deskBusy = true;
    syncFormVisibility();
    try {
      const body = await apiPost('/api/fingerprint/desktop/harvest', {
        client: $('fp-desk-client')?.value || local.deskClient,
        model: $('fp-id-model')?.value || '',
      });
      if (body.run && body.run.id) local.selectedIdentId = body.run.id;
      if (body.overview) render(body.overview);
      if (body.added > 0) {
        local.onToast(`桌面端日志回采成功：新增 ${body.added} 条样本`);
      } else {
        local.onToast(`已扫描 ${body.journalsChecked || 0} 份本地日志，暂未检测到带当前会话码的新回复`);
      }
    } catch (err) {
      local.onToast(`回采失败：${err.message}`);
    } finally {
      local.deskBusy = false;
      syncFormVisibility();
    }
  }

  async function desktopPasteAnalyze() {
    if (isOfflineInstalled()) {
      local.onToast('安装版离线模式不执行桌面回采；请显式使用 --live 或 --demo');
      return;
    }
    const text = ($('fp-desk-paste-input')?.value || '').trim();
    if (!text) {
      local.onToast('请先在文本框中粘贴桌面端的回复内容');
      return;
    }
    try {
      const body = await apiPost('/api/fingerprint/desktop/paste', {
        text,
        client: $('fp-desk-client')?.value || local.deskClient,
        model: $('fp-id-model')?.value || '',
        profile: local.identProfile === 'quick' ? 'quick' : 'standard',
      });
      if ($('fp-desk-paste-input')) $('fp-desk-paste-input').value = '';
      if (body.run && body.run.id) local.selectedIdentId = body.run.id;
      if (body.overview) render(body.overview);
      local.onToast(`已解析 ${body.added} 条桌面端样本并更新 Top-5 归因`);
    } catch (err) {
      local.onToast(`解析失败：${err.message}`);
    }
  }

  async function createGroupFromInput() {
    const input = $('fp-new-group-input');
    const name = (input?.value || '').trim();
    if (!name) {
      local.onToast('请输入新分组名称');
      input?.focus();
      return;
    }
    const { key: ch, label: chLabel } = activeChannel();
    try {
      const body = await apiPost('/api/fingerprint/groups', { name, channel: ch });
      if (input) input.value = '';
      if (body.group?.id) {
        local.selectedGroupByChannel[ch] = body.group.id;
        local.selectedModelByChannel[`${ch}::${body.group.id}`] = '';
        local.selectedGroupId = body.group.id;
        local.selectedGroupModelId = '';
      }
      if (body.overview) render(body.overview);
      local.onToast(`已在「${chLabel}」创建分组「${body.group?.name || name}」`);
      $('fp-new-model-input')?.focus();
    } catch (err) {
      local.onToast(`创建分组失败：${err.message}`);
    }
  }

  async function createModelInGroupFromInput() {
    const { ch, grp } = currentGroupModel();
    if (!grp) {
      local.onToast('请先在当前渠道下创建分组');
      return;
    }
    const input = $('fp-new-model-input');
    const name = (input?.value || '').trim();
    if (!name) {
      local.onToast('请输入分组下的模型名称');
      input?.focus();
      return;
    }
    try {
      const body = await apiPost(`/api/fingerprint/groups/${encodeURIComponent(grp.id)}/models`, { name });
      if (input) input.value = '';
      if (body.model?.id) {
        local.selectedGroupByChannel[ch] = grp.id;
        local.selectedModelByChannel[`${ch}::${grp.id}`] = body.model.id;
        local.selectedGroupId = grp.id;
        local.selectedGroupModelId = body.model.id;
        applyGroupModelInputs(body.model);
      }
      if (body.overview) render(body.overview);
      local.onToast(`已在「${grp.name}」下新增模型「${body.model?.name || name}」`);
    } catch (err) {
      local.onToast(`新增模型失败：${err.message}`);
    }
  }

  async function deleteGroupById(groupId) {
    const ch = activeChannel().key;
    try {
      const res = await fetch(`/api/fingerprint/groups/${encodeURIComponent(groupId)}`, {
        method: 'DELETE',
        headers: { 'X-Bench-Fingerprint': '1' },
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
      if (local.selectedGroupByChannel[ch] === groupId) {
        local.selectedGroupByChannel[ch] = '';
      }
      delete local.selectedModelByChannel[`${ch}::${groupId}`];
      if (local.selectedGroupId === groupId) {
        local.selectedGroupId = '';
        local.selectedGroupModelId = '';
      }
      if (body.overview) render(body.overview);
      local.onToast('已删除分组');
    } catch (err) {
      local.onToast(`删除分组失败：${err.message}`);
    }
  }

  async function deleteGroupModelById(groupId, modelId) {
    const ch = activeChannel().key;
    try {
      const res = await fetch(`/api/fingerprint/groups/${encodeURIComponent(groupId)}/models/${encodeURIComponent(modelId)}`, {
        method: 'DELETE',
        headers: { 'X-Bench-Fingerprint': '1' },
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
      if (local.selectedModelByChannel[`${ch}::${groupId}`] === modelId) {
        local.selectedModelByChannel[`${ch}::${groupId}`] = '';
      }
      if (local.selectedGroupModelId === modelId) local.selectedGroupModelId = '';
      if (body.overview) render(body.overview);
      local.onToast('已移除分组下模型');
    } catch (err) {
      local.onToast(`移除模型失败：${err.message}`);
    }
  }

  async function saveIdentSnapshot(runId) {
    try {
      const { ch } = currentGroupModel();
      let { grp, mdl } = currentGroupModel();
      const run = (local.data?.identification?.runs || []).find((r) => r.id === runId);
      if (!grp) {
        const gRes = await apiPost('/api/fingerprint/groups', { name: '默认分组', channel: ch });
        grp = gRes.group;
        local.selectedGroupByChannel[ch] = grp.id;
        local.selectedGroupId = grp.id;
      }
      if (!mdl) {
        const mName = (run?.claimedModel || run?.topMatches?.[0]?.model || $('fp-id-model')?.value || '默认模型').trim();
        const mRes = await apiPost(`/api/fingerprint/groups/${encodeURIComponent(grp.id)}/models`, { name: mName });
        mdl = mRes.model;
        local.selectedModelByChannel[`${ch}::${grp.id}`] = mdl.id;
        local.selectedGroupModelId = mdl.id;
      }
      const body = await apiPost('/api/fingerprint/ident-snapshot', {
        runId,
        channel: ch,
        groupId: grp.id,
        groupModelId: mdl.id,
      });
      if (body.overview) render(body.overview);
      local.onToast(`已将信道快照存入「${grp.name} / ${mdl.name}」`);
    } catch (err) {
      local.onToast(`保存信道快照失败：${err.message}`);
    }
  }

  async function updateDubiasBank() {
    const btn = $('fp-bank-update-btn');
    if (btn && btn.disabled) return;
    if (btn) {
      btn.disabled = true;
      btn.textContent = '校验更新中…';
    }
    try {
      const body = await apiPost('/api/fingerprint/bank/update', {});
      if (body.overview) render(body.overview);
      if (local.bankOpen) await refreshBankList();
      local.onToast(body.message || '已完成 Dubias 官方指纹库检查');
    } catch (err) {
      local.onToast(`更新官方库失败：${err.message}`);
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = '检查更新官方库';
      }
    }
  }

  async function rollbackDubiasBank() {
    try {
      const body = await apiPost('/api/fingerprint/bank/rollback', {});
      if (body.overview) render(body.overview);
      if (local.bankOpen) await refreshBankList();
      local.onToast(body.message || '已回退至上一版 Dubias 指纹库');
    } catch (err) {
      local.onToast(`回退失败：${err.message}`);
    }
  }

  async function submitEnroll(runId) {
    const modelId = ($('fp-enroll-model-input')?.value || '').trim();
    if (!modelId) {
      local.onToast('请输入要收录的模型标识（如 openai/gpt-6-luna）');
      return;
    }
    try {
      const body = await apiPost('/api/fingerprint/bank/enroll', { runId, modelId });
      local.enrollOpen = false;
      if (body.overview) render(body.overview);
      if (local.bankOpen) await refreshBankList();
      local.onToast(`已将 ${body.enrolled?.id || modelId} 收录为本机官方参考指纹`);
    } catch (err) {
      local.onToast(`收录失败：${err.message}`);
    }
  }

  async function removeCustomModel(modelId) {
    try {
      const res = await fetch(`/api/fingerprint/bank/${encodeURIComponent(modelId)}`, {
        method: 'DELETE',
        headers: { 'X-Bench-Fingerprint': '1' },
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
      if (body.overview) render(body.overview);
      await refreshBankList();
      local.onToast(`已从本机自收录库移除 ${modelId}`);
    } catch (err) {
      local.onToast(`移除失败：${err.message}`);
    }
  }

  async function executeProbe() {
    if (local.running) return;
    local.running = true;
    syncFormVisibility();
    try {
      const isCli = local.probeMode === 'cli';
      const { ch, grp, mdl } = currentGroupModel();
      const body = await apiPost('/api/fingerprint/probe', {
        mode: local.probeMode,
        suite: local.probeSuite,
        channel: ch,
        groupId: grp?.id || '',
        groupModelId: mdl?.id || '',
        protocol: $('fp-protocol-select')?.value || local.probeProtocol,
        ...(isCli ? {} : httpConfig()),
        cliAgent: $('fp-cli-select')?.value || local.probeCli,
        model: $('fp-model-input')?.value || '',
        runs: isCli ? 1 : Number($('fp-runs-select')?.value || local.probeRuns),
        ...(local.data?.installed ? {} : { simulateScenario: $('fp-sim-select')?.value || local.probeSim }),
      });
      if (body.run && body.run.id) local.selectedRunId = body.run.id;
      if (body.overview) render(body.overview);
      const title = body.run?.transportFailures?.length ? '探针中断' : '探针完成';
      local.onToast(title);
    } catch (err) {
      local.onToast(`探针失败：${err.message}`);
    } finally {
      local.running = false;
      local.progress = { active: false };
      syncFormVisibility();
    }
  }

  async function saveBaseline(runId) {
    try {
      const { ch, grp, mdl } = currentGroupModel();
      const body = await apiPost('/api/fingerprint/baseline', {
        runId,
        channel: ch,
        groupId: grp?.id || '',
        groupModelId: mdl?.id || '',
      });
      if (body.overview) render(body.overview);
      local.onToast('已将该次探针保存为参考基线（仅隔离目录）');
    } catch (err) {
      local.onToast(`保存基线失败：${err.message}`);
    }
  }

  async function executeSpecific() {
    if (local.specificRunning) return;
    local.specificRunning = true;
    syncFormVisibility();
    try {
      const isHttp = local.specificMode === 'http';
      const { ch, grp, mdl } = currentGroupModel();
      const body = await apiPost('/api/fingerprint/specific', {
        mode: local.specificMode,
        channel: ch,
        groupId: grp?.id || '',
        groupModelId: mdl?.id || '',
        protocol: $('fp-spec-protocol')?.value || local.specificProtocol,
        ...(isHttp ? httpConfig() : {}),
        cliAgent: $('fp-spec-cli-select')?.value || local.specificCli,
        model: $('fp-spec-model')?.value || '',
        includeMultimodal: Boolean($('fp-spec-inc-mm')?.checked ?? true),
        includePollution: Boolean($('fp-spec-inc-poll')?.checked ?? true),
        includeNegativeBoundary: Boolean($('fp-spec-neg-boundary')?.checked),
        allowFilesApi: Boolean($('fp-spec-allow-files')?.checked),
        retentionDepth: $('fp-spec-retention-depth')?.value || 'light',
        ...(local.data?.installed ? {} : { simScenario: $('fp-spec-sim-select')?.value || local.specificSim }),
      });
      if (body.run && body.run.id) local.selectedSpecificId = body.run.id;
      if (body.overview) render(body.overview);
      local.onToast(`专项核验完成：${body.run?.verdictLabel || '已完成'}`);
    } catch (err) {
      local.onToast(`专项核验失败：${err.message}`);
    } finally {
      local.specificRunning = false;
      local.progress = { active: false };
      syncFormVisibility();
    }
  }

  async function saveSpecificSnapshot(runId) {
    try {
      const { ch } = currentGroupModel();
      let { grp, mdl } = currentGroupModel();
      const run = (local.data?.identification?.specificRuns || []).find((r) => r.id === runId);
      if (!grp) {
        const gRes = await apiPost('/api/fingerprint/groups', { name: '默认分组', channel: ch });
        grp = gRes.group;
        local.selectedGroupByChannel[ch] = grp.id;
        local.selectedGroupId = grp.id;
      }
      if (!mdl) {
        const mName = (run?.claimedModel || $('fp-spec-model')?.value || '默认模型').trim();
        const mRes = await apiPost(`/api/fingerprint/groups/${encodeURIComponent(grp.id)}/models`, { name: mName });
        mdl = mRes.model;
        local.selectedModelByChannel[`${ch}::${grp.id}`] = mdl.id;
        local.selectedGroupModelId = mdl.id;
      }
      const body = await apiPost('/api/fingerprint/specific/snapshot', {
        runId,
        channel: ch,
        groupId: grp.id,
        groupModelId: mdl.id,
      });
      if (body.overview) render(body.overview);
      local.onToast(`已将专项能力与纯净度快照存入「${grp.name} / ${mdl.name}」`);
    } catch (err) {
      local.onToast(`保存专项快照失败：${err.message}`);
    }
  }

  function setSpecPackWarn(msg) {
    const el = $('fp-spec-pack-warn');
    if (!el) return;
    if (!msg) {
      el.textContent = '';
      el.classList.add('hidden');
    } else {
      el.textContent = msg;
      el.classList.remove('hidden');
    }
  }

  async function generateDesktopSpecificPack() {
    if (local.specPackBusy) return;
    local.specPackBusy = true;
    setSpecPackWarn('');
    try {
      const body = await apiPost('/api/fingerprint/specific/pack', {
        model: $('fp-spec-model')?.value || '',
      });
      if (body.overview) render(body.overview);
      if (!body.pack?.destroyed) window.BenchBlackHole?.respawn?.();
      const where = body.pack?.onDesktop ? '桌面' : '隔离目录';
      local.onToast(`已在${where}生成黑洞测试包 #${body.pack?.sessionCode || ''}，请点「打开目录」单独拖入媒体文件并配合提示词发送`);
    } catch (err) {
      local.onToast(`导出测试包失败：${err.message}`);
    } finally {
      local.specPackBusy = false;
    }
  }

  async function destroyDesktopSpecificPack() {
    setSpecPackWarn('');
    try {
      const body = await apiPost('/api/fingerprint/specific/pack/destroy', {});
      if (body.overview) render(body.overview);
      local.onToast('已销毁桌面黑洞测试包');
    } catch (err) {
      local.onToast(`销毁失败：${err.message}`);
    }
  }

  async function openDesktopSpecificPack() {
    try {
      await apiPost('/api/fingerprint/specific/pack/open', {});
    } catch (err) {
      local.onToast(`无法打开目录：${err.message}`);
    }
  }

  async function gradeDesktopSpecificReply() {
    const text = ($('fp-spec-pack-reply')?.value || '').trim();
    if (!text) {
      local.onToast('请先粘贴桌面端的回复内容');
      return;
    }
    setSpecPackWarn('');
    try {
      const body = await apiPost('/api/fingerprint/specific/pack/grade', {
        kind: $('fp-spec-pack-kind')?.value || 'auto',
        text,
        model: $('fp-spec-model')?.value || '',
      });
      if ($('fp-spec-pack-reply')) $('fp-spec-pack-reply').value = '';
      if (body.overview) render(body.overview);
      if (body.allClientUnsupported) {
        setSpecPackWarn('当前所有项均为「客户端未支持 / 未透传」，尚未获得有效模型判分；已保留测试包供你单独拖入文件重测，或改走 HTTP 通道验证。');
      }
      const suffix = body.autoDestroyed ? ' · 全部判卷完成，已自动销毁桌面黑洞包' : '';
      const items = Array.isArray(body.gradedItems) ? body.gradedItems : (body.grade ? [body.grade] : []);
      const batchN = Number(body.gradedBatchCount || items.length || 1);
      let summaryTxt;
      if (batchN > 1) {
        const okN = items.filter((g) => g.status === 'native_pass' || g.status === 'boundary_consistent').length;
        const unsupN = items.filter((g) => g.status === 'unsupported_by_client').length;
        const failN = Math.max(0, items.length - okN - unsupN);
        const parts = [];
        if (okN) parts.push(`${okN} 项通过`);
        if (unsupN) parts.push(`${unsupN} 项客户端未支持`);
        if (failN) parts.push(`${failN} 项异常`);
        summaryTxt = `批量判卷完成（${parts.join(' / ') || `${batchN} 项`}）`;
      } else {
        summaryTxt = `判卷完成：${body.grade?.statusLabel || body.grade?.status || '已完成'}`;
      }
      local.onToast(`${summaryTxt}${suffix}`);
    } catch (err) {
      setSpecPackWarn(err.message);
      local.onToast(`未计入判卷：${err.message}`);
    }
  }

  function bind({ onToast, onReturnMonitor } = {}) {
    bindProvider();
    if (typeof onToast === 'function') local.onToast = onToast;
    if (typeof onReturnMonitor === 'function') local.onReturnMonitor = onReturnMonitor;
    window.addEventListener('ab:fp-viz-mode', () => {
      if (window.BenchService) return window.BenchService.repaint();
      if (local.data?.identification) renderIdentResult(local.data.identification);
    });
    window.addEventListener('ab:theme-changed', () => {
      requestAnimationFrame(() => {
        if (!window.BenchService) paintRadarCanvases($('fp-ident-result'));
        else window.BenchService.paintTheme?.();
        window.BenchBlackHole?.refreshTheme?.();
      });
    });

    document.querySelectorAll('#fp-filter-bar [data-fp-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        local.filter = btn.dataset.fpFilter;
        document.querySelectorAll('#fp-filter-bar [data-fp-filter]').forEach((b) => {
          b.setAttribute('aria-selected', String(b === btn));
        });
        updateSegPill($('fp-filter-bar'), false);
        if (local.data) renderMatrix(local.data.rows);
      });
    });

    $('fp-search-input')?.addEventListener('input', (ev) => {
      local.search = ev.target.value;
      if (local.data) renderMatrix(local.data.rows);
    });

    if (window.BenchService) {
      const matrixWrap = $('fp-matrix-pill')?.parentElement;
      if (matrixWrap && typeof ResizeObserver !== 'undefined') {
        new ResizeObserver(() => updateMatrixPill(true)).observe(matrixWrap);
      }
      if (typeof ResizeObserver !== 'undefined') {
        const segRo = new ResizeObserver((entries) => {
          for (const e of entries) updateSegPill(e.target, true);
        });
        $('page-fingerprint')?.querySelectorAll('.fp-seg-bar').forEach((bar) => segRo.observe(bar));
      }
      requestAnimationFrame(() => syncAllSegPills(true));
      window.BenchService.bind({ onToast: local.onToast, onReturnMonitor: local.onReturnMonitor, apiPost, copyText, activeProvider, selectMatrixRow,
        panel: openProviderModal, selectProviderById, renderProviderUI, setProviderUnlockedVisual, mode: _getFpVizMode,
        syncSegPills: syncAllSegPills,
        clearPassiveFilter,
        isProviderDrawerOpen: () => Boolean($('fp-provider-drawer') && !$('fp-provider-drawer').hidden),
        closeProviderDrawer: (restore = false) => setProviderOpen(false, restore) });
      return;
    }

    $('fp-bank-search')?.addEventListener('input', (ev) => {
      local.bankQuery = ev.target.value;
      refreshBankList();
    });

    $('fp-bank-toggle-btn')?.addEventListener('click', () => {
      local.bankOpen = !local.bankOpen;
      syncFormVisibility();
      if (local.bankOpen) refreshBankList();
    });
    $('fp-group-toggle-btn')?.addEventListener('click', () => {
      local.groupDrawerOpen = !local.groupDrawerOpen;
      syncGroupControls(local.data?.identification);
    });
    $('fp-group-add-btn')?.addEventListener('click', () => {
      local.groupDrawerOpen = true;
      syncGroupControls(local.data?.identification);
      $('fp-new-group-input')?.focus();
    });
    $('fp-model-add-btn')?.addEventListener('click', () => {
      local.groupDrawerOpen = true;
      syncGroupControls(local.data?.identification);
      if (local.selectedGroupId) $('fp-new-model-input')?.focus();
      else $('fp-new-group-input')?.focus();
    });
    $('fp-new-group-submit')?.addEventListener('click', createGroupFromInput);
    $('fp-new-model-submit')?.addEventListener('click', createModelInGroupFromInput);
    $('fp-new-group-input')?.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') { ev.preventDefault(); createGroupFromInput(); }
    });
    $('fp-new-model-input')?.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') { ev.preventDefault(); createModelInGroupFromInput(); }
    });
    $('fp-group-select')?.addEventListener('change', (ev) => {
      const ch = activeChannel().key;
      local.selectedGroupByChannel[ch] = ev.target.value;
      local.selectedModelByChannel[`${ch}::${ev.target.value}`] = '';
      local.selectedGroupId = ev.target.value;
      local.selectedGroupModelId = '';
      syncGroupControls(local.data?.identification);
      const { mdl } = currentGroupModel();
      applyGroupModelInputs(mdl);
      if (local.data) {
        renderIdentResult(local.data.identification);
        renderProbeResult(local.data.probeRuns, local.data.probeBaselines);
      }
    });
    $('fp-group-model-select')?.addEventListener('change', (ev) => {
      const ch = activeChannel().key;
      const gid = local.selectedGroupByChannel[ch] || local.selectedGroupId;
      local.selectedModelByChannel[`${ch}::${gid}`] = ev.target.value;
      local.selectedGroupModelId = ev.target.value;
      syncGroupControls(local.data?.identification);
      const { mdl } = currentGroupModel();
      applyGroupModelInputs(mdl);
      if (local.data) {
        renderIdentResult(local.data.identification);
        renderProbeResult(local.data.probeRuns, local.data.probeBaselines);
      }
    });
    $('fp-group-list')?.addEventListener('click', (ev) => {
      const delGrp = ev.target.closest('[data-del-group]');
      if (delGrp) {
        ev.stopPropagation();
        deleteGroupById(delGrp.dataset.delGroup);
        return;
      }
      const delMdl = ev.target.closest('[data-del-model-id]');
      if (delMdl) {
        ev.stopPropagation();
        deleteGroupModelById(delMdl.dataset.delGroupId, delMdl.dataset.delModelId);
        return;
      }
      const row = ev.target.closest('.fp-group-model-row');
      if (row) {
        const ch = activeChannel().key;
        local.selectedGroupByChannel[ch] = row.dataset.groupId;
        local.selectedModelByChannel[`${ch}::${row.dataset.groupId}`] = row.dataset.groupModelId;
        local.selectedGroupId = row.dataset.groupId;
        local.selectedGroupModelId = row.dataset.groupModelId;
        syncGroupControls(local.data?.identification);
        const { mdl } = currentGroupModel();
        applyGroupModelInputs(mdl);
        if (local.data) {
          renderIdentResult(local.data.identification);
          renderProbeResult(local.data.probeRuns, local.data.probeBaselines);
        }
      }
    });
    $('fp-bank-update-btn')?.addEventListener('click', updateDubiasBank);
    $('fp-bank-rollback-btn')?.addEventListener('click', rollbackDubiasBank);

    $('fp-tab-identify')?.addEventListener('click', () => { closeSpecModelDrawer(); local.activeTab = 'identify'; syncFormVisibility(); syncChannelView(); });
    $('fp-tab-probe')?.addEventListener('click', () => { closeSpecModelDrawer(); local.activeTab = 'probe'; syncFormVisibility(); syncChannelView(); });
    $('fp-tab-specific')?.addEventListener('click', () => { closeSpecModelDrawer(); local.activeTab = 'specific'; syncFormVisibility(); syncChannelView(); });

    // Specific Verification Tab controls
    $('fp-spec-mode-http')?.addEventListener('click', () => { closeSpecModelDrawer(); local.specificMode = 'http'; syncFormVisibility(); syncChannelView(); });
    $('fp-spec-mode-cli')?.addEventListener('click', () => { closeSpecModelDrawer(); local.specificMode = 'cli'; syncFormVisibility(); syncChannelView(); });
    $('fp-spec-mode-desktop')?.addEventListener('click', () => {
      if (isOfflineInstalled()) {
        local.onToast('安装版离线模式不生成桌面资产包；请显式使用 --live 或 --demo');
        return;
      }
      closeSpecModelDrawer();
      local.specificMode = 'desktop'; syncFormVisibility(); syncChannelView();
    });
    $('fp-spec-protocol')?.addEventListener('change', (ev) => {
      local.specificProtocol = ev.target.value;
      local.fetchedModels.specific = [];
      renderSpecificProfileBanner();
      syncFormVisibility();
    });
    $('fp-spec-cli-select')?.addEventListener('change', (ev) => { local.specificCli = ev.target.value; renderEtaBanners(); syncChannelView(); });
    const specModelInput = $('fp-spec-model');
    const specModelDrawer = $('fp-spec-model-drawer');
    specModelInput?.addEventListener('compositionstart', () => { local.specModelComposing = true; });
    specModelInput?.addEventListener('compositionend', () => {
      local.specModelComposing = false;
      renderSpecificProfileBanner();
      renderEtaBanners();
      openSpecModelDrawer();
    });
    specModelInput?.addEventListener('input', () => {
      renderSpecificProfileBanner();
      renderEtaBanners();
      if (!local.specModelComposing) openSpecModelDrawer();
    });
    specModelInput?.addEventListener('focus', () => {
      const val = (specModelInput.value || '').trim().toLowerCase();
      if (!val) return;
      const isExact = getSpecModelCatalog().some((it) => it.id.toLowerCase() === val);
      if (!isExact) openSpecModelDrawer();
    });
    specModelInput?.addEventListener('keydown', (ev) => {
      if (local.specModelComposing) return;
      if (ev.key === 'ArrowDown') {
        ev.preventDefault();
        if (!local.specModelDrawerOpen) {
          openSpecModelDrawer({ expandSiblingSeries: true });
        } else if (local.specModelItems.length) {
          local.specModelActiveIdx = (local.specModelActiveIdx + 1) % local.specModelItems.length;
          syncSpecModelDrawerActive();
        }
      } else if (ev.key === 'ArrowUp') {
        if (local.specModelDrawerOpen && local.specModelItems.length) {
          ev.preventDefault();
          local.specModelActiveIdx = (local.specModelActiveIdx - 1 + local.specModelItems.length) % local.specModelItems.length;
          syncSpecModelDrawerActive();
        }
      } else if (ev.key === 'Enter') {
        if (local.specModelDrawerOpen && local.specModelActiveIdx >= 0 && local.specModelItems[local.specModelActiveIdx]) {
          ev.preventDefault();
          selectSpecModelFromDrawer(local.specModelItems[local.specModelActiveIdx]);
        }
      } else if (ev.key === 'Escape') {
        if (local.specModelDrawerOpen) {
          ev.preventDefault();
          ev.stopPropagation();
          closeSpecModelDrawer();
        }
      } else if (ev.key === 'Tab') {
        if (local.specModelDrawerOpen) closeSpecModelDrawer();
      }
    });
    specModelDrawer?.addEventListener('mousedown', (ev) => {
      if (ev.target.closest('[data-spec-model-pick]')) {
        // Keep input focused while allowing global pointerdown press-ripple & click to complete
        ev.preventDefault();
      }
    });
    specModelDrawer?.addEventListener('click', (ev) => {
      const opt = ev.target.closest('[data-spec-model-pick]');
      if (!opt) return;
      ev.preventDefault();
      ev.stopPropagation();
      selectSpecModelFromDrawer(opt.dataset.specModelPick, opt);
    });
    specModelDrawer?.addEventListener('mousemove', (ev) => {
      const opt = ev.target.closest('[data-spec-model-idx]');
      if (!opt) return;
      const idx = Number(opt.dataset.specModelIdx);
      if (Number.isInteger(idx) && idx !== local.specModelActiveIdx) {
        local.specModelActiveIdx = idx;
        syncSpecModelDrawerActive();
      }
    });
    document.addEventListener('pointerdown', (ev) => {
      if (!local.specModelDrawerOpen) return;
      const wrap = specModelInput?.closest('.fp-spec-model-wrap');
      if (wrap && !wrap.contains(ev.target)) closeSpecModelDrawer();
    }, true);
    $('fp-spec-fetch-models')?.addEventListener('click', () => fetchEndpointModels('specific'));
    $('fp-spec-model-picker')?.addEventListener('change', (ev) => {
      const val = ev.target.value;
      if (!val) return;
      if ($('fp-spec-model')) $('fp-spec-model').value = val;
      renderSpecificProfileBanner();
      local.onToast(`已选择模型 ${val}`);
    });
    $('fp-spec-inc-mm')?.addEventListener('change', syncFormVisibility);
    $('fp-spec-inc-poll')?.addEventListener('change', syncFormVisibility);
    $('fp-spec-neg-boundary')?.addEventListener('change', renderEtaBanners);
    $('fp-spec-preset-both')?.addEventListener('click', () => {
      if ($('fp-spec-inc-mm')) $('fp-spec-inc-mm').checked = true;
      if ($('fp-spec-inc-poll')) $('fp-spec-inc-poll').checked = true;
      syncFormVisibility();
    });
    $('fp-spec-preset-poll')?.addEventListener('click', () => {
      if ($('fp-spec-inc-mm')) $('fp-spec-inc-mm').checked = false;
      if ($('fp-spec-inc-poll')) $('fp-spec-inc-poll').checked = true;
      syncFormVisibility();
    });
    $('fp-spec-preset-mm')?.addEventListener('click', () => {
      if ($('fp-spec-inc-mm')) $('fp-spec-inc-mm').checked = true;
      if ($('fp-spec-inc-poll')) $('fp-spec-inc-poll').checked = false;
      syncFormVisibility();
    });
    $('fp-spec-sim-select')?.addEventListener('change', (ev) => {
      const sc = ev.target.value;
      local.specificSim = sc;
      const meta = (local.data?.specificScenarios || []).find((s) => s.key === sc);
      if (meta) {
        if ($('fp-spec-model') && meta.model) $('fp-spec-model').value = meta.model;
        if ($('fp-spec-protocol') && meta.protocol) {
          $('fp-spec-protocol').value = meta.protocol;
          local.specificProtocol = meta.protocol;
        }
        if ($('fp-spec-neg-boundary')) $('fp-spec-neg-boundary').checked = sc === 'claude55_boundary_spoof';
      }
      renderSpecificProfileBanner();
      syncFormVisibility();
    });
    $('fp-spec-run-btn')?.addEventListener('click', executeSpecific);
    $('fp-spec-cancel-btn')?.addEventListener('click', cancelActive);
    $('fp-spec-pack-btn')?.addEventListener('click', generateDesktopSpecificPack);
    $('fp-spec-pack-grade-btn')?.addEventListener('click', gradeDesktopSpecificReply);

    // Blind Identification controls
    $('fp-id-mode-http')?.addEventListener('click', () => { local.identMode = 'http'; syncFormVisibility(); syncChannelView(); });
    $('fp-id-mode-cli')?.addEventListener('click', () => { local.identMode = 'cli'; syncFormVisibility(); syncChannelView(); });
    $('fp-id-mode-desktop')?.addEventListener('click', () => {
      if (isOfflineInstalled()) {
        local.onToast('安装版离线模式不执行桌面回采；请显式使用 --live 或 --demo');
        return;
      }
      local.identMode = 'desktop'; syncFormVisibility(); syncChannelView();
    });
    $('fp-id-eng-dubias')?.addEventListener('click', () => {
      local.identEngine = 'dubias';
      const simEl = $('fp-id-sim-select');
      if (!local.data?.useLiveHost && !local.data?.installed && simEl && !/^(ds1214|gpt63|gemini4)/.test(simEl.value)) {
        simEl.value = 'ds1214_match';
        local.identSim = 'ds1214_match';
        if ($('fp-id-model')) $('fp-id-model').value = 'deepseek-v4.1-flash-1214';
      }
      syncFormVisibility();
    });
    $('fp-id-eng-pamela')?.addEventListener('click', () => {
      local.identEngine = 'pamela';
      const simEl = $('fp-id-sim-select');
      if (!local.data?.useLiveHost && !local.data?.installed && simEl && /^(ds1214|gpt63|gemini4)/.test(simEl.value)) {
        simEl.value = 'swap_claude_to_qwen';
        local.identSim = 'swap_claude_to_qwen';
        if ($('fp-id-model')) $('fp-id-model').value = 'anthropic/claude-opus-4.6';
      }
      syncFormVisibility();
    });
    $('fp-id-fetch-models')?.addEventListener('click', () => fetchEndpointModels('identify'));
    $('fp-id-model-picker')?.addEventListener('change', (ev) => {
      const val = ev.target.value;
      if (!val) return;
      if ($('fp-id-model')) $('fp-id-model').value = val;
      if (/deepseek-v4|1214|1017|6\.3|gemini-4|opus-5|qwen4|glm-5\.4/i.test(val)) {
        local.identEngine = 'dubias';
        syncFormVisibility();
      }
      local.onToast(`已选择模型 ${val}`);
    });
    $('fp-probe-fetch-models')?.addEventListener('click', () => fetchEndpointModels('probe'));
    $('fp-probe-model-picker')?.addEventListener('change', (ev) => {
      const val = ev.target.value;
      if (!val) return;
      if ($('fp-model-input')) $('fp-model-input').value = val;
      local.onToast(`已选择模型 ${val}`);
    });
    $('fp-id-prof-quick')?.addEventListener('click', () => { local.identProfile = 'quick'; syncFormVisibility(); });
    $('fp-id-prof-standard')?.addEventListener('click', () => { local.identProfile = 'standard'; syncFormVisibility(); });
    $('fp-id-prof-deep')?.addEventListener('click', () => { local.identProfile = 'deep'; syncFormVisibility(); });
    $('fp-id-tok-select')?.addEventListener('change', renderEtaBanners);
    $('fp-id-cli-select')?.addEventListener('change', (ev) => { local.identCli = ev.target.value; renderEtaBanners(); syncChannelView(); });
    $('fp-audit-unit')?.addEventListener('input', renderEtaBanners);
    $('fp-audit-list')?.addEventListener('click', () => auditManage('list'));
    $('fp-audit-sessions')?.addEventListener('click', e => {
      const b = e.target.closest('[data-audit-action]');
      if (b) auditManage(b.dataset.auditAction, b.dataset.session, b);
    });
    for (const id of ['fp-version-budget','fp-version-knowledge','fp-version-refill']) {
      $(id)?.addEventListener('change', syncFormVisibility);
    }
    for (const id of ['fp-check-six','fp-check-short','fp-check-version']) {
      $(id)?.addEventListener('click',()=>{
        local.six=id==='fp-check-six'; local.version=id==='fp-check-version'; syncFormVisibility();
      });
    }
    $('fp-id-run-btn')?.addEventListener('click', executeIdentify);
    $('fp-id-cancel-btn')?.addEventListener('click', cancelActive);

    // Desktop Harvest controls
    $('fp-desk-client')?.addEventListener('change', (ev) => { local.deskClient = ev.target.value; syncChannelView(); });
    $('fp-desk-pack-mode')?.addEventListener('change', (ev) => {
      local.deskPackMode = ev.target.value;
      renderDesktopHarvestPanel(local.data?.desktopHarvest);
      syncFormVisibility();
    });
    $('fp-desk-copy-btn')?.addEventListener('click', (event) => copyText($('fp-desk-prompt-box')?.value || '', '桌面端探针提示词', event.currentTarget));
    $('fp-desk-reset-btn')?.addEventListener('click', desktopReset);
    $('fp-desk-harvest-btn')?.addEventListener('click', desktopHarvestLogs);
    $('fp-desk-paste-btn')?.addEventListener('click', desktopPasteAnalyze);

    $('fp-id-sim-select')?.addEventListener('change', (ev) => {
      const sc = ev.target.value;
      local.identSim = sc;
      local.identEngine = /^(ds1214|gpt63|gemini4)/.test(sc) ? 'dubias' : 'pamela';
      const defaults = {
        ds1214_mixed:'deepseek-v4.1-flash-1214', ds1214_triple:'deepseek-v4.1-flash-1214',
        mixed_claude_qwen:'anthropic/claude-opus-4.6',
        ds1214_match: 'deepseek-v4.1-flash-1214',
        ds1214_split: 'deepseek-v4.1-flash-1214',
        ds1214_stale_1017: 'deepseek-v4.1-flash-1214',
        gpt63_match: 'gpt-6.3-astra',
        gemini4_neon_match: 'gemini-4-neon',
        swap_claude_to_qwen: 'anthropic/claude-opus-4.6',
        match_claude: 'anthropic/claude-opus-4.6',
        match_gpt5: 'openai/gpt-5.5',
        unenrolled_new: 'gpt-6-luna',
      };
      const val = defaults[sc];
      if (val && $('fp-id-model')) $('fp-id-model').value = val;
      syncFormVisibility();
    });

    // Degradation Probe controls
    $('fp-mode-http')?.addEventListener('click', () => { local.probeMode = 'http'; syncFormVisibility(); syncChannelView(); });
    $('fp-mode-cli')?.addEventListener('click', () => { local.probeMode = 'cli'; syncFormVisibility(); syncChannelView(); });
    $('fp-suite-quick')?.addEventListener('click', () => { local.probeSuite = 'quick'; syncFormVisibility(); });
    $('fp-suite-full')?.addEventListener('click', () => { local.probeSuite = 'full'; syncFormVisibility(); });
    $('fp-id-protocol')?.addEventListener('change', () => {
      local.fetchedModels.identify = [];
      syncFormVisibility();
    });
    $('fp-protocol-select')?.addEventListener('change', () => {
      local.fetchedModels.probe = [];
      syncFormVisibility();
    });
    $('fp-runs-select')?.addEventListener('change', renderEtaBanners);
    $('fp-cli-select')?.addEventListener('change', (ev) => { local.probeCli = ev.target.value; renderEtaBanners(); syncChannelView(); });
    $('fp-run-btn')?.addEventListener('click', executeProbe);
    $('fp-probe-cancel-btn')?.addEventListener('click', cancelActive);

    // Keep estimated finish clock fresh every 10s while on Page 6
    setInterval(() => {
      if (document.body.dataset.activePage !== 'fingerprint' || document.hidden) return;
      renderEtaBanners();
    }, 10000);

    const matrixWrap = $('fp-matrix-pill')?.parentElement;
    if (matrixWrap && typeof ResizeObserver !== 'undefined') {
      new ResizeObserver(() => updateMatrixPill(true)).observe(matrixWrap);
    }
    if (typeof ResizeObserver !== 'undefined') {
      const segRo = new ResizeObserver((entries) => {
        for (const e of entries) updateSegPill(e.target, true);
      });
      $('page-fingerprint')?.querySelectorAll('.fp-seg-bar').forEach((bar) => segRo.observe(bar));
    }
    requestAnimationFrame(() => syncAllSegPills(true));
    const page = $('page-fingerprint');
    if (page) {
      page.addEventListener('keydown', (ev) => {
        if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing) return;
        if (ev.target.matches('tr[data-fp-agent]') && ['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(ev.key)) {
          const rows = Array.from($('fp-l0-tbody')?.querySelectorAll('tr[data-fp-agent]') || []);
          const idx = rows.indexOf(ev.target);
          if (idx >= 0 && rows.length) {
            const target = ev.key === 'Home' ? rows[0] : ev.key === 'End' ? rows[rows.length - 1] : rows[(idx + (ev.key === 'ArrowUp' ? -1 : 1) + rows.length) % rows.length];
            ev.preventDefault();
            target.focus({ preventScroll: true });
            selectMatrixRow(target.dataset.fpRow || target.dataset.fpAgent);
            return;
          }
        }
        if (ev.target.matches('tr[data-fp-agent]') && ['Enter', ' '].includes(ev.key)) {
          ev.preventDefault();
          selectMatrixRow(ev.target.dataset.fpRow || ev.target.dataset.fpAgent);
          ev.target.focus({ preventScroll: true });
          return;
        }
        const bar = ev.target.closest('.fp-seg-bar');
        if (!bar || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(ev.key)) return;
        const tabs = Array.from(bar.querySelectorAll('button:enabled'));
        const next = tabs.indexOf(ev.target) + (ev.key === 'ArrowLeft' ? -1 : 1);
        const target = ev.key === 'Home' ? tabs[0] : ev.key === 'End' ? tabs.at(-1) : tabs[(next + tabs.length) % tabs.length];
        ev.preventDefault();
        target.focus();
        target.click();
      });
      page.addEventListener('click', (ev) => {
        const fillBtn = ev.target.closest('[data-fp-fill]');
        if (fillBtn) {
          ev.stopPropagation();
          fillProbeFromAgent(fillBtn.dataset.fpFill, fillBtn.dataset.fpChannel || '');
          return;
        }
        const delModel = ev.target.closest('[data-fp-del-model]');
        if (delModel) {
          ev.stopPropagation();
          removeCustomModel(delModel.dataset.fpDelModel);
          return;
        }
        const row = ev.target.closest('tr[data-fp-agent]');
        if (row) {
          selectMatrixRow(row.dataset.fpRow || row.dataset.fpAgent);
          return;
        }
        const action = ev.target.closest('[data-six]')?.dataset.six;
        if(action){
          const cur=local.data?.identification?.runs?.find(x=>x.id===local.selectedIdentId);
          if(!cur)return;
          if(action==='copy'){
            if(!navigator.clipboard?.writeText || !cur.evidenceJSON){local.onToast('当前环境不支持复制');return;}
            navigator.clipboard.writeText(JSON.stringify({sha256:cur.evidenceDigest,record:cur.evidenceJSON},null,2))
              .then(()=>local.onToast('已复制脱敏记录与校验摘要')).catch(()=>local.onToast('复制失败，请检查剪贴板权限'));
          }else{
            local.proofId=local.proofId===cur.id?null:cur.id;
            renderIdentResult(local.data.identification);
            $('fp-ident-result').querySelector('[data-six=proof]')?.focus({preventScroll:true});
          }
          return;
        }
        const identChip = ev.target.closest('[data-fp-ident]');
        if (identChip) {
          local.selectedIdentId = identChip.dataset.fpIdent;
          local.enrollOpen = false;
          if (local.data) renderIdentResult(local.data.identification);
          return;
        }
        const hist = ev.target.closest('[data-fp-run]');
        if (hist) {
          local.selectedRunId = hist.dataset.fpRun;
          if (local.data) renderProbeResult(local.data.probeRuns, local.data.probeBaselines);
          return;
        }
        const snapBtn = ev.target.closest('#fp-ident-snapshot-btn');
        if (snapBtn && !snapBtn.disabled) {
          saveIdentSnapshot(snapBtn.dataset.runId);
          return;
        }
        const enrollToggle = ev.target.closest('#fp-enroll-toggle-btn');
        if (enrollToggle && !enrollToggle.disabled) {
          local.enrollOpen = !local.enrollOpen;
          if (local.data) renderIdentResult(local.data.identification);
          $('fp-enroll-model-input')?.focus();
          return;
        }
        const enrollCancel = ev.target.closest('#fp-enroll-cancel-btn');
        if (enrollCancel) {
          local.enrollOpen = false;
          if (local.data) renderIdentResult(local.data.identification);
          return;
        }
        const enrollSubmit = ev.target.closest('#fp-enroll-submit-btn');
        if (enrollSubmit) {
          submitEnroll(enrollSubmit.dataset.runId);
          return;
        }
        const baseBtn = ev.target.closest('#fp-save-baseline');
        if (baseBtn && !baseBtn.disabled) {
          saveBaseline(baseBtn.dataset.runId);
          return;
        }
        const specChip = ev.target.closest('[data-fp-spec]');
        if (specChip) {
          local.selectedSpecificId = specChip.dataset.fpSpec;
          if (local.data) renderSpecificResult(local.data.identification);
          return;
        }
        const specSnapBtn = ev.target.closest('#fp-spec-snapshot-btn');
        if (specSnapBtn && !specSnapBtn.disabled) {
          saveSpecificSnapshot(specSnapBtn.dataset.runId);
          return;
        }
        const specPackCopyBtn = ev.target.closest('[data-spec-pack-copy]');
        if (specPackCopyBtn) {
          const cid = specPackCopyBtn.dataset.specPackCopy;
          const pack = local.data?.desktopHarvest?.specificPack;
          const item = (pack?.prompts || []).find((p) => p.id === cid);
          if (item?.prompt) {
            copyText(item.prompt, `${item.filename} 提示词`, specPackCopyBtn);
          } else {
            local.onToast('当前测试包已销毁或无可用提示词');
          }
          return;
        }
        const specPackBtn = ev.target.closest('[data-spec-pack-action]');
        const specPackAct = specPackBtn?.dataset.specPackAction;
        if (specPackAct === 'copy-batch') {
          const pack = local.data?.desktopHarvest?.specificPack;
          if (pack?.batchPrompt) {
            copyText(pack.batchPrompt, '整包 4 合 1 提示词', specPackBtn);
          } else {
            local.onToast('当前测试包已销毁或无整包提示词');
          }
          return;
        }
        if (specPackAct === 'destroy') {
          destroyDesktopSpecificPack();
          return;
        }
        if (specPackAct === 'open') {
          openDesktopSpecificPack();
          return;
        }
        const specCopy = ev.target.closest('[data-spec="copy"]');
        if (specCopy) {
          const cur = (local.data?.identification?.specificRuns || []).find((x) => x.id === local.selectedSpecificId);
          if (cur?.evidenceJSON && navigator.clipboard?.writeText) {
            navigator.clipboard.writeText(JSON.stringify({ sha256: cur.evidenceDigest, record: cur.evidenceJSON }, null, 2))
              .then(() => local.onToast('已复制脱敏专项证据与摘要'))
              .catch(() => local.onToast('复制失败，请检查剪贴板权限'));
          } else {
            local.onToast('当前环境不支持复制');
          }
        }
      });
    }
  }

  window.BenchFingerprint = {
    bind,
    render,
    syncPill() {
      window.BenchService?.activate();
      updateMatrixPill(true);
      syncAllSegPills(true);
    },
    updateProgress(prog) {
      local.progress = prog || { active: false };
      syncProviderLock();
      if (window.BenchService) return window.BenchService.progress(local.progress);
      renderProgressBox();
    },
    onReconnect() {
      window.BenchService?.onReconnect?.();
    },
    clearPassiveFilter,
    focusAgent(target) {
      const S = fpState();
      const normalized = S ? S.normalizeFocusTarget(target) : null;
      if (S && normalized) {
        S.setEvent(normalized);
        const st = S.getState();
        if (st.selectedPassiveRowKey) local.selectedAgent = st.selectedPassiveRowKey;
      } else if (typeof target === 'string' && target) {
        local.selectedAgent = target;
      } else if (target && typeof target === 'object') {
        const ref = target.eventRef || target;
        if (ref.agentKey) {
          local.selectedAgent = (ref.channelHint === 'desktop' || ref.channelHint === 'cli')
            ? `${ref.agentKey}:${ref.channelHint}`
            : ref.agentKey;
        }
      }
      if (window.BenchService) window.BenchService.focusAgent(normalized || target);
      if (local.data) renderMatrix(local.data.rows);
    },
    async capture(target) {
      if (window.BenchService) return window.BenchService.capture(target);
      if (!local.data) {
        const res = await fetch('/api/fingerprint');
        if (res.ok) render(await res.json());
      }
      if (target.startsWith('fingerprint-six') && local.data?.isCapture && !local.data?.useLiveHost) {
        local.activeTab='identify';
        local.identMode='http';
        local.identEngine='dubias';
        local.six=true;
        local.version=false;
        const demo=target.includes('split') ? 'ds1214_triple' : 'ds1214_match';
        const item=local.data.identification.runs.find(r=>r.profile==='six' && r.simScenario===demo);
        $('fp-id-sim-select').value=demo;
        $('fp-id-sim-select').dispatchEvent(new Event('change'));
        local.selectedIdentId=item?.id;
        local.proofId=target.includes('proof') ? item?.id:null;
        syncFormVisibility();
        renderIdentResult(local.data.identification);
        $('page-fingerprint').scrollTop=0;
        if (local.proofId) $('six-why').scrollIntoView({block:'center',behavior:'instant'});
      } else if (target.startsWith('fingerprint-provider')) {
        local.activeTab = 'probe';
        local.probeMode = 'http';
        local.probeSuite = 'quick';
        syncFormVisibility();
        if (target.endsWith('-settings')) openProviderModal();
        else if (local.providers.length) setProviderOpen(true);
        $('page-fingerprint').scrollTop = 0;
      } else if (target === 'fingerprint-budget' || target === 'fingerprint-quick') {
        local.activeTab = 'probe';
        local.probeMode = 'http';
        local.probeSuite = target === 'fingerprint-quick' ? 'quick' : 'full';
        syncFormVisibility();
        if (local.data?.useLiveHost === false && local.data?.isCapture === true) {
          $('fp-protocol-select').value = target.endsWith('budget') ? 'responses' : 'openai';
          $('fp-protocol-select').dispatchEvent(new Event('change'));
          $('fp-sim-select').value = target.endsWith('budget') ? 'budget_over' : 'verified';
          $('fp-sim-select').dispatchEvent(new Event('change'));
          await executeProbe();
        }
        $('page-fingerprint').scrollTop = 0;
      } else if (target === 'fingerprint-probe') {
        local.activeTab = 'probe';
        local.probeMode = 'cli';
        local.probeSuite = 'full';
        syncFormVisibility();
        const runs = local.data?.probeRuns || [];
        if (runs[0]) {
          local.selectedRunId = runs[0].id;
          renderProbeResult(runs, local.data?.probeBaselines);
        }
        $('page-fingerprint').scrollTop = 0;
      } else if (target === 'fingerprint-specific') {
        local.activeTab = 'specific';
        local.specificMode = 'http';
        syncFormVisibility();
        renderSpecificResult(local.data?.identification);
        $('page-fingerprint').scrollTop = 0;
      } else if (target === 'fingerprint-desktop') {
        local.activeTab = 'identify';
        local.identMode = isOfflineInstalled() ? 'http' : 'desktop';
        syncFormVisibility();
        $('page-fingerprint').scrollTop = 0;
      } else if (target === 'fingerprint-l0') {
        local.activeTab = 'identify';
        syncFormVisibility();
        const sec = $('fp-l0-heading')?.closest('section');
        if (sec) sec.scrollIntoView({ behavior: 'instant', block: 'start' });
      } else {
        local.activeTab = 'identify';
        local.identMode = 'http';
        local.enrollOpen = false;
        syncFormVisibility();
        const runs = local.data?.identification?.runs || [];
        if (runs[0]) {
          local.selectedIdentId = runs[0].id;
          renderIdentResult(local.data?.identification);
        }
        $('page-fingerprint').scrollTop = 0;
      }
    },
  };
})();
