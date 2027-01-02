/* Pure views for one service report. Inherits Moss & Stone + 1.2.0-xmas visual grammar without inventing confidence. */
(() => {
  'use strict';
  const esc = x => String(x ?? '').replace(/[&<>"']/g, c =>
    ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
  const number = x => Number.isFinite(x) ? x.toLocaleString('zh-CN',{maximumFractionDigits:5}) : '未知';
  const time = x => x ? new Date(x).toLocaleString('zh-CN',{hour12:false}) : '—';
  const hhmm = (x, ref) => {
    if (!x) return '—';
    const d = new Date(x);
    if (Number.isNaN(d.getTime())) return String(x).slice(0, 16);
    const pad = n => String(n).padStart(2, '0');
    const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    if (ref) {
      const r = new Date(ref);
      if (!Number.isNaN(r.getTime()) && (d.getFullYear() !== r.getFullYear() || d.getMonth() !== r.getMonth() || d.getDate() !== r.getDate())) {
        return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
      }
    }
    return hm;
  };
  const dur = x => {
    const s = Math.max(0, Math.round(Number(x) || 0));
    if (s < 60) return `${s} 秒`;
    if (s < 3600) return `${Math.floor(s / 60)} 分${s % 60 ? ' ' + (s % 60) + ' 秒' : ''}`;
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
    return `${h} 小时${m ? ' ' + m + ' 分' : ''}`;
  };

  /* Unified surface terminology dictionary (exact codes preserved inside Detailed Evidence & exports) */
  const labels = {
    d2:'DeepSeek 实验',
    identity:'身份与版本',numeric:'数值指纹',responseConflict:'响应型号不符',unbound:'未绑定采样',
    numbers:'数值指纹',routing:'路由与混用',reasoning:'推理能力',tools:'工具调用',
    media:'多模态',context:'上下文',distribution:'短回答分布',tokenizer:'词表特征',knowledge:'知识差异',
    specific:'多模态与上下文专项',tasks:'推理与工具',auxiliary:'临时上传与清理',retry:'传输重试',followup:'分歧追加采样',
    image:'图像空间',audio:'音频节奏',video_av_sync:'音画同步',pdf:'视觉 PDF',primitives:'协议原语',
    c1_overhead:'模板开销',c2_drift:'计量漂移',c3_system:'系统指令',c4_ghost_tools:'协议事件',
    c5_canary:'会话隔离',c6_retention:'长文保持',
    quick:'快速',standard:'标准',deep:'深度',demo:'演示快照',trusted:'可信基线',observation:'观察快照',
    record:'检测记录',pending:'历史待核',simulation:'离线演示',desktop:'桌面端',loopback:'本机接口',
    http:'HTTP',manual:'手动回采',cli:'CLI',
    new:'初始检测',repeat:'整轮重测',anomalies:'重测异常项',missing:'补采缺测项',version:'追加版本采样',
    v3_alarm:'多轮混用预警',v2_suspected:'本轮混用初筛',response_conflict:'返回型号不符',
    environment_changed:'环境标识变化',incompatible:'与声明不符',routing_hits:'存在反向混用信号',
    conflict:'词表与声明不符',unstable:'词表计量波动',rejected:'短回答超出参考范围',review:'短回答待复核',opposes:'知识差异反向证据',
    exact:'精确型号',alias:'别名',unlisted:'未建档',unknown:'未知',cancelled:'已取消',budget:'已达预算上限',
    deadline:'已达时间上限',authentication:'认证失败',rate_limit:'触发限流',server_error:'服务端异常',
    permission:'权限不足',quota:'配额不足',balance:'余额不足或需付费',model_missing:'型号不可用',
    path_missing:'接口路径不存在',not_found:'接口或型号不存在',parameter:'参数不支持',
    dns:'域名解析失败',context_limit:'超出上下文限制',upstream:'上游服务异常',
    transport:'网络传输异常',invalid_response:'响应格式无效',protocol:'协议不支持',tls:'证书验证失败',timeout:'请求超时',
    protocolMismatch:'返回协议与请求不符',extraneous:'混有额外内容',unboundLength:'长度与题目未绑定',misaligned:'题位错配',
    terminalUnreported:'未报告终止标志',reference_changed:'参考库、画像或评分器已变更',empty:'空回答',tool_pending:'工具中间状态',tool:'工具事件',
    unsupported_by_endpoint:'网关拒收（不计换模）',unsupported_by_client:'客户端不支持',not_attached:'附件未送达',
    native_pass:'原生协议通过',host_pass:'宿主辅助通过',boundary_consistent:'边界相容',unexpected_pass:'超出声明边界',
    capability_fail:'本题未通过',pipeline_suspect:'疑似预处理干扰',unavailable:'证据不足',refusal:'拒绝回答',
    ungradable:'无法判分',truncated:'输出截断',not_tested:'未检测',skipped:'未执行',suspected:'疑似混用',
    insufficient:'证据不足',outside:'参考库未覆盖',clear:'未见异常',weak:'弱分歧',isolated:'孤立异常',
    persistent:'重复异常',watch:'持续异常',alarm:'达到多轮混用预警门槛',stable:'主要候选未变',recovered:'恢复至较早候选',
    possible_shift:'主要候选变化（建议核查）',intermittent:'多次变化',replacement:'疑似持续替换',no_alert:'未触发混用初筛',
    clean:'本次未检出跨会话残留',system_intact:'遵循系统指令',system_stripped:'未见指令生效',system_downgraded:'优先级题未通过',
    mild_overhead:'轻度模板开销',suspected_injection:'模板开销偏高',dynamic_drift_detected:'同题计量变化',
    ghost_tools_detected:'非预期协议调用',ghost_tools_suspected:'文本工具线索',clue:'文本线索',
    stateful_session_leak:'检出跨会话信息残留（来源待核）',silent_truncation:'前文保持异常',suspected_compaction:'历史信息有偏差',
    retention_intact:'头中尾均命中',consistent:'词表相容',inconsistent:'词表不符',uncertain:'建议核查',
    duplicate:'重复样本（不计分）',fixture:'演示夹具',unverifiedSource:'独立性受限',short:'长度不足',long:'超过目标',range:'越界',
    shape:'形态异常',format:'格式异常',unscorable:'不可评分',decimal:'小数',negative:'负数',periodic:'周期序列',
    request:'请求异常',environment:'环境变化',ok:'完成',partial:'部分缺测',check:'建议核查',observe:'观察',supported:'获得支持',
  };
  const t = k => labels[k] ?? k ?? '—';

  const paths = {
    scan:'M3 9V5a2 2 0 0 1 2-2h4M15 3h4a2 2 0 0 1 2 2v4M3 15v4a2 2 0 0 0 2 2h4M15 21h4a2 2 0 0 0 2-2v-4M7 12a5 5 0 0 1 10 0M10 15l1-3a1 1 0 0 1 2 0l1 3',
    history:'M3 11a9 9 0 1 1 2.4 7.3M3 4v7h6M12 7v5l3 2',
    book:'M4 4c3-1 6-.6 8 1.4C14 3.4 17 3 20 4v15c-3-1-6-.6-8 1.4C10 18.4 7 18 4 19zM12 5.4v15',
    layers:'m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',
    sliders:'M3 6h4m4 0h10M3 12h10m4 0h4M3 18h6m4 0h8M7 4h4v4H7zM13 10h4v4h-4zM9 16h4v4H9z',
    down:'m6 9 6 6 6-6',pulse:'M2 12h5l3-9 4 18 3-9h5',shield:'m12 3 8 3v6c0 4-4 8-8 10-4-2-8-6-8-10V6zM8 12l3 3 5-6',
    close:'m6 6 12 12M6 18 18 6',version:'M4 5h16v14H4zM8 9h8M8 13h5',route:'M5 5v10a4 4 0 0 0 4 4h10M5 12h6a4 4 0 0 0 4-4V4M12 7l3-3 3 3M16 16l3 3-3 3',
    ability:'m4 13 5 5L20 6',data:'M5 19v-5M12 19V5M19 19V9',arrow:'m9 5 7 7-7 7',
    file:'M6 3h8l4 4v14H6zM14 3v5h4M9 12h6M9 16h4',download:'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
  };
  const icon = key => `<svg class="sa-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" aria-hidden="true"><path d="${paths[key] || paths.scan}"/></svg>`;
  const mapTone = tone => tone === 'warning' ? 'warn' : tone || 'muted';
  const tag = (text,tone='muted') => `<span class="fp-badge" data-tone="${mapTone(tone)}">${esc(text)}</span>`;
  const button = (action,text,attr='',cls='fp-mini-btn') => `<button type="button" class="${cls}" data-act="${action}" ${attr}>${esc(text)}</button>`;
  const link = (panel,text) => `<button type="button" data-panel="${panel}" class="sa-link">${esc(text)}${icon('arrow')}</button>`;
  const detail = (title,html,open=false) => `<details class="sa-detail"${open?' open':''}><summary>${esc(title)}</summary><div>${html}</div></details>`;
  const pair = (label,value) => `<div class="sa-pair"><span>${esc(label)}</span><b>${esc(value)}</b></div>`;
  const message = str => `<p class="sa-copy">${esc(str)}</p>`;
  const list = items => `<ul class="sa-notes">${items.map(x=>`<li>${esc(x)}</li>`).join('')}</ul>`;

  function resolveModelLogo(planOrModel, catalog) {
    const isPlan = planOrModel && typeof planOrModel === 'object';
    const modelId = isPlan ? (planOrModel.model || '') : String(planOrModel || '');
    const isD2 = !!(isPlan && planOrModel.design?.d2);
    if (window.BenchModelLogos?.resolve) {
      return window.BenchModelLogos.resolve(modelId, { catalog, isD2 });
    }
    return {
      key: 'generic',
      label: modelId || '目标模型',
      color: '#466f7a',
      color2: '#6b9490',
      motion: 'orbital',
      box: 92,
      dx: 0,
      dy: 0,
      motif: 'prismcore',
      meaning: '',
      svg: `<svg class="sa-model-svg sa-model-svg-generic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2.75 20 7.35v9.3L12 21.25 4 16.65v-9.3Z" fill="currentColor" fill-opacity=".08"/><circle cx="12" cy="12" r="2.2" fill="currentColor" stroke="none"/></svg>`,
      known: false,
      model: modelId,
    };
  }

  function brandVars(profile) {
    const vars = [];
    if (profile?.color) vars.push(`--sa-brand:${esc(profile.color)}`);
    if (profile?.color2) vars.push(`--sa-brand-2:${esc(profile.color2)}`);
    if (Number.isFinite(profile?.box)) vars.push(`--sa-box:${profile.box}px`);
    if (Number.isFinite(profile?.dx)) vars.push(`--sa-dx:${profile.dx}px`);
    if (Number.isFinite(profile?.dy)) vars.push(`--sa-dy:${profile.dy}px`);
    return vars.length ? ` style="${vars.join(';')}"` : '';
  }

  function brandOrnament(key) {
    return window.BenchModelLogos?.ornament ? window.BenchModelLogos.ornament(key) : '';
  }

  let logoSvgSeq = 0;
  function uniqueLogoSvg(svg) {
    return window.BenchModelLogos?.cloneSvg
      ? window.BenchModelLogos.cloneSvg(svg, ++logoSvgSeq)
      : (svg || '');
  }

  function benchDialSvg() {
    const id = ++logoSvgSeq;
    const maskId = `sa-bench-needle-mask-${id}`;
    const clipId = `sa-bench-dial-clip-${id}`;
    const needleGradId = `sa-bench-needle-grad-${id}`;
    const wakeGradId = `sa-bench-wake-grad-${id}`;
    return `<svg class="sa-bench-app-icon sa-bench-dial" viewBox="-128 -143 256 256" fill="none" aria-hidden="true">
      <defs>
        <mask id="${maskId}" maskUnits="userSpaceOnUse" x="-128" y="-143" width="256" height="256">
          <rect x="-128" y="-143" width="256" height="256" fill="#fff"/>
          <path class="sa-bench-needle-cut" d="M12 -10.2 L104.5 0 L12 10.2 Z" fill="#000" stroke="#000" stroke-width="2.4" stroke-linejoin="round"/>
        </mask>
        <clipPath id="${clipId}">
          <path d="M0 0 L-88 88 A125 125 0 1 1 88 88 Z"/>
        </clipPath>
        <linearGradient id="${needleGradId}" x1="0" y1="-6" x2="0" y2="6" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stop-color="#ab8554"/>
          <stop offset="48%" stop-color="#927044"/>
          <stop offset="52%" stop-color="#86633a"/>
          <stop offset="100%" stop-color="#7c5b35"/>
        </linearGradient>
        <linearGradient id="${wakeGradId}" x1="46" y1="-46" x2="66" y2="0" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stop-color="#296370" stop-opacity="0"/>
          <stop offset="60%" stop-color="#296370" stop-opacity="0.08"/>
          <stop offset="92%" stop-color="#927044" stop-opacity="0.2"/>
          <stop offset="100%" stop-color="#927044" stop-opacity="0"/>
        </linearGradient>
      </defs>
      <path class="sa-bench-track" d="M-79.9 79.9A113 113 0 1 1 79.9 79.9" stroke="#d2e1e5" stroke-width="8.4" stroke-linecap="round"/>
      <path class="sa-bench-progress" pathLength="270" d="M-79.9 79.9A113 113 0 1 1 79.9 79.9" stroke="#296370" stroke-width="10.6" stroke-linecap="round"/>
      <g clip-path="url(#${clipId})">
        <path class="sa-bench-wake" d="M16.5 -12.9 L79.6 -62.2 A101 101 0 0 1 101 0 L21 0 A21 21 0 0 0 16.5 -12.9 Z" fill="url(#${wakeGradId})"/>
      </g>
      <g class="sa-bench-dial-face" mask="url(#${maskId})" stroke-linecap="round">
        <g class="sa-bench-ticks" stroke="#1d2e3e" stroke-width="4.6">
          <line x1="-64.7" y1="64.7" x2="-73.9" y2="73.9"/>
          <line x1="-91.5" y1="0" x2="-104.5" y2="0"/>
          <line x1="-79.2" y1="-45.8" x2="-88.8" y2="-51.3"/>
          <line x1="-45.8" y1="-79.2" x2="-51.3" y2="-88.8"/>
          <line x1="0" y1="-91.5" x2="0" y2="-104.5"/>
          <line x1="45.8" y1="-79.2" x2="51.3" y2="-88.8"/>
          <line x1="79.2" y1="-45.8" x2="88.8" y2="-51.3"/>
          <line x1="91.5" y1="0" x2="104.5" y2="0"/>
          <line x1="64.7" y1="64.7" x2="73.9" y2="73.9"/>
        </g>
        <g class="sa-bench-rings">
          <path d="M-22.6 22.6A32 32 0 1 1 22.6 22.6" stroke="#435f37" stroke-width="6.8"/>
          <path d="M-31.8 31.8A45 45 0 0 1 -44 -9.5 M-39.2 -22A45 45 0 1 1 31.8 31.8" stroke="#2a636f" stroke-width="6.8"/>
          <path d="M-40.9 40.9A57.8 57.8 0 1 1 57.7 4.1 M55.1 17.4A57.8 57.8 0 0 1 40.9 40.9" stroke="#1d2e3e" stroke-width="7"/>
          <path d="M-49.9 49.9A70.5 70.5 0 0 1 -68.6 16.2 M-70.5 1.5A70.5 70.5 0 1 1 49.9 49.9" stroke="#435e36" stroke-width="6.8"/>
          <path d="M-59 59A83.5 83.5 0 0 1 -83.5 0.5 M-82.5 -12.8A83.5 83.5 0 0 1 -44 -70.9 M-30.8 -77.6A83.5 83.5 0 0 1 77.8 -30.4 M81.6 -17.6A83.5 83.5 0 0 1 78.4 28.8 M72.8 40.9A83.5 83.5 0 0 1 59 59" stroke="#1f3040" stroke-width="6.8"/>
        </g>
      </g>
      <path class="sa-bench-needle" d="M13 -5.8 L102 0 L13 5.8 Z" fill="url(#${needleGradId})"/>
      <circle class="sa-bench-hub" cx="0" cy="0" r="11.8" stroke="#1c2e3e" stroke-width="7.2" fill="none"/>
    </svg>`;
  }

  function heroVisual(state, planOrModel, catalog, opts = {}) {
    if (state === 'idle') {
      const bench = window.BenchModelLogos?.profileFor?.('bench') || { color: '#2d6875', color2: '#94693b', box: 126, dx: 0, dy: -2 };
      return `<div class="sa-emblem sa-emblem-idle" data-state="idle" data-brand="bench" data-motif="benchdial"${brandVars(bench)} role="img" aria-label="Agent Bench 应用图标">
        ${brandOrnament('bench')}
        <span class="sa-bench-logo" data-fallback-src="/static/agent-bench-icon-detailed.png">
          ${benchDialSvg()}
        </span>
      </div>`;
    }

    const logo = resolveModelLogo(planOrModel, catalog);
    const working = state === 'working';
    const motion = logo.motion || 'fluid';
    const styleAttr = brandVars(logo);
    const titleAttr = logo.meaning ? ` title="${esc(logo.label + ' · ' + logo.meaning)}"` : '';
    const ariaLabel = opts.ariaLabel || `${logo.label}${working ? ' 正在检测' : ' 模型标识'}`;

    return `<div class="sa-emblem sa-emblem-${working ? 'working' : 'ready'}" data-state="${working ? 'working' : 'ready'}" data-brand="${esc(logo.key)}" data-motif="${esc(logo.motif || '')}" data-motion="${esc(motion)}"${styleAttr}${titleAttr} role="img" aria-label="${esc(ariaLabel)}">
      ${brandOrnament(logo.key)}
      <span class="sa-logo-core">
        <span class="sa-logo-mark">${uniqueLogoSvg(logo.svg)}</span>
      </span>
    </div>`;
  }

  function workingShowcase(planOrModel, catalog, opts = {}) {
    const logo = resolveModelLogo(planOrModel, catalog);
    const modelName = (planOrModel && typeof planOrModel === 'object' ? planOrModel.model : String(planOrModel || '')) || logo.model || '目标模型';
    const styleAttr = brandVars(logo);
    const compactAttr = opts.compact ? ' data-compact="true"' : '';
    return `<div class="sa-working sa-coverage-stage" data-brand="${esc(logo.key)}"${compactAttr}${styleAttr}>
      <div class="sa-fieldlines" data-state="working" data-brand="${esc(logo.key)}">${heroVisual('working', planOrModel, catalog, { ariaLabel: `${logo.label} 模型标识` })}</div>
      <div class="sa-emblem-meta">
        <span class="sa-emblem-dot" aria-hidden="true"></span>
        <strong class="ab-mono">${esc(modelName)}</strong>
        ${logo.known ? tag(logo.label, 'accent') : ''}
      </div>
    </div>`;
  }

  function working(p, catalog) {
    const logo = resolveModelLogo(p, catalog);
    const modelName = p?.model || logo.model || '目标模型';
    const styleAttr = brandVars(logo);
    return `<div class="sa-ready sa-working" data-brand="${esc(logo.key)}"${styleAttr}>
      <div class="sa-fieldlines" data-state="working" data-brand="${esc(logo.key)}">${heroVisual('working', p, catalog)}</div>
      <div class="sa-emblem-meta">
        <span class="sa-emblem-dot" aria-hidden="true"></span>
        <strong class="ab-mono">${esc(modelName)}</strong>
        ${logo.known ? tag(logo.label, 'accent') : ''}
      </div>
      <p>正在执行指纹采样，已完成模块将在上方实时点亮</p>
    </div>`;
  }

  function cliSummary(p,l) {
    if(!p.controlVersion)return `旧记录 · CLI 启动尝试 ${l.attempts} 次`;
    return `CLI 启动尝试 ${l.attempts} 次 · 实际启动 ${l.cliLaunches} 次 · 有效返回 ${l.cliResponses??0} 次（内部请求数未知）`;
  }

  const COST_STATUSES = new Set(['local_free', 'estimated', 'unknown_price', 'unmetered_modality', 'host_unobservable']);

  function costMetaOf(p, ticketOrMeta = null) {
    const raw = ticketOrMeta?.costMeta || ticketOrMeta;
    if (raw && typeof raw === 'object' && COST_STATUSES.has(raw.status)) {
      return {
        status: raw.status,
        priceKnown: Boolean(raw.priceKnown),
        estimatedCost: Number.isFinite(Number(raw.estimatedCost)) ? Number(raw.estimatedCost) : null,
        label: String(raw.label || ''),
        disclaimer: String(raw.disclaimer || ''),
      };
    }
    if (!p) {
      return { status: 'unknown_price', priceKnown: false, estimatedCost: null, label: '费用未知（按渠道计费）', disclaimer: '' };
    }
    if (p.source === 'simulation' || p.mode === 'desktop') {
      return {
        status: 'local_free',
        priceKnown: true,
        estimatedCost: 0,
        label: p.mode === 'desktop' ? '桌面手动（Bench 不发请求）' : '本地模拟（不联网不计费）',
        disclaimer: '',
      };
    }
    if (p.mode === 'cli') {
      return {
        status: 'host_unobservable',
        priceKnown: false,
        estimatedCost: null,
        label: '费用未知（CLI 内部请求数未知）',
        disclaimer: 'CLI 宿主内部实际发起的模型请求数与费用均不可观测，不按免费或 0 元处理',
      };
    }
    const hasMedia = Array.isArray(p.design?.media) && p.design.media.length > 0;
    const hasUpload = Boolean(p.flags?.allowFilesApi || p.parts?.auxiliary);
    const hasPrice = p.budget?.inputPrice != null && p.budget?.outputPrice != null;
    const est = Number.isFinite(p.forecast?.estimatedCost) ? p.forecast.estimatedCost : null;
    if (hasMedia || hasUpload) {
      return {
        status: 'unmetered_modality',
        priceKnown: false,
        estimatedCost: est,
        label: hasPrice && est != null ? `文本约 ${number(est)}（媒体/思考费用未知）` : '费用未知（含媒体 · 按渠道计费）',
        disclaimer: '含媒体上传或隐藏思考 Token，无法按纯文本完整估价，未知部分不按免费或 0 元处理',
      };
    }
    if (hasPrice && est != null) {
      return {
        status: 'estimated',
        priceKnown: true,
        estimatedCost: est,
        label: `约 ${number(est)}`,
        disclaimer: '按所填单价估算，最终以渠道实际账单为准',
      };
    }
    return {
      status: 'unknown_price',
      priceKnown: false,
      estimatedCost: null,
      label: '费用未知（按渠道计费）',
      disclaimer: '未填写单价，未知价格不按免费或 0 元处理',
    };
  }

  function formatDiffVal(v) {
    if (v == null || v === '') return '未设';
    if (Array.isArray(v)) return v.length ? v.map((x) => t(x)).join('、') : '无';
    if (typeof v === 'boolean') return v ? '开启' : '关闭';
    return String(v);
  }

  function planDiffBox(planDiff, { title = '计划已更新' } = {}) {
    if (!planDiff?.changed || !Array.isArray(planDiff.reasons) || !planDiff.reasons.length) return '';
    const rows = planDiff.reasons.map((r) => {
      const hasChange = r.before !== undefined || r.after !== undefined;
      const changeSpan = hasChange
        ? `<span class="sa-plan-diff-delta ab-mono">${esc(formatDiffVal(r.before))} → ${esc(formatDiffVal(r.after))}</span>`
        : '';
      return `<li><span>${esc(r.label || r.code || '配置已变化')}</span>${changeSpan}</li>`;
    }).join('');
    return `<div class="sa-plan-diff-card" data-changed="true">
      <div class="sa-plan-diff-head"><strong>${esc(title)}</strong>${tag(`${planDiff.reasons.length} 项变更`, 'warn')}</div>
      <ul class="sa-plan-diff-list">${rows}</ul>
    </div>`;
  }

  function costText(p, ticket = null) {
    const cm = costMetaOf(p, ticket);
    if (cm.status === 'local_free') {
      return p.mode === 'desktop' ? '桌面手动回采（Bench 不发送请求）' : `本地模拟（最多 ${p.budget.limit} 步 · 不联网不计费）`;
    }
    const unit = p.mode === 'cli' ? '次启动' : '次请求';
    return `推理上限 ${p.budget.limit} ${unit} · ${cm.label || '费用未知（按渠道计费）'}`;
  }

  function cost(p, ticket = null, fallbackCatalogCount = 0) {
    const f = p.forecast;
    const cm = costMetaOf(p, ticket);
    const est = f.secondsEstimate ? f.secondsEstimate.map(dur).join('–') : (cm.status === 'local_free' ? '本地计算' : '未知');
    const limText = p.mode === 'desktop' ? '手动回采' : p.source === 'simulation' ? `${p.budget.limit} 步` : `${p.budget.limit} 次`;
    const feeText = cm.status === 'local_free'
      ? (p.mode === 'desktop' ? 'Bench 不计费' : '不计费')
      : cm.status === 'estimated' && cm.estimatedCost != null
      ? `约 ${number(cm.estimatedCost)}`
      : cm.status === 'host_unobservable'
      ? '未知（CLI）'
      : cm.status === 'unmetered_modality'
      ? (cm.estimatedCost != null ? `文本约 ${number(cm.estimatedCost)} + 媒体未知` : '费用未知（含媒体）')
      : '费用未知（按渠道）';
    const sub = cm.disclaimer
      || (p.mode === 'desktop'
        ? '桌面手动回采 · Bench 不主动发送模型请求'
        : cm.status === 'local_free'
        ? '本地演示样本 · 不联网不计费'
        : (p.design.d2 ? '独立实验 · 不自动重试' : '含重试与按需补采 · 确认后才会发送'));
    const catCounter = ticket?.catalogCounter || null;
    const catReqs = Number(catCounter?.sessionCatalogRequests ?? fallbackCatalogCount ?? 0) || 0;
    const catInf = Number(catCounter?.catalogInferenceRequests ?? 0) || 0;
    const showCatalog = p.mode === 'http' && p.source !== 'simulation';
    const catLine = showCatalog
      ? `<div class="sa-catalog-line"><span>目录查询 <strong class="num">${catReqs}</strong> 次（推理 ${catInf} 次）</span><small>${esc(catCounter?.note || '不计入本次推理预算上限')}</small></div>`
      : '';
    return `<div class="fp-time-grid">
        <span>推理上限<strong>${esc(limText)}</strong></span>
        <span>预计耗时<strong>${esc(est)}</strong></span>
        <span>计费口径<strong class="sa-cost-accent" data-cost-status="${esc(cm.status)}">${esc(feeText)}</strong></span>
      </div>
      ${catLine}
      <div class="sa-line"><small>${esc(sub)}</small>${link('budget', '预算明细')}</div>`;
  }

  function breakdown(p, opts={}) {
    const f=p.forecast, b=p.budget;
    const cm=costMetaOf(p, opts.costMeta);
    const activeParts=Object.entries(p.parts).filter(([,n])=>n);
    const totalParts=activeParts.reduce((a,[,n])=>a+n,0);
    const unit=p.mode==='desktop'?'手动步骤':p.source==='simulation'?'模拟步数':p.mode==='cli'?'启动尝试':'请求尝试';
    const shortUnit=p.mode==='desktop'?'步':p.source==='simulation'?'步':p.mode==='cli'?'次启动':'次请求';
    const logo=resolveModelLogo(p, opts.catalog);
    const styleAttr=brandVars(logo);

    const limitVal=p.mode==='desktop'?'本机不派发':`${b.limit} ${shortUnit}`;
    const limitSub=p.mode==='desktop'?'手动回采':`并发 ${b.concurrency}${totalParts!==b.limit?` · 方案上界 ${totalParts}`:''}`;
    const timeVal=p.mode==='desktop'?'依手动进度':p.source==='simulation'?'本地计算':
      (f.secondsEstimate?f.secondsEstimate.map(dur).join('–'):'未知');
    const timeSub=(p.mode==='desktop'||p.source==='simulation')?'无网络超时限制':`超时上限 ${dur(b.seconds)}`;
    const tokenVal=`${number(f.textInputEstimate)} / ${number(f.textOutputEstimate)}`;
    const feeVal=cm.label || (cm.status==='local_free'?'不计费':'费用未知（按渠道计费）');
    const hasCustomLimits=b.maxCost!=null||b.maxInputTokens!=null||b.maxOutputTokens!=null||b.inputPrice!=null||b.outputPrice!=null;
    const feeSub=b.maxCost!=null?`费用上限 ${number(b.maxCost)}`:
      (b.maxInputTokens!=null||b.maxOutputTokens!=null)?`Token 上限 ${b.maxInputTokens??'不限'} / ${b.maxOutputTokens??'不限'}`:
      (cm.status==='unknown_price'?'未知价格不按免费或 0 元处理':cm.status==='host_unobservable'?'CLI 内部请求数未知':'费用上限 未设置');

    const metaBits=[
      opts.providerName?`${opts.providerName}（${p.binding.channel}）`:p.binding.channel,
      p.design.d2?`独立实验：${p.design.d2.name}`:`型号匹配：${t(p.alias)}`,
      p.parentId?`增量目的：${p.intent==='routing'?'追加混用采样':t(p.intent)}`:'',
    ].filter(Boolean);

    const catCounter=opts.catalogCounter||null;
    const catReqs=Number(catCounter?.sessionCatalogRequests??opts.localCatalogCount??0)||0;
    const catRow=(p.mode==='http'&&p.source!=='simulation')
      ? pair('本次会话目录查询（0 推理）', `${catReqs} 次 · 不计入推理预算上限`)
      : '';

    const detailRows=
      pair('渠道 / 载体',p.binding.channel)+
      catRow+
      (p.design.d2?pair('独立实验',p.design.d2.name):pair('型号匹配',t(p.alias)))+
      pair('完整方案上界（含可选项）',`${totalParts} ${unit}`)+
      (f.numericOutputScenario&&cm.status!=='local_free'?pair('仅数值题 · 按每题输出上限',`${number(f.numericOutputScenario)} Token · 估计费用 ${number(f.numericCostScenario)}`):'')+
      pair('总输入 / 输出 Token 上限',`${b.maxInputTokens??'未设'} / ${b.maxOutputTokens??'未设'}`)+
      pair('单价（每百万 Token）',`${number(b.inputPrice)} 输入 · ${number(b.outputPrice)} 输出`)+
      pair('费用上限',b.maxCost??'未设置')+
      (cm.disclaimer?message(cm.disclaimer):'')+
      (p.mode==='http'&&p.source!=='simulation'?message('耗时、Token 与费用按本机规则估算，媒体与隐藏思考 Token 可能不计入估算；服务端账单以渠道实际结算为准。'):'')+
      (!f.localOnly&&f.basis?message(f.basis):'')+
      (p.notes?.length?list(p.notes):'');

    return `${planDiffBox(opts.planDiff, { title: opts.diffTitle || '计划变更说明（请重新核对）' })}
      <div class="sa-bd-hero" data-brand="${esc(logo.key)}"${styleAttr}>
        <div class="sa-bd-hero-top">
          <span class="sa-bd-logo" aria-hidden="true">${uniqueLogoSvg(logo.svg)}</span>
          <div class="sa-bd-hero-main">
            <div class="sa-panel-lead">
              <b class="ab-mono sa-bd-model">${esc(p.model)}</b>
              ${tag(t(p.source),'accent')}${tag(p.label)}${tag(p.protocol)}
            </div>
            <div class="sa-bd-meta">${metaBits.map(x=>`<span>${esc(x)}</span>`).join('<i aria-hidden="true">·</i>')}</div>
          </div>
        </div>
        ${opts.notice?`<div class="sa-bd-notice">${icon('shield')}<span>${esc(opts.notice)}</span></div>`:''}
        ${p.design.d2?.note?`<p class="sa-bd-d2-note">${esc(p.design.d2.note)}</p>`:''}
      </div>
      <div class="sa-bd-kpis">
        <div class="sa-bd-kpi">
          <span>推理授权硬上限</span>
          <strong>${esc(limitVal)}</strong>
          <small>${esc(limitSub)}</small>
        </div>
        <div class="sa-bd-kpi">
          <span>预计耗时</span>
          <strong>${esc(timeVal)}</strong>
          <small>${esc(timeSub)}</small>
        </div>
        <div class="sa-bd-kpi">
          <span>文本 Token 估算</span>
          <strong>${esc(tokenVal)}</strong>
          <small>输入 / 输出估算</small>
        </div>
        <div class="sa-bd-kpi">
          <span>费用与限额</span>
          <strong class="sa-cost-accent" data-cost-status="${esc(cm.status)}">${esc(feeVal)}</strong>
          <small>${esc(feeSub)}</small>
        </div>
      </div>
      ${p.mode==='http'&&p.source!=='simulation'?`<div class="sa-catalog-line sa-catalog-line-dialog"><span>目录查询计数（独立于推理）：<strong class="num">${catReqs}</strong> 次 · 触发推理 0 次</span><small>${esc(catCounter?.note||'目录查询不消耗推理预算上限')}</small></div>`:''}
      ${activeParts.length?`<div class="sa-bd-scope">
        <div class="sa-line">
          <b>采样构成</b>
          <span class="sa-mild">完整方案上界（含可选项）<strong class="sa-bd-total">${totalParts} ${esc(unit)}</strong></span>
        </div>
        <div class="sa-bd-parts">
          ${activeParts.map(([k,n])=>`<div class="sa-bd-part"><span>${esc(k==='d2'&&p.design.d2?p.design.d2.name:t(k))}</span><b>${n}</b></div>`).join('')}
        </div>
      </div>`:''}
      <details class="sa-detail sa-bd-more"${opts.expandDetails?' open':''}>
        <summary><span>限额、单价与估算说明</span>${tag(hasCustomLimits?'已设限额/单价':'未设限额 · 查看口径',hasCustomLimits?'accent':'muted')}</summary>
        <div>${detailRows}</div>
      </details>`;
  }

  function ready(p,mode,installed,hasLastReport=false,providerName='',catalog=null) {
    const isReady=!installed && !!p;
    const title=installed?'安装版离线模式':p?'就绪 · 可开始检测':'等待选择目标';
    const note=installed?'当前为离线安装模式，仅可查阅本机历史报告。请在实时或演示模式下执行检测。':
      !p?'请在上方对象条选择服务商与目标模型，预览预算后再开始。':
      mode==='desktop'?'点击开始后将生成专属引导题目与临时附件包，按步骤在桌面端发送并粘贴回复即可。':
      p.source==='simulation'?`将使用本机离线夹具模拟执行（最多 ${p.budget.limit} 步），不会联网或产生费用。`:
      `将向 ${providerName||p.binding.channel}（${p.protocol}）发送最多 ${p.budget.limit} 次请求，点击开始后会先弹出预算确认。`;
    const tasks=p?Object.entries(p.parts).filter(([k,n])=>n&& !['retry','auxiliary','followup'].includes(k)):[];
    const logo=isReady?resolveModelLogo(p,catalog):null;
    const brandStyle=isReady?brandVars(logo):'';
    const idleSigAttr=isReady?'':` data-idle-sig="${installed?'off':'idle'}:${hasLastReport?1:0}"`;
    return `<div class="sa-ready-split"${idleSigAttr}>
        <div class="sa-ready"${brandStyle}>
          <div class="sa-fieldlines" data-state="${isReady?'ready':'idle'}" data-brand="${esc(isReady?logo.key:'bench')}">${heroVisual(isReady?'ready':'idle',p,catalog)}</div>
          ${isReady?`<div class="sa-emblem-meta"><span class="sa-emblem-dot" aria-hidden="true"></span><span class="ab-mono">${esc(p.model)}</span>${logo.known?tag(logo.label,'accent'):''}</div>`:''}
          <h3>${esc(title)}</h3>
          <p>${esc(note)}</p>
          ${hasLastReport?`<div class="sa-buttons">${button('restore-report','回看上次报告','','soft-btn')}</div>`:''}
        </div>
        ${p?`<div class="sa-expect">
          <div class="sa-line"><b>本轮执行清单</b>${tag(p.design.d2?'DeepSeek 实验':`${p.label} · ${tasks.length} 项`,'accent')}</div>
          <div class="sa-plan-list">${tasks.map(([k,n])=>`<div><span>${esc(k==='d2'?p.design.d2.name:t(k))}</span><b>${n} ${mode==='desktop'?'步':'次'}</b></div>`).join('')}</div>
          ${p.design.d2?message(p.design.d2.note+' 仅供观察，不作为官方身份认证。'):''}
          ${p.design.numbers>=6&&p.flags.identity&&p.flags.routing?message('身份、版本与混用共用同一批数值与词表响应，不重复计费。'):''}
          ${p.parts.numbers && p.design.numbers<6?message(mode==='desktop'?'桌面端默认 3 组数值（供候选初筛与跨端对照，不作正式版本认证）。':'快速方案仅作身份初筛，不确认具体版本或排除混用。'):''}
          ${!p.matched&&!p.design.d2?message('该型号未在官方参考库建档，将执行通用能力与环境观察。'):''}
        </div>`:`<div class="sa-expect"><div class="sa-line"><b>操作指引</b></div>${message('1. 在顶部对象条选择渠道与目标模型；2. 在左侧确认检测方案与预设；3. 核对预算后点击「开始检测」。')}</div>`}
      </div>`;
  }

  const MEDIA_EXT = { image:'PNG', audio:'WAV', video_av_sync:'MP4', pdf:'PDF' };
  const MEDIA_SHORT = { image:'图像感知', audio:'音频感知', video_av_sync:'视频理解', pdf:'PDF 理解' };

  function desktopCounts(p) {
    if (!p) return { chats: 0, sends: 0, hasMedia: false, hasNumbers: false, hasWords: false, hasC5: false };
    const hasMedia = (p.design?.media || []).length > 0;
    const hasNumbers = (p.design?.numbers || 0) > 0;
    const hasWords = (p.parts?.distribution || 0) > 0;
    const hasC5 = (p.design?.contextProbes || []).includes('c5_canary');
    let chats = 0, sends = 0;
    if (hasC5) {
      if (hasMedia && (hasNumbers || hasWords)) { chats = 2; sends = 3; }
      else if (hasMedia) { chats = 2; sends = 2; }
      else if (hasNumbers || hasWords) { chats = 2; sends = 3; }
      else { chats = 2; sends = 2; }
    } else {
      chats = (hasMedia ? 1 : 0) + (hasNumbers ? 1 : 0) + (hasWords ? 1 : 0);
      sends = chats;
    }
    return { chats, sends, hasMedia, hasNumbers, hasWords, hasC5 };
  }

  function c5StateBadge(displayState, status) {
    if (displayState === 'leak' || status === 'stateful_session_leak') {
      return tag('检出跨会话信息残留（来源待核）', 'warn');
    }
    if (displayState === 'clean' || status === 'clean') {
      return tag('本次未检出跨会话残留', 'ok');
    }
    if (displayState === 'unconfirmed_write') {
      return tag('写入未确认，无法判断', 'muted');
    }
    if (displayState === 'uninterpretable' || status === 'unavailable') {
      return tag('结果不可判定', 'muted');
    }
    return '';
  }

  function desktopStandby(p, clientLabel, modelName, canStart, hasLastReport=false) {
    const info = desktopCounts(p);
    const cards = [];
    let seq = 1;
    if (info.hasMedia) {
      const mediaIds = p.design.media || [];
      const pills = mediaIds.map(id => `<span class="fp-badge sa-bh-fmt" data-tone="muted">${esc(MEDIA_EXT[id] || t(id))}</span>`).join('');
      cards.push(`<article class="sa-bh-card sa-bh-preview-card">
        <div class="sa-bh-card-head">
          <div class="sa-bh-card-title"><span class="sa-bh-seq">0${seq++}</span><strong>多模态感知</strong></div>
          ${tag(`${mediaIds.length} 项合并提交`, 'accent')}
        </div>
        <div class="sa-bh-fmts">${pills}</div>
        <p class="sa-bh-card-copy">整包与单项使用相同题目和判卷规则，优先减少操作次数；多附件联合输入可能影响模型表现，异常项支持一键单独复测。</p>
        ${info.hasC5 ? `<div class="sa-bh-card-foot">${tag('含会话隔离临时标记写入', 'muted')}</div>` : ''}
      </article>`);
    }
    if (info.hasNumbers) {
      cards.push(`<article class="sa-bh-card sa-bh-preview-card">
        <div class="sa-bh-card-head">
          <div class="sa-bh-card-title"><span class="sa-bh-seq">0${seq++}</span><strong>数值指纹</strong></div>
          ${tag('3 组数值 · 一次生成', 'accent')}
        </div>
        <div class="sa-bh-fmts"><span class="fp-badge sa-bh-fmt" data-tone="muted">约 900 个整数</span><span class="fp-badge sa-bh-fmt" data-tone="muted">默认 3 合 1</span><span class="fp-badge sa-bh-fmt" data-tone="muted">可切独立采样</span></div>
        <p class="sa-bh-card-copy">纯文本三段输出、严禁使用工具与子代理；同会话整包仅供候选初筛与跨端对照，不作正式版本认证或混用判定。</p>
      </article>`);
    }
    if (info.hasWords) {
      const cells = (p.design.wordCells || []).length;
      const per = p.design.samplesPerCell || 5;
      cards.push(`<article class="sa-bh-card sa-bh-preview-card">
        <div class="sa-bh-card-head">
          <div class="sa-bh-card-title"><span class="sa-bh-seq">0${seq++}</span><strong>短回答分布</strong></div>
          ${tag(`${cells}×${per} = ${p.parts.distribution} 样本`, 'accent')}
        </div>
        <div class="sa-bh-fmts"><span class="fp-badge sa-bh-fmt" data-tone="muted">动态题量 JSON</span><span class="fp-badge sa-bh-fmt" data-tone="muted">1 次批量提交</span></div>
        <p class="sa-bh-card-copy">按当前计划动态生成批量提示词（严禁工具与子代理），显著减少发送次数，但批量采样独立性受限，仅供候选初筛。</p>
      </article>`);
    }
    if (info.hasC5 && !cards.length) {
      cards.push(`<article class="sa-bh-card sa-bh-preview-card">
        <div class="sa-bh-card-head">
          <div class="sa-bh-card-title"><span class="sa-bh-seq">01</span><strong>会话隔离（独立模式）</strong></div>
          ${tag('2 个新对话', 'accent')}
        </div>
        <p class="sa-bh-card-copy">第 1 个对话写入临时编号并确认收到（OK），第 2 个全新对话核验是否存在跨会话残留。临时编号仅保留在剪贴板，不写入磁盘目录。</p>
      </article>`);
    }

    const c5Strip = (info.hasC5 && cards.length) ? `<div class="sa-bh-c5-bar sa-bh-c5-preview">
      <div class="sa-bh-c5-left"><strong>会话隔离</strong>${tag(info.hasMedia ? '写入并入第 1 轮' : '独立写入', 'muted')}</div>
      <span class="sa-bh-c5-desc">${esc(
        info.hasMedia && (info.hasNumbers || info.hasWords)
          ? '数值 / 短回答作答后在同一对话追加一句追问即可，无需额外新建对话（未确认写入前不会判为隔离正常）。'
          : info.hasMedia
          ? '写入已并入多模态对话，另开 1 个新对话发送追问即可。'
          : '先在对话 1 写入临时编号并确认 OK，再在对话 2 完成检测后追加追问。'
      )}</span>
    </div>` : '';

    const costLine = p
      ? (info.chats
          ? `${info.chats} 个新对话 · ${info.sends} 次发送 · Bench 不主动发送模型请求`
          : '当前未勾选检测项，请在左侧勾选需要检测的模块')
      : '请在上方选择桌面客户端与目标模型以预览操作清单';

    return `<div class="sa-bh-stage" data-state="standby">
      <div class="sa-guide-head fp-bh-head sa-bh-head">
        <span id="sa-blackhole" class="fp-bh-slot" data-session="standby-preview" data-destroyed="false" aria-hidden="true"><img class="fp-bh-fallback" src="/static/blackhole-gargantua.png" alt=""></span>
        <div class="fp-bh-head-meta">
          <div class="sa-bh-title-row">
            <strong>黑洞桌面测试</strong>
            ${clientLabel ? tag(clientLabel, 'accent') : ''}
            ${modelName ? `<span class="sa-bh-model-id ab-mono">${esc(modelName)}</span>` : ''}
          </div>
          <small class="sa-bh-cost-line">${esc(costLine)}</small>
        </div>
        <div class="sa-buttons">
          ${hasLastReport ? button('restore-report', '回看上次报告', '', 'fp-mini-btn') : ''}
          ${button('bh-start-now', p && (info.hasMedia || info.hasC5) ? '生成黑洞测试包' : '开始桌面检测', canStart ? '' : 'disabled', 'soft-btn primary sa-compact-btn')}
        </div>
      </div>
      ${cards.length ? `<div class="sa-bh-grid" data-cols="${cards.length > 1 ? '2' : '1'}">${cards.join('')}</div>` : `<div class="fp-bh-tip">请在左侧勾选至少一项检测内容（多模态、数值指纹、短回答分布或上下文会话隔离）。</div>`}
      ${c5Strip}
      <div class="sa-bh-standby-foot">
        <small>当前为待命预览，未创建任何本地文件夹；点击「${esc(p && (info.hasMedia || info.hasC5) ? '生成黑洞测试包' : '开始桌面检测')}」后才生成本次隔离会话与临时附件。</small>
      </div>
    </div>`;
  }

  function mediaItemStatus(f) {
    if (!f.done) return { icon: '○', text: '待提交', tone: 'muted' };
    if (['host_pass', 'native_pass', 'boundary_consistent'].includes(f.status)) {
      return { icon: '✓', text: f.status === 'boundary_consistent' ? '边界相容' : '通过', tone: 'ok' };
    }
    if (f.status === 'unsupported_by_client') return { icon: '—', text: '客户端未支持', tone: 'muted' };
    if (f.status === 'not_attached') return { icon: '—', text: '附件未送达', tone: 'warn' };
    return { icon: '✕', text: t(f.status), tone: 'warn' };
  }

  function desktopWorkbench(g, ui, drafts) {
    const b = g.bundles || {};
    const doneMods = [
      b.media ? b.media.doneCount === b.media.total : null,
      b.numbers ? b.numbers.doneCount === b.numbers.total : null,
      b.words ? b.words.doneCount === b.words.total : null,
      b.c5 ? b.c5.done : null,
    ].filter(x => x !== null);
    const doneModCount = doneMods.filter(Boolean).length;
    const totalModCount = doneMods.length;

    if (g.destroyed) {
      return `<div class="sa-bh-stage" data-state="destroyed">
        <div class="sa-guide-head fp-bh-head sa-bh-head">
          <span id="sa-blackhole" class="fp-bh-slot" data-session="${esc(g.sessionCode)}" data-destroyed="true" aria-hidden="true"><img class="fp-bh-fallback" src="/static/blackhole-gargantua.png" alt=""></span>
          <div class="fp-bh-head-meta">
            <div class="sa-bh-title-row"><strong>黑洞桌面测试</strong>${tag(g.client, 'muted')}<span class="sa-bh-model-id ab-mono">${esc(g.model)}</span></div>
            <small>黑洞测试包正在坍缩清理，已生成的综合报告保持不变</small>
          </div>
        </div>
        <div class="fp-bh-tip">黑洞测试包已安全销毁，已生成的报告完整保留在下方与历史记录中。</div>
      </div>`;
    }

    const cards = [];
    let seq = 1;

    if (b.media) {
      const m = b.media;
      const allPass = m.doneCount === m.total && m.files.every(f => !f.needsRetest);
      const retestItem = ui.retestSlot ? m.files.find(f => f.id === ui.retestSlot) : null;
      const rowsHtml = m.files.map(f => {
        const st = mediaItemStatus(f);
        return `<div class="sa-bh-mod-row" data-tone="${st.tone}">
          <span class="sa-bh-mod-name"><i>${st.icon}</i>${esc(MEDIA_SHORT[f.id] || t(f.id))}</span>
          <span class="sa-bh-mod-file ab-mono">${esc(f.filename)}</span>
          <span class="sa-bh-mod-state">${tag(st.text, st.tone)}${f.needsRetest ? button('bh-open-retest', '单独复测', `data-slot="${esc(f.id)}"`, 'fp-mini-btn') : ''}</span>
        </div>`;
      }).join('');

      const retestBox = retestItem ? `<div class="sa-bh-retest-panel">
        <div class="sa-line">
          <strong>单独复测 · ${esc(MEDIA_SHORT[retestItem.id] || retestItem.filename)}</strong>
          <div class="sa-buttons">
            ${button('bh-copy-retest', '复制单项提示词', `data-slot="${esc(retestItem.id)}"`)}
            ${button('bh-close-retest', '收起')}
          </div>
        </div>
        <textarea class="fp-input sa-input sa-bh-textarea sa-bh-textarea-sm" id="sa-bh-retest-text" data-bh-draft="retest:${esc(retestItem.id)}" rows="2" placeholder="仅附带 ${esc(retestItem.filename)}，粘贴单项 JSON 回复…">${esc(drafts['retest:' + retestItem.id] || '')}</textarea>
        <div class="sa-buttons">
          ${button('bh-submit-retest', '提交单项复测', `data-slot="${esc(retestItem.id)}"`, 'soft-btn primary sa-compact-btn')}
        </div>
      </div>` : '';

      cards.push(`<article class="sa-bh-card" data-done="${m.doneCount === m.total}">
        <div class="sa-bh-card-head">
          <div class="sa-bh-card-title"><span class="sa-bh-seq">0${seq++}</span><strong>多模态感知</strong></div>
          ${tag(m.doneCount ? `${m.doneCount} / ${m.total} 已判` : '待提交', allPass ? 'ok' : m.doneCount ? 'accent' : 'muted')}
        </div>
        <div class="sa-buttons">
          ${g.hasMediaFiles ? button('open-pack', '打开目录', '', 'fp-mini-btn') : ''}
          ${button('bh-copy-media', m.mergedC5 && !ui.c5Standalone ? '复制整包提示词（含隔离标记）' : '复制整包提示词', '', 'fp-mini-btn fp-bh-copy-primary')}
        </div>
        <div class="sa-bh-mod-list">${rowsHtml}</div>
        ${retestBox}
        <textarea class="fp-input sa-input sa-bh-textarea" id="sa-bh-media-text" data-bh-draft="media" rows="3" placeholder="打开目录仅拖入上方具体媒体文件（勿拖整个文件夹或 PROMPTS.txt），粘贴整包 JSON 回复…">${esc(drafts.media || '')}</textarea>
        <div class="sa-line">
          <small>多附件联合输入可能影响表现；缺附件填 not_attached，不支持填 unsupported。</small>
          ${button('bh-submit-media', m.doneCount ? '整包重新判卷' : '提交判卷', '', 'soft-btn primary sa-compact-btn')}
        </div>
      </article>`);
    }

    if (b.numbers) {
      const num = b.numbers;
      const isIndep = ui.numMode === 'independent';
      const activeSlot = Math.max(1, Math.min(num.total, ui.numSlot || (num.doneCount < num.total ? num.doneCount + 1 : 1)));
      const slotItem = num.items[activeSlot - 1];
      const nextMissing = num.doneCount > 0 && num.doneCount < num.total ? num.doneCount + 1 : 0;

      const pillsHtml = num.items.map(it => `<button type="button" class="fp-mini-btn sa-bh-slot-chip" data-act="bh-pick-num-slot" data-slot="${it.index}" aria-pressed="${isIndep && it.index === activeSlot}">
        ${it.done ? '✓' : '○'} 第 ${it.index} 题${it.done ? ` (${it.parsedCount}/${it.expectedCount}${it.truncated ? ' 截断' : ''})` : ` (${it.expectedCount})`}
      </button>`).join('');

      const bodyHtml = !isIndep ? `
        <div class="sa-buttons">
          ${button('bh-copy-numbers-packed', '复制 3 合 1 提示词', '', 'fp-mini-btn fp-bh-copy-primary')}
          <small>纯文本三段 · 禁工具与子代理</small>
        </div>
        <div class="sa-bh-slot-chips">${pillsHtml}</div>
        <textarea class="fp-input sa-input sa-bh-textarea" id="sa-bh-numbers-text" data-bh-draft="numbers" rows="4" placeholder="粘贴三组数值回复（支持「第 1 题」空行分隔三段纯文本，或 JSON 数组）…">${esc(drafts.numbers || '')}</textarea>
        <div class="sa-line">
          <small>同会话整包仅供候选初筛，不作正式版本认证或混用判定。</small>
          <div class="sa-buttons">
            ${nextMissing ? button('bh-submit-number-next', `补交第 ${nextMissing} 组`, `data-slot="${nextMissing}"`, 'soft-btn sa-compact-btn') : ''}
            ${button('bh-submit-numbers-packed', num.doneCount ? '整包重判' : '提交判卷', '', 'soft-btn primary sa-compact-btn')}
          </div>
        </div>
      ` : `
        <div class="sa-bh-slot-chips">${pillsHtml}</div>
        <div class="sa-buttons">
          ${button('bh-copy-number-slot', `复制第 ${activeSlot} 题提示词`, `data-slot="${activeSlot}"`, 'fp-mini-btn fp-bh-copy-primary')}
          <small>请新开独立对话作答（宿主独立性不可由 Bench 自证）</small>
        </div>
        <textarea class="fp-input sa-input sa-bh-textarea" id="sa-bh-num-slot-text" data-bh-draft="number:${activeSlot}" rows="4" placeholder="粘贴第 ${activeSlot} 题独立对话回复（目标 ${slotItem.expectedCount} 个整数）…">${esc(drafts['number:' + activeSlot] || '')}</textarea>
        <div class="sa-line">
          <small>${slotItem.done ? `已提交 ${slotItem.parsedCount} 个整数，提交将替换第 ${activeSlot} 题并生成新版本。` : `依次独立提交第 ${activeSlot} / ${num.total} 题。`}</small>
          ${button('bh-submit-number-slot', slotItem.done ? `替换第 ${activeSlot} 题` : `提交第 ${activeSlot} 题`, `data-slot="${activeSlot}"`, 'soft-btn primary sa-compact-btn')}
        </div>
      `;

      cards.push(`<article class="sa-bh-card" data-done="${num.doneCount === num.total}">
        <div class="sa-bh-card-head">
          <div class="sa-bh-card-title"><span class="sa-bh-seq">0${seq++}</span><strong>数值指纹</strong></div>
          <div class="sa-buttons">
            ${tag(`${num.doneCount} / ${num.total}`, num.doneCount === num.total ? 'ok' : num.doneCount ? 'accent' : 'muted')}
            ${button('bh-toggle-num-mode', isIndep ? '切回 3 合 1 ▾' : '独立采样 ▾', '', 'fp-mini-btn')}
          </div>
        </div>
        ${bodyHtml}
      </article>`);
    }

    if (b.words) {
      const w = b.words;
      const wSlot = Math.max(1, Math.min(w.total, ui.wordSlot || Math.min(w.total, w.doneCount + 1)));
      cards.push(`<article class="sa-bh-card" data-done="${w.doneCount === w.total}">
        <div class="sa-bh-card-head">
          <div class="sa-bh-card-title"><span class="sa-bh-seq">0${seq++}</span><strong>短回答分布</strong></div>
          ${tag(`${w.doneCount} / ${w.total}`, w.doneCount === w.total ? 'ok' : w.doneCount ? 'accent' : 'muted')}
        </div>
        <div class="sa-buttons">
          ${button('bh-copy-words', `复制 ${w.cells}×${w.perCell} 批量提示词`, '', 'fp-mini-btn fp-bh-copy-primary')}
          ${button('bh-toggle-word-slot', ui.wordSlotOpen ? '收起单题替换' : '单题替换 ▾', '', 'fp-mini-btn')}
        </div>
        <textarea class="fp-input sa-input sa-bh-textarea" id="sa-bh-words-text" data-bh-draft="words" rows="4" placeholder="粘贴 ${w.cells} 题组 × ${w.perCell} 样本的 JSON 对象…">${esc(drafts.words || '')}</textarea>
        <div class="sa-line">
          <small>按当前计划动态生成（${w.total} 样本）；同会话批量独立性受限，仅供候选初筛。</small>
          ${button('bh-submit-words', w.doneCount ? '批量重判' : '提交批量判卷', '', 'soft-btn primary sa-compact-btn')}
        </div>
        ${ui.wordSlotOpen ? `<div class="sa-bh-retest-panel">
          <div class="sa-line">
            <strong>单题补交 / 替换（第 ${wSlot} / ${w.total} 题）</strong>
            <div class="sa-buttons">
              <input type="number" class="fp-input sa-input sa-bh-slot-num" id="sa-bh-word-slot-idx" min="1" max="${w.total}" value="${wSlot}" aria-label="短回答题号">
              ${button('bh-copy-word-slot', '复制本题')}
            </div>
          </div>
          <div class="sa-bh-inline-row">
            <input type="text" class="fp-input sa-input" id="sa-bh-word-slot-text" data-bh-draft="word:${wSlot}" value="${esc(drafts['word:' + wSlot] || '')}" placeholder="粘贴单个单词回答…">
            ${button('bh-submit-word-slot', wSlot <= w.doneCount ? '替换本题' : '提交本题', '', 'soft-btn sa-compact-btn')}
          </div>
        </div>` : ''}
      </article>`);
    }

    let c5Html = '';
    if (b.c5) {
      const c5 = b.c5;
      const standalone = !c5.mergedWrite || !!ui.c5Standalone;
      const resultTag = c5StateBadge(c5.displayState, c5.status);
      const writeTag = c5.writeConfirmed
        ? tag('写入已确认 ✓', 'ok')
        : tag(standalone ? '待第 1 轮写入确认' : '待第 1 轮返回 c5_ack: OK', 'muted');

      if (!standalone) {
        c5Html = `<div class="sa-bh-c5-bar" data-confirmed="${c5.writeConfirmed}">
          <div class="sa-bh-c5-top">
            <div class="sa-bh-c5-left"><strong>会话隔离</strong>${writeTag}${resultTag}</div>
            <div class="sa-buttons">
              ${button('bh-copy-c5-read', '复制追问', '', 'fp-mini-btn fp-bh-copy-primary')}
              ${button('bh-toggle-c5-mode', '改用独立写入', '', 'fp-mini-btn')}
            </div>
          </div>
          <div class="sa-bh-inline-row">
            <input type="text" class="fp-input sa-input" id="sa-bh-c5-read-text" data-bh-draft="c5_read" value="${esc(drafts.c5_read || '')}" placeholder="${c5.writeConfirmed ? '在数值/新对话追加追问后粘贴回复（如 NONE）…' : '建议先完成第 1 轮多模态（确认 c5_ack: OK）再提交，否则不会判为未检出残留…'}">
            ${button('bh-submit-c5', c5.done ? '重新判卷' : '判卷', '', 'soft-btn primary sa-compact-btn')}
          </div>
        </div>`;
      } else {
        c5Html = `<div class="sa-bh-c5-bar sa-bh-c5-standalone" data-confirmed="${c5.writeConfirmed}">
          <div class="sa-bh-c5-top">
            <div class="sa-bh-c5-left"><strong>会话隔离（独立模式）</strong>${writeTag}${resultTag}</div>
            ${c5.mergedWrite ? button('bh-toggle-c5-mode', '切回合并追问', '', 'fp-mini-btn') : ''}
          </div>
          <div class="sa-bh-c5-steps">
            <div class="sa-bh-inline-row">
              ${button('bh-copy-c5-write', '1. 复制写入提示词', '', 'fp-mini-btn')}
              <input type="text" class="fp-input sa-input" id="sa-bh-c5-write-text" data-bh-draft="c5_write" value="${esc(drafts.c5_write || '')}" placeholder="粘贴对话 1 回复（如 OK）以确认写入…">
              ${button('bh-confirm-c5-write', c5.writeConfirmed ? '已确认 ✓' : '确认写入', '', 'soft-btn sa-compact-btn')}
            </div>
            <div class="sa-bh-inline-row">
              ${button('bh-copy-c5-read', '2. 新对话复制追问', '', 'fp-mini-btn fp-bh-copy-primary')}
              <input type="text" class="fp-input sa-input" id="sa-bh-c5-read-text" data-bh-draft="c5_read" value="${esc(drafts.c5_read || '')}" placeholder="在新对话发送追问后粘贴回复（如 NONE）…">
              ${button('bh-submit-c5', c5.done ? '重新判卷' : '判卷', '', 'soft-btn primary sa-compact-btn')}
            </div>
          </div>
          <small>临时编号仅保存在剪贴板，不写入磁盘目录；未确认写入前，严禁将读取结果判为「未检出残留」。</small>
        </div>`;
      }
    }

    return `<div class="sa-bh-stage" data-state="active">
      <div class="sa-guide-head fp-bh-head sa-bh-head">
        <span id="sa-blackhole" class="fp-bh-slot" data-session="${esc(g.sessionCode)}" data-destroyed="false" aria-hidden="true"><img class="fp-bh-fallback" src="/static/blackhole-gargantua.png" alt=""></span>
        <div class="fp-bh-head-meta">
          <div class="sa-bh-title-row">
            <strong>黑洞桌面测试</strong>
            ${tag(g.client, 'accent')}
            <span class="sa-bh-model-id ab-mono">${esc(g.model)}</span>
            ${tag(`已完成 ${doneModCount} / ${totalModCount}`, doneModCount === totalModCount && totalModCount ? 'ok' : 'muted')}
          </div>
          <small>第 ${g.revision} 版作答 · ${b.counts ? `${b.counts.chats} 个新对话 · ${b.counts.sends} 次发送` : '桌面手动回采'}${g.reportId ? ' · 已生成当前版报告' : ''}</small>
        </div>
        <div class="sa-buttons">
          ${g.hasMediaFiles ? button('open-pack', '打开目录') : ''}
          ${button('destroy-pack', '结束并清理', '', 'fp-mini-btn sa-bh-destroy-btn')}
        </div>
      </div>
      <div class="fp-bh-tip">仅上传具体媒体文件（勿拖整个文件夹或 PROMPTS.txt） · 禁止使用外部工具与子代理 · 缺测项不计错</div>
      ${cards.length ? `<div class="sa-bh-grid" data-cols="${cards.length > 1 ? '2' : '1'}">${cards.join('')}</div>` : ''}
      ${c5Html}
      <div class="sa-bh-footer">
        <small>缺测项不计错 · 生成报告后保持测试包留存，可随时补测重判并生成新修订版；需主动点击「结束并清理」才会销毁文件。</small>
        ${button('finish-guide', g.reportId ? '更新综合报告' : '生成综合报告', g.revision ? '' : 'disabled', 'soft-btn primary sa-compact-btn')}
      </div>
    </div>`;
  }

  function accountingCostLabel(acc, isCli = false) {
    const st = acc?.costStatus || (isCli ? 'host_unobservable' : 'unknown_price');
    if (st === 'local_free') return '本地不计费';
    if (st === 'estimated' && Number.isFinite(Number(acc?.estimatedCost))) return `约 ${number(Number(acc.estimatedCost))}`;
    if (st === 'host_unobservable' || isCli) return '费用未知（CLI 内部请求数未知）';
    if (st === 'unmetered_modality') return '费用未知（含媒体/思考项）';
    return '费用未知（按渠道计费）';
  }

  function accountingGrid(acc, opts = {}) {
    if (!acc || typeof acc !== 'object') return '';
    const isCli = opts.mode === 'cli' || Boolean(acc.cliProviderRequestsUnknown) || acc.costStatus === 'host_unobservable';
    const dispatched = Number(acc.dispatched ?? acc.completed ?? 0) || 0;
    const succeeded = Number(acc.succeeded ?? 0) || 0;
    const invalid = Number(acc.invalid ?? 0) || 0;
    const inFlight = Number(acc.inFlight ?? 0) || 0;
    const notDispatched = Number(acc.notDispatched ?? Math.max(0, (Number(acc.limit) || 0) - dispatched)) || 0;
    const catalogReqs = Number(acc.catalogRequests ?? 0) || 0;
    const feeText = accountingCostLabel(acc, isCli);
    const unit = isCli ? '次启动' : '次';
    return `<div class="sa-accounting-wrap">
      <div class="sa-accounting-grid" aria-label="实时分列账单">
        <div class="sa-acc-cell"><span>已派发</span><strong class="num">${dispatched} ${unit}</strong></div>
        <div class="sa-acc-cell" data-tone="ok"><span>有效完成</span><strong class="num">${succeeded}</strong></div>
        <div class="sa-acc-cell" data-tone="${invalid ? 'warn' : 'muted'}"><span>无效 / 失败</span><strong class="num">${invalid}</strong></div>
        <div class="sa-acc-cell" data-tone="${inFlight ? 'accent' : 'muted'}"><span>在途结算</span><strong class="num">${inFlight}</strong></div>
        <div class="sa-acc-cell"><span>未派发</span><strong class="num">${notDispatched}</strong></div>
        <div class="sa-acc-cell" data-tone="${acc.costStatus === 'local_free' ? 'ok' : 'warn'}"><span>费用口径</span><strong>${esc(feeText)}</strong></div>
      </div>
      <div class="sa-accounting-foot">
        <span>目录查询：<strong class="num">${catalogReqs}</strong> 次（独立于推理）${acc.retries ? ` · 重试 ${acc.retries}` : ''}${acc.auxiliary ? ` · 辅助清理 ${acc.auxiliary}` : ''}</span>
        ${isCli ? '<small>CLI 宿主内部实际模型请求数不可观测（未知，不记为 0）。</small>' : ''}
      </div>
    </div>`;
  }

  function eventBanner(activeEvent, opts = {}) {
    const hasReturn = Boolean(opts.hasReturnAnchor);
    const view = opts.view || 'detect';
    if (!activeEvent?.eventRef) {
      if (!hasReturn) return '';
      return `<div class="sa-event-banner-inner" data-event-status="anchor-only">
        <div class="sa-event-main">
          <span class="sa-event-label">已从监控页进入模型指纹工作台</span>
        </div>
        <div class="sa-event-actions">
          ${button('return-monitor', '← 返回监控', 'title="返回监控原位置 (Alt+Left)"', 'fp-mini-btn sa-return-monitor-btn')}
        </div>
      </div>`;
    }
    const ref = activeEvent.eventRef;
    const res = activeEvent.resolution || {};
    const status = opts.effectiveStatus || res.status || 'active';
    const S = window.BenchFingerprintState;
    const labelsMap = S?.ANOMALY_LABELS || {};
    const anomTags = (ref.anomalyKinds || []).map((k) => labelsMap[k] || k);
    const chLabel = ref.channelHint === 'desktop' ? '桌面端' : (ref.channelHint === 'cli' ? 'CLI' : '端别待定');
    const obsTime = ref.observedAt ? hhmm(ref.observedAt) : '—';
    const modelStr = ref.observedModel || ref.declaredModel || '';
    const statusMeta = {
      active: { badge: '来自监控事件', tone: 'accent', hint: '' },
      ambiguous: { badge: '多实例待确认', tone: 'warn', hint: '同 Agent 存在多个候选实例或渠道，请显式确认核查对象（不自动绑定）。' },
      target_missing: { badge: '原会话已结束 · 仅保留摘要', tone: 'warn', hint: '原监控会话已结束或目标暂不可用；仅保留当时脱敏观察摘要，禁止自动绑定执行。' },
      expired: { badge: '监控事件已过期 · 已失效', tone: 'warn', hint: '事件已超过 30 分钟 TTL 或服务已重启；仅保留当时脱敏观察摘要，禁止自动绑定执行。' },
    }[status] || { badge: '来自监控事件', tone: 'accent', hint: '' };

    const metaBits = [
      ref.agentKey ? `${ref.agentKey} (${chLabel})` : '',
      `观察 ${obsTime}`,
      modelStr ? `模型 ${modelStr}` : '',
      anomTags.length ? anomTags.join(' · ') : '',
    ].filter(Boolean);

    const actions = [];
    if (hasReturn) {
      actions.push(button('return-monitor', '← 返回监控', 'title="返回监控原位置 (Alt+Left)"', 'fp-mini-btn sa-return-monitor-btn'));
    }
    if (status === 'expired' || status === 'target_missing') {
      actions.push(button('event-manual-select', '手动选择复测对象', '', 'fp-mini-btn'));
      actions.push(button('event-view-history', '查看同模型历史', '', 'fp-mini-btn'));
    } else if (view === 'passive' && !opts.offline) {
      actions.push(button('event-confirm-detect', '确认检测对象 →', '', 'soft-btn primary sa-compact-btn'));
    }
    actions.push(button('event-clear', '关闭条', 'aria-label="关闭监控事件条"', 'fp-mini-btn'));

    return `<div class="sa-event-banner-inner" data-event-status="${esc(status)}">
      <div class="sa-event-main">
        <div class="sa-event-head">
          ${tag(statusMeta.badge, statusMeta.tone)}
          <strong class="sa-event-summary" title="${esc(metaBits.join(' · '))}">${esc(metaBits.join(' · ') || '监控异常复核')}</strong>
        </div>
        ${statusMeta.hint ? `<small class="sa-event-hint">${esc(statusMeta.hint)}</small>` : ''}
      </div>
      <div class="sa-event-actions">${actions.join('')}</div>
    </div>`;
  }

  function disambigBar(disambig, opts = {}) {
    if (!disambig) return '';
    const blocked = Boolean(disambig.blocked);
    const confirmed = Boolean(opts.confirmed);
    const selectedMode = opts.selectedMode || '';
    const selectedProviderId = opts.selectedProviderId || '';
    const selectedClient = opts.selectedClient || '';
    const selectedInstance = opts.selectedInstance || '';
    const referenceOnly = Boolean(opts.referenceOnly);
    const instances = Array.isArray(disambig.instances) ? disambig.instances : [];
    const candidates = Array.isArray(disambig.candidates) ? disambig.candidates : [];
    const savedProviders = Array.isArray(disambig.savedProviders) ? disambig.savedProviders : [];

    const heading = blocked
      ? (disambig.reason === 'expired'
        ? '原监控事件已过期，请手动选定本次检测渠道'
        : '原监控会话已结束或目标缺失，请手动选定本次检测渠道')
      : disambig.multiInstance
      ? '检测到多个活跃实例，请显式选定核查对象与执行渠道'
      : '首次主动核查前请显式选择本次检测渠道';

    const instHtml = instances.length > 1 ? `<div class="sa-disambig-group">
      <span class="sa-disambig-label">1. 选择监控实例（脱敏摘要）</span>
      <div class="sa-disambig-options" role="radiogroup" aria-label="选择要核查的实例">
        ${instances.map((inst) => {
          const on = selectedInstance === inst.rowKey;
          const ch = inst.channel === 'desktop' ? '桌面端' : 'CLI';
          const text = `${ch}${inst.observedModel ? ' · ' + inst.observedModel : ''}${inst.runtimeActive ? ' · 运行中' : ''}`;
          return `<button type="button" class="sa-disambig-opt" role="radio" aria-checked="${String(on)}" data-disambig-instance="${esc(inst.rowKey)}">
            <strong>${esc(text)}</strong>
            <small>${esc(t(inst.riskLevel || 'observe'))}</small>
          </button>`;
        }).join('')}
      </div>
    </div>` : '';

    const chanBtns = [];
    for (const c of candidates) {
      if (!c) continue;
      if (c.mode === 'cli') {
        const on = confirmed && selectedMode === 'cli' && selectedClient === c.client;
        chanBtns.push(`<button type="button" class="sa-disambig-opt" role="radio" aria-checked="${String(on)}" data-disambig-mode="cli" data-disambig-client="${esc(c.client || '')}"${c.supported ? '' : ' disabled'}>
          <strong>${esc(c.label || '本机 CLI')}${c.sameOriginProven ? ' · 同源' : ''}</strong>
          <small>${esc(c.reason || '本机 CLI 宿主启动（内部请求数未知）')}</small>
        </button>`);
      } else if (c.mode === 'desktop') {
        const on = confirmed && selectedMode === 'desktop' && selectedClient === c.client;
        chanBtns.push(`<button type="button" class="sa-disambig-opt" role="radio" aria-checked="${String(on)}" data-disambig-mode="desktop" data-disambig-client="${esc(c.client || '')}"${c.supported ? '' : ' disabled'}>
          <strong>${esc(c.label || '桌面手动回采')}</strong>
          <small>${esc(c.reason || '桌面手动回采（Bench 不发请求）')}</small>
        </button>`);
      }
    }
    const httpCand = candidates.find((c) => c && c.mode === 'http');
    if (httpCand && httpCand.supported) {
      for (const prov of savedProviders) {
        const on = confirmed && selectedMode === 'http' && selectedProviderId === prov.id;
        chanBtns.push(`<button type="button" class="sa-disambig-opt" role="radio" aria-checked="${String(on)}" data-disambig-mode="http" data-disambig-provider="${esc(prov.id)}" data-disambig-revision="${esc(prov.revision || '')}">
          <strong>HTTP · ${esc(prov.name)}</strong>
          <small>独立对照（reference_only · 无法证明与监控同一上游）</small>
        </button>`);
      }
      chanBtns.push(`<button type="button" class="sa-disambig-opt sa-disambig-add" data-act="disambig-add-provider">
        <strong>+ 新增 / 管理自定义 HTTP 服务商</strong>
        <small>${savedProviders.length ? '或添加新的 HTTP 核查接口' : '当前尚未保存自定义 HTTP 接口'}</small>
      </button>`);
    }
    if (!opts.isLive && !opts.offline) {
      const on = confirmed && selectedMode === 'http' && selectedProviderId === 'demo';
      chanBtns.push(`<button type="button" class="sa-disambig-opt" role="radio" aria-checked="${String(on)}" data-disambig-mode="http" data-disambig-provider="demo">
        <strong>离线演示样本</strong>
        <small>本地夹具模拟 · 不联网不计费</small>
      </button>`);
    }

    const refBanner = referenceOnly ? `<div class="sa-ref-only-banner" role="status">
      ${tag('独立对照 · reference_only', 'warn')}
      <span>无法证明所选 HTTP 服务商与监控会话使用同一上游，本次结果仅作独立对照（reference_only），不直接归因于监控异常。</span>
    </div>` : '';

    const statusLine = !confirmed
      ? `<div class="sa-disambig-warn" role="alert">未显式选定渠道前已禁用「开始检测」，严禁静默沿用上次服务商账号或按模型同名猜测绑定。</div>`
      : '';

    return `<div class="sa-disambig-inner" data-confirmed="${String(confirmed)}">
      <div class="sa-line">
        <div class="sa-heading-wrap"><strong>${esc(heading)}</strong>${tag(confirmed ? '已显式确认' : '待显式选择', confirmed ? 'ok' : 'warn')}</div>
        ${confirmed ? button('disambig-change', '重新选择渠道') : ''}
      </div>
      ${instHtml}
      <div class="sa-disambig-group">
        <span class="sa-disambig-label">${instances.length > 1 ? '2. ' : ''}选择执行渠道（需手动点击确认）</span>
        <div class="sa-disambig-options" role="radiogroup" aria-label="选择本次检测渠道">${chanBtns.join('')}</div>
      </div>
      ${refBanner}
      ${statusLine}
    </div>`;
  }

  function recoveryBanner(recovery) {
    if (!recovery) return '';
    const items = Array.isArray(recovery.items) ? recovery.items : [];
    const listHtml = items.length ? `<div class="sa-recovery-list">${items.slice(0, 5).map((x) => `
      <div class="sa-line sa-recovery-item">
        <span><strong class="ab-mono">${esc(x.model || '—')}</strong> · ${esc(x.channel || '—')} · ${esc(time(x.at))} · ${esc(x.title || t(x.status))}</span>
        ${button('read', '查看记录', `data-id="${esc(x.id)}"`)}
      </div>`).join('')}</div>` : '<small>最近历史记录为空，请先核对上游渠道控制台账单。</small>';
    return `<div class="sa-recovery-inner">
      <div class="sa-line">
        <strong>${esc(recovery.title || '断连期间检测状态待核 · 已停止自动重发')}</strong>
        ${button('dismiss-recovery', '知道了')}
      </div>
      <p class="sa-copy">${esc(recovery.message || '上次检测在断连或刷新期间中断，状态待核；本工具绝不自动重跑或补发请求，请先核对最近历史记录与渠道账单。')}</p>
      ${listHtml}
    </div>`;
  }

  function receiptBanner(receipt, meta = {}) {
    if (!receipt || typeof receipt !== 'object') return '';
    const stopTxt = receipt.stop ? ` · 结束原因：${t(receipt.stop)}` : '';
    const title = meta.recovered
      ? `断连期间检测已完成，已自动加载落库结果（未重跑${stopTxt}）`
      : `本轮执行回执${stopTxt}`;
    return `<div class="sa-receipt-inner">
      <div class="sa-line">
        <strong>${esc(title)}</strong>
        ${button('dismiss-receipt', '收起')}
      </div>
      ${accountingGrid(receipt, { mode: meta.mode || (receipt.cliProviderRequestsUnknown ? 'cli' : 'http') })}
    </div>`;
  }

  function progress(data, p) {
    const done = Number(data.completed) || 0;
    const total = Number(data.total) || p?.budget.limit || 0;
    const pct = total ? Math.min(100, Math.round(done * 100 / total)) : 0;
    const cancelling = Boolean(data.cancelling);
    const completed = data.completedItems || {};
    const plannedKeys = p
      ? Object.entries(p.parts).filter(([k, n]) => n && !['retry', 'auxiliary', 'followup'].includes(k)).map(([k]) => k)
      : Object.keys(completed);
    const modCards = plannedKeys.map((k) => {
      const hit = completed[k] || (k === 'numbers' ? completed.identity : null);
      const tone = hit ? (hit.failed ? 'warn' : 'ok') : (done ? 'accent' : 'muted');
      const val = hit ? (hit.failed ? '未完成' : (hit.nearest ? `${hit.nearest} · ` : '') + `${hit.valid} / ${hit.planned}`) : (done ? '采样中…' : '等待队列');
      return `<div class="six-item" data-tone="${tone}"><div class="six-key"><i></i><span>${esc(k === 'd2' ? (p?.design?.d2?.name || 'DeepSeek 实验') : t(k))}</span></div><b>${esc(val)}</b></div>`;
    }).join('');
    const accHtml = data.accounting
      ? accountingGrid(data.accounting, { mode: data.mode || p?.mode })
      : '';
    const cancelNote = cancelling
      ? '已请求取消，等待在途请求结算… 仅停止未派发请求，在途请求可能已产生渠道计费。'
      : '取消仅停止未派发请求，在途请求可能已产生渠道计费。';
    return `<div class="fp-progress-box">
        <div class="fp-progress-top">
          <strong>${esc(cancelling ? '已请求取消，等待在途结束…' : (data.stage || '正在初始化采样'))}</strong>
          <div class="sa-progress-head-right">
            <span class="num"><b>${done}</b> / ${total || '—'}（${pct}%）</span>
            ${button('cancel-run', cancelling ? '等待在途结束…' : '取消检测', cancelling ? 'disabled' : '', 'fp-mini-btn sa-progress-cancel-btn')}
          </div>
        </div>
        <div class="fp-progress-track"><div class="fp-progress-fill" style="width:${pct}%"></div></div>
        <div class="fp-progress-times"><span>已用 ${Math.round(data.elapsedSec || 0)} 秒 · 分母为授权上限，按需跳过不补满</span><span>${esc(cancelNote)}</span></div>
      </div>
      ${accHtml}
      ${modCards ? `<div class="sa-live-mods">${modCards}</div>` : ''}`;
  }

  function tally(x) {
    if (!x.planned) return '未检测';
    if (!x.tested) return `缺测 ${x.missing} 项 · 暂不可判`;
    return `${x.passed} / ${x.tested} 项通过${x.missing?` · 缺测 ${x.missing} 项`:''}`;
  }
  function outcomeTone(x) {
    return !x.planned?'muted':x.failed?'warn':x.missing?'muted':'ok';
  }

  /* Per-question pass/fail/skip capsule bar (.fp-seg-pills from 1.2.0-xmas) */
  function capabilityPills(r) {
    const items=[];
    for(const key of ['reasoning','tools','media','context']){
      const sec=r.capabilities?.[key];
      if(!sec?.planned)continue;
      for(const it of sec.items||[]){
        const st=it.passed===true?'pass':it.passed===false?'fail':'skip';
        items.push({st,tip:`${t(key)} · ${it.test||t(it.id)}：${it.passed===true?'通过':it.passed===false?'未通过':t(it.status||'未测')}`});
      }
    }
    if(!items.length)return '';
    return `<div class="fp-seg-pills" aria-label="逐题通过分布">${items.slice(0,24).map(x=>`<i class="fp-seg-pill" data-st="${x.st}" title="${esc(x.tip)}"></i>`).join('')}</div>`;
  }

  function sixCard(label,value,sub,which,tone='muted',extraHtml='',meta={}) {
    const keyAttr=meta.key?` data-metric-key="${esc(meta.key)}"`:'';
    const pendingAttr=meta.pending?' data-pending="true"':'';
    const updatedAttr=meta.updated?' data-updated="true"':'';
    const liveBadge=meta.pending?'<span class="sa-card-progress">检测中…</span>':'';
    return `<div class="six-item sa-dimension" data-tone="${mapTone(tone)}"${keyAttr}${pendingAttr}${updatedAttr}>
      <div class="six-key"><i></i>${icon(which)}<span>${esc(label)}</span>${liveBadge}</div>
      <b title="${esc(value)}">${esc(value)}</b>
      ${extraHtml}
      ${sub?`<span>${esc(sub)}</span>`:''}
    </div>`;
  }

  /* Flexible N-axis (3-6) HiDPI Canvas Radar + Horizontal Bar Profile (.fp-radar-card / .fp-profile-card) */
  function evidenceChart(r,mode,plan=null,catalog=null,meta={}) {
    const radarAttrs=` data-metric-key="radar"${meta.pending?' data-pending="true"':''}${meta.updated?' data-updated="true"':''}`;
    const radarLive=meta.pending?'<span class="sa-card-progress">更新中…</span>':'';
    const rawAxes=[
      {label:'数值',valid:r.valid,planned:r.numericPlanned,failed:false},
      {label:'短回答',valid:r.distribution?.valid||0,planned:r.distribution?.planned||0,failed:false},
      ...Object.entries(r.capabilities||{}).map(([k,x])=>({
        label:t(k).replace('能力','').replace('调用',''),
        valid:x.tested,planned:x.planned,failed:!!x.failed
      })),
    ].filter(x=>x.planned>0);
    if (!rawAxes.length) {
      return `<div class="fp-profile-card sa-profile-showcase" data-rows="0" aria-label="证据覆盖"${radarAttrs}>
        <div class="sa-chart-head"><strong>证据覆盖</strong>${radarLive || '<span>可判分 / 计划 · 非真实性</span>'}</div>
        ${workingShowcase(plan, catalog)}
        <div class="fp-radar-foot">本轮仅执行单项观测，无多维覆盖图</div>
      </div>`;
    }

    const cur=rawAxes.map(x=>({
      label:x.label,
      v:x.planned?x.valid/x.planned:0,
      valid:x.valid,
      total:x.planned,
      measured:x.valid>0,
      state:x.valid===0?'untested':x.failed?'anomaly':'ok',
    }));
    const tone=r.warning?'warn':'ok';

    if (mode==='bars' || cur.length<3) {
      const rowsHtml=cur.map(d=>{
        const pct=Math.round(d.v*100);
        const col=d.state==='anomaly'?'var(--warning)':'var(--accent)';
        return `<div class="fp-prof-row" data-measured="${d.measured}" data-state="${esc(d.state)}">
          <div class="fp-prof-meta"><span class="fp-prof-name">${esc(d.label)}</span><strong class="fp-prof-val num">${d.valid} / ${d.total}</strong></div>
          <div class="fp-prof-track">${d.measured?`<div class="fp-prof-fill" style="width:${pct}%;background:${col}"></div>`:''}</div>
        </div>`;
      }).join('');
      const sparse = cur.length < 3;
      const emblemHtml = sparse ? workingShowcase(plan, catalog, { compact: cur.length === 2 }) : '';
      return `<div class="fp-profile-card${sparse ? ' sa-profile-showcase' : ''}" data-rows="${cur.length}" aria-label="证据覆盖条形图"${radarAttrs}>
        <div class="sa-chart-head"><strong>证据覆盖</strong>${radarLive || '<span>可判分 / 计划 · 非真实性</span>'}</div>
        ${emblemHtml}
        <div class="fp-profile-list">${rowsHtml}</div>
      </div>`;
    }

    const payload=JSON.stringify({cur,tone});
    const hasAnom=cur.some(d=>d.state==='anomaly');
    const hasUntested=cur.some(d=>!d.measured);
    const foot=hasAnom&&hasUntested?'实点实测 · 橙圈有异常 · 灰圈缺测':
      hasAnom?'实点实测 · 橙圈含未通过项':hasUntested?'实点实测 · 灰圈缺测':'各维度可判分覆盖轮廓';
    return `<div class="fp-radar-card" aria-label="证据覆盖雷达图"${radarAttrs}>
      <div class="sa-chart-head"><strong>证据覆盖</strong>${radarLive || '<span>可判分 / 计划 · 非真实性</span>'}</div>
      <div class="fp-radar-stage">
        <canvas class="fp-radar-canvas" width="296" height="196" data-sa-radar="${esc(payload)}"></canvas>
      </div>
      <div class="fp-radar-foot">${esc(foot)}</div>
    </div>`;
  }

  function paintCoverageRadar(root) {
    if (!root) return;
    root.querySelectorAll('canvas.fp-radar-canvas[data-sa-radar]').forEach(cv=>{
      let spec;
      try { spec=JSON.parse(cv.dataset.saRadar||''); } catch { return; }
      const cur=spec?.cur||[];
      const n=cur.length;
      if (n<3) return;
      const cssW=296, cssH=196;
      const dpr=Math.max(window.devicePixelRatio||1,2);
      cv.width=Math.round(cssW*dpr);
      cv.height=Math.round(cssH*dpr);
      const ctx=cv.getContext('2d');
      if (!ctx) return;
      ctx.setTransform(dpr,0,0,dpr,0,0);
      ctx.clearRect(0,0,cssW,cssH);

      const cs=getComputedStyle(cv);
      const rv=(name,fb)=>(cs.getPropertyValue(name)||'').trim()||fb;
      const toneCol={ok:'--success',warn:'--warning',alert:'--error',accent:'--accent'}[spec.tone]||'--accent';
      const mainCol=rv(toneCol,'#4d7347');
      const warnCol=rv('--warning','#983a10');
      const inkCol=rv('--ink','#1c2318');
      const mutedCol=rv('--muted','#535d4f');
      const divCol=rv('--divider','rgba(100,116,139,0.25)');
      const surfCol=rv('--surface','#ffffff');

      const cx=cssW/2, cy=100, R=50;
      const pt=(idx,ratio)=>{
        const ang=(-Math.PI/2)+(idx*Math.PI*2/n);
        return [cx+Math.cos(ang)*R*ratio, cy+Math.sin(ang)*R*ratio];
      };

      ctx.lineWidth=1;
      ctx.strokeStyle=divCol;
      [0.25,0.5,0.75,1].forEach(lv=>{
        ctx.beginPath();
        for(let i=0;i<n;i++){
          const [x,y]=pt(i,lv);
          if(i===0)ctx.moveTo(x,y); else ctx.lineTo(x,y);
        }
        ctx.closePath();
        ctx.stroke();
      });
      for(let i=0;i<n;i++){
        const [x,y]=pt(i,1);
        ctx.beginPath(); ctx.moveTo(cx,cy); ctx.lineTo(x,y); ctx.stroke();
      }

      ctx.save();
      ctx.beginPath();
      cur.forEach((d,i)=>{
        const [x,y]=pt(i,d.measured?Math.max(0.14,d.v):0.14);
        if(i===0)ctx.moveTo(x,y); else ctx.lineTo(x,y);
      });
      ctx.closePath();
      ctx.fillStyle=mainCol;
      ctx.globalAlpha=0.16;
      ctx.fill();
      ctx.globalAlpha=1;
      ctx.lineWidth=2;
      ctx.lineJoin='round';
      ctx.strokeStyle=mainCol;
      ctx.stroke();
      ctx.restore();

      cur.forEach((d,i)=>{
        const [x,y]=pt(i,d.measured?Math.max(0.14,d.v):0.14);
        ctx.beginPath();
        ctx.arc(x,y,4,0,Math.PI*2);
        if(!d.measured){
          ctx.fillStyle=surfCol; ctx.fill();
          ctx.lineWidth=1.8; ctx.strokeStyle=mutedCol; ctx.stroke();
        }else if(d.state==='anomaly'){
          ctx.fillStyle=surfCol; ctx.fill();
          ctx.lineWidth=2.1; ctx.strokeStyle=warnCol; ctx.stroke();
        }else{
          ctx.fillStyle=mainCol; ctx.fill();
          ctx.lineWidth=1.5; ctx.strokeStyle=surfCol; ctx.stroke();
        }

        const ang=(-Math.PI/2)+(i*Math.PI*2/n);
        const ca=Math.cos(ang), sa=Math.sin(ang);
        const side=Math.abs(ca)>=0.35;
        const lx=Math.max(8,Math.min(cssW-8,cx+ca*(R+(side?18:16))));
        const ly=Math.max(14,Math.min(cssH-14,cy+sa*(R+(side?14:22))));
        ctx.textAlign=!side?'center':(ca>0?'left':'right');
        ctx.textBaseline='middle';
        ctx.fillStyle=d.state==='anomaly'?warnCol:(!d.measured?mutedCol:inkCol);
        if(side){
          ctx.font='500 11.5px "Inter","HarmonyOS Sans SC","Microsoft YaHei UI",sans-serif';
          ctx.fillText(d.label, lx, ly-6.5);
          ctx.font='700 11.5px "Inter","HarmonyOS Sans SC","Microsoft YaHei UI",sans-serif';
          ctx.fillText(`${d.valid}/${d.total}`, lx, ly+7.5);
        }else{
          ctx.font='600 11.5px "Inter","HarmonyOS Sans SC","Microsoft YaHei UI",sans-serif';
          ctx.fillText(`${d.label} ${d.valid}/${d.total}`, lx, ly);
        }
      });
    });
  }

  const routeDesc = d => `${d.v2Alert?'疑似混用':t(d.v2.status)} · ${d.v2.hits??'—'} 个反向事件`;

  function contextDetails(y) {
    if(y.status==='not_tested')return '';
    const bits=[];
    if(y.id==='c1_overhead') bits.push(`首题计量 ${number(y.measuredPromptTokens)} tok · 额外估计 ${number(y.estimatedInjectedTokens)} tok`);
    if(y.id==='c2_drift') bits.push(`同题计量 ${(y.promptTokensPair||[]).map(number).join(' / ')||'缺测'} · 缓存 ${y.cacheStatus==='hit'?'命中':y.cacheStatus==='miss'?'未命中':'缺测'}`);
    if(y.id==='c4_ghost_tools') bits.push(y.protocolProof?'协议已记录非预期工具调用（未执行）':'未见协议证据');
    if(y.id==='c5_canary') {
      if(y.status==='stateful_session_leak') bits.push('可能来自客户端跨会话记忆、共享上下文、误用同会话或服务端残留');
      else if(y.status==='clean') bits.push('已确认第 1 轮写入成功');
      else if(y.status==='unavailable'&&y.writeConfirmed===false) bits.push('写入未确认，无法判断（未确认写入前严禁判为未检出残留）');
      else if(y.status==='unavailable') bits.push('结果不可判定');
    }
    if(y.id==='c6_retention') bits.push(y.hits?`头中尾命中：${['头','中','尾'].map((c,i)=>c+(y.hits[['head','mid','tail'][i]]?'✓':'×')).join(' ')}`:'缺测');
    return bits.join(' · ');
  }

  function specSectionHtml(key, x) {
    const itemsHtml=(x.items||[]).map(y=>{
      const resolvedAnom=!!(y.historicalAnomaly&&y.retestResolved);
      const tone=resolvedAnom?'warn':y.passed===true?'ok':y.passed===false?'warn':'muted';
      let badgeText=y.status?t(y.status):y.passed==null?'缺测':y.passed?'通过':'未通过';
      if(key==='context'&&y.id==='c5_canary'&&y.status==='unavailable'){
        badgeText=y.writeConfirmed===false?'写入未确认，无法判断':'结果不可判定';
      }
      const extraBits=[];
      if(resolvedAnom&&y.originalAnomaly){
        extraBits.push(`原异常已保留：${t(y.originalAnomaly.status||'未通过')}（${hhmm(y.originalAnomaly.at)}）→ 复测通过`);
      }
      if(key==='media'&&y.fieldMatches){
        const hits=Object.values(y.fieldMatches).filter(Boolean).length;
        extraBits.push(`字段命中 ${hits}/${Object.keys(y.fieldMatches).length}${y.mediaDroppedSuspected?' · 建议核对附件传递':''}`);
      }else if(key==='context'){
        const d=contextDetails(y);
        if(d)extraBits.push(d);
      }
      if((y.attemptHistory||[]).length>1&&!resolvedAnom){
        extraBits.push(`累计采样 ${y.attemptHistory.length} 次`);
      }
      const extra=extraBits.join(' · ');
      const badges=resolvedAnom?`${tag('复测通过','ok')}${tag('曾异常 · 已保留','warn')}`:tag(badgeText,tone);
      return `<div class="fp-spec-item" data-tone="${tone}">
        <div class="fp-spec-item-top"><strong>第 ${y.group} 轮 · ${esc(y.test||t(y.id))}</strong><span class="sa-badges">${badges}</span></div>
        ${extra?`<div class="fp-spec-item-detail">${esc(extra)}</div>`:''}
      </div>`;
    }).join('');
    const note=key==='media'
      ? `原生协议通过 ${x.native} · 宿主辅助 ${x.hostAssisted} · 边界相容 ${x.boundary} · 不适用 ${x.notApplicable}。${x.profileMatched?'':'未建档型号仅作通用能力观察。'}`
      : key==='context'
      ? '模板开销、缓存策略与协议事件分列统计；单次异常不能直接推断服务商行为意图。'
      : '';
    return `<div class="fp-spec-grid">${itemsHtml}</div>${note?message(note):''}`;
  }

  function evidence(e,r,opts={}) {
    const i=r.identity,tok=r.tokenizer,dist=r.distribution,rt=r.routing;
    const sup=opts.supplements;
    const knowledge=i.review.knowledge;
    const caps=r.capabilities;
    const maxScore=Math.max(0.001,...(i.candidates||[]).map(x=>Number(x.score)||0));
    const claimedLow=(e.plan.model||'').toLowerCase();

    const rankHtml=(i.candidates||[]).length ? `
      <div class="fp-evidence-col">
        <div class="fp-sub-heading"><strong>数值候选重排</strong><span>重排分 · 非身份概率（声明不参与初排）</span></div>
        <div class="fp-rank-list">
          ${i.candidates.map((x,j)=>{
            const pct=Math.max(4,Math.min(100,Math.round(((Number(x.score)||0)/maxScore)*100)));
            const isTop=j===0;
            const isConflict=isTop&&i.compatible===false;
            const isClaimed=x.model.toLowerCase()===claimedLow;
            return `<div class="fp-rank-row" data-top="${isTop&&!isConflict}" data-conflict="${isConflict}" data-claimed="${isClaimed}">
              <span class="fp-rank-num">#${j+1}</span>
              <span class="fp-rank-name"><span class="fp-rank-id ab-mono">${esc(x.model)}</span>${isClaimed?tag('声明','accent'):''}</span>
              <div class="fp-rank-bar"><div class="fp-rank-bar-fill" style="width:${pct}%"></div></div>
              <span class="fp-rank-jsd num">${esc(number(x.score))}</span>
            </div>`;
          }).join('')}
        </div>
      </div>` : message('本轮未产生数值候选排名。');

    const tokCardHtml=`<div class="fp-tok-card">
      <div class="fp-tok-head"><strong>词表特征与短回答分布</strong>${tok.enabled?tag(t(tok.claim),tok.claim==='consistent'?'ok':tok.claim==='inconsistent'?'warn':'muted'):tag('未测')}</div>
      ${tok.enabled?pair('最近词表',`${tok.nearest||'缺测'}${tok.shared?' · 多型号共享':''}`)+
        pair('候选 / 等价类',`${tok.models??'—'} / ${tok.classes??'—'}`)+
        pair('重复计量 / 模板开销',`${tok.stable==null?'待核':tok.stable?'稳定':'有变化'} · 估计 +${number(tok.templateTokens)} tok`):message('未启用词表特征检测。')}
      ${dist.enabled?pair('短回答有效样本',`${dist.valid} / ${dist.planned}`)+
        (dist.ranked||[]).slice(0,4).map(x=>pair(x.model,'JSD '+number(x.meanJsd))).join('')+
        (dist.canEnroll?`<div class="sa-buttons">${button('word-compare','与本机观察对照')}${button('word-enroll','收录为本机观察')}</div>`:'')
        :''}
    </div>`;

    const onlyAbn=!!opts.onlyAbnormal;
    const entries=e.ledger.entries||[];
    const byStatus=new Map();
    for(const x of entries){
      const k=x.simulated?'simulation':(x.detailCode||x.status);
      byStatus.set(k,(byStatus.get(k)||0)+1);
    }
    const isAbnormalEntry=x=>!x.simulated&&!['ok','tool'].includes(x.status);
    const abnCount=entries.filter(isAbnormalEntry).length;
    const shownEntries=onlyAbn?entries.filter(isAbnormalEntry):entries;

    return [
      ...r.d2?[]:[
        detail('候选重排、版本验证与词表特征',
          `<div class="fp-evidence-split">${rankHtml}<div class="fp-evidence-col fp-evidence-side">${tokCardHtml}</div></div>`+
          pair('前两名分差',number(i.gap))+pair('主要版本',i.primary||'未确认')+pair('开集边界',i.openSet.label)+
          Object.entries(i.singleVotes||{}).map(([m,n])=>pair('单题支持 · '+m,n)).join('')+
          Object.entries(i.batchVotes||{}).map(([m,n])=>pair('批次支持 · '+m,n)).join('')+
          (i.review.references||[]).map(x=>pair(x.model,`留组 ${x.looWins}/${x.groups} · 半径 ${number(x.radius)}`)).join('')+
          list(i.openSet.reasons||[])+message(knowledge?`知识差异核验：${knowledge.status}（${knowledge.count} 题）。`:'无合格成对知识参考或未启用，未发起额外知识请求。')),
        detail(`数值采样质量明细 · ${r.samples.length} 条`,
          pair('独立位置 / 可排名 / 合格',`${r.independent} / ${r.rankable} / ${r.valid}`)+
          (e.plan.source==='manual'?pair('桌面采样方式',
            (e.manual?.log||[]).some(ev=>ev.kind?.startsWith('number:')&&ev.collectionMode==='packed')
              ?'同会话整包 · 供候选初筛（不作正式版本认证或混用判定）'
              :'桌面分会话采样 · 宿主独立性不可由 Bench 自证'):'')+
          r.samples.map((s,j)=>pair(`${j+1} · ${s.grade} 级 · ${s.attemptId||'手动'}`,
            `目标 ${s.expected} / 返回 ${s.returned} / 计分 ${s.scored} · ${s.reasons.map(t).join(' / ')||t(s.status)}`)).join('')+
          message('A 级满足来源与协议规则 · B 级来源受限 · C 级仅可排名 · D 级无效。')),
        detail('路由混用与多轮覆盖（含 V2 / V3 指标）',
          pair('本轮初筛 (V2)',routeDesc(rt))+pair('同段累计 (V3)',`${t(rt.risk.level)} · 有效 ${rt.risk.n}`)+
          pair('渠道历史最高风险',t(r.history.peak))+
          pair('首次越线',r.history.firstAt?`${time(r.history.firstAt)} · 第 ${r.history.firstPosition} 个位置`:'无记录')+
          pair('主要候选变化趋势',`${t(r.history.trend.pattern)}（历史 ${r.history.trend.historical||'未知'} / 本轮 ${r.history.trend.current||'未知'}）`)+
          pair('累计目标覆盖',`${rt.coverage.target}（尚缺 ${rt.coverage.remaining}，不会自动追加）`)+
          (rt.risk.n?pair(`假设独立路由占比 ${rt.coverage.rate}%`,`至少采到 1 次概率：${number(100*rt.coverage.captures[0].chance)}%`):'')+
          (rt.risk.alternatives||[]).map(x=>pair(x.model,`强事件 ${x.strong} · 弱事件 ${x.weak} · log E ${number(x.logE)} / ${number(x.threshold)}`)).join('')+
          message('跨环境仅观察，不合并统计。事件数不是流量占比。')),
      ],
      ...Object.entries(caps).filter(([,x])=>x.planned).map(([key,x])=>
        detail(`${t(key)} · ${tally(x)}`, specSectionHtml(key, x))),
      detail('本轮方案与预算明细',breakdown(e.plan,{catalog:opts.catalog})),
      detail('尝试明细、方法边界与本地验签',
        pair('报告编号',e.id)+(e.plan.parentId?pair('父报告',e.plan.parentId):'')+
        (sup?.count?pair('底层分批存储',`共 ${sup.batches.length} 批（已补测 ${sup.count} 次${sup.contrastCount?` · 独立对照 ${sup.contrastCount} 批`:''}）`):'')+
        pair('采样环境摘要',r.context.objectId)+pair('参考库 / 评分器',`${r.context.reference} / ${r.context.scorer}`)+
        pair('总耗时 / Token',`${Math.round((sup?.totalElapsedMs??e.elapsedMs)/100)/10} 秒 · 输入 ${number(sup?sup.totalInputTokens:e.ledger.inputTokens)} / 输出 ${number(sup?sup.totalOutputTokens:e.ledger.outputTokens)}`)+
        pair('重试 / 补采 / 辅助清理',`${e.ledger.retries} / ${e.ledger.refills} / 失败清理 ${e.ledger.failedCleanup}`)+
        (sup?.count?message('以下为初始检测批次尝试流水；各补测批次原件请点击顶部「查看补测记录」逐批核查。'):'')+
        `<div class="sa-attempts-bar">
          <div class="sa-badges">${[...byStatus].map(([k,n])=>tag(`${t(k)} ${n}`,['ok','tool','simulation'].includes(k)?'ok':'warn')).join('')||tag('无网络尝试')}</div>
          ${entries.length?`<label class="fp-spec-check-row sa-demo-chip"><input type="checkbox" id="sa-only-abnormal" ${onlyAbn?'checked':''}><span>仅看异常项${abnCount?` (${abnCount})`:''}</span></label>`:''}
        </div>`+
        (shownEntries.length?shownEntries.map(x=>{
          const abn=isAbnormalEntry(x);
          return `<div class="sa-pair sa-attempt-row" data-abnormal="${abn}"><span>${esc(x.attemptId+' · '+x.stage)}</span><b>${esc([x.httpStatus?'HTTP '+x.httpStatus:'',t(x.detailCode||x.status),x.simulated?'模拟':number(x.elapsedMs)+' ms',x.cacheReadTokens!=null?'缓存读 '+number(x.cacheReadTokens):''].filter(Boolean).join(' · '))}</b></div>`;
        }).join(''):message(onlyAbn?'本轮无异常尝试项。':'无网络传输尝试记录。'))+
        (e.errors||[]).map(x=>pair(t(x.section)+' · 未完成',x.type)).join('')+
        list(r.limits||[])+
        `<div class="sa-buttons">${button('verify','本地验签（校验 L1–L4 摘要与规则 · 0 额外请求）')}</div>`),
    ].join('');
  }

  function supplementBar(doc, opts={}) {
    const e=doc.evidence, p=e.plan, sup=doc.supplements;
    const active=opts.supplementing;
    if ((!sup || !sup.count) && !active) return '';
    const updated=opts.updatedKeys?.has('supplements');
    if (active) {
      const intentLabel=active.intent==='routing'?'追加混用采样':t(active.intent);
      const priorText=sup?.count
        ? `已补测 ${sup.count} 次 · ${p.source==='simulation'?`累计模拟 ${sup.totalSimulated} 步`:`累计请求 ${sup.totalRequests} 次`}`
        : '首次补测进行中';
      return `<div class="sa-supplement-bar" data-state="running" data-metric-key="supplements">
        <div class="sa-supplement-summary">
          <span class="sa-supplement-dot" aria-hidden="true"></span>
          <strong>本轮检测 · 正在${esc(intentLabel)}</strong>
          <small>${esc(priorText)} · 原报告保持展示，完成后原地更新</small>
        </div>
        ${sup?.count ? button('batch-tree','查看补测记录','','fp-mini-btn sa-supplement-btn') : ''}
      </div>`;
    }
    const reqText=p.source==='simulation'
      ? `累计模拟 ${sup.totalSimulated} 步`
      : p.source==='cli'
      ? `累计启动 ${sup.totalRequests} 次`
      : `累计请求 ${sup.totalRequests} 次`;
    return `<div class="sa-supplement-bar" data-metric-key="supplements"${updated?' data-updated="true"':''}>
      <div class="sa-supplement-summary">
        <span class="sa-supplement-dot" aria-hidden="true"></span>
        <strong>本轮检测 · 已补测 ${sup.count} 次 · ${esc(reqText)} · 最后更新 ${esc(hhmm(sup.lastUpdatedAt, e.at))}</strong>
        ${sup.hasHistoricalAnomaly ? tag('保留历史异常','warn') : ''}
        ${sup.contrastCount ? tag(`独立对照 ${sup.contrastCount}`,'muted') : ''}
      </div>
      ${button('batch-tree','查看补测记录','','fp-mini-btn sa-supplement-btn')}
    </div>`;
  }

  function batchTree(doc) {
    const e=doc.evidence, p=e.plan, sup=doc.supplements;
    if (!sup || !sup.batches?.length) return message('当前报告仅包含初始检测批次。');
    const isSim=p.source==='simulation';
    const rootLabel=`模型指纹报告 · ${p.model}`;
    const reqWord=isSim?'模拟':'请求';
    const unit=isSim?'步':'次';

    const rowsHtml=sup.batches.map((b,idx)=>{
      const isLast=idx===sup.batches.length-1;
      const roleTag=b.role==='initial'
        ? tag('初始检测','accent')
        : b.role==='contrast'
        ? tag('独立对照批次 · 不混合统计','warn')
        : tag('并入当前报告','ok');
      const countVal=isSim?b.simulated:b.requests;
      const metrics=[
        `${reqWord} ${countVal} ${unit}`,
        b.numericPlanned?`数值 ${b.validNumeric}/${b.numericPlanned}${b.independentNumeric?` (独立 ${b.independentNumeric})`:''}`:'',
        b.ability?.planned?`能力 ${b.ability.passed}/${b.ability.tested}${b.ability.missing?` · 缺测 ${b.ability.missing}`:''}`:'',
        b.environment?.planned?`环境 ${b.environment.passed}/${b.environment.tested}${b.environment.failed?` · 异常 ${b.environment.failed}`:''}`:'',
        b.stop?t(b.stop):'',
      ].filter(Boolean).join(' · ');
      const contrastNote=b.role==='contrast'&&b.isolationReasons?.length
        ? `<div class="sa-batch-iso">隔离原因：${esc(b.isolationReasons.join('、'))}（不与主统计直接混合）</div>` : '';
      return `<div class="sa-batch-node" data-role="${esc(b.role)}" data-last="${isLast}">
        <div class="sa-batch-branch" aria-hidden="true"></div>
        <div class="sa-batch-card">
          <div class="sa-line">
            <div class="sa-batch-title">
              <strong>${esc(b.intentLabel || t(b.intent))}</strong>
              <span class="ab-mono sa-batch-time">${esc(hhmm(b.at, e.at))}</span>
              ${roleTag}
              ${b.warning?tag('含异常线索','warn'):''}
            </div>
            ${button('read-batch','查看原批',`data-id="${esc(b.id)}" data-root="${esc(e.id)}"`)}
          </div>
          <div class="sa-batch-meta">${esc(metrics)}</div>
          ${contrastNote}
        </div>
      </div>`;
    }).join('');

    const histAnoms=sup.historicalAnomalies||[];
    const histHtml=histAnoms.length ? `<div class="sa-batch-section">
      <div class="sa-line"><b>已保留的历史异常记录（异常复测不抹除）</b>${tag(`${histAnoms.length} 项`,'warn')}</div>
      <div class="sa-batch-anom-list">${histAnoms.map(a=>`<div class="sa-pair">
        <span>${esc(t(a.section))} · 第 ${a.group} 轮 ${esc(t(a.slot)||a.label)}</span>
        <b>${esc(t(a.originalStatus))}（${esc(hhmm(a.originalAt, e.at))}）→ ${a.resolved?'复测已通过（原异常保留）':'仍待核查'}</b>
      </div>`).join('')}</div>
    </div>` : '';

    return `<div class="sa-batch-head">
        <div class="sa-line">
          <strong class="ab-mono">${esc(rootLabel)}</strong>
          ${tag(`共 ${sup.batches.length} 批 · 已补测 ${sup.count} 次`,'accent')}
        </div>
        <small>前端合并展示，底层按批次独立封存；每一批均保留原始摘要与证据，支持单独查看与 L1/L2 校验。</small>
      </div>
      <div class="sa-batch-tree">${rowsHtml}</div>
      ${histHtml}`;
  }

  function report(doc,mode,allowRun=true,opts={}) {
    const e=doc.evidence,r=doc.result,i=r.identity,w=r.routing,env=r.environment,l=e.ledger,p=e.plan;
    const sup=doc.supplements;
    const pendingKeys=opts.pendingKeys||new Set();
    const updatedKeys=opts.updatedKeys||new Set();
    const routingActive=Boolean(p.flags.routing || r.routingEnabled);
    const metaFor=key=>({key,pending:pendingKeys.has(key),updated:updatedKeys.has(key)});
    const primary=!p.flags.identity||!r.numericPlanned&&!p.parts.distribution?'未检测':i.compatible===true?'相容':i.compatible===false?'与声明不符（建议核查）':
      i.batchCompatible===true?'本批初筛相容':i.batchCompatible===false?'本批候选不同（建议核查）':
      p.alias==='alias'?'别名 · 不能确认快照':p.alias==='unlisted'?'未建档参考':'证据不足';
    const source=[t(p.source),p.source==='simulation'?t(p.mode):r.context.provider||r.context.client,r.d2?.label||p.label].join(' · ');
    const sent=l.entries.filter(a=>a.wireState==='sent').length;
    const writeNote=Number(p.controlVersion)>=4&&sent<l.attempts?` · 未完整写出 ${l.attempts-sent} 次`:'';
    const reqSummary=sup?.count
      ? (p.source==='simulation'?`累计模拟 ${sup.totalSimulated} 步 · 共 ${sup.batches.length} 批 · 0 外发`:
         p.source==='cli'?`累计 CLI 启动尝试 ${sup.totalRequests} 次 · 共 ${sup.batches.length} 批`:
         `累计已发请求 ${sup.totalRequests} 次 · 共 ${sup.batches.length} 批`)
      : (p.mode==='desktop'?`桌面手动回采 · 第 ${e.manual.version} 版 · 0 外发`:
         p.source==='simulation'?`本地模拟 ${l.simulated} 步 · 0 外发`:
         p.source==='cli'?cliSummary(p,l):`已发请求 ${l.attempts} / ${p.budget.limit} 次${writeNote}`);

    const heroTone=r.warning?'warn':(r.hasHistoricalAnomaly?'warn':p.source==='simulation'?'accent':'ok');
    const boundaryLine=p.source==='simulation'
      ? '离线演示样本仅用于熟悉界面与报告结构，不作为正式判定依据。'
      : r.d2
      ? p.design.d2.note+'（仅供观察，不作为官方身份认证。）'
      : r.hasHistoricalAnomaly&&!r.warning
      ? '部分异常项复测已通过，但原始异常记录已永久保留，不作为可信基线。'
      : '行为相似性非官方身份认证；未触发混用预警不排除极低比例混用。';

    const heroPills=[
      r.numericPlanned?`<span class="fp-hero-metric" data-metric-key="numeric" data-tone="${r.independent>=6?'ok':'muted'}"${updatedKeys.has('numeric')?' data-updated="true"':''}>独立数值 ${r.independent} / ${r.numericPlanned}</span>`:'',
      routingActive?`<span class="fp-hero-metric" data-metric-key="routing" data-tone="${w.v2Alert||w.v3Alarm?'warn':'ok'}"${updatedKeys.has('routing')?' data-updated="true"':''}>${w.v3Alarm?'多轮混用预警':w.v2Alert?'本轮混用初筛触发':'本轮未预警'}</span>`:'',
      r.ability?.planned?`<span class="fp-hero-metric" data-metric-key="ability" data-tone="${outcomeTone(r.ability)}"${updatedKeys.has('ability')?' data-updated="true"':''}>能力 ${r.ability.passed}/${r.ability.tested}</span>`:'',
    ].filter(Boolean).join('');

    const top=`${supplementBar(doc, opts)}<div class="fp-viz-hero sa-lead" data-tone="${heroTone}">
        <div class="sa-line">
          <div>
            <div class="sa-badges" style="margin-bottom:4px"><span>${esc(source)}</span><small>· ${esc(time(e.at))}</small></div>
            <h3>${esc(r.title)}</h3>
            <div><span class="sa-model">${esc(p.model)}</span><small>${esc(reqSummary)} · ${l.stop&&!sup?.count?esc(t(l.stop)):'已结束'}</small></div>
          </div>
          <div class="sa-hero-pills">${heroPills}</div>
        </div>
        <div class="fp-viz-summary" data-tone="${heroTone}">${esc(boundaryLine)}</div>
      </div>`;

    const experiment=r.d2;
    let dimGrid='';
    if(experiment){
      const x=experiment, screen=p.engine==='d2', grid=p.engine==='d2grid';
      const cards=[
        sixCard('独立实验',x.label,'DeepSeek 实验轨','scan','accent'),
        sixCard('有效 / 已尝试',`${x.valid} / ${x.attempted}`,'单轮采样有效计数','data',x.abstained?'warn':'accent'),
        sixCard('弃判次数',`${x.abstained} 次`,x.abstained?'未达判定阈值或格式不符':'无弃判','pulse',x.abstained?'warn':'ok'),
      ];
      if(screen){
        cards.push(sixCard('系列倾向',x.family||'未确认','V4 / V4.1 签条统计','layers','accent'));
        cards.push(sixCard('日期倾向',x.date||'未确认','1017 / 1214 概率复核','version','accent'));
      }else if(!grid){
        cards.push(sixCard('反向票数',String(x.reverse??'证据不足'),'100 次采样反向统计','route',r.warning?'warn':'ok'));
        cards.push(sixCard('第 3 票位置',String(x.firstThree??'未达到'),'早停/越线参考位','pulse','muted'));
      }
      if(x.matchesClaim!=null)cards.push(sixCard('与声明对照',x.matchesClaim?'行为相容':'建议核查','仅作实验观察','shield',x.matchesClaim?'ok':'warn'));
      cards.push(sixCard('证据用途','仅供观察 · 不入可信基线','独立实验不合并基线','shield','muted'));
      dimGrid=`<div class="sa-dimensions"><div class="sa-q-exp">${cards.join('')}</div></div>`;
    }else{
      const routeSub=!routingActive?'未勾选路由检测':(w.risk?.n?`累计有效 ${w.risk.n} 条 · ${r.history.trend.pattern==='insufficient'?'本轮单次观察':'趋势：'+t(r.history.trend.pattern)}`:(r.history.trend.pattern==='insufficient'?'本轮单次观察':'趋势：'+t(r.history.trend.pattern)));
      const routeVal=!routingActive?'未检测':w.v3Alarm?'触发多轮混用预警':w.v2Alert?'本轮混用初筛触发':'未见异常（无法排除极低比例混用）';
      const envHasResolved=Boolean(env.historicalFailed && !env.failed);
      const envVal=e.environment.changed?'部署或标识发生变化':!env.planned?'未检测':env.failed?'检出环境异常（建议核查）':envHasResolved?'复测未复现 · 保留历史异常':env.cacheMissing?'前缀缓存对照缺测':env.missing?'部分缺测':'已测项未见明显异常';
      const envTone=e.environment.changed||envHasResolved?'warn':outcomeTone(env);
      const verVal=i.versionSupported?'主要版本获得支持（实验性）':!p.flags.identity||!r.numericPlanned?'未检测':r.numericPlanned<6?'采样不足两批':'未确认';
      const top4=[
        sixCard('最近候选',!p.flags.identity?'未检测':i.nearest?i.nearest:'无法可靠解释',i.family?`家族：${i.family}`:'盲排首位候选','scan',i.primary?'accent':'muted','',metaFor('nearest')),
        sixCard('与声明一致',primary,p.flags.identity?'数值与词表综合对照':'未启用身份检测','shield',i.compatible===false?'warn':i.compatible?'ok':'muted','',metaFor('compatible')),
        sixCard('具体版本',verVal,'需 6 条以上独立数值','version',i.versionSupported?'ok':'muted','',metaFor('version')),
        sixCard('混用与替代',routeVal,routeSub,'route',w.v2Alert||w.v3Alarm?'warn':routingActive?'ok':'muted','',metaFor('routing')),
      ];
      const abilitySub=r.ability.resolvedAnomalies
        ? `含 ${r.ability.resolvedAnomalies} 项复测通过（原异常保留）`
        : '推理、工具与多模态汇总';
      const suffVal=(r.numericPlanned?`${r.independent} 条独立数值 · `:'')+(r.incomplete?'部分缺测':r.hasHistoricalAnomaly?'含历史异常':i.primary?'较充分':'仅供观察');
      const bot3=[
        sixCard('能力表现',tally(r.ability),abilitySub,'ability',r.ability.resolvedAnomalies&&!r.ability.failed?'warn':outcomeTone(r.ability),capabilityPills(r),metaFor('ability')),
        sixCard('环境干扰',envVal,envHasResolved?`原检出 ${env.historicalFailed} 项异常，已永久留存`:'模板开销、指令遵循与会话隔离','pulse',envTone,'',metaFor('environment')),
        sixCard('证据充分度',suffVal,'A 级来源可纳入同段统计','data',r.incomplete||r.hasHistoricalAnomaly?'warn':'accent','',metaFor('sufficiency')),
      ];
      dimGrid=`<div class="sa-dimensions"><div class="sa-q-top">${top4.join('')}</div><div class="sa-q-bot">${bot3.join('')}</div></div>`;
    }

    const diff=r.previous,trend=r.history.trend;
    const retest=[...r.anomalies.length?['anomalies']:[],...r.missing.length?['missing']:[],'repeat',
                  ...(p.mode==='http'&&r.numericPlanned?['version','routing']:[])];
    const names={anomalies:'重测异常项',missing:'补采缺测项',repeat:'整轮重测',version:'追加版本采样 (+6 次)',routing:'追加混用采样'};
    const tips={
      anomalies:'在当前报告内重测异常项并更新状态，保留原始异常记录',
      missing:'在当前报告内补齐缺测证据并重新计算覆盖率',
      repeat:'独立新建一份报告完成整轮检测，并与原报告进行对比',
      version:'在当前报告内累积有效数值样本，重新评估具体版本',
      routing:'在当前报告内扩充混用检测样本，重新评估混用风险',
    };
    const isSupBusy=Boolean(opts.supplementing);
    const firstGap=r.missing[0];
    const gapNote=r.missing.length?`缺测项目（不计为答错）：${r.missing.map(t).join('、')}${firstGap&&allowRun&&p.mode!=='desktop'?' · 可点右侧「补采缺测项」在当前报告原地补齐':''}。`:'';

    const driftStatus=r.warning||e.environment.changed?'warn':(r.history.count>1?'stable':'');
    const sparkCols=(opts.sparkSeries||[]).length>=2
      ? `<div class="fp-spark-wrap" title="近 ${opts.sparkSeries.length} 轮实测能力通过率（仅同环境可比）">
          <div class="fp-spark-cols">${opts.sparkSeries.map((pt,idx)=>`<i class="fp-spark-col" data-cur="${idx===opts.sparkSeries.length-1}" style="height:${Math.max(2,Math.round(pt.pct*0.24))}px;background:${pt.warn?'var(--warning)':'var(--accent)'}" title="${esc(pt.tip)}"></i>`).join('')}</div>
          <span class="fp-spark-label num">近 ${opts.sparkSeries.length} 次</span>
        </div>` : '';

    const expVotesText=experiment
      ? (experiment.votes.map((v,j)=>{
          if(v==null)return '—';
          if(p.engine==='d2grid')return '合格';
          if(p.engine==='d2date'||(p.engine==='d2'&&j>=4))return v===1?'1017':'1214';
          return v===0?'V4':'V4.1';
        }).join(' · ')||'未采样')
      : '';
    const midLeft=experiment
      ? ((experiment.votes||[]).length<=16
        ? `<div class="fp-profile-card sa-profile-showcase sa-exp-showcase">
            <div class="sa-line"><b>实验票序列</b>${tag(experiment.label,'accent')}</div>
            ${workingShowcase(p, opts.catalog, { compact: true })}
            <div class="sa-exp-votes">
              ${message(expVotesText)}
              ${message('说明：— 表示弃判；票数不是流量占比，也不是官方身份概率。')}
            </div>
          </div>`
        : `<div class="fp-subcard sa-retest-box"><div class="sa-line"><b>实验票序列</b>${tag(experiment.label,'accent')}</div>
            ${message(expVotesText)}
            ${message('说明：— 表示弃判；票数不是流量占比，也不是官方身份概率。')}</div>`)
      : evidenceChart(r,mode,p,opts.catalog,metaFor('radar'));

    const midRight=`<div class="sa-mid-right">
      <div class="fp-drift-card" data-status="${driftStatus}">
        <div class="fp-drift-viz">
          <div class="fp-drift-main">
            <strong>同渠道历史 · ${r.history.count} 轮</strong>
            <span class="fp-delta-pill">${esc(diff.label)}</span>
          </div>
          ${sparkCols}
          ${button('diff','趋势详情')}
        </div>
        <div style="margin-top:6px">
          ${pair('可信基线',r.baseline.label)}
          ${pair('环境分段变化',`${r.history.transitions.length} 次 · ${t(trend.pattern)}`)}
          ${Object.entries(diff.paired||{}).map(([k,v])=>pair(k==='tasks'?'同题推理对照':'同题工具对照',`${v.pairs} 对 · 退化 ${v.lost} · 改善 ${v.gained}`)).join('')}
        </div>
      </div>
      <div class="sa-retest-box">
        <b>建议后续操作</b>
        ${list(r.advice||[])}
        ${allowRun&&p.mode!=='desktop'?`<div class="sa-buttons">${retest.map(k=>button('retest',names[k],`data-intent="${k}" title="${esc(tips[k])}"${isSupBusy?' disabled':''}`)).join('')}</div>`:''}
      </div>
    </div>`;

    return top + dimGrid +
      (gapNote?message(gapNote):'') +
      (e.errors.length?message('部分阶段未完整执行：'+e.errors.map(x=>t(x.section)).join('、')+'（已保留已完成结果）。'):'') +
      `<div class="sa-mid-split">${midLeft}${midRight}</div>` +
      `<div class="sa-line sa-title-row"><b>详细证据</b>${tag('含完整技术代号 · 实验性指标')}</div>` +
      `<div class="sa-evidence">${evidence(e,r,{...opts,supplements:sup})}</div>` +
      `<div class="sa-line sa-actions">
        <div class="sa-actions-group">
          ${button('pin','保存'+t(r.snapshotTier),'','soft-btn sa-compact-btn')}
          ${r.canSaveTrustedBaseline?button('trust','设为可信基线','','fp-mini-btn'):''}
        </div>
        <div class="sa-actions-group">
          ${button('json','导出脱敏 JSON')}
          ${button('text','导出可读报告')}
          ${button('copy-report','复制摘要')}
        </div>
      </div>`;
  }

  /* B05 Read-Only Diff Explanation View (bench-diff-view-1) + Client Fallback */
  const DIFF_DIM_LABELS = {
    identity: '与声明一致',
    version: '具体版本',
    routing: '混用与替代',
    ability: '能力表现',
    environment: '环境干扰',
    tokenizer: '词表特征',
    distribution: '短回答分布',
    latency_cost: '延迟与成本',
  };

  function buildFallbackDiffView(docA, docB, mode = 'pair') {
    const summarizeSide = (doc) => {
      if (!doc?.evidence || !doc?.result) return null;
      const e = doc.evidence, r = doc.result, ctx = r.context || {};
      return {
        id: e.id,
        at: e.at,
        model: e.plan?.model || ctx.claimedModel || '',
        channel: ctx.provider || ctx.client || e.plan?.binding?.channel || '',
        source: e.plan?.source || ctx.source || '',
        batchCount: doc.supplements?.batches?.length || 1,
        tiers: [r.snapshotTier || 'record'],
      };
    };

    const mismatchReasons = [];
    const insufficiencyReasons = [];
    const rightDoc = docB || null;
    const leftDoc = docA || null;

    if (!leftDoc || !rightDoc) {
      insufficiencyReasons.push('无历史基线或对比对象（首次观测或缺少可对照报告）');
    } else {
      const aE = leftDoc.evidence, aR = leftDoc.result, aP = aE.plan, aC = aR.context || {};
      const bE = rightDoc.evidence, bR = rightDoc.result, bP = bE.plan, bC = bR.context || {};
      if (aP.source === 'simulation' || bP.source === 'simulation') {
        insufficiencyReasons.push('包含离线演示样本，不构成正式可比结论');
      }
      if (aE.environment?.changed || bE.environment?.changed) {
        insufficiencyReasons.push('存在运行环境变化，样本稳定性不足');
      }
      if (aE.environment?.responseConflict || bE.environment?.responseConflict) {
        insufficiencyReasons.push('存在响应型号冲突，样本稳定性不足');
      }
      if (aR.referenceChanged || bR.referenceChanged) {
        insufficiencyReasons.push('运行期间参考库或配置发生变更');
      }
      const hasOverlap = (aR.numericPlanned > 0 && aR.valid > 0 && bR.numericPlanned > 0 && bR.valid > 0)
        || (aR.ability?.tested > 0 && bR.ability?.tested > 0)
        || (aR.environment?.tested > 0 && bR.environment?.tested > 0)
        || (aR.tokenizer?.enabled && bR.tokenizer?.enabled)
        || (aR.distribution?.valid > 0 && bR.distribution?.valid > 0);
      if (!hasOverlap) {
        insufficiencyReasons.push('两侧共同可判分维度交集为 0');
      }

      if ((aC.claimedModel || aP.model) !== (bC.claimedModel || bP.model)) {
        mismatchReasons.push({ dimension: 'model', code: 'model_changed', label: '声明模型或目标版本名不同', left: aC.claimedModel || aP.model, right: bC.claimedModel || bP.model });
      }
      if (aC.channelId !== bC.channelId || aC.mode !== bC.mode || aC.source !== bC.source) {
        mismatchReasons.push({ dimension: 'channel', code: 'channel_changed', label: '渠道、账号、接入方式或来源类别不同', left: aC.provider || aC.client || aP.binding?.channel, right: bC.provider || bC.client || bP.binding?.channel });
      }
      if (aC.protocol !== bC.protocol || (aE.environment?.wireTag || '') !== (bE.environment?.wireTag || '')) {
        mismatchReasons.push({ dimension: 'protocol', code: 'protocol_changed', label: '接口协议或响应传输形态不同', left: aC.protocol || aP.protocol, right: bC.protocol || bP.protocol });
      }
      if ((aC.deploymentId || '') !== (bC.deploymentId || '') || (aE.environment?.deploymentTag || '') !== (bE.environment?.deploymentTag || '') || (aE.environment?.modelTag || '') !== (bE.environment?.modelTag || '')) {
        mismatchReasons.push({ dimension: 'deployment', code: 'deployment_changed', label: '环境备注、服务端部署指纹或返回型号标识不同', left: aE.environment?.deploymentTag || aC.deploymentId || '默认', right: bE.environment?.deploymentTag || bC.deploymentId || '默认' });
      }
      if (aC.reference !== bC.reference || aP.design?.profile !== bP.design?.profile || aP.knowledgeDigest !== bP.knowledgeDigest || aP.design?.tokenizerDigest !== bP.design?.tokenizerDigest) {
        mismatchReasons.push({ dimension: 'reference', code: 'reference_changed', label: '参考库、能力画像、知识库或词表版本不同', left: aC.reference || '—', right: bC.reference || '—' });
      }
      if (aC.scorer !== bC.scorer) {
        mismatchReasons.push({ dimension: 'scorer', code: 'scorer_changed', label: '评分器版本不同（旧报告保留只读，不强制重算）', left: aC.scorer || '—', right: bC.scorer || '—' });
      }
      if (aP.engine !== bP.engine || aP.reasoningMode !== bP.reasoningMode || aP.design?.depth !== bP.design?.depth || aP.design?.rounds !== bP.design?.rounds) {
        mismatchReasons.push({ dimension: 'sampling', code: 'sampling_changed', label: '检测引擎、推理档位、长上下文深度或采样条件不同', left: `${aP.engine}/${aP.reasoningMode || 'default'}`, right: `${bP.engine}/${bP.reasoningMode || 'default'}` });
      }
    }

    const level = insufficiencyReasons.length
      ? 'insufficient_evidence'
      : mismatchReasons.length
      ? 'reference_only'
      : 'comparable';
    const labelMap = {
      comparable: '可比',
      reference_only: '仅对照（不生成增减结论）',
      insufficient_evidence: '证据不足',
    };

    const dimDisp = (doc, fn) => (doc ? fn(doc.evidence, doc.result) : '—');
    const idDisp = (_e, r) => (r.identity?.compatible === true ? '相容' : r.identity?.compatible === false ? '与声明不符（建议核查）' : r.identity?.nearest || '证据不足');
    const verDisp = (_e, r) => (r.identity?.versionSupported ? `获得支持 (${r.identity.primary || r.identity.nearest || ''})` : `未确认（独立数值 ${r.independent}/${r.numericPlanned}）`);
    const rtDisp = (_e, r) => (r.routing?.label || '—');
    const abDisp = (_e, r) => tally(r.ability || { planned: 0 });
    const envDisp = (e, r) => (e.environment?.changed ? '环境发生变化' : !r.environment?.planned ? '未检测' : r.environment.failed ? `异常 ${r.environment.failed} 项` : `通过 ${r.environment.passed}/${r.environment.tested}`);
    const tokDisp = (_e, r) => (r.tokenizer?.enabled ? (r.tokenizer.nearest || t(r.tokenizer.claim)) : '未测');

    const rawDims = [
      ['identity', '与声明一致', idDisp],
      ['version', '具体版本', verDisp],
      ['routing', '混用与替代', rtDisp],
      ['ability', '能力表现', abDisp],
      ['environment', '环境干扰', envDisp],
      ['tokenizer', '词表特征', tokDisp],
    ].map(([key, label, fn]) => {
      const lv = dimDisp(leftDoc, fn);
      const rv = dimDisp(rightDoc, fn);
      const gaps = [];
      if (key === 'version' && rightDoc && (rightDoc.result.independent || 0) < 6) {
        gaps.push(`右侧有效独立数值仅 ${rightDoc.result.independent || 0}/6 条`);
      }
      const subLevel = level !== 'comparable' ? level : (gaps.length ? 'insufficient_evidence' : 'comparable');
      return {
        key,
        label,
        subLevel,
        leftDisplay: lv,
        rightDisplay: rv,
        changed: lv !== rv,
        deltaText: (subLevel === 'comparable' && lv !== rv) ? `${lv} → ${rv}` : null,
        evidenceGaps: gaps,
      };
    });

    const anchorDoc = rightDoc || leftDoc;
    const sup = anchorDoc?.supplements;
    const batchLineage = anchorDoc ? {
      rootId: anchorDoc.evidence.id,
      isRepeatRoot: Boolean(anchorDoc.evidence.plan?.intent === 'repeat' || anchorDoc.evidence.plan?.parentId),
      parentId: anchorDoc.evidence.plan?.parentId || '',
      mergedBatchCount: sup ? (sup.batches || []).filter((b) => b.role === 'merged').length : 0,
      contrastBatchCount: sup?.contrastCount || 0,
      historicalAnomalyCount: sup?.historicalAnomalies?.length || 0,
      batches: sup?.batches?.length
        ? sup.batches.map((b) => ({
            id: b.id,
            intent: b.intent,
            role: b.role,
            at: b.at,
            isolationReasons: b.isolationReasons || [],
          }))
        : [{ id: anchorDoc.evidence.id, intent: anchorDoc.evidence.plan?.intent || 'new', role: 'initial', at: anchorDoc.evidence.at, isolationReasons: [] }],
    } : null;

    const recommendedActions = [];
    if (anchorDoc && anchorDoc.evidence.plan?.mode !== 'desktop') {
      const r = anchorDoc.result;
      if (r.missing?.length) {
        recommendedActions.push({
          intent: 'missing', label: '补采缺测项', treeBehavior: 'attach_to_root',
          treeBehaviorNote: '挂入原批次树原地合并（失败不覆盖有效项）',
          enabled: true, reason: `当前有 ${r.missing.length} 项缺测`,
        });
      }
      if (r.anomalies?.length) {
        recommendedActions.push({
          intent: 'anomalies', label: '重测异常项', treeBehavior: 'attach_to_root',
          treeBehaviorNote: '挂入原批次树更新现状，历史异常永久保留',
          enabled: true, reason: `当前有 ${r.anomalies.length} 项待核异常`,
        });
      }
      if (anchorDoc.evidence.plan?.mode === 'http' && r.numericPlanned && (r.independent || 0) < 6) {
        recommendedActions.push({
          intent: 'version', label: '追加版本采样', treeBehavior: 'attach_to_root',
          treeBehaviorNote: '挂入原批次树去重累计独立数值样本',
          enabled: true, reason: `当前独立数值 ${r.independent || 0} 条，尚不足 6 条`,
        });
      }
      recommendedActions.push({
        intent: 'repeat', label: '整轮重测', treeBehavior: 'new_root',
        treeBehaviorNote: '另起新根生成独立报告并与原报告并排对比',
        enabled: true, reason: '以相同条件另起一轮完整采样进行纵向对照',
      });
    }

    return {
      schema: 'bench-diff-view-1',
      mode,
      comparability: {
        level,
        label: labelMap[level],
        allowDeltaClaims: level === 'comparable',
        allowAccumulate: level === 'comparable',
        mismatchReasons,
        insufficiencyReasons,
      },
      left: summarizeSide(leftDoc),
      right: summarizeSide(rightDoc),
      dimensions: rawDims,
      batchLineage,
      recommendedActions,
      limits: [
        '不可比不算退化，缺测不算失败。',
        '行为相似性不等于服务商真实身份证明，不构成官方背书。',
      ],
    };
  }

  function diffView(diffData, opts = {}) {
    if (!diffData || typeof diffData !== 'object') return message('暂无可展示的差异解释数据。');
    const comp = diffData.comparability || {
      level: 'insufficient_evidence',
      label: '证据不足',
      allowDeltaClaims: false,
      allowAccumulate: false,
      mismatchReasons: [],
      insufficiencyReasons: [],
    };
    const level = ['comparable', 'reference_only', 'insufficient_evidence'].includes(comp.level)
      ? comp.level
      : 'insufficient_evidence';
    const allowDelta = Boolean(comp.allowDeltaClaims && level === 'comparable');
    const badgeTone = level === 'comparable' ? 'ok' : (level === 'reference_only' ? 'warn' : 'muted');
    const modeTitle = diffData.mode === 'baseline'
      ? '基线差异解释'
      : diffData.mode === 'batch_tree'
      ? '批次演进差异解释'
      : '双报告差异解释';

    const mismatchItems = Array.isArray(comp.mismatchReasons) ? comp.mismatchReasons : [];
    const insuffItems = Array.isArray(comp.insufficiencyReasons) ? comp.insufficiencyReasons : [];

    const reasonsHtml = (mismatchItems.length || insuffItems.length) ? `<div class="sa-diff-reasons" data-level="${esc(level)}">
      ${mismatchItems.length ? `<div class="sa-diff-reason-block">
        <strong>不可比原因（仅作并排参考，不生成增减结论）</strong>
        <ul>${mismatchItems.map((m) => `<li data-mismatch-dim="${esc(m.dimension || '')}"><span>${esc(m.label || m.code || '条件不同')}</span>${(m.left != null || m.right != null) ? `<code class="ab-mono">${esc(String(m.left ?? '—'))} vs ${esc(String(m.right ?? '—'))}</code>` : ''}</li>`).join('')}</ul>
      </div>` : ''}
      ${insuffItems.length ? `<div class="sa-diff-reason-block">
        <strong>证据不足原因（缺测不算失败、不可比不算退化）</strong>
        <ul>${insuffItems.map((reason) => `<li data-insuff-reason="true">${esc(typeof reason === 'string' ? reason : (reason.label || reason.message || String(reason)))}</li>`).join('')}</ul>
      </div>` : ''}
    </div>` : '';

    const sideCard = (side, sideLabel) => {
      if (!side) {
        return `<div class="fp-viz-hero sa-diff-side" data-tone="muted">
          <div class="sa-line">${tag(sideLabel, 'muted')}</div>
          <strong>无历史基线可对比（首次观测）</strong>
          <small>不伪造 0% 变化或退化结论</small>
        </div>`;
      }
      const tiers = Array.isArray(side.tiers) ? side.tiers : [];
      return `<div class="fp-viz-hero sa-diff-side" data-tone="accent">
        <div class="sa-line">
          <div class="sa-badges">${tag(sideLabel, 'accent')}${tiers.map((tr) => tag(t(tr), tr === 'trusted' ? 'ok' : 'muted')).join('')}${side.batchCount > 1 ? tag(`共 ${side.batchCount} 批`, 'muted') : ''}</div>
          <small>${esc(time(side.at))}</small>
        </div>
        <strong class="ab-mono">${esc(side.model || '—')}</strong>
        <small>${esc([side.channel, side.source ? t(side.source) : ''].filter(Boolean).join(' · '))}</small>
      </div>`;
    };

    const dims = Array.isArray(diffData.dimensions) ? diffData.dimensions : [];
    const tableHead = allowDelta
      ? '<tr><th>对比维度</th><th>左侧 / 基线</th><th>右侧 / 当前</th><th>变化说明</th></tr>'
      : '<tr><th>对比维度</th><th>左侧 / 基线读数</th><th>右侧 / 当前读数</th></tr>';

    const tableRows = dims.map((dim) => {
      const dimLabel = dim.label || DIFF_DIM_LABELS[dim.key] || dim.key || '维度';
      const gaps = Array.isArray(dim.evidenceGaps) ? dim.evidenceGaps : [];
      const gapHtml = gaps.length ? `<div class="sa-diff-gaps">${gaps.map((g) => `<small>${esc(g)}</small>`).join('')}</div>` : '';
      const subOk = allowDelta && dim.subLevel === 'comparable';
      if (!allowDelta) {
        // STRICT RED LINE: allowDeltaClaims === false -> ZERO delta arrows, ZERO deltaText, ZERO degradation % claims!
        return `<tr data-dim="${esc(dim.key || '')}" data-sub-level="${esc(dim.subLevel || level)}">
          <td><strong>${esc(dimLabel)}</strong>${gapHtml}</td>
          <td>${esc(dim.leftDisplay ?? '—')}</td>
          <td>${esc(dim.rightDisplay ?? '—')}</td>
        </tr>`;
      }
      const deltaCell = subOk
        ? (dim.deltaText ? `<span class="sa-diff-delta">${esc(dim.deltaText)}</span>` : '<span class="sa-mild">无显著变化</span>')
        : `${tag(dim.subLevel === 'insufficient_evidence' ? '子维度证据不足' : '仅对照', 'muted')}`;
      return `<tr data-dim="${esc(dim.key || '')}" data-diff="${String(Boolean(dim.changed && subOk))}" data-sub-level="${esc(dim.subLevel || level)}">
        <td><strong>${esc(dimLabel)}</strong>${gapHtml}</td>
        <td>${esc(dim.leftDisplay ?? '—')}</td>
        <td>${esc(dim.rightDisplay ?? '—')}</td>
        <td>${deltaCell}</td>
      </tr>`;
    }).join('');

    const lineage = diffData.batchLineage;
    const lineageHtml = lineage ? `<div class="sa-diff-lineage">
      <div class="sa-line">
        <strong>批次谱系</strong>
        <div class="sa-badges">
          ${tag(lineage.isRepeatRoot ? '整轮重测 · 独立新根' : '初始根报告', lineage.isRepeatRoot ? 'accent' : 'muted')}
          ${lineage.mergedBatchCount ? tag(`合并补测 ${lineage.mergedBatchCount} 批`, 'ok') : ''}
          ${lineage.contrastBatchCount ? tag(`独立对照 ${lineage.contrastBatchCount} 批`, 'warn') : ''}
          ${lineage.historicalAnomalyCount ? tag(`历史异常保留 ${lineage.historicalAnomalyCount} 项`, 'warn') : ''}
        </div>
      </div>
      ${(lineage.batches || []).length ? `<div class="sa-diff-batch-list">${lineage.batches.map((b) => {
        const roleTxt = b.role === 'initial' ? '初始批次' : (b.role === 'contrast' ? '独立对照批（不混入主统计）' : '合并入原批次树');
        const roleTone = b.role === 'initial' ? 'accent' : (b.role === 'contrast' ? 'warn' : 'ok');
        const iso = (b.isolationReasons || []).length ? `<small class="sa-batch-iso">隔离原因：${esc(b.isolationReasons.join('、'))}</small>` : '';
        return `<div class="sa-diff-batch-row" data-role="${esc(b.role || '')}">
          <div class="sa-badges"><strong>${esc(t(b.intent))}</strong>${tag(roleTxt, roleTone)}<small class="ab-mono">${esc(hhmm(b.at))}</small></div>
          ${iso}
        </div>`;
      }).join('')}</div>` : ''}
    </div>` : '';

    const actions = Array.isArray(diffData.recommendedActions) ? diffData.recommendedActions : [];
    const targetId = diffData.right?.id || lineage?.rootId || diffData.left?.id || '';
    const actionsHtml = actions.length ? `<div class="sa-diff-actions">
      <div class="sa-line"><strong>建议后续操作</strong><small>明确区分挂原批次树 vs 另起新根</small></div>
      <div class="sa-diff-action-grid">${actions.map((a) => {
        const isNewRoot = a.treeBehavior === 'new_root';
        const treeBadge = isNewRoot ? tag('另起新根', 'muted') : tag('挂原批次树', 'accent');
        const dis = (!a.enabled || opts.offline || opts.busy) ? ' disabled' : '';
        return `<div class="sa-diff-action-card" data-tree-behavior="${esc(a.treeBehavior || '')}">
          <div class="sa-line">
            <div class="sa-badges"><strong>${esc(a.label || t(a.intent))}</strong>${treeBadge}</div>
            ${button('diff-retest', a.label || t(a.intent), `data-intent="${esc(a.intent)}" data-report-id="${esc(targetId)}"${dis}`)}
          </div>
          ${a.reason ? `<small>${esc(a.reason)}</small>` : ''}
          ${a.treeBehaviorNote ? `<small class="sa-diff-tree-note">${esc(a.treeBehaviorNote)}</small>` : ''}
        </div>`;
      }).join('')}</div>
    </div>` : '';

    const limits = Array.isArray(diffData.limits) && diffData.limits.length
      ? diffData.limits
      : ['不可比不算退化，缺测不算失败。', '行为相似性不构成服务商真实身份证明。'];

    return `<div class="sa-diff-view" data-comparability="${esc(level)}" data-allow-delta="${String(allowDelta)}">
      <div class="sa-line sa-diff-header">
        <div class="sa-heading-wrap">
          <strong>${esc(modeTitle)}</strong>
          ${tag(comp.label || level, badgeTone)}
          ${comp.allowAccumulate === false ? tag('不合并累计统计', 'muted') : ''}
        </div>
        ${button('close-compare', '← 返回当前报告')}
      </div>
      <div class="sa-compare-heads">
        ${sideCard(diffData.left, diffData.mode === 'baseline' ? '对照基线 / 上次' : '左侧报告')}
        ${sideCard(diffData.right, diffData.mode === 'baseline' ? '当前报告' : '右侧报告')}
      </div>
      ${reasonsHtml}
      ${dims.length ? `<div class="sa-compare-table-wrap">
        <table class="sa-compare-table">
          <thead>${tableHead}</thead>
          <tbody>${tableRows}</tbody>
        </table>
      </div>` : message('暂无共同可展示维度。')}
      ${lineageHtml}
      ${actionsHtml}
      <div class="sa-diff-limits">${list(limits)}</div>
    </div>`;
  }

  /* B06 Local Verify Dialog Content (strict L1/L2/L3/L4 & trusted wording boundaries) */
  function verifyDialogContent(result) {
    const r = result || {};
    const isLegacy = Boolean(r.profile && r.profile !== 'service');
    const l1Val = r.L1 ? '校验一致 ✓' : '未通过';
    const l2Val = r.L2 ? '重算一致 ✓' : '未通过';
    const l3Val = r.L3
      ? String(r.L3)
      : '未执行（仅在另行提供合法完整且参考库/评分器版本匹配的本机原始回答时，对明确列出的模块重评分；未列出模块仍仅 L2）';
    const l4Val = '本机自测不可用（无第三方独立采集证明，不认证服务商真实身份或模型权重来源）';
    const trustedRow = r.trusted != null
      ? pair('本机可信基线条件', r.trusted
          ? '满足本机可信基线条件（无历史异常、同环境完整独立采样的本机对照锚点，非官方背书）'
          : '未满足本机可信基线条件（不作为本机可信基线，非官方背书）')
      : '';
    const batchesRow = r.batchesVerified
      ? pair('分批完整复算', `已逐批校验 ${r.batchesVerified} 个底层批次与合并结论 ✓（缺任一 batchDocs 原批均拒绝通过 L2）`)
      : '';
    const legacyNote = isLegacy
      ? message('历史待核 · 按原版规则核对内部一致性，缺少统一来源字段，不自动升格为可信基线，不提供 L3/L4。')
      : '';

    return `<div class="sa-verify-levels">
      ${pair('L1 · 结构与摘要校验', `${l1Val} — 仅核对报告 JSON 结构完整且 SHA-256 摘要未被修改，不重算规则与结论`)}
      ${pair('L2 · 规则与分批复算', `${l2Val} — 按同版本规则复算计划、预算、计数、分批合并与结论均与摘要一致`)}
      ${batchesRow}
      ${pair('L3 · 可选样本重评分', l3Val)}
      ${pair('L4 · 第三方采集证明', l4Val)}
      ${trustedRow}
    </div>
    ${legacyNote}
    ${r.scope ? message(r.scope) : ''}
    ${message('能力边界提示：本地 L1/L2/L3 复核仅验证记录完整性与同版本规则一致性，不构成对服务商真实身份或模型权重的背书。')}`;
  }

  /* Two-Report Cross-Channel Side-by-Side Comparison View (delegates to unified B05 diffView) */
  function compareDocs(docA, docB) {
    return diffView(buildFallbackDiffView(docA, docB, 'pair'));
  }

  function history(data, selectedIds=[]) {
    const selSet=new Set(selectedIds);
    const records=data.items.map(x=>{
      const checked=selSet.has(x.id);
      const routeText=x.alarm?'多轮混用预警':x.v2Alert?'本轮混用初筛触发':t(x.risk);
      return `<article class="sa-record">
        <div class="sa-line">
          <div class="sa-record-head-left">
            <label class="fp-spec-check-row sa-record-pick" title="勾选两条记录可并排对比"><input type="checkbox" data-compare-pick="${esc(x.id)}" ${checked?'checked':''}><span>对比</span></label>
            <strong class="ab-mono">${esc(x.model)}</strong>
            ${tag(x.title,x.alarm||x.v2Alert?'warn':'accent')}
          </div>
          <small>${esc(time(x.at))}${x.supplementCount&&x.lastUpdatedAt&&x.lastUpdatedAt!==x.at?` · 更新 ${esc(hhmm(x.lastUpdatedAt,x.at))}`:''}</small>
        </div>
        <div class="sa-badges">
          ${tag(t(x.source))}${tag(t(x.preset))}
          ${(x.tiers||[]).map(tier=>tag(t(tier),tier==='trusted'?'ok':'muted')).join('')}
          ${x.supplementCount?tag(`已补测 ${x.supplementCount} 次`,x.hasHistoricalAnomaly?'warn':'accent'):''}
          ${x.contrastCount?tag(`独立对照 ${x.contrastCount}`,'muted'):''}
          ${x.alarm?tag('多轮混用预警','warn'):x.historicalAlarm?tag('渠道曾预警','warn'):''}
          ${x.parentId?tag('整轮重测'):''}${x.archived?tag('已分段'):''}
        </div>
        <div class="sa-history-metrics">
          ${pair('渠道',x.channel+' · '+x.channelId.slice(0,8))}
          ${pair('主要候选',x.primary||'未确认')}
          ${pair('混用状态',routeText)}
          ${pair('能力表现',tally(x.ability))}
        </div>
        <div class="sa-line">
          <small>${x.demo?'离线演示 · 无实测':`${x.supplementCount?'累计':''}请求 ${x.requests} 次 · 中位 ${x.medianMs==null?'未知':number(x.medianMs)+' ms'}`} · 独立数值 ${x.independent} · 质量 ${esc(x.quality.join('/')||'—')}</small>
          <div class="sa-buttons">${button('trend','同渠道',`data-id="${esc(x.id)}"`)}${button('read','查看报告',`data-id="${esc(x.id)}"`)}</div>
        </div>
      </article>`;
    }).join('');
    return (records || `<div class="sa-empty">${icon('history')}<b>没有符合条件的记录</b><span>完成新的检测后将自动保存在本机。</span></div>`)+
      (data.total>data.limit?`<div class="sa-line sa-pages">${button('prev','上一页',data.offset?'':'disabled')}<span class="sa-mild">${data.offset+1}–${Math.min(data.total,data.offset+data.limit)} / ${data.total}</span>${button('next','下一页',data.offset+data.limit>=data.total?'disabled':'')}</div>`:'');
  }

  function registryList(records, q='') {
    const term=q.trim().toLowerCase();
    const found=records.filter(x=>!term||[x.model,x.label,x.family,x.displayName,x.capTag].some(v=>String(v||'').toLowerCase().includes(term)));
    if(!found.length) return `<div class="sa-empty">${icon('book')}<b>没有匹配的参考记录</b><span>可清空搜索词或切换顶部分类标签。</span></div>`;
    return `<div class="sa-lib-grid">${found.slice(0,120).map(x=>`
      <div class="fp-group-model-row sa-lib-card">
        <div class="sa-lib-card-top">
          <div class="min-w-0">
            <div class="fp-group-model-name ab-mono" title="${esc(x.model)}">${esc(x.model)}</div>
            <div class="sa-lib-card-meta">${esc(x.source||'能力画像')}${x.grade?` · ${esc(x.grade)} 级`:''}${x.date?` · ${esc(x.date)}`:''}</div>
          </div>
          <div class="sa-buttons">
            <button type="button" class="fp-mini-btn" data-bring-model="${esc(x.model)}">带入检测</button>
            ${x.removable?button('word-remove','移除',`data-id="${esc(x.model)}"`):''}
          </div>
        </div>
        <div class="sa-lib-card-meta">${esc(x.capTag || (x.groups?`组/单元 ${x.groups} · 有效样本 ${x.valid}`:'内置参考条目'))}</div>
      </div>`).join('')}</div>`+
      (found.length>120?message(`当前展示前 120 / ${found.length} 条，可输入关键词精确筛选。`):'');
  }

  function libraryView(d, opts={}) {
    const tab=opts.tab||'numeric';
    const q=opts.query||'';
    const live=!!opts.live, busy=!!opts.busy;
    const profiles=(opts.catalog||[]).map(row=>({
      model:row.id,source:row.seriesLabel||row.family||'画像',capTag:row.capTag||row.displayName||'',family:row.family,displayName:row.displayName,
    }));
    const listMap={
      numeric:(d.records||[]).filter(x=>x.source==='Dubias'&&!x.removable),
      behavioral:(d.records||[]).filter(x=>x.source!=='Dubias'&&!x.removable),
      local:(d.records||[]).filter(x=>x.removable),
      profiles,
    };
    const activeRecords=listMap[tab]||d.records||[];
    const eligible=(opts.legacyRuns||[]).filter(r=>r.engine==='pamela'&&r.source==='http'&&!r.simulated&&r.context&&r.canEnroll&&r.calibration?.eligible);

    return `<div class="fp-bank-update-row">
        <span>数值候选 <b>${d.numeric}</b> · 短回答候选 <b>${d.behavioral}</b> · 词表等价类 <b>${d.tokenizerClasses}</b>（覆盖 ${d.tokenizerModels} 型号）· 知识对照 ${d.knowledge.usable}/${d.knowledge.pairs} 对</span>
        <div class="fp-row-actions">
          ${button('grid','导出覆盖矩阵')}
          ${button('bank-update','检查官方更新',busy||!live?'disabled':'')}
          ${button('bank-rollback','回退上一参考',busy||!live?'disabled':'')}
        </div>
      </div>
      <div class="sa-lib-toolbar">
        <label class="search-pill">
          <svg class="search-icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
          <input id="sa-registry-q" type="search" value="${esc(q)}" placeholder="搜索参考型号、家族或能力标签" aria-label="搜索参考型号" autocomplete="off">
        </label>
        <span class="sa-mild">当前分类共 ${activeRecords.length} 条 · ${d.independentlyValidated} 条独立验收</span>
      </div>
      <div id="sa-catalog">${registryList(activeRecords, q)}</div>
      ${tab==='local'?`<div class="sa-expect">${message('本机自收录仅用于同环境观察对照，不加入官方候选库。新报告可在“词表特征与短回答分布”中收录。')}${
        eligible.length?eligible.map(r=>`<div class="sa-line"><span>${esc(r.claimedModel)} · ${esc(r.timestamp)}</span>${button('old-enroll','收录旧版短回答分布',`data-id="${esc(r.id)}"`)}</div>`).join(''):''
      }</div>`:''}`;
  }

  function registry(data,q='') {
    return registryList(data.records||[], q);
  }

  window.BenchServiceViews={esc,icon,tag,button,link,t,time,hhmm,dur,pair,detail,message,list,number,
    heroVisual,working,costMetaOf,cost,costText,planDiffBox,breakdown,ready,desktopStandby,desktopWorkbench,desktopCounts,
    eventBanner,disambigBar,accountingGrid,recoveryBanner,receiptBanner,progress,report,batchTree,
    buildFallbackDiffView,diffView,verifyDialogContent,compareDocs,paintCoverageRadar,history,libraryView,registry,registryList};
})();
