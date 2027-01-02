/* Single authoritative frontend target & event state source for Model Fingerprint Workbench.
 * Pure JS, zero external dependencies, deterministic helpers shared across monitor, passive matrix,
 * detect workbench and history views.
 */
(() => {
  'use strict';

  const RETURN_ANCHOR_KEY = 'ab_fp_return_anchor';
  const INFLIGHT_KEY = 'ab_fp_inflight';
  const EVENT_SCHEMA = 'bench-event-ref-1';
  const DEFAULT_TTL_SEC = 1800;
  const SUPPLEMENT_INTENTS = new Set(['missing', 'anomalies', 'version', 'routing']);
  const BOUND_FOLLOWUP_INTENTS = new Set(['missing', 'anomalies', 'version', 'routing', 'repeat']);

  const ANOMALY_LABELS = {
    identity_mismatch: '标识不同',
    degraded_risk: '运行异常',
    watch_risk: '运行关注',
    drift_down: '吞吐下降漂移',
    cusum_up: '延迟上行漂移',
    context_high: '上下文告警',
    tool_errors: '工具调用错误',
    model_errors: '模型调用错误',
    stalled: '会话停滞',
    loop_suspected: '疑似循环',
  };

  const PRIVATE_PATTERNS = [
    /[a-zA-Z]:\\[^\s]+/,
    /(?:^|\s)\/(?:Users|home|var|etc|tmp|opt|mnt)\/[^\s]+/i,
    /~\/[^\s]+/,
    /\bsk-[a-zA-Z0-9_-]{8,}\b/i,
    /\bBearer\s+[a-zA-Z0-9._-]{8,}\b/i,
    /[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/,
    /https?:\/\/[^\s]*[?@][^\s]*/i,
    /[\r\n]/,
  ];

  function storageGet(key) {
    try {
      if (typeof sessionStorage === 'undefined') return null;
      const raw = sessionStorage.getItem(key);
      return raw ? JSON.parse(raw) : null;
    } catch {
      return null;
    }
  }

  function storageSet(key, value) {
    try {
      if (typeof sessionStorage === 'undefined') return;
      if (value == null) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, JSON.stringify(value));
    } catch {
      /* ignore restricted storage */
    }
  }

  function sanitizePublicName(value, maxLen = 160) {
    if (value == null) return null;
    const text = String(value).trim();
    if (!text || text.length > maxLen) return null;
    if (['—', '-', '未上报', '未配置', '未知', 'unknown', 'null', 'undefined'].includes(text)) return null;
    if (PRIVATE_PATTERNS.some((re) => re.test(text))) return null;
    return text;
  }

  function normalizeAgentKey(raw) {
    const clean = String(raw || '').trim().toLowerCase().replace(/[^a-z0-9._-]/g, '');
    return clean.slice(0, 64);
  }

  function normalizeChannelHint(raw) {
    const s = String(raw || '').trim().toLowerCase();
    if (s === 'desktop' || s === 'cli') return s;
    return 'unknown';
  }

  function rowKey(row) {
    if (!row) return '';
    return row.rowKey || (row.channel ? `${row.agent}:${row.channel}` : String(row.agent || ''));
  }

  function installedL0Rows(rows) {
    return (Array.isArray(rows) ? rows : []).filter((r) => {
      if (!r || r.installed === false) return false;
      if ('hasDesktop' in r || 'hasCli' in r) {
        return Boolean(r.hasDesktop || r.hasCli);
      }
      return true;
    });
  }

  function filterPassiveRows(rows, filter = 'all', search = '') {
    const q = String(search || '').trim().toLowerCase();
    return installedL0Rows(rows).filter((r) => {
      if (filter === 'alerts') {
        if (r.riskLevel !== 'degraded' && r.riskLevel !== 'watch' && r.identityState !== 'mismatch') return false;
      } else if (filter === 'running') {
        if (!r.runtimeActive && !r.sessionCount) return false;
      }
      if (q) {
        const hay = [
          r.name, r.agent, r.kind, r.channel, r.declaredModel, r.observedModel, r.provider, r.protocol,
        ].join(' ').toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function parseTargetSpec(target) {
    if (!target) return null;
    if (typeof target === 'string') {
      const raw = target.trim();
      if (!raw) return null;
      const parts = raw.split(':');
      if (parts.length === 2 && (parts[1] === 'desktop' || parts[1] === 'cli')) {
        const agentKey = normalizeAgentKey(parts[0]);
        return { rowKey: `${agentKey}:${parts[1]}`, agentKey, channelHint: parts[1] };
      }
      const agentKey = normalizeAgentKey(raw);
      return agentKey ? { rowKey: '', agentKey, channelHint: 'unknown' } : null;
    }
    if (typeof target === 'object') {
      const ref = target.eventRef && typeof target.eventRef === 'object' ? target.eventRef : target;
      const explicitRk = typeof target.rowKey === 'string' && target.rowKey.includes(':')
        ? target.rowKey.trim().toLowerCase()
        : '';
      if (explicitRk) {
        const [a, ch] = explicitRk.split(':');
        return { rowKey: explicitRk, agentKey: normalizeAgentKey(a), channelHint: normalizeChannelHint(ch) };
      }
      const agentKey = normalizeAgentKey(ref.agentKey || ref.agent || '');
      const channelHint = normalizeChannelHint(ref.channelHint || ref.channel || '');
      if (!agentKey) return null;
      const rk = (channelHint === 'desktop' || channelHint === 'cli') ? `${agentKey}:${channelHint}` : '';
      return { rowKey: rk, agentKey, channelHint };
    }
    return null;
  }

  /**
   * Pure passive-table row selection resolver.
   * Guarantees exact `agent:channel` matching when channel is specified, and NEVER silently falls
   * back to row 0 when an explicit target is hidden by filter/search or missing.
   */
  function resolvePassiveRowSelection(rows, filter = 'all', search = '', target = null) {
    const installed = installedL0Rows(rows);
    const visible = filterPassiveRows(rows, filter, search);
    const spec = parseTargetSpec(target);

    if (!spec) {
      if (visible.length) {
        return {
          found: true,
          rowKey: rowKey(visible[0]),
          row: visible[0],
          hiddenByFilter: false,
          missing: false,
          ambiguous: false,
          targetKey: null,
          matches: [visible[0]],
        };
      }
      return {
        found: false,
        rowKey: null,
        row: null,
        hiddenByFilter: false,
        missing: installed.length === 0,
        ambiguous: false,
        targetKey: null,
        matches: [],
      };
    }

    const matchList = (list) => {
      if (spec.rowKey) {
        return list.filter((r) => rowKey(r).toLowerCase() === spec.rowKey);
      }
      return list.filter((r) => normalizeAgentKey(r.agent) === spec.agentKey);
    };

    const visibleHits = matchList(visible);
    if (visibleHits.length) {
      return {
        found: true,
        rowKey: rowKey(visibleHits[0]),
        row: visibleHits[0],
        hiddenByFilter: false,
        missing: false,
        ambiguous: !spec.rowKey && visibleHits.length > 1,
        targetKey: spec.rowKey || spec.agentKey,
        matches: visibleHits,
      };
    }

    const installedHits = matchList(installed);
    if (installedHits.length) {
      return {
        found: false,
        rowKey: null,
        row: null,
        hiddenByFilter: true,
        missing: false,
        ambiguous: !spec.rowKey && installedHits.length > 1,
        targetKey: spec.rowKey || spec.agentKey,
        hiddenRowKey: rowKey(installedHits[0]),
        hiddenRow: installedHits[0],
        matches: [],
      };
    }

    return {
      found: false,
      rowKey: null,
      row: null,
      hiddenByFilter: false,
      missing: true,
      ambiguous: false,
      targetKey: spec.rowKey || spec.agentKey,
      matches: [],
    };
  }

  function sanitizeReturnAnchor(anchor) {
    if (!anchor || typeof anchor !== 'object') return null;
    const page = ['monitor', 'agent', 'models', 'fingerprint', 'personalize'].includes(anchor.page)
      ? anchor.page
      : 'monitor';
    const source = typeof anchor.source === 'string' && /^[a-z0-9._:-]{1,64}$/i.test(anchor.source.trim())
      ? anchor.source.trim()
      : 'auto';
    const rawSessionId = typeof anchor.sessionId === 'string' ? anchor.sessionId.trim() : '';
    const sessionId = rawSessionId && rawSessionId.length <= 160 && !PRIVATE_PATTERNS.some((re) => re.test(rawSessionId))
      ? rawSessionId
      : '';
    const focusId = typeof anchor.focusId === 'string' && /^[a-zA-Z0-9_-]{1,80}$/.test(anchor.focusId.trim())
      ? anchor.focusId.trim()
      : '';
    const scrollTop = Math.max(0, Math.round(Number(anchor.scrollTop) || 0));
    const savedAt = Number.isFinite(Number(anchor.savedAt)) ? Number(anchor.savedAt) : Date.now();
    return { page, source, sessionId, scrollTop, focusId, savedAt };
  }

  function sanitizeInflightRun(info) {
    if (!info || typeof info !== 'object') return null;
    const planId = typeof info.planId === 'string' ? info.planId.trim().slice(0, 128) : '';
    if (!planId) return null;
    return {
      planId,
      parentId: typeof info.parentId === 'string' ? info.parentId.trim().slice(0, 128) : '',
      intent: typeof info.intent === 'string' ? info.intent.trim().slice(0, 32) : 'new',
      runId: typeof info.runId === 'string' ? info.runId.trim().slice(0, 128) : '',
      model: sanitizePublicName(info.model) || '',
      channel: typeof info.channel === 'string' ? info.channel.trim().slice(0, 96) : '',
      clientAttemptId: typeof info.clientAttemptId === 'string' ? info.clientAttemptId.trim().slice(0, 128) : '',
      startedAt: Number.isFinite(Number(info.startedAt)) ? Number(info.startedAt) : Date.now(),
    };
  }

  function normalizeFocusTarget(target) {
    if (!target) return null;
    const now = Date.now();
    if (typeof target === 'string') {
      const spec = parseTargetSpec(target);
      if (!spec) return null;
      const issuedIso = new Date(now).toISOString();
      const expiresIso = new Date(now + DEFAULT_TTL_SEC * 1000).toISOString();
      return {
        eventRef: {
          schema: EVENT_SCHEMA,
          legacy: true,
          eventId: '',
          agentKey: spec.agentKey,
          channelHint: spec.channelHint,
          sessionRef: null,
          observedAt: issuedIso,
          issuedAt: issuedIso,
          expiresAt: expiresIso,
          ttlSeconds: DEFAULT_TTL_SEC,
          observedModel: null,
          declaredModel: null,
          sourceType: 'legacy_call',
          anomalyKinds: [],
          clues: {},
        },
        resolution: null,
        returnAnchor: null,
      };
    }
    if (typeof target === 'object') {
      const rawRef = target.eventRef && typeof target.eventRef === 'object' ? target.eventRef : target;
      const agentKey = normalizeAgentKey(rawRef.agentKey || rawRef.agent || '');
      const channelHint = normalizeChannelHint(rawRef.channelHint || rawRef.channel || '');
      const issuedIso = typeof rawRef.issuedAt === 'string' && rawRef.issuedAt ? rawRef.issuedAt : new Date(now).toISOString();
      const ttlSeconds = Math.min(3600, Math.max(60, Number(rawRef.ttlSeconds) || DEFAULT_TTL_SEC));
      const expiresIso = typeof rawRef.expiresAt === 'string' && rawRef.expiresAt
        ? rawRef.expiresAt
        : new Date(now + ttlSeconds * 1000).toISOString();
      const eventRef = {
        schema: EVENT_SCHEMA,
        legacy: Boolean(rawRef.legacy || rawRef.sourceType === 'legacy_call'),
        eventId: typeof rawRef.eventId === 'string' ? rawRef.eventId : '',
        agentKey,
        channelHint,
        sessionRef: typeof rawRef.sessionRef === 'string' ? rawRef.sessionRef : null,
        observedAt: typeof rawRef.observedAt === 'string' && rawRef.observedAt ? rawRef.observedAt : issuedIso,
        issuedAt: issuedIso,
        expiresAt: expiresIso,
        ttlSeconds,
        observedModel: sanitizePublicName(rawRef.observedModel),
        declaredModel: sanitizePublicName(rawRef.declaredModel),
        sourceType: ['monitor_health', 'passive_matrix', 'session_drawer', 'legacy_call'].includes(rawRef.sourceType)
          ? rawRef.sourceType
          : 'monitor_health',
        anomalyKinds: Array.isArray(rawRef.anomalyKinds)
          ? [...new Set(rawRef.anomalyKinds.filter((k) => Object.prototype.hasOwnProperty.call(ANOMALY_LABELS, k)))]
          : [],
        clues: rawRef.clues && typeof rawRef.clues === 'object' ? {
          providerHint: sanitizePublicName(rawRef.clues.providerHint, 64),
          protocolHint: ['openai', 'responses', 'anthropic', 'gemini'].includes(rawRef.clues.protocolHint)
            ? rawRef.clues.protocolHint
            : null,
          effortHint: sanitizePublicName(rawRef.clues.effortHint, 32),
          riskLevel: ['normal', 'watch', 'degraded', 'insufficient'].includes(rawRef.clues.riskLevel)
            ? rawRef.clues.riskLevel
            : null,
          riskScore: Number.isFinite(Number(rawRef.clues.riskScore))
            ? Math.max(0, Math.min(100, Math.round(Number(rawRef.clues.riskScore))))
            : null,
          contextWindowSource: sanitizePublicName(rawRef.clues.contextWindowSource, 32),
          activeInstanceCount: Number.isFinite(Number(rawRef.clues.activeInstanceCount))
            ? Math.max(0, Math.round(Number(rawRef.clues.activeInstanceCount)))
            : 0,
        } : {},
      };
      return {
        eventRef,
        resolution: target.resolution && typeof target.resolution === 'object' ? target.resolution : null,
        returnAnchor: sanitizeReturnAnchor(target.returnAnchor),
      };
    }
    return null;
  }

  function isEventExpired(eventRef, nowMs = Date.now()) {
    if (!eventRef || !eventRef.expiresAt) return false;
    const exp = Date.parse(eventRef.expiresAt);
    return Number.isFinite(exp) && nowMs > exp;
  }

  /**
   * Decision 2A: Determine whether inline channel/instance disambiguation (.sa-disambig-bar) must open.
   * STRICTLY applies ONLY to first-time active checks from L0 monitoring (`intent === 'new'` & no `parentId`).
   * Follow-up actions (`missing`, `anomalies`, `version`, `routing`, `repeat`) bound to `parentId` NEVER trigger disambiguation.
   */
  function requiresChannelDisambiguation(resolution, options = {}) {
    const intent = String(options.intent || 'new');
    const parentId = String(options.parentId || '').trim();
    if (parentId || BOUND_FOLLOWUP_INTENTS.has(intent)) {
      return {
        required: false,
        blocked: false,
        reason: 'bound_followup',
        multiInstance: false,
        multiChannel: false,
        hasHttpChoice: false,
        instances: [],
        candidates: [],
        savedProviders: [],
      };
    }
    if (!resolution || typeof resolution !== 'object') {
      return {
        required: false,
        blocked: false,
        reason: 'no_event',
        multiInstance: false,
        multiChannel: false,
        hasHttpChoice: false,
        instances: [],
        candidates: [],
        savedProviders: [],
      };
    }

    const status = String(resolution.status || 'active');
    const instances = Array.isArray(resolution.instances) ? resolution.instances : [];
    const candidates = Array.isArray(resolution.channelCandidates) ? resolution.channelCandidates : [];
    const httpCandidate = candidates.find((c) => c && c.mode === 'http') || null;
    const savedProviders = Array.isArray(httpCandidate?.savedProviders)
      ? httpCandidate.savedProviders
      : (Array.isArray(options.providers) ? options.providers : []);

    if (status === 'expired' || status === 'target_missing') {
      return {
        required: true,
        blocked: true,
        reason: status,
        multiInstance: false,
        multiChannel: false,
        hasHttpChoice: savedProviders.length > 0,
        instances,
        candidates,
        savedProviders,
      };
    }

    const supported = candidates.filter((c) => c && c.supported);
    const multiInstance = status === 'ambiguous' || instances.length > 1;
    const multiChannel = supported.length > 1;
    const hasHttpChoice = Boolean(
      httpCandidate && httpCandidate.supported && (httpCandidate.requiresExplicitPick || savedProviders.length > 0)
    );
    const onlyUnprovenHttp = supported.length === 1 && supported[0].mode === 'http';
    const explicitRequired = supported.some((c) => c.requiresExplicitPick);

    if (multiInstance || multiChannel || onlyUnprovenHttp || (options.isLive !== false && hasHttpChoice) || explicitRequired) {
      return {
        required: true,
        blocked: false,
        reason: multiInstance ? 'ambiguous_instance' : (multiChannel ? 'multiple_channels' : 'explicit_http_pick'),
        multiInstance,
        multiChannel,
        hasHttpChoice,
        instances,
        candidates,
        savedProviders,
      };
    }

    return {
      required: false,
      blocked: false,
      reason: supported.length === 1 ? 'unique_same_origin' : 'no_supported_candidate',
      uniqueCandidate: supported.length === 1 ? supported[0] : null,
      multiInstance: false,
      multiChannel: false,
      hasHttpChoice: false,
      instances,
      candidates,
      savedProviders,
    };
  }

  function deriveHistoryScope(input) {
    const src = input || state;
    const target = src.explicitTarget || {};
    const ref = src.activeEvent?.eventRef || null;
    const model = sanitizePublicName(target.model) || sanitizePublicName(ref?.observedModel) || sanitizePublicName(ref?.declaredModel) || '';
    let channel = '';
    if (target.mode === 'http' && target.providerId) channel = `http:${target.providerId}`;
    else if (target.mode === 'cli' && target.client) channel = `cli:${target.client}`;
    else if (target.mode === 'desktop' && target.client) channel = `desktop:${target.client}`;
    return {
      agentKey: ref?.agentKey || target.client || '',
      model,
      channel,
      query: model || ref?.agentKey || '',
    };
  }

  function emptyExplicitTarget() {
    return {
      mode: null,
      providerId: null,
      providerRevision: '',
      client: '',
      model: '',
      explicitConfirmed: false,
      sameOriginProven: null,
      referenceOnly: false,
    };
  }

  const listeners = new Set();
  const state = {
    activeEvent: null,
    selectedPassiveRowKey: null,
    explicitTarget: emptyExplicitTarget(),
  };

  function emit(reason) {
    const snap = getState();
    for (const fn of [...listeners]) {
      try {
        fn(snap, reason);
      } catch {
        /* isolate subscriber errors */
      }
    }
  }

  function getState() {
    return {
      activeEvent: state.activeEvent ? {
        eventRef: state.activeEvent.eventRef ? { ...state.activeEvent.eventRef } : null,
        resolution: state.activeEvent.resolution ? { ...state.activeEvent.resolution } : null,
        returnAnchor: state.activeEvent.returnAnchor ? { ...state.activeEvent.returnAnchor } : null,
      } : null,
      selectedPassiveRowKey: state.selectedPassiveRowKey,
      explicitTarget: { ...state.explicitTarget },
    };
  }

  function subscribe(fn) {
    if (typeof fn !== 'function') return () => {};
    listeners.add(fn);
    return () => listeners.delete(fn);
  }

  function setEvent(payload) {
    const normalized = normalizeFocusTarget(payload);
    if (!normalized) {
      clearEvent();
      return null;
    }
    if (normalized.returnAnchor) {
      storageSet(RETURN_ANCHOR_KEY, normalized.returnAnchor);
    } else {
      const stored = sanitizeReturnAnchor(storageGet(RETURN_ANCHOR_KEY));
      if (stored && !normalized.eventRef.legacy) normalized.returnAnchor = stored;
    }
    state.activeEvent = normalized;
    const ref = normalized.eventRef;
    if (ref?.agentKey) {
      state.selectedPassiveRowKey = (ref.channelHint === 'desktop' || ref.channelHint === 'cli')
        ? `${ref.agentKey}:${ref.channelHint}`
        : ref.agentKey;
    }
    state.explicitTarget = {
      ...emptyExplicitTarget(),
      model: ref?.observedModel || ref?.declaredModel || '',
      explicitConfirmed: false,
    };
    emit('event');
    return getState().activeEvent;
  }

  function updateEventResolution(resolution) {
    if (!state.activeEvent || !resolution || typeof resolution !== 'object') return null;
    const nextRef = resolution.eventRef
      ? (normalizeFocusTarget({ eventRef: resolution.eventRef })?.eventRef || state.activeEvent.eventRef)
      : state.activeEvent.eventRef;
    state.activeEvent = {
      ...state.activeEvent,
      eventRef: nextRef,
      resolution,
    };
    emit('resolution');
    return getState().activeEvent;
  }

  function clearEvent({ keepReturnAnchor = false } = {}) {
    state.activeEvent = null;
    state.explicitTarget.referenceOnly = false;
    if (!keepReturnAnchor) storageSet(RETURN_ANCHOR_KEY, null);
    emit('clear-event');
  }

  function setSelectedPassiveRowKey(rk) {
    const next = rk ? String(rk) : null;
    if (state.selectedPassiveRowKey === next) return;
    state.selectedPassiveRowKey = next;
    emit('passive-row');
  }

  function setExplicitTarget(partial) {
    if (!partial || typeof partial !== 'object') return getState().explicitTarget;
    state.explicitTarget = {
      ...state.explicitTarget,
      ...partial,
    };
    emit('explicit-target');
    return getState().explicitTarget;
  }

  function resetExplicitTarget() {
    state.explicitTarget = emptyExplicitTarget();
    emit('explicit-target');
  }

  function saveReturnAnchor(anchor) {
    const clean = sanitizeReturnAnchor(anchor);
    storageSet(RETURN_ANCHOR_KEY, clean);
    if (state.activeEvent && clean) {
      state.activeEvent.returnAnchor = clean;
    }
    return clean;
  }

  function loadReturnAnchor() {
    if (state.activeEvent?.returnAnchor) return { ...state.activeEvent.returnAnchor };
    return sanitizeReturnAnchor(storageGet(RETURN_ANCHOR_KEY));
  }

  function clearReturnAnchor() {
    if (state.activeEvent) state.activeEvent.returnAnchor = null;
    storageSet(RETURN_ANCHOR_KEY, null);
  }

  function saveInflightRun(info) {
    const clean = sanitizeInflightRun(info);
    storageSet(INFLIGHT_KEY, clean);
    return clean;
  }

  function loadInflightRun() {
    return sanitizeInflightRun(storageGet(INFLIGHT_KEY));
  }

  function clearInflightRun() {
    storageSet(INFLIGHT_KEY, null);
  }

  function reset() {
    state.activeEvent = null;
    state.selectedPassiveRowKey = null;
    state.explicitTarget = emptyExplicitTarget();
    storageSet(RETURN_ANCHOR_KEY, null);
    storageSet(INFLIGHT_KEY, null);
    emit('reset');
  }

  window.BenchFingerprintState = {
    EVENT_SCHEMA,
    DEFAULT_TTL_SEC,
    RETURN_ANCHOR_KEY,
    INFLIGHT_KEY,
    ANOMALY_LABELS,
    SUPPLEMENT_INTENTS,
    BOUND_FOLLOWUP_INTENTS,
    rowKey,
    installedL0Rows,
    filterPassiveRows,
    resolvePassiveRowSelection,
    requiresChannelDisambiguation,
    deriveHistoryScope,
    normalizeFocusTarget,
    sanitizePublicName,
    sanitizeReturnAnchor,
    sanitizeInflightRun,
    isEventExpired,
    getState,
    subscribe,
    setEvent,
    updateEventResolution,
    clearEvent,
    setSelectedPassiveRowKey,
    setExplicitTarget,
    resetExplicitTarget,
    saveReturnAnchor,
    loadReturnAnchor,
    clearReturnAnchor,
    saveInflightRun,
    loadInflightRun,
    clearInflightRun,
    reset,
  };
})();
