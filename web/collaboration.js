/* Read-only Superagent view. Remote data is inserted only as text. */
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const header = {'X-Bench-Collaboration': '1'};
  const labels = {
    running:['执行中','success'], queued:['排队中','info'], idle:['等待输入',''],
    delivery:['投递失败','error'], answer:['待回复','warning'], review:['待验收','warning'],
    blocked:['受阻','warning'], failed:['执行失败','error'], stuck:['会话待确认','error'],
    completed:['已完成','success'], merged:['已合并','success'], closed:['已关闭',''],
    dropped:['已放弃',''], stopped:['已停止',''], ended:['已结束',''], unknown:['状态未知',''],
  };
  const cards = [
    ['running','执行中','▶','正在执行的工单'],
    ['queued','排队中','≡','等待工作端接手'],
    ['attention','待处理','!','待回复、验收或排障'],
    ['ended','已结束','✓','包含完成与停止'],
  ];
  const knownAgent = { codex:'Codex', claude:'Claude', pi:'Pi', qoder:'Qoder', workbuddy:'WorkBuddy' };
  const sources = {manual:'控制台', wechat:'微信', github:'GitHub'};
  const phases = { started:'执行开始', report:'工作端报告', ended:'工单结束', attention:'请求人工回复' };
  const progressNames = {
    tool_started:'工具开始执行', tool_finished:'工具执行结束', turn_started:'执行轮次开始',
    turn_finished:'执行轮次结束', running:'工作端执行中', thinking:'工作端思考中',
  };
  const failures = {
    offline: ['服务离线', '未连接到本机 Superagent 服务', '请从 Superagent 原有控制台启动服务，Bench 会自动重连。'],
    config: ['未配置', '找不到可用的 Superagent 配置', '请检查连接设置。'],
    auth: ['认证失败', '无法读取 Superagent 工单', '请检查管理凭据是否属于当前 Windows 用户，然后点击刷新。'],
    incompatible: ['接口不可用', '当前服务不是兼容的 Superagent 接口', '请检查本机端口及 Superagent 版本。'],
    oversize: ['数据过大', 'Superagent 返回的数据超过读取上限', '请在 Superagent 原有控制台查看完整记录。'],
    bench: ['读取失败', '无法连接 Bench 本地后端', '请点击刷新，或在 Bench 重启后再试。'],
  };
  const fmt = new Intl.DateTimeFormat('zh-CN', {month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
  const clock = new Intl.DateTimeFormat('zh-CN', {hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  const get = (dict, key, fallback) => Object.hasOwn(dict, key) ? dict[key] : fallback;
  const format = (v, formatter = fmt) => v && !Number.isNaN(Date.parse(v)) ? formatter.format(new Date(v)) : '—';
  const make = (tag, className, value) => {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (value != null) el.textContent = value;
    return el;
  };
  function editable(el, name, token) {
    el.dataset.design = name;
    if (token) el.dataset.style = token;
    return el;
  }
  function badge(value, tone = '') {
    const el = editable(make('span', 'collab-badge', value), '状态胶囊');
    el.dataset.tone = tone;
    return el;
  }
  let snapshot = null, active = false, timer = null, pending = null, page = 0, filter = 'all';
  let selected = null, lastRows = '', lastDetail = '', lastTeam = '', availableLogos = null;
  const pageSize = 8;
  const list = () => snapshot?.data?.tickets || [];
  const sourceLabel = (t) => t.sources.map((key) => get(sources, key, key)).join('、') || '—';
  const ticketStatus = (t) => get(labels, t.status, labels.unknown);

  function mountCards() {
    $('collab-metrics').replaceChildren(...cards.map(([id, label, icon, desc]) => {
      const btn = editable(make('button','card ov-card'), '指标卡 · ' + label, 'metric');
      btn.type = 'button'; btn.dataset.filter = id; btn.setAttribute('aria-pressed','false');
      const head = make('span','ov-card-head');
      const mark = editable(make('span','ov-icon',icon), '指标图标底板', 'accent-bg');
      mark.setAttribute('aria-hidden','true');
      head.append(mark, make('span','card-title',label));
      const val = make('strong','ov-big num','—'); val.id = 'collab-kpi-' + id;
      btn.append(head,val);
      btn.addEventListener('click', () => setFilter(filter === id ? 'all' : id));
      return btn;
    }));
  }

  function render() {
    const snap = snapshot;
    const data = snap?.data;
    const link = $('collab-connection'), note = $('collab-note');
    if (snap?.connection === 'connected') {
      const demo = snap.mode === 'demo';
      link.textContent = demo ? '演示数据' : data.paused ? '服务已暂停' : data.healthy === false ? '服务有异常' : '服务已连接';
      link.dataset.tone = demo ? 'info' : data.paused || data.healthy === false ? 'warning' : 'success';
      note.classList.toggle('hidden', !data.ticketError);
      if (data.ticketError) {
        link.textContent = data.paused ? '服务已暂停' : '部分可用';
        link.dataset.tone = 'warning';
        note.dataset.stale = 'false';
        $('collab-note-title').textContent = '已读取协作成员，工单暂不可用';
        $('collab-note-text').textContent = data.ticketError === 'oversize'
          ? '工单数据超过读取上限，请在 Superagent 控制台查看。'
          : '未能读取工单状态，Bench 将自动重试。';
      }
    } else if (snap) {
      const reason = get(failures, snap.connection, failures.bench);
      link.textContent = snap.mode === 'demo' ? '离线演示' : reason[0];
      link.dataset.tone = data ? 'warning' : 'error';
      $('collab-note-title').textContent = reason[1];
      $('collab-note-text').textContent = data ? '显示 ' + format(data.at, clock) + ' 的最后一次快照。' + reason[2] : reason[2];
      note.dataset.stale = String(!!data);
      note.classList.remove('hidden');
    }
    $('collab-data').classList.toggle('hidden', !data);
    if (!data) {
      selected = null;
      lastTeam = lastRows = '';
      $('collab-members').replaceChildren();
      $('collab-rows').replaceChildren();
      renderDetail();
      return;
    }
    for (const [id] of cards) $('collab-kpi-' + id).textContent = data.counts[id] ?? '—';
    const sig = JSON.stringify([data.master, data.workers, data.warningCount]);
    if (sig !== lastTeam) {
      lastTeam = sig;
      renderTeam(data);
    }
    if (selected && !list().some((t) => t.id === selected)) selected = null;
    renderRows();
    renderDetail();
  }

  function renderTeam(data) {
    const attached = data.workers.filter((w) => w.attached === true).length;
    $('collab-team-count').textContent = '已接入 ' + attached + ' / ' + data.workers.length + ' 个工作端'
      + (data.warningCount > 0 ? '  ·  ' + data.warningCount + ' 项权限提示' : '');
    const group = [];
    if (data.master) group.push({
      label:'路由主控', kind:data.master.kind,
      detail:[get(knownAgent, data.master.kind, data.master.kind), data.master.model].filter(Boolean).join(' · '),
      labelStatus:data.master.busy === true ? '忙碌' : data.master.busy === false ? '就绪' : '未知',
      tone:data.master.busy === true ? 'info' : '',
    });
    for (const w of data.workers) {
      group.push({
        label:w.label, kind:w.kind, detail: [
          w.active == null ? '工作端' : w.active ? '执行中 ' + w.active + ' 单' : '空闲',
          w.effort ? '默认 ' + w.effort : '',
          w.context ? (w.context % 1000 === 0 ? (w.context / 1000) + 'K' : w.context) : '',
        ].filter(Boolean).join(' · '),
        hint:'接入状态仅表示已挂载，不代表模型请求成功。' + (w.context ? '默认上下文：' + w.context + ' tokens。' : ''),
        labelStatus:w.attached === true ? '已接入' : w.attached === false ? '未接入' : '状态未知',
        tone:w.attached === true ? 'success' : '',
      });
    }
    const contents = group.map((member) => {
      const item = editable(make('div','collab-member'), member.label + ' · 成员卡');
      if (member.hint) item.title = member.hint;
      const left = make('div','collab-member-name');
      const avatar = editable(make('span','collab-avatar'), '成员图标底板', 'accent-bg');
      avatar.setAttribute('aria-hidden','true');
      if (Object.hasOwn(knownAgent, member.kind) && availableLogos?.has(member.kind)) {
        const img = make('img'); img.src = '/api/agent-logo/' + member.kind + '.png'; img.alt = '';
        img.addEventListener('error', () => { avatar.textContent = member.label[0]; });
        avatar.append(img);
      } else avatar.textContent = member.label[0];
      const text = make('div');
      text.append(make('strong','',member.label), make('span','muted-label',member.detail || '—'));
      left.append(avatar, text);
      item.append(left, badge(member.labelStatus, member.tone));
      return item;
    });
    $('collab-members').replaceChildren(...(contents.length ? contents : [make('span','muted-label','暂无接入的协作成员')]));
  }

  function setFilter(id) {
    filter = id; page = 0;
    $('collab-filter').value = id;
    renderRows();
  }

  function drawRow(t) {
    const row = make('tr');
    row.dataset.selected = String(t.id === selected);
    const titleCell = make('td','collab-ticket-cell');
    const btn = make('button','collab-ticket-button',t.title);
    btn.type = 'button'; btn.dataset.ticket = t.id;
    btn.setAttribute('aria-controls','collab-detail');
    btn.setAttribute('aria-expanded',String(t.id === selected));
    titleCell.append(btn,make('div','collab-ticket-id num',t.id));
    const status = make('td'); status.append(badge(...ticketStatus(t)));
    row.append(titleCell,make('td','collab-worker-cell',t.worker || '—'),status,
      make('td','collab-source-cell',sourceLabel(t)),make('td','collab-time-cell num',format(t.updated)));
    return row;
  }

  function renderRows() {
    for (const b of $('collab-metrics').querySelectorAll('button')) b.setAttribute('aria-pressed',String(b.dataset.filter === filter));
    const data = snapshot?.data;
    if (!data) return;
    const query = $('collab-search').value.trim().toLocaleLowerCase();
    const found = list().filter((t) => (filter === 'all' || filter === t.group)
      && (!query || [t.title,t.id].some((v) => v.toLocaleLowerCase().includes(query))));
    const pageCount = Math.max(1,Math.ceil(found.length / pageSize));
    page = Math.min(page,pageCount - 1);
    const visible = found.slice(page * pageSize, (page + 1) * pageSize);
    const sig = JSON.stringify([visible.map(({events,...r}) => r),selected]);
    const body = $('collab-rows');
    if (sig !== lastRows) {
      lastRows = sig;
      const focusId = body.contains(document.activeElement) ? document.activeElement.dataset.ticket : null;
      body.replaceChildren(...visible.map(drawRow));
      if (focusId) (findTrigger(focusId) || $('collab-search')).focus({preventScroll:true});
    }
    const countLabel = data.ticketError ? '—' : found.length === data.total ? '共 ' + data.total + ' 单' : found.length + ' / ' + data.total + ' 单';
    if ($('collab-count').textContent !== countLabel) $('collab-count').textContent = countLabel;
    $('collab-empty').textContent = data.ticketError ? '工单暂不可用' : data.total ? '没有匹配的工单' : '暂无协作工单';
    $('collab-empty').classList.toggle('hidden', !!found.length);
    $('collab-pagination').classList.toggle('hidden', pageCount < 2);
    $('collab-page-idx').textContent = (page + 1) + ' / ' + pageCount;
    $('collab-prev').disabled = page === 0;
    $('collab-next').disabled = page + 1 === pageCount;
    if(active)$('topbar-clock').textContent='更新于 '+format(data.at,clock);
    $('collab-update').textContent = (snapshot.mode === 'demo' ? '示例快照 ' : '读取于 ') + format(data.at,clock)
      + (list().length < data.total ? ' · 仅展示最近与未结的 ' + list().length + ' 单' : '');
  }

  function findTrigger(id) {
    return Array.from($('collab-rows').querySelectorAll('button')).find((b) => b.dataset.ticket === id);
  }

  function openDetail(id, focus = true) {
    selected = id;
    renderRows(); renderDetail();
    if (focus) $('collab-close').focus({preventScroll:matchMedia('(min-width:1140px)').matches});
  }

  function closeDetail() {
    const id = selected;
    selected = null; renderRows(); renderDetail();
    (findTrigger(id) || $('collab-search')).focus({preventScroll:matchMedia('(min-width:1140px)').matches});
  }

  function renderDetail() {
    const t = selected && list().find((item) => item.id === selected);
    $('collab-detail').classList.toggle('hidden',!t);
    $('collab-workspace').dataset.detail = String(!!t);
    const sig = JSON.stringify(t || null);
    if (sig === lastDetail) return;
    lastDetail = sig;
    const detail = $('collab-detail-body');
    if (!t) { detail.replaceChildren(); return; }
    const fields = make('dl','collab-fields');
    for (const [key,value] of [
      ['工单 ID',t.id], ['工作端',t.worker || '未观测到'], ['来源',sourceLabel(t)], ['创建于',format(t.created)], ['更新于',format(t.updated)],
    ]) fields.append(make('dt','',key),make('dd','',value));
    const events = t.events.map((event) => {
      const el = make('li','collab-event');
      const content = make('div');
      const name = event.kind === 'progress' ? get(progressNames,event.label,event.label || '工作端进度')
        : get(phases,event.kind,'工单事件');
      content.append(make('strong','',name),make('time','muted-label num',format(event.at)));
      if (event.text) content.append(make('p','',event.text));
      el.append(content);
      return el;
    });
    const timeline = make('ol','collab-events'); timeline.append(...events);
    detail.replaceChildren(make('p','collab-detail-title',t.title),badge(...ticketStatus(t)),fields,
      make('h4','','最近记录'),events.length ? timeline : make('p','muted-label','暂无事件记录'));
  }

  async function refresh(sample = 'normal') {
    if (pending) return pending;
    const btn = $('collab-refresh');
    btn.setAttribute('aria-busy','true');
    btn.textContent = '刷新中…';
    pending = (async () => {
      try {
        const res = await fetch('/api/collaboration?sample=' + encodeURIComponent(sample),
          {headers:header,cache:'no-store',signal:AbortSignal.timeout(9000)});
        if (!res.ok) throw Error('Unavailable');
        snapshot = await res.json();
      } catch (_) {
        snapshot = {connection:'bench',mode:snapshot?.mode,data:snapshot?.data};
      } finally {
        pending = null;
        btn.removeAttribute('aria-busy');
        btn.textContent = '刷新';
        if(active)render(); else dirty=true;
      }
    })();
    return pending;
  }

  let dirty=false;
  function activate(value) {
    if (active === value) return;
    active = value;
    clearInterval(timer);
    if (active) {
      if(snapshot?.data)$('topbar-clock').textContent='更新于 '+format(snapshot.data.at,clock);
      if(dirty){dirty=false;render();}
      if (!snapshot || snapshot.mode === 'live') refresh();
      timer = setInterval(() => { if (!document.hidden) refresh(); },10000);
    }
  }

  function setLogos(list) {
    if (Array.isArray(list)) {
      availableLogos = new Set(list);
      lastTeam = '';
      if (snapshot?.data) renderTeam(snapshot.data);
    }
  }

  function bind(showToast, logoAgents) {
    if (Array.isArray(logoAgents)) availableLogos = new Set(logoAgents);
    mountCards();
    $('collab-refresh').addEventListener('click',() => refresh());
    $('collab-filter').addEventListener('change',(e) => setFilter(e.target.value));
    $('collab-search').addEventListener('input',() => { page = 0; renderRows(); });
    $('collab-prev').addEventListener('click',() => { page--; renderRows(); });
    $('collab-next').addEventListener('click',() => { page++; renderRows(); });
    $('collab-rows').addEventListener('click',(e) => {
      const btn = e.target.closest('button[data-ticket]');
      if (btn) openDetail(btn.dataset.ticket);
    });
    $('collab-close').addEventListener('click',closeDetail);
    const picker = $('collab-penpot-file');
    document.addEventListener('keydown',(e) => {
      if (!active || e.defaultPrevented) return;
      if (e.key === 'Escape' && selected) { e.preventDefault(); closeDetail(); }
      if (e.key === 'F4') { e.preventDefault(); picker.click(); }
    });
    picker.addEventListener('change',async () => {
      const file = picker.files[0]; picker.value = '';
      if (!file) return;
      try {
        if (file.size > 16 * 1024 * 1024) throw Error('Too large');
        const res = await fetch('/api/collaboration/design',{method:'POST',headers:header,body:file});
        if (!res.ok) throw Error('Not a compatible board');
        const styles = await res.json();
        for (const key of ['hero','metric','team','board','detail','divider','accent-bg','accent']) {
          $('collab-root').style.removeProperty('--collab-' + key);
          if (styles[key]) $('collab-root').style.setProperty('--collab-' + key, styles[key]);
        }
        showToast('已应用协作页样式（本次窗口）');
      } catch (_) { showToast('未应用：请选择本版协作页的 .penpot 导出文件'); }
    });
  }

  async function capture(target) {
    if (pending) await pending;
    selected = null; page = 0; $('page-collab').scrollTop = 0; $('collab-search').value = ''; setFilter('all');
    await refresh(target === 'collab-offline' ? 'offline' : target === 'collab-empty' ? 'empty' : target === 'collab-partial' ? 'partial' : 'normal');
    if (target.startsWith('collab-detail')) {
      const t = list().find((row) => row.status === 'blocked');
      if (t) openDetail(t.id,false);
      if (target === 'collab-detail-narrow') {
        $('page-collab').scrollTop = Math.max(0, $('collab-detail').offsetTop - 12);
      }
    }
    if (target === 'collab-filtered') setFilter('attention');
  }

  window.BenchCollaboration = {bind,activate,capture,refresh,setLogos};
})();
