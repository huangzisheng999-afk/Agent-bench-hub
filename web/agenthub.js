/* AgentHub Workspace Controller · Native Moss & Stone Four-Season UI */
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

  function fmtBytes(b) {
    if (b === null || b === undefined || !Number.isFinite(Number(b))) return '—';
    let v = Number(b);
    const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    let i = 0;
    while (Math.abs(v) >= 1024 && i < units.length - 1) {
      v /= 1024;
      i += 1;
    }
    return `${v.toFixed(i === 0 ? 0 : 2)} ${units[i]}`;
  }

  function fmtNum(n) {
    return n === null || n === undefined || !Number.isFinite(Number(n))
      ? '—'
      : Number(n).toLocaleString('en-US');
  }

  function fmtTime(t) {
    if (!t) return '—';
    return String(t).replace('T', ' ').slice(0, 16);
  }

  function extInfo(name) {
    const s = String(name || '');
    const dot = s.lastIndexOf('.');
    const ext = dot > 0 ? s.slice(dot + 1).toLowerCase() : '';
    let kind = 'other';
    if (/^(pdf|md|txt|doc|docx|rtf|epub|odt)$/.test(ext)) kind = 'doc';
    else if (/^(py|pyi|ts|tsx|js|jsx|mjs|html|htm|css|scss|go|rs|java|kt|c|cpp|h|cs|ps1|bat|cmd|sh|ipynb|sql)$/.test(ext)) kind = 'code';
    else if (/^(csv|xls|xlsx|json|xml|tsv|parquet)$/.test(ext)) kind = 'data';
    else if (/^(png|jpg|jpeg|gif|webp|svg|ico|psd|penpot|fig|ppt|pptx|mp4|mov|mp3|wav)$/.test(ext)) kind = 'media';
    else if (/^(zip|rar|7z|tar|gz|xz|exe|msi|apk)$/.test(ext)) kind = 'archive';
    return { label: (ext || 'FILE').slice(0, 4).toUpperCase(), kind };
  }

  function dirOf(path, name) {
    const p = String(path || '');
    const n = String(name || '');
    if (n && p.endsWith(n)) return p.slice(0, -n.length);
    const idx = Math.max(p.lastIndexOf('\\'), p.lastIndexOf('/'));
    return idx > 0 ? p.slice(0, idx + 1) : '';
  }

  function statusBadge(file) {
    const raw = file.linkstate || file.state || file.role || '';
    if (raw === 'verified') return { text: '已核验', tone: 'ok' };
    if (raw === 'delivered') return { text: '已交付', tone: 'accent' };
    if (raw === 'draft') return { text: '草稿', tone: 'warn' };
    if (raw === '登记后变化' || raw === '版本变化' || raw === '索引未见' || raw === '未见') {
      return { text: raw, tone: 'warn' };
    }
    if (raw === '手动关联' || raw === '单元跟踪') return { text: raw, tone: 'accent' };
    if (raw === '交付') return { text: '交付', tone: 'accent' };
    if (raw === '历史') return { text: '历史快照', tone: 'muted' };
    return { text: raw || '工作区', tone: 'muted' };
  }

  function stageTone(stage) {
    if (stage === '新候选' || stage === '待处理') return 'warn';
    if (stage === '有登记交付' || stage === '已完成') return 'ok';
    if (stage === '有交付线索' || stage === '进行中') return 'accent';
    return 'muted';
  }

  function levelTone(level) {
    if (level === 'P0') return 'alert';
    if (level === 'P1') return 'warn';
    if (level === 'P2') return 'accent';
    return 'muted';
  }

  async function hubFetch(url, { method = 'GET', body = null } = {}) {
    const headers = { 'X-Bench-Hub': '1' };
    const opts = { method, headers };
    if (body !== null) {
      headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  const local = {
    hub: null,          // { ok, mode, error, data, clients, loading }
    storage: null,
    storageLoading: false,
    storageError: '',
    activePage: 'monitor',
    // Page-specific state
    files: {
      q: '', source: '当前', pid: '', agent: '', category: '', unit: '', sort: '最新',
      page: 0, limit: 60, total: 0, rows: [], loading: false, error: '', seq: 0,
    },
    results: { view: 'outputs', pid: '', q: '' },
    projects: { q: '', cat: 'all' },
    tasks: { filter: 'all', pid: '', q: '', selectedTid: '', selectedUnit: '' },
    storageTab: 'roles', // roles | agents | growth | cache | duplicates
    dupFilter: 'all',
    dupQuery: '',
    // Callbacks injected by app.js
    onNavigate: () => {},
    onToast: () => {},
    openDrawer: () => {},
    closeDrawer: () => {},
    openBenchDataDir: () => {},
  };

  function dataOf() {
    return (local.hub && local.hub.data) || null;
  }

  function projectName(pid) {
    const d = dataOf();
    if (!d || !d.projects) return pid || '待归属';
    return (d.projects[pid] && d.projects[pid].name) || (pid === 'NEW' ? '待归属' : pid || '—');
  }

  function unitById(uid) {
    const d = dataOf();
    if (!d || !d.units) return null;
    return d.units.find((u) => u.id === uid) || null;
  }

  async function copyPath(path) {
    const text = String(path || '');
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      local.onToast('路径已复制');
      return;
    } catch (_) {}
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
      local.onToast('路径已复制');
    } catch (_) {
      local.onToast('复制失败，请在详情面板手动复制');
    }
  }

  async function openFolder(file) {
    if (!file || file.role === '历史' || file.linkstate === '索引未见') {
      local.onToast('历史与未见记录只可复制路径');
      return;
    }
    try {
      const res = await hubFetch('/api/hub/folder', {
        method: 'POST',
        body: { path: file.path, size: file.size, mtime: file.mtime },
      });
      local.onToast(res.message || '已请求打开所在目录');
    } catch (err) {
      local.onToast(`打开失败 · ${err.message}`);
    }
  }

  async function refreshCatalog(force = true) {
    try {
      const res = await hubFetch('/api/hub/refresh', { method: 'POST', body: {} });
      setHubPayload(res);
      local.storage = null;
      local.onToast(res.ok ? 'AgentHub 索引已刷新' : `连接异常 · ${res.error}`);
      renderCurrent();
    } catch (err) {
      local.onToast(`刷新失败 · ${err.message}`);
    }
  }

  function setHubPayload(payload) {
    if (!payload) return;
    local.hub = payload;
    updateFooterBadge();
  }

  function updateFooterBadge() {
    const badge = $('sidebar-hub-status');
    if (!badge || !local.hub) return;
    const dot = badge.querySelector('.status-dot');
    const txt = badge.querySelector('.hub-conn-label');
    if (local.hub.mode === 'demo') {
      if (dot) dot.className = 'status-dot success';
      if (txt) txt.textContent = 'AgentHub 演示';
    } else if (local.hub.mode === 'installed') {
      if (dot) dot.className = 'status-dot warning';
      if (txt) txt.textContent = 'AgentHub 离线';
    } else if (local.hub.ok) {
      if (dot) dot.className = 'status-dot success';
      const ts = local.hub.data?.time ? local.hub.data.time.slice(11, 16) : '';
      if (txt) txt.textContent = ts ? `索引 ${ts}` : 'AgentHub 已连接';
    } else if (local.hub.loading) {
      if (dot) dot.className = 'status-dot muted';
      if (txt) txt.textContent = '连接 AgentHub…';
    } else {
      if (dot) dot.className = 'status-dot warning';
      if (txt) txt.textContent = '索引未连接';
    }
  }

  // -------------------- SHARED FILE TABLE BUILDER --------------------
  function fileTableColgroupHtml() {
    return `<colgroup><col /><col class="col-proj" /><col class="col-state" /><col class="col-size" /><col class="col-time" /><col class="col-ops" /></colgroup>`;
  }

  function buildFileRowsHtml(items, rowKeyPrefix = 'f') {
    if (!items || !items.length) {
      return `<tr><td colspan="6"><div class="empty-state">当前条件下暂无匹配文件</div></td></tr>`;
    }
    return items.map((f, idx) => {
      const ext = extInfo(f.name);
      const st = statusBadge(f);
      const canAct = f.role !== '历史' && f.linkstate !== '索引未见';
      return `
        <tr data-clickable="true" data-hub-file-idx="${idx}" data-row-scope="${rowKeyPrefix}" tabindex="0">
          <td>
            <div class="hub-file-cell">
              <span class="hub-ext-tag" data-kind="${ext.kind}">${esc(ext.label)}</span>
              <div class="hub-file-meta">
                <span class="hub-file-name" title="${esc(f.name)}">${esc(f.name)}</span>
                <span class="hub-file-path" title="${esc(f.path)}">${esc(dirOf(f.path, f.name))}</span>
              </div>
            </div>
          </td>
          <td>
            <div class="fp-model-pair">
              <span class="fp-model-main">${esc(projectName(f.pid))}</span>
              <span class="fp-model-sub">${esc(f.agent || f.pid || '—')}</span>
            </div>
          </td>
          <td><span class="fp-badge" data-tone="${st.tone}">${esc(st.text)}</span></td>
          <td class="right num">${esc(fmtBytes(f.size))}</td>
          <td class="right num col-time">${esc(fmtTime(f.modified))}</td>
          <td class="right col-ops">
            <div class="hub-row-ops">
              <button type="button" class="fp-mini-btn" data-hub-op="copy" data-hub-file-idx="${idx}">复制</button>
              ${canAct ? `<button type="button" class="fp-mini-btn" data-hub-op="folder" data-hub-file-idx="${idx}">目录</button>` : ''}
            </div>
          </td>
        </tr>`;
    }).join('');
  }

  function bindFileTableEvents(tbodyEl, items) {
    if (!tbodyEl) return;
    tbodyEl.onclick = (ev) => {
      const btn = ev.target.closest('button[data-hub-op]');
      if (btn) {
        ev.stopPropagation();
        const f = items[Number(btn.dataset.hubFileIdx)];
        if (!f) return;
        if (btn.dataset.hubOp === 'copy') copyPath(f.path);
        else if (btn.dataset.hubOp === 'folder') openFolder(f);
        return;
      }
      const tr = ev.target.closest('tr[data-hub-file-idx]');
      if (!tr) return;
      const f = items[Number(tr.dataset.hubFileIdx)];
      if (f) openFileDrawer(f);
    };
    tbodyEl.onkeydown = (ev) => {
      if (ev.key !== 'Enter' && ev.key !== ' ') return;
      const tr = ev.target.closest('tr[data-hub-file-idx]');
      if (!tr) return;
      ev.preventDefault();
      const f = items[Number(tr.dataset.hubFileIdx)];
      if (f) openFileDrawer(f);
    };
  }

  // -------------------- DRAWERS (FILE / PROJECT / DUPLICATE GROUP) --------------------
  function openFileDrawer(file) {
    const d = dataOf();
    const canAct = file.role !== '历史' && file.linkstate !== '索引未见';
    const st = statusBadge(file);
    const linkedTasks = (d?.tasks || []).filter((t) =>
      (d.manual || []).concat(d.automatic || []).some((l) => l.task === t.id && l.path === file.path)
    );
    const hasUnit = Boolean(file.unit && unitById(file.unit));
    const canUnbind = Boolean(file.task && file.linkstate !== '单元跟踪');

    const bodyHtml = `
      <div class="drawer-section">
        <div class="hub-head-left" style="margin-bottom:8px">
          <span class="fp-badge" data-tone="${st.tone}">${esc(st.text)}</span>
          <span class="fp-badge" data-tone="muted">${esc(file.category || file.role || '文件')}</span>
        </div>
        <div class="hub-drawer-path">${esc(file.path)}</div>
        <div class="hub-drawer-actions" style="margin-top:10px">
          <button type="button" class="soft-btn primary" id="hub-drw-copy">复制路径</button>
          ${canAct ? `<button type="button" class="soft-btn" id="hub-drw-folder">打开所在目录</button>` : ''}
          ${canAct ? `<button type="button" class="soft-btn" id="hub-drw-bind">关联到任务</button>` : ''}
          ${hasUnit ? `<button type="button" class="soft-btn" id="hub-drw-unit">查看工作单元</button>` : ''}
          ${canUnbind ? `<button type="button" class="soft-btn" id="hub-drw-unbind">解除关联</button>` : ''}
        </div>
      </div>

      <div class="drawer-section">
        <div class="card-title" style="margin-bottom:8px">元数据信息</div>
        <div class="hub-drawer-kv">
          <div class="hub-drawer-cell"><span>归属项目</span><strong>${esc(projectName(file.pid))} · ${esc(file.pid || '—')}</strong></div>
          <div class="hub-drawer-cell"><span>索引来源</span><strong>${esc(file.agent || '—')}</strong></div>
          <div class="hub-drawer-cell"><span>逻辑大小</span><strong class="num">${esc(fmtBytes(file.size))}</strong></div>
          <div class="hub-drawer-cell"><span>修改时间</span><strong class="num">${esc(fmtTime(file.modified))}</strong></div>
        </div>
        <div class="hub-sub-note" style="margin-top:10px">
          关联任务：${linkedTasks.length ? linkedTasks.map((t) => `<span class="fp-badge" data-tone="accent">${esc(t.name)}</span>`).join(' ') : '无关联任务'}
        </div>
      </div>

      <div class="drawer-section">
        <div class="hub-card-head" style="margin-bottom:8px">
          <span class="card-title">保护等级核查</span>
          <span id="hub-drw-level" class="fp-badge" data-tone="muted">核查中…</span>
        </div>
        <div id="hub-drw-evidence" class="drawer-list">
          <span class="hub-sub-note">正在查询 AgentHub 保护清单…</span>
        </div>
      </div>
    `;

    local.openDrawer(file.name, `${projectName(file.pid)} · 只读元数据详情`, bodyHtml, () => {
      const bCopy = $('hub-drw-copy');
      if (bCopy) bCopy.onclick = () => copyPath(file.path);
      const bFolder = $('hub-drw-folder');
      if (bFolder) bFolder.onclick = () => openFolder(file);
      const bBind = $('hub-drw-bind');
      if (bBind) bBind.onclick = () => { local.closeDrawer(); openBindModal(file); };
      const bUnit = $('hub-drw-unit');
      if (bUnit) bUnit.onclick = () => {
        local.closeDrawer();
        goTo('hub-tasks', { unit: file.unit });
      };
      const bUnbind = $('hub-drw-unbind');
      if (bUnbind) bUnbind.onclick = async () => {
        try {
          const res = await hubFetch('/api/hub/tasks/unbind', {
            method: 'POST', body: { id: file.task, path: file.path },
          });
          setHubPayload(res.hub);
          local.closeDrawer();
          local.onToast('已解除任务关联');
          renderCurrent();
        } catch (err) {
          local.onToast(`解除失败 · ${err.message}`);
        }
      };
    });

    // Async protection check
    hubFetch('/api/hub/check', { method: 'POST', body: { path: file.path } })
      .then((res) => {
        const lvl = $('hub-drw-level');
        const box = $('hub-drw-evidence');
        if (!lvl || !box) return;
        lvl.textContent = `${res.level} · 匹配 ${res.matches} 条`;
        lvl.dataset.tone = levelTone(res.level);
        const ev = (res.evidence || []).slice(0, 6);
        box.innerHTML = `
          <div class="hub-sub-note">${esc(res.policy || '保护清单仅作核对，不构成删除许可。')}</div>
          ${ev.length ? ev.map((item) => `
            <div class="hub-evidence-item">
              <div class="hub-head-left">
                <span class="fp-badge" data-tone="${levelTone(item.level)}">${esc(item.level)}</span>
                <strong>${esc(item.relation)}</strong>
                <span class="hub-sub-note">${esc(item.reason || '')}</span>
              </div>
              <div class="hub-evidence-path">${esc(item.path)}</div>
            </div>`).join('') : '<div class="hub-sub-note">未命中特定保护条目；未收录不代表可清理。</div>'}
        `;
      })
      .catch((err) => {
        const lvl = $('hub-drw-level');
        const box = $('hub-drw-evidence');
        if (lvl) lvl.textContent = '待核';
        if (box) box.innerHTML = `<div class="hub-sub-note">${esc(err.message)}</div>`;
      });
  }

  function openProjectDrawer(proj) {
    const stats = proj.stats || [0, 0, 0];
    const bodyHtml = `
      <div class="drawer-section">
        <div class="hub-head-left" style="margin-bottom:10px">
          <span class="fp-badge" data-tone="accent">${esc(proj.id)}</span>
          <span class="fp-badge" data-tone="muted">${esc(proj.category)}</span>
          <span class="fp-badge" data-tone="muted">${esc(proj.stage)}</span>
          ${proj.p0 > 0 ? `<span class="fp-badge" data-tone="alert">P0 引用 ${proj.p0}</span>` : ''}
        </div>
        <div class="hub-drawer-path">${esc(proj.path || '仅本机索引归组，无独立工程根目录')}</div>
        <div class="hub-drawer-actions" style="margin-top:12px">
          <button type="button" class="soft-btn primary" id="hub-prj-files">查文件</button>
          <button type="button" class="soft-btn" id="hub-prj-results">看交付</button>
          <button type="button" class="soft-btn" id="hub-prj-tasks">工作单元</button>
          <button type="button" class="soft-btn" id="hub-prj-newtask">新建任务</button>
        </div>
      </div>
      <div class="drawer-section">
        <div class="card-title" style="margin-bottom:8px">当前索引统计</div>
        <div class="hub-drawer-kv">
          <div class="hub-drawer-cell"><span>索引文件</span><strong class="num">${esc(fmtNum(stats[0]))}</strong></div>
          <div class="hub-drawer-cell"><span>交付文件</span><strong class="num">${esc(fmtNum(stats[2]))}</strong></div>
          <div class="hub-drawer-cell"><span>逻辑大小</span><strong class="num">${esc(fmtBytes(stats[1]))}</strong></div>
          <div class="hub-drawer-cell"><span>P0 保护引用</span><strong class="num">${esc(fmtNum(proj.p0))}</strong></div>
        </div>
      </div>
    `;
    local.openDrawer(proj.name, `${proj.id} · 项目注册表详情`, bodyHtml, () => {
      $('hub-prj-files').onclick = () => { local.closeDrawer(); goTo('hub-files', { pid: proj.id }); };
      $('hub-prj-results').onclick = () => { local.closeDrawer(); goTo('hub-results', { pid: proj.id }); };
      $('hub-prj-tasks').onclick = () => { local.closeDrawer(); goTo('hub-tasks', { pid: proj.id }); };
      $('hub-prj-newtask').onclick = () => { local.closeDrawer(); openCreateTaskModal({ pid: proj.id }); };
    });
  }

  function openDupGroupDrawer(group) {
    const bodyHtml = `
      <div class="drawer-section">
        <div class="hub-head-left" style="margin-bottom:8px">
          <span class="fp-badge" data-tone="${levelTone(group.level)}">${esc(group.level)}</span>
          <span class="fp-badge" data-tone="${group.result.startsWith('存在') ? 'warn' : 'ok'}">${esc(group.result)}</span>
          <span class="fp-badge" data-tone="muted">${esc(fmtBytes(group.b))} · ${group.n} 条路径</span>
        </div>
        <div style="font-weight:700;color:var(--ink);margin-bottom:6px">${esc(group.advice)}</div>
        <div class="hub-drawer-path">历史 SHA-256 · ${esc(group.sha)}</div>
      </div>
      <div class="drawer-section">
        <div class="card-title" style="margin-bottom:8px">组内路径核查（仅比对元数据，不执行清理）</div>
        <div class="drawer-list">
          ${(group.items || []).map((item) => `
            <div class="hub-evidence-item">
              <div class="hub-head-left">
                <span class="fp-badge" data-tone="${levelTone(item.level)}">${esc(item.level)}</span>
                <span class="fp-badge" data-tone="${item.status === '元数据相符' ? 'ok' : 'warn'}">${esc(item.status)}</span>
                <strong>${esc(item.pid)} · ${esc(item.role)}</strong>
                <span class="hub-sub-note">硬链接数 ${esc(item.links || '未知')}</span>
              </div>
              <div class="hub-evidence-path">${esc(item.path)}</div>
            </div>
          `).join('')}
        </div>
      </div>
    `;
    local.openDrawer(group.name, `重复组 #${group.id} · 跨登记项核查`, bodyHtml);
  }

  // -------------------- INLINE MOSS & STONE MODALS --------------------
  function closeModal() {
    const overlay = $('hub-modal-overlay');
    if (overlay) {
      overlay.classList.add('hidden');
      overlay.innerHTML = '';
    }
  }

  function projectOptionsHtml(selectedPid = 'NEW') {
    const d = dataOf();
    const list = Object.values((d && d.projects) || {});
    return list.map((p) =>
      `<option value="${esc(p.id)}" ${p.id === selectedPid ? 'selected' : ''}>${esc(p.id)} · ${esc(p.name)}</option>`
    ).join('');
  }

  function openCreateTaskModal({ pid = 'NEW', bindFile = null, scope = '' } = {}) {
    const overlay = $('hub-modal-overlay');
    if (!overlay) return;
    const unit = scope ? unitById(scope) : null;
    const defaultName = unit ? unit.name.slice(0, 60) : '';
    overlay.innerHTML = `
      <div class="hub-modal" role="dialog" aria-modal="true" aria-label="新建本机任务">
        <div class="hub-modal-head">
          <h3>${bindFile ? '新建任务并关联文件' : scope ? '将工作单元设为跟踪任务' : '新建本机任务'}</h3>
          <button type="button" class="soft-btn" id="hub-modal-close">关闭 ×</button>
        </div>
        <div class="fp-field">
          <label for="hub-new-task-name">任务名称（1–60 字，勿填写密钥或敏感内容）</label>
          <input id="hub-new-task-name" class="fp-input" type="text" maxlength="60" placeholder="例如：Moss & Stone 界面联调验收" value="${esc(defaultName)}" autocomplete="off">
        </div>
        <div class="fp-field">
          <label for="hub-new-task-pid">所属项目</label>
          <select id="hub-new-task-pid" class="fp-select">${projectOptionsHtml(pid)}</select>
        </div>
        ${bindFile ? `<div class="fp-security-note">将同时关联：<strong>${esc(bindFile.name)}</strong></div>` : ''}
        <div class="fp-security-note">
          ${scope
            ? '关联此工作单元现在及未来的交付路径，可随时在任务详情中停止跟踪。'
            : '仅在 AgentHub 本地账本建立任务及文件关联元数据，不向任何 Agent 派单，不修改原文件。'}
        </div>
        <div class="hub-modal-foot">
          <button type="button" class="soft-btn" id="hub-modal-cancel">取消</button>
          <button type="button" class="soft-btn primary" id="hub-modal-submit">${bindFile ? '创建并关联' : '创建任务'}</button>
        </div>
      </div>
    `;
    overlay.classList.remove('hidden');
    const inp = $('hub-new-task-name');
    if (inp) setTimeout(() => inp.focus(), 20);
    $('hub-modal-close').onclick = closeModal;
    $('hub-modal-cancel').onclick = closeModal;
    overlay.onclick = (e) => { if (e.target === overlay) closeModal(); };
    const submit = async () => {
      const name = (inp.value || '').trim();
      if (!name) {
        local.onToast('请输入任务名称');
        return;
      }
      const btn = $('hub-modal-submit');
      btn.disabled = true;
      try {
        const res = await hubFetch('/api/hub/tasks', {
          method: 'POST',
          body: {
            name,
            pid: $('hub-new-task-pid').value || 'NEW',
            scope,
            bindFile: bindFile ? { path: bindFile.path, size: bindFile.size, mtime: bindFile.mtime } : null,
          },
        });
        setHubPayload(res.hub);
        closeModal();
        local.onToast('本机任务已创建');
        goTo('hub-tasks', { tid: res.created.id });
      } catch (err) {
        local.onToast(`创建失败 · ${err.message}`);
        btn.disabled = false;
      }
    };
    $('hub-modal-submit').onclick = submit;
    inp.onkeydown = (e) => { if (e.key === 'Enter') submit(); };
  }

  function openBindModal(file) {
    const d = dataOf();
    const tasks = (d && d.tasks) || [];
    if (!tasks.length) {
      openCreateTaskModal({ pid: file.pid || 'NEW', bindFile: file });
      return;
    }
    const overlay = $('hub-modal-overlay');
    if (!overlay) return;
    overlay.innerHTML = `
      <div class="hub-modal" role="dialog" aria-modal="true" aria-label="关联文件到任务">
        <div class="hub-modal-head">
          <h3>关联到本机任务</h3>
          <button type="button" class="soft-btn" id="hub-modal-close">关闭 ×</button>
        </div>
        <div class="hub-drawer-path">${esc(file.name)}<br><span style="color:var(--muted);font-size:13px">${esc(file.path)}</span></div>
        <div class="fp-field">
          <label for="hub-bind-select">选择目标任务</label>
          <select id="hub-bind-select" class="fp-select">
            ${tasks.map((t) => `<option value="${esc(t.id)}">${esc(t.name)} · ${esc(t.status)}</option>`).join('')}
          </select>
        </div>
        <div class="hub-modal-foot">
          <button type="button" class="soft-btn" id="hub-bind-new">另建任务</button>
          <button type="button" class="soft-btn primary" id="hub-bind-save">确认关联</button>
        </div>
      </div>
    `;
    overlay.classList.remove('hidden');
    $('hub-modal-close').onclick = closeModal;
    overlay.onclick = (e) => { if (e.target === overlay) closeModal(); };
    $('hub-bind-new').onclick = () => openCreateTaskModal({ pid: file.pid || 'NEW', bindFile: file });
    $('hub-bind-save').onclick = async () => {
      const tid = $('hub-bind-select').value;
      const btn = $('hub-bind-save');
      btn.disabled = true;
      try {
        const res = await hubFetch('/api/hub/tasks/bind', {
          method: 'POST',
          body: { id: tid, path: file.path, size: file.size, mtime: file.mtime },
        });
        setHubPayload(res.hub);
        closeModal();
        local.onToast('已关联到本机任务');
        goTo('hub-tasks', { tid });
      } catch (err) {
        local.onToast(`关联失败 · ${err.message}`);
        btn.disabled = false;
      }
    };
  }

  // -------------------- PAGE NAVIGATION HELPER --------------------
  function goTo(page, params = {}) {
    if (page === 'hub-files') {
      local.files = {
        ...local.files,
        q: params.q ?? '',
        source: params.source ?? '当前',
        pid: params.pid ?? '',
        agent: params.agent ?? '',
        category: params.category ?? '',
        unit: params.unit ?? '',
        sort: params.sort ?? '最新',
        page: 0,
      };
    } else if (page === 'hub-results') {
      local.results = {
        view: params.view ?? 'outputs',
        pid: params.pid ?? '',
        q: params.q ?? '',
      };
    } else if (page === 'hub-tasks') {
      local.tasks = {
        ...local.tasks,
        pid: params.pid ?? '',
        selectedTid: params.tid ?? '',
        selectedUnit: params.unit ?? '',
      };
    } else if (page === 'hub-storage' && params.tab) {
      local.storageTab = params.tab;
    }
    local.onNavigate(page);
    renderPage(page);
  }

  function disconnectedBannerHtml() {
    if (!local.hub || local.hub.ok || local.hub.loading) return '';
    if (local.hub.mode === 'installed') return `
      <div class="hub-alert-bar" role="status">
        <span>安装版离线启动：未加载演示数据，也未读取本机 AgentHub 索引。如需本机只读索引，请显式使用 --live。</span>
      </div>`;
    return `
      <div class="hub-alert-bar" role="status">
        <span>无法读取最新 AgentHub 索引：${esc(local.hub.error || '请检查本机依赖与索引')}</span>
        <button type="button" class="soft-btn primary" data-hub-retry="1">重试连接</button>
      </div>
    `;
  }

  function bindRetryButton(root) {
    const btn = root && root.querySelector('[data-hub-retry="1"]');
    if (btn) btn.onclick = () => refreshCatalog(true);
  }

  // -------------------- PAGE 1: WORKSPACE HOME --------------------
  function renderHome() {
    const root = $('hub-home-root');
    if (!root) return;
    const d = dataOf();
    const clients = (local.hub && local.hub.clients) || [];
    const runningCount = clients.filter((c) => c.running).length;
    if (!d) {
      root.innerHTML = `${disconnectedBannerHtml()}<div class="hub-card"><div class="empty-state">${local.hub?.loading ? '正在连接本机 AgentHub 2.3 索引…' : '暂无索引快照，客户端观测页仍正常可用。'}</div></div>`;
      bindRetryButton(root);
      return;
    }
    const t = d.totals || {};
    const recentOutputs = (d.outputs || []).slice(0, 30);
    root.innerHTML = `
      ${disconnectedBannerHtml()}
      <div class="hub-kpi-grid" aria-label="工作总览核心指标">
        <button type="button" class="hub-kpi-card" data-accent="true" data-hub-jump="hub-clients">
          <div class="hub-kpi-top"><span class="hub-kpi-label">运行中的客户端</span><span class="hub-kpi-arrow">↗</span></div>
          <strong class="hub-kpi-val num" data-tone="ok">${esc(fmtNum(runningCount))}</strong>
          <span class="hub-kpi-sub">本机进程与实时观测 · 共 ${clients.length} 适配</span>
        </button>
        <button type="button" class="hub-kpi-card" data-hub-jump="hub-files">
          <div class="hub-kpi-top"><span class="hub-kpi-label">索引文件</span><span class="hub-kpi-arrow">↗</span></div>
          <strong class="hub-kpi-val num">${esc(fmtNum(t.n))}</strong>
          <span class="hub-kpi-sub">${esc(fmtBytes(t.b))} · 逻辑大小</span>
        </button>
        <button type="button" class="hub-kpi-card" data-hub-jump="hub-results">
          <div class="hub-kpi-top"><span class="hub-kpi-label">交付成果</span><span class="hub-kpi-arrow">↗</span></div>
          <strong class="hub-kpi-val num" data-tone="accent">${esc(fmtNum(t.outputs))}</strong>
          <span class="hub-kpi-sub">${esc(fmtNum(t.receipts))} 项匹配回执 · ${(d.pending || []).length} 项待核对</span>
        </button>
        <button type="button" class="hub-kpi-card" data-hub-jump="hub-tasks">
          <div class="hub-kpi-top"><span class="hub-kpi-label">工作单元</span><span class="hub-kpi-arrow">↗</span></div>
          <strong class="hub-kpi-val num">${esc(fmtNum((d.units || []).length))}</strong>
          <span class="hub-kpi-sub">${esc(fmtNum((d.tasks || []).length))} 个本机任务 · ${(d.units || []).filter((u) => u.stage === '新候选').length} 个新候选</span>
        </button>
      </div>

      <section class="hub-card" aria-label="最近交付文件">
        <div class="hub-card-head">
          <div class="hub-head-left">
            <h2 class="card-title">最近交付</h2>
            <span class="hub-sub-note">按文件修改时间排序 · 点击行打开右侧详情与保护等级核查</span>
          </div>
          <div class="hub-head-actions">
            <button type="button" class="soft-btn" id="hub-home-newtask">＋ 新建任务</button>
            <button type="button" class="soft-btn primary" id="hub-home-allresults">全部成果 →</button>
          </div>
        </div>
        <div class="hub-table-wrap">
          <table class="hub-table hub-file-table">
            ${fileTableColgroupHtml()}
            <thead>
              <tr>
                <th>文件名 / 所在位置</th>
                <th>项目 / 来源</th>
                <th>状态</th>
                <th class="right">大小</th>
                <th class="right col-time">修改时间</th>
                <th class="right col-ops">快捷操作</th>
              </tr>
            </thead>
            <tbody id="hub-home-tbody">${buildFileRowsHtml(recentOutputs, 'home')}</tbody>
          </table>
        </div>
        <div class="hub-foot-bar">
          <span>${local.hub.mode === 'demo' ? '隔离样例数据 · 不读写生产库' : (local.hub.mode === 'installed' ? '安装版离线 · 未加载演示数据' : `本机只读索引 · 最近更新 ${fmtTime(d.time)}`)}</span>
          <span>不读正文 · 不执行文件 · Ctrl+F 查找文件</span>
        </div>
      </section>
    `;
    bindRetryButton(root);
    root.querySelectorAll('[data-hub-jump]').forEach((el) => {
      el.onclick = () => goTo(el.dataset.hubJump);
    });
    const newBtn = $('hub-home-newtask');
    if (newBtn) newBtn.onclick = () => openCreateTaskModal();
    const allBtn = $('hub-home-allresults');
    if (allBtn) allBtn.onclick = () => goTo('hub-results');
    bindFileTableEvents($('hub-home-tbody'), recentOutputs);
  }

  // -------------------- PAGE 2: CLIENTS --------------------
  function renderClients() {
    const root = $('hub-clients-root');
    if (!root) return;
    const clients = (local.hub && local.hub.clients) || [];
    const running = clients.filter((c) => c.running).length;
    const indexed = clients.filter((c) => c.hubAgent).length;
    const totalFiles = clients.reduce((s, c) => s + (c.files || 0), 0);
    const totalOutputs = clients.reduce((s, c) => s + (c.outputs || 0), 0);

    root.innerHTML = `
      ${disconnectedBannerHtml()}
      <div class="hub-kpi-grid">
        <div class="hub-kpi-card">
          <span class="hub-kpi-label">已接入客户端</span>
          <strong class="hub-kpi-val num">${esc(fmtNum(clients.length))}</strong>
          <span class="hub-kpi-sub">本机 AI Agent 适配器</span>
        </div>
        <div class="hub-kpi-card">
          <span class="hub-kpi-label">当前运行中</span>
          <strong class="hub-kpi-val num" data-tone="ok">${esc(fmtNum(running))}</strong>
          <span class="hub-kpi-sub">来自 Agent Bench 实时进程观测</span>
        </div>
        <div class="hub-kpi-card">
          <span class="hub-kpi-label">已匹配索引来源</span>
          <strong class="hub-kpi-val num" data-tone="accent">${esc(fmtNum(indexed))}</strong>
          <span class="hub-kpi-sub">累计 ${esc(fmtNum(totalFiles))} 个已索引文件</span>
        </div>
        <div class="hub-kpi-card">
          <span class="hub-kpi-label">已统计交付成果</span>
          <strong class="hub-kpi-val num">${esc(fmtNum(totalOutputs))}</strong>
          <span class="hub-kpi-sub">点击客户端行直达该来源文件列表</span>
        </div>
      </div>

      <section class="hub-card">
        <div class="hub-card-head">
          <div class="hub-head-left">
            <h2 class="card-title">本机客户端与资产来源</h2>
            <span class="hub-sub-note">融合 Bench 实时运行态与 AgentHub 索引统计 · 点击行查看该来源文件</span>
          </div>
        </div>
        <div class="hub-table-wrap">
          <table class="hub-table">
            <thead>
              <tr>
                <th>客户端</th>
                <th>运行状态</th>
                <th class="right">活跃会话 / 进程</th>
                <th class="right">索引文件</th>
                <th class="right">交付成果</th>
                <th class="right">逻辑大小</th>
              </tr>
            </thead>
            <tbody id="hub-clients-tbody">
              ${clients.map((c, idx) => `
                <tr data-clickable="${c.hubAgent ? 'true' : 'false'}" data-client-idx="${idx}" tabindex="${c.hubAgent ? '0' : '-1'}">
                  <td>
                    <div class="hub-client-cell">
                      ${window.BenchIcons.html(c.key,'auto','hub-client-logo')}
                      <div class="fp-model-pair">
                        <span class="fp-model-main">${esc(c.label)}</span>
                        <span class="fp-model-sub">${esc(c.hubAgent ? `来源：${c.hubAgent}` : '未匹配独立索引目录')}</span>
                      </div>
                    </div>
                  </td>
                  <td>
                    <span class="fp-badge" data-tone="${c.running ? 'ok' : 'muted'}">${c.running ? '运行中' : '未检测到'}</span>
                  </td>
                  <td class="right num">${c.running ? `${c.runningSessions || c.pidCount}` : '0'}</td>
                  <td class="right num">${esc(c.files !== null ? fmtNum(c.files) : '—')}</td>
                  <td class="right num">${esc(c.outputs !== null ? fmtNum(c.outputs) : '—')}</td>
                  <td class="right num">${esc(fmtBytes(c.bytes))}</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      </section>
    `;
    bindRetryButton(root);
    const tbody = $('hub-clients-tbody');
    if (tbody) {
      tbody.onclick = (ev) => {
        const tr = ev.target.closest('tr[data-client-idx]');
        if (!tr) return;
        const c = clients[Number(tr.dataset.clientIdx)];
        if (c && c.hubAgent) goTo('hub-files', { agent: c.hubAgent });
        else local.onToast('该客户端尚未匹配独立索引来源');
      };
    }
  }

  // -------------------- PAGE 3: TASKS & WORK UNITS --------------------
  function renderTasks() {
    const root = $('hub-tasks-root');
    if (!root) return;
    const d = dataOf();
    if (!d) {
      root.innerHTML = `${disconnectedBannerHtml()}<div class="hub-card"><div class="empty-state">正在等待 AgentHub 索引数据…</div></div>`;
      bindRetryButton(root);
      return;
    }

    // Detail drill-down view (Selected Task or Selected Work Unit)
    if (local.tasks.selectedTid || local.tasks.selectedUnit) {
      const tid = local.tasks.selectedTid;
      const uid = local.tasks.selectedUnit;
      const task = tid ? (d.tasks || []).find((x) => x.id === tid) : null;
      const unit = uid ? unitById(uid) : null;
      if (task || unit) {
        const items = task
          ? (d.manual || []).concat(d.automatic || []).filter((x) => x.task === task.id)
          : (d.outputs || []).filter((x) => x.unit === unit.id);
        root.innerHTML = `
          <div class="hub-detail-strip">
            <div class="hub-head-left">
              <button type="button" class="soft-btn" id="hub-task-back">← 返回列表</button>
              <strong style="font-size:15px">${esc(task ? task.name : unit.name)}</strong>
              <span class="fp-badge" data-tone="${stageTone(task ? task.status : unit.stage)}">${esc(task ? task.status : unit.stage)}</span>
              <span class="hub-sub-note">${esc(task ? `${projectName(task.pid)} · ${task.id}` : unit.unit)}</span>
            </div>
            <div class="hub-head-actions">
              ${task ? `
                <select id="hub-task-status-sel" class="fp-select" style="width:110px">
                  ${['待处理', '进行中', '已完成', '已归档'].map((st) => `<option value="${st}" ${st === task.status ? 'selected' : ''}>${st}</option>`).join('')}
                </select>
                <button type="button" class="soft-btn primary" id="hub-task-save-status">保存状态</button>
                ${task.scope ? `<button type="button" class="soft-btn" id="hub-task-toggle-track">${task.tracking ? '停止单元跟踪' : '恢复单元跟踪'}</button>` : ''}
                <button type="button" class="soft-btn" id="hub-task-find-files">查找并关联文件</button>
              ` : `
                <button type="button" class="soft-btn primary" id="hub-unit-all-files">查看单元全部文件</button>
                <button type="button" class="soft-btn" id="hub-unit-track-task">设为跟踪任务</button>
              `}
            </div>
          </div>

          <section class="hub-card">
            <div class="hub-card-head">
              <div class="hub-head-left">
                <h2 class="card-title">${task ? '已关联成果文件' : '同目录交付线索'}</h2>
                <span class="fp-badge" data-tone="muted">${items.length} 项</span>
              </div>
              <span class="hub-sub-note">${task ? '点击文件行可打开详情或解除手动关联' : '工作单元按登记目录自动聚合，不代表真实会话 ID'}</span>
            </div>
            <div class="hub-table-wrap">
              <table class="hub-table hub-file-table">
                ${fileTableColgroupHtml()}
                <thead>
                  <tr>
                    <th>文件名 / 所在位置</th>
                    <th>项目 / 来源</th>
                    <th>关联 / 状态</th>
                    <th class="right">大小</th>
                    <th class="right col-time">修改时间</th>
                    <th class="right col-ops">快捷操作</th>
                  </tr>
                </thead>
                <tbody id="hub-task-detail-tbody">${buildFileRowsHtml(items, 'taskdetail')}</tbody>
              </table>
            </div>
          </section>
        `;
        $('hub-task-back').onclick = () => {
          local.tasks.selectedTid = '';
          local.tasks.selectedUnit = '';
          renderTasks();
        };
        if (task) {
          $('hub-task-save-status').onclick = async () => {
            const st = $('hub-task-status-sel').value;
            try {
              const res = await hubFetch('/api/hub/tasks/status', {
                method: 'POST', body: { id: task.id, status: st },
              });
              setHubPayload(res.hub);
              local.onToast(`任务状态已更新为「${st}」`);
              renderTasks();
            } catch (err) {
              local.onToast(`保存失败 · ${err.message}`);
            }
          };
          const toggleBtn = $('hub-task-toggle-track');
          if (toggleBtn) {
            toggleBtn.onclick = async () => {
              try {
                const res = await hubFetch('/api/hub/tasks/tracking', {
                  method: 'POST', body: { id: task.id, tracking: !task.tracking },
                });
                setHubPayload(res.hub);
                local.onToast(task.tracking ? '已停止单元自动跟踪' : '已恢复单元自动跟踪');
                renderTasks();
              } catch (err) {
                local.onToast(`操作失败 · ${err.message}`);
              }
            };
          }
          $('hub-task-find-files').onclick = () => goTo('hub-files', { pid: task.pid === 'NEW' ? '' : task.pid });
        } else if (unit) {
          $('hub-unit-all-files').onclick = () => goTo('hub-files', { unit: unit.id });
          $('hub-unit-track-task').onclick = () => openCreateTaskModal({
            pid: (unit.projects || []).length === 1 ? unit.projects[0] : 'NEW',
            scope: unit.id,
          });
        }
        bindFileTableEvents($('hub-task-detail-tbody'), items);
        return;
      }
    }

    // List view
    const allTasks = [...(d.tasks || [])].reverse();
    const allUnits = d.units || [];
    const candidates = allUnits.filter((u) => u.stage === '新候选');
    const q = local.tasks.q.trim().casefold ? local.tasks.q.trim().toLowerCase() : local.tasks.q.trim().toLowerCase();
    const pid = local.tasks.pid;
    const flt = local.tasks.filter;

    const combined = [];
    if (flt === 'all' || flt === 'tasks') {
      for (const t of allTasks) {
        if (pid && t.pid !== pid) continue;
        if (q && !(t.name + t.id).toLowerCase().includes(q)) continue;
        const count = (d.manual || []).concat(d.automatic || []).filter((l) => l.task === t.id).length;
        combined.push({ kind: 'task', raw: t, name: t.name, sub: t.id, pid: t.pid, basis: t.scope ? '本机任务 · 跟踪' : '本机任务', status: t.status, outputs: count, time: fmtTime(t.at) });
      }
    }
    if (flt === 'all' || flt === 'units' || flt === 'candidates') {
      for (const u of allUnits) {
        if (flt === 'candidates' && u.stage !== '新候选') continue;
        if (pid && !(u.projects || []).includes(pid)) continue;
        if (q && !(u.name + u.unit + u.id).toLowerCase().includes(q)) continue;
        const pLabel = (u.projects || []).length === 1 ? projectName(u.projects[0]) : '多个归属';
        combined.push({ kind: 'unit', raw: u, name: u.name, sub: u.unit, pid: pLabel, basis: '目录聚合', status: u.stage, outputs: u.outputs, time: u.modified });
      }
    }

    root.innerHTML = `
      ${disconnectedBannerHtml()}
      <div class="hub-kpi-grid">
        <div class="hub-kpi-card">
          <span class="hub-kpi-label">本机任务</span>
          <strong class="hub-kpi-val num" data-tone="accent">${esc(fmtNum(allTasks.length))}</strong>
          <span class="hub-kpi-sub">手动追踪与成果关联</span>
        </div>
        <div class="hub-kpi-card">
          <span class="hub-kpi-label">工作单元</span>
          <strong class="hub-kpi-val num">${esc(fmtNum(allUnits.length))}</strong>
          <span class="hub-kpi-sub">按登记目录自动聚合</span>
        </div>
        <div class="hub-kpi-card">
          <span class="hub-kpi-label">新项目候选</span>
          <strong class="hub-kpi-val num" data-tone="${candidates.length ? 'warn' : 'ok'}">${esc(fmtNum(candidates.length))}</strong>
          <span class="hub-kpi-sub">含工程清单与启动线索 · 未自动转正</span>
        </div>
        <div class="hub-kpi-card">
          <span class="hub-kpi-label">已关联文件</span>
          <strong class="hub-kpi-val num">${esc(fmtNum((d.manual || []).length + (d.automatic || []).length))}</strong>
          <span class="hub-kpi-sub">手动 ${(d.manual || []).length} · 单元跟踪 ${(d.automatic || []).length}</span>
        </div>
      </div>

      <section class="hub-card">
        <div class="hub-card-head">
          <div class="hub-head-left">
            <h2 class="card-title">任务与工作单元</h2>
            <div class="fp-seg-bar" role="tablist" aria-label="任务筛选">
              ${[['all', '全部'], ['tasks', '本机任务'], ['units', '工作单元'], ['candidates', '新候选']].map(([k, lbl]) =>
                `<button type="button" class="fp-seg-btn" role="tab" data-task-flt="${k}" aria-selected="${flt === k}">${lbl}</button>`
              ).join('')}
            </div>
          </div>
          <div class="hub-head-actions">
            <button type="button" class="soft-btn primary" id="hub-tasks-create">＋ 新建任务</button>
          </div>
        </div>
        <div class="hub-toolbar">
          <label class="search-pill">
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
            <input id="hub-tasks-q" type="search" placeholder="搜索任务名、工作单元路径或 ID" value="${esc(local.tasks.q)}" autocomplete="off" />
          </label>
          <select id="hub-tasks-pid" class="fp-select">
            <option value="">全部项目</option>
            ${Object.values(d.projects || {}).map((p) => `<option value="${esc(p.id)}" ${p.id === pid ? 'selected' : ''}>${esc(p.name)} · ${esc(p.id)}</option>`).join('')}
          </select>
        </div>
        <div class="hub-table-wrap">
          <table class="hub-table">
            <thead>
              <tr>
                <th>名称 / 目录</th>
                <th>归属项目</th>
                <th>依据</th>
                <th>状态 / 阶段</th>
                <th class="right">成果</th>
                <th class="right">更新时间</th>
              </tr>
            </thead>
            <tbody id="hub-tasks-tbody">
              ${combined.length ? combined.map((row, idx) => `
                <tr data-clickable="true" data-task-row="${idx}" tabindex="0">
                  <td>
                    <div class="fp-model-pair" style="max-width:340px">
                      <span class="fp-model-main">${esc(row.name)}</span>
                      <span class="fp-model-sub" title="${esc(row.sub)}">${esc(row.sub)}</span>
                    </div>
                  </td>
                  <td>${esc(row.kind === 'task' ? projectName(row.pid) : row.pid)}</td>
                  <td><span class="fp-badge" data-tone="${row.kind === 'task' ? 'accent' : 'muted'}">${esc(row.basis)}</span></td>
                  <td><span class="fp-badge" data-tone="${stageTone(row.status)}">${esc(row.status)}</span></td>
                  <td class="right num">${esc(fmtNum(row.outputs))}</td>
                  <td class="right num">${esc(row.time)}</td>
                </tr>
              `).join('') : `<tr><td colspan="6"><div class="empty-state">当前筛选条件下暂无任务或工作单元</div></td></tr>`}
            </tbody>
          </table>
        </div>
      </section>
    `;
    bindRetryButton(root);
    $('hub-tasks-create').onclick = () => openCreateTaskModal({ pid: local.tasks.pid || 'NEW' });
    root.querySelectorAll('[data-task-flt]').forEach((b) => {
      b.onclick = () => { local.tasks.filter = b.dataset.taskFlt; renderTasks(); };
    });
    const qInput = $('hub-tasks-q');
    qInput.oninput = () => { local.tasks.q = qInput.value; renderTasks(); };
    const pSel = $('hub-tasks-pid');
    pSel.onchange = () => { local.tasks.pid = pSel.value; renderTasks(); };
    const tbody = $('hub-tasks-tbody');
    tbody.onclick = (ev) => {
      const tr = ev.target.closest('tr[data-task-row]');
      if (!tr) return;
      const item = combined[Number(tr.dataset.taskRow)];
      if (!item) return;
      if (item.kind === 'task') { local.tasks.selectedTid = item.raw.id; local.tasks.selectedUnit = ''; }
      else { local.tasks.selectedUnit = item.raw.id; local.tasks.selectedTid = ''; }
      renderTasks();
    };
  }

  // -------------------- PAGE 4: FILE CENTER --------------------
  async function loadFiles(page = 0) {
    const f = local.files;
    f.page = Math.max(0, page);
    const seq = ++f.seq;
    f.loading = true;
    f.error = '';
    renderFilesTableOnly();
    const qs = new URLSearchParams({
      q: f.q, source: f.source, pid: f.pid, agent: f.agent,
      category: f.category, unit: f.unit, sort: f.sort,
      page: String(f.page), limit: String(f.limit),
    });
    try {
      const res = await hubFetch(`/api/hub/files?${qs.toString()}`);
      if (seq !== f.seq) return;
      f.loading = false;
      f.rows = res.files || [];
      f.total = Number(res.total || 0);
      renderFilesTableOnly();
    } catch (err) {
      if (seq !== f.seq) return;
      f.loading = false;
      f.rows = [];
      f.total = 0;
      f.error = err.message;
      renderFilesTableOnly();
    }
  }

  function renderFilesTableOnly() {
    const tbody = $('hub-files-tbody');
    const info = $('hub-files-meta');
    const prev = $('hub-files-prev');
    const next = $('hub-files-next');
    const pageLbl = $('hub-files-page');
    if (!tbody) return;
    const f = local.files;
    if (f.loading) {
      tbody.innerHTML = `<tr><td colspan="6"><div class="empty-state">正在查询索引…</div></td></tr>`;
    } else if (f.error) {
      tbody.innerHTML = `<tr><td colspan="6"><div class="empty-state">${esc(f.error)}</div></td></tr>`;
    } else {
      tbody.innerHTML = buildFileRowsHtml(f.rows, 'files');
      bindFileTableEvents(tbody, f.rows);
    }
    const maxPage = Math.max(1, Math.ceil(f.total / f.limit));
    if (info) {
      info.textContent = f.source === '历史'
        ? `历史快照（176 万条旧库只读） · 匹配 ${fmtNum(f.total)} 项`
        : `当前增量索引 · 匹配 ${fmtNum(f.total)} 项`;
    }
    if (pageLbl) pageLbl.textContent = `第 ${f.page + 1} / ${maxPage} 页`;
    if (prev) prev.disabled = f.loading || f.page <= 0;
    if (next) next.disabled = f.loading || (f.page + 1) * f.limit >= f.total;
  }

  function renderFiles() {
    const root = $('hub-files-root');
    if (!root) return;
    const d = dataOf();
    const f = local.files;
    const unit = f.unit ? unitById(f.unit) : null;
    const projects = Object.values((d && d.projects) || {});
    const agents = Object.keys((d && d.agents) || {}).sort();
    const categories = ['文档', '图像与设计', '演示', '表格与数据', '代码与网页', '安装与压缩包', '音视频', '备份', '其他'];

    root.innerHTML = `
      ${disconnectedBannerHtml()}
      <section class="hub-card">
        <div class="hub-card-head">
          <div class="hub-head-left">
            <h2 class="card-title">文件检索中心</h2>
            <div class="fp-seg-bar" role="tablist" aria-label="检索范围">
              <button type="button" class="fp-seg-btn" role="tab" data-file-src="当前" aria-selected="${f.source === '当前'}">当前索引</button>
              <button type="button" class="fp-seg-btn" role="tab" data-file-src="历史" aria-selected="${f.source === '历史'}">历史快照</button>
            </div>
          </div>
          <span id="hub-files-meta" class="hub-sub-note num">准备就绪</span>
        </div>

        <div class="hub-toolbar">
          <label class="search-pill">
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
            <input id="hub-files-q" type="search" placeholder="${f.source === '历史' ? '输入关键词检索 176 万条历史快照（如 文件管理）' : '搜索文件名或路径（回车查询）'}" value="${esc(f.q)}" autocomplete="off" />
          </label>
          <select id="hub-files-pid" class="fp-select">
            <option value="">全部项目</option>
            ${projects.map((p) => `<option value="${esc(p.id)}" ${p.id === f.pid ? 'selected' : ''}>${esc(p.name)} · ${esc(p.id)}</option>`).join('')}
          </select>
          ${f.source === '当前' ? `
            <select id="hub-files-agent" class="fp-select">
              <option value="">全部来源</option>
              ${agents.map((a) => `<option value="${esc(a)}" ${a === f.agent ? 'selected' : ''}>${esc(a)}</option>`).join('')}
            </select>
            <select id="hub-files-cat" class="fp-select">
              <option value="">全部类型</option>
              ${categories.map((c) => `<option value="${esc(c)}" ${c === f.category ? 'selected' : ''}>${esc(c)}</option>`).join('')}
            </select>
            <select id="hub-files-sort" class="fp-select" style="min-width:96px">
              <option value="最新" ${f.sort === '最新' ? 'selected' : ''}>最新修改</option>
              <option value="大小" ${f.sort === '大小' ? 'selected' : ''}>大小降序</option>
            </select>
          ` : ''}
          <button type="button" class="soft-btn primary" id="hub-files-go">搜索</button>
          <button type="button" class="soft-btn" id="hub-files-reset">重置</button>
        </div>

        ${unit ? `
          <div class="hub-unit-banner">
            <span>限定工作单元：<strong>${esc(unit.name)}</strong>（${esc(unit.unit)}）</span>
            <div class="hub-head-actions">
              <button type="button" class="soft-btn" id="hub-files-backunit">返回单元</button>
              <button type="button" class="soft-btn" id="hub-files-clearunit">清除限定</button>
            </div>
          </div>
        ` : ''}

        <div class="hub-table-wrap">
          <table class="hub-table hub-file-table">
            ${fileTableColgroupHtml()}
            <thead>
              <tr>
                <th>文件名 / 所在位置</th>
                <th>项目 / 来源</th>
                <th>状态</th>
                <th class="right">大小</th>
                <th class="right col-time">修改时间</th>
                <th class="right col-ops">快捷操作</th>
              </tr>
            </thead>
            <tbody id="hub-files-tbody"></tbody>
          </table>
        </div>

        <div class="hub-foot-bar">
          <span class="hub-sub-note">点击任意行在右侧抽屉查看保护级别与任务关联</span>
          <div class="hub-pager">
            <span id="hub-files-page" class="num">第 1 / 1 页</span>
            <button type="button" class="soft-btn" id="hub-files-prev" disabled>上一页</button>
            <button type="button" class="soft-btn" id="hub-files-next" disabled>下一页</button>
          </div>
        </div>
      </section>
    `;

    bindRetryButton(root);
    root.querySelectorAll('[data-file-src]').forEach((btn) => {
      btn.onclick = () => {
        const nextSrc = btn.dataset.fileSrc;
        if (nextSrc === '历史' && f.unit) {
          local.onToast('限定工作单元时不能查历史快照，已自动清除单元限定');
          f.unit = '';
        }
        f.source = nextSrc;
        if (nextSrc === '历史') { f.agent = ''; f.category = ''; f.sort = '最新'; }
        renderFiles();
      };
    });
    const runSearch = (pg = 0) => {
      f.q = ($('hub-files-q')?.value || '').trim();
      f.pid = $('hub-files-pid')?.value || '';
      if (f.source === '当前') {
        f.agent = $('hub-files-agent')?.value || '';
        f.category = $('hub-files-cat')?.value || '';
        f.sort = $('hub-files-sort')?.value || '最新';
      }
      if (f.source === '历史' && !f.q) {
        f.rows = []; f.total = 0; f.error = '请输入关键词以检索历史快照（例如「文件管理」或「README」）';
        renderFilesTableOnly();
        return;
      }
      loadFiles(pg);
    };
    $('hub-files-go').onclick = () => runSearch(0);
    $('hub-files-reset').onclick = () => goTo('hub-files');
    $('hub-files-q').onkeydown = (e) => { if (e.key === 'Enter') runSearch(0); };
    ['hub-files-pid', 'hub-files-agent', 'hub-files-cat', 'hub-files-sort'].forEach((id) => {
      const el = $(id);
      if (el) el.onchange = () => runSearch(0);
    });
    $('hub-files-prev').onclick = () => loadFiles(f.page - 1);
    $('hub-files-next').onclick = () => loadFiles(f.page + 1);
    if (unit) {
      $('hub-files-backunit').onclick = () => goTo('hub-tasks', { unit: unit.id });
      $('hub-files-clearunit').onclick = () => { f.unit = ''; renderFiles(); };
    }
    if (f.source === '历史' && !f.q) {
      f.rows = []; f.total = 0; f.error = '请输入关键词以检索历史快照（例如「文件管理」或「README」）';
      renderFilesTableOnly();
    } else {
      loadFiles(f.page);
    }
  }

  // -------------------- PAGE 5: PROJECTS --------------------
  function renderProjects() {
    const root = $('hub-projects-root');
    if (!root) return;
    const d = dataOf();
    if (!d) {
      root.innerHTML = `${disconnectedBannerHtml()}<div class="hub-card"><div class="empty-state">正在等待项目注册表数据…</div></div>`;
      bindRetryButton(root);
      return;
    }
    const all = Object.values(d.projects || {});
    const q = local.projects.q.trim().toLowerCase();
    const cat = local.projects.cat;
    const filtered = all
      .filter((p) => {
        if (cat === 'formal' && !p.id.startsWith('PRJ-')) return false;
        if (cat === 'history' && !p.id.startsWith('HIS-')) return false;
        if (cat === 'p0' && !(p.p0 > 0)) return false;
        if (q && !(p.id + p.name + (p.path || '') + (p.category || '')).toLowerCase().includes(q)) return false;
        return true;
      })
      .sort((a, b) => ((b.stats?.[1] || 0) - (a.stats?.[1] || 0)) || a.id.localeCompare(b.id));

    root.innerHTML = `
      ${disconnectedBannerHtml()}
      <section class="hub-card">
        <div class="hub-card-head">
          <div class="hub-head-left">
            <h2 class="card-title">项目注册表</h2>
            <span class="fp-badge" data-tone="muted">${filtered.length} / ${all.length} 项</span>
          </div>
          <div class="fp-seg-bar" role="tablist" aria-label="项目分类">
            ${[['all', '全部'], ['formal', '正式项目'], ['history', '历史主题'], ['p0', '含 P0 保护']].map(([k, lbl]) =>
              `<button type="button" class="fp-seg-btn" role="tab" data-prj-cat="${k}" aria-selected="${cat === k}">${lbl}</button>`
            ).join('')}
          </div>
        </div>
        <div class="hub-toolbar">
          <label class="search-pill">
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
            <input id="hub-projects-q" type="search" placeholder="搜索项目名称、ID、类别或路径" value="${esc(local.projects.q)}" autocomplete="off" />
          </label>
        </div>
        <div class="hub-table-wrap">
          <table class="hub-table">
            <thead>
              <tr>
                <th>项目名称 / 参考路径</th>
                <th>登记编号</th>
                <th>类别 / 阶段</th>
                <th class="right">当前文件</th>
                <th class="right">交付</th>
                <th class="right">逻辑大小</th>
                <th class="right">P0 引用</th>
              </tr>
            </thead>
            <tbody id="hub-projects-tbody">
              ${filtered.length ? filtered.map((p, idx) => `
                <tr data-clickable="true" data-prj-idx="${idx}" tabindex="0">
                  <td>
                    <div class="fp-model-pair" style="max-width:340px">
                      <span class="fp-model-main">${esc(p.name)}</span>
                      <span class="fp-model-sub" title="${esc(p.path || '')}">${esc(p.path || '本机索引聚合')}</span>
                    </div>
                  </td>
                  <td><span class="fp-badge" data-tone="${p.id.startsWith('PRJ-') ? 'accent' : 'muted'}">${esc(p.id)}</span></td>
                  <td><span class="hub-sub-note">${esc(p.category)} · ${esc(p.stage)}</span></td>
                  <td class="right num">${esc(fmtNum(p.stats?.[0] ?? 0))}</td>
                  <td class="right num">${esc(fmtNum(p.stats?.[2] ?? 0))}</td>
                  <td class="right num">${esc(fmtBytes(p.stats?.[1] ?? 0))}</td>
                  <td class="right">${p.p0 > 0 ? `<span class="fp-badge" data-tone="alert">${p.p0}</span>` : `<span class="hub-sub-note">0</span>`}</td>
                </tr>
              `).join('') : `<tr><td colspan="7"><div class="empty-state">未找到匹配项目</div></td></tr>`}
            </tbody>
          </table>
        </div>
        <div class="hub-foot-bar">
          <span>点击项目行打开详情抽屉 · 项目入口与 P0 引用来自登记快照，当前文件来自实时增量索引</span>
        </div>
      </section>
    `;
    bindRetryButton(root);
    root.querySelectorAll('[data-prj-cat]').forEach((b) => {
      b.onclick = () => { local.projects.cat = b.dataset.prjCat; renderProjects(); };
    });
    const qEl = $('hub-projects-q');
    qEl.oninput = () => { local.projects.q = qEl.value; renderProjects(); };
    $('hub-projects-tbody').onclick = (ev) => {
      const tr = ev.target.closest('tr[data-prj-idx]');
      if (!tr) return;
      const p = filtered[Number(tr.dataset.prjIdx)];
      if (p) openProjectDrawer(p);
    };
  }

  // -------------------- PAGE 6: DELIVERABLES / RESULTS --------------------
  function renderResults() {
    const root = $('hub-results-root');
    if (!root) return;
    const d = dataOf();
    if (!d) {
      root.innerHTML = `${disconnectedBannerHtml()}<div class="hub-card"><div class="empty-state">正在等待交付成果索引…</div></div>`;
      bindRetryButton(root);
      return;
    }
    const view = local.results.view;
    const pid = local.results.pid;
    const q = local.results.q.trim().toLowerCase();
    const raw = (view === 'receipts' ? d.receipts : view === 'pending' ? d.pending : d.outputs) || [];
    const items = raw.filter((x) => (!pid || x.pid === pid) && (!q || x.path.toLowerCase().includes(q)));

    root.innerHTML = `
      ${disconnectedBannerHtml()}
      <section class="hub-card">
        <div class="hub-card-head">
          <div class="hub-head-left">
            <h2 class="card-title">交付成果与回执</h2>
            <div class="fp-seg-bar" role="tablist" aria-label="交付视图">
              <button type="button" class="fp-seg-btn" role="tab" data-res-view="outputs" aria-selected="${view === 'outputs'}">全部交付 (${(d.outputs || []).length})</button>
              <button type="button" class="fp-seg-btn" role="tab" data-res-view="receipts" aria-selected="${view === 'receipts'}">已登记回执 (${(d.receipts || []).length})</button>
              <button type="button" class="fp-seg-btn" role="tab" data-res-view="pending" aria-selected="${view === 'pending'}">待核对 (${(d.pending || []).length})</button>
            </div>
          </div>
          <span class="hub-sub-note num">当前显示 ${items.length} 项</span>
        </div>

        <div class="hub-toolbar">
          <label class="search-pill">
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
            <input id="hub-res-q" type="search" placeholder="按文件名或路径实时筛选交付成果" value="${esc(local.results.q)}" autocomplete="off" />
          </label>
          <select id="hub-res-pid" class="fp-select">
            <option value="">全部项目</option>
            ${Object.values(d.projects || {}).map((p) => `<option value="${esc(p.id)}" ${p.id === pid ? 'selected' : ''}>${esc(p.name)} · ${esc(p.id)}</option>`).join('')}
          </select>
        </div>

        <div class="hub-table-wrap">
          <table class="hub-table hub-file-table">
            ${fileTableColgroupHtml()}
            <thead>
              <tr>
                <th>文件名 / 所在位置</th>
                <th>项目 / 来源</th>
                <th>状态</th>
                <th class="right">大小</th>
                <th class="right col-time">修改时间</th>
                <th class="right col-ops">快捷操作</th>
              </tr>
            </thead>
            <tbody id="hub-results-tbody">${buildFileRowsHtml(items, 'results')}</tbody>
          </table>
        </div>
        <div class="hub-foot-bar">
          <span>交付目录与已登记回执按路径合并去重 · 已核验仅代表登记时元数据状态，不代表正文一致</span>
        </div>
      </section>
    `;
    bindRetryButton(root);
    root.querySelectorAll('[data-res-view]').forEach((b) => {
      b.onclick = () => { local.results.view = b.dataset.resView; renderResults(); };
    });
    $('hub-res-q').oninput = (e) => { local.results.q = e.target.value; renderResults(); };
    $('hub-res-pid').onchange = (e) => { local.results.pid = e.target.value; renderResults(); };
    bindFileTableEvents($('hub-results-tbody'), items);
  }

  // -------------------- PAGE 7: STORAGE ANALYTICS --------------------
  async function ensureStorage(force = false) {
    if (!force && local.storage) return local.storage;
    if (!force && local.storagePromise) return local.storagePromise;
    local.storageLoading = true;
    local.storageError = '';
    if (local.activePage === 'hub-storage') renderStorage();
    const pending = (async () => {
      try {
        const res = await hubFetch(`/api/hub/storage${force ? '?force=1' : ''}`);
        if (res?.mode === 'installed') {
          local.storage = null;
          local.storageError = res.error || '安装版离线模式不加载存储分析数据；请显式使用 --live';
          return null;
        }
        local.storage = res;
        return res;
      } catch (err) {
        local.storageError = err.message;
        return null;
      } finally {
        local.storageLoading = false;
        if (local.storagePromise === pending) local.storagePromise = null;
        if (local.activePage === 'hub-storage') renderStorage();
      }
    })();
    local.storagePromise = pending;
    return pending;
  }

  function drawGrowthChart() {
    const canvas = $('hub-growth-canvas');
    if (!canvas || !local.storage || !local.storage.timeline) return;
    const pts = local.storage.timeline.points || [];
    const dpr = Math.max(1, window.devicePixelRatio || 1);
    const w = canvas.clientWidth || 720;
    const h = canvas.clientHeight || 156;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    const cs = getComputedStyle(document.documentElement);
    const accent = cs.getPropertyValue('--accent').trim() || '#316240';
    const wash = cs.getPropertyValue('--accent-wash').trim() || '#e4efe4';
    const divider = cs.getPropertyValue('--divider').trim() || '#d5e0d8';
    const muted = cs.getPropertyValue('--muted').trim() || '#55685d';
    const surface = cs.getPropertyValue('--surface').trim() || '#ffffff';

    if (pts.length < 2) {
      ctx.fillStyle = muted;
      ctx.font = '500 12px "Noto Sans SC", "Segoe UI", sans-serif';
      ctx.fillText('仅有一个观测批次，更多每日增量运行后将绘制连续增长曲线。', 12, h / 2);
      return;
    }

    const pad = { l: 74, r: 22, t: 18, b: 28 };
    const cw = Math.max(10, w - pad.l - pad.r);
    const ch = Math.max(10, h - pad.t - pad.b);
    const vals = pts.map((p) => Number(p.b || 0));
    const minV = Math.min(...vals);
    const maxV = Math.max(...vals);
    const span = Math.max(maxV - minV, 1);

    // Subtle gridlines
    ctx.strokeStyle = divider;
    ctx.lineWidth = 1;
    ctx.fillStyle = muted;
    ctx.font = '500 11px "Noto Sans SC", "Segoe UI", sans-serif';
    ctx.textAlign = 'right';
    for (let i = 0; i <= 2; i += 1) {
      const y = pad.t + (ch * i) / 2;
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(w - pad.r, y);
      ctx.stroke();
      const v = maxV - (span * i) / 2;
      ctx.fillText(fmtBytes(v), pad.l - 10, y + 4);
    }
    ctx.textAlign = 'left';

    const coords = pts.map((p, i) => ({
      x: pad.l + (cw * i) / (pts.length - 1),
      y: pad.t + ch - ((Number(p.b || 0) - minV) / span) * ch,
      label: String(p.at || '').slice(5, 10),
    }));

    // Soft seasonal wash area
    ctx.beginPath();
    ctx.moveTo(coords[0].x, pad.t + ch);
    for (const c of coords) ctx.lineTo(c.x, c.y);
    ctx.lineTo(coords[coords.length - 1].x, pad.t + ch);
    ctx.closePath();
    ctx.fillStyle = wash;
    ctx.globalAlpha = 0.72;
    ctx.fill();
    ctx.globalAlpha = 1;

    // Accent trend line
    ctx.beginPath();
    coords.forEach((c, idx) => (idx === 0 ? ctx.moveTo(c.x, c.y) : ctx.lineTo(c.x, c.y)));
    ctx.strokeStyle = accent;
    ctx.lineWidth = 2.2;
    ctx.lineJoin = 'round';
    ctx.stroke();

    // Data points & date labels
    coords.forEach((c, idx) => {
      ctx.beginPath();
      ctx.arc(c.x, c.y, 3.6, 0, Math.PI * 2);
      ctx.fillStyle = surface;
      ctx.fill();
      ctx.strokeStyle = accent;
      ctx.lineWidth = 2;
      ctx.stroke();
      if (idx === 0 || idx === coords.length - 1 || idx % Math.max(1, Math.floor(coords.length / 5)) === 0) {
        ctx.fillStyle = muted;
        ctx.textAlign = idx === 0 ? 'left' : idx === coords.length - 1 ? 'right' : 'center';
        ctx.fillText(c.label, c.x, h - 8);
      }
    });
    ctx.textAlign = 'left';
  }

  function renderStorage() {
    const root = $('hub-storage-root');
    if (!root) return;
    if (!local.storage) {
      if (!local.storageLoading && !local.storageError) ensureStorage();
      root.innerHTML = `
        <div class="hub-card">
          <div class="empty-state">
            ${local.storageError ? `读取存储分析失败：${esc(local.storageError)}` : '正在比对历史快照与磁盘元数据…'}
            ${local.storageError ? `<div style="margin-top:10px"><button type="button" class="soft-btn primary" id="hub-st-retry">重新读取</button></div>` : ''}
          </div>
        </div>
      `;
      const retry = $('hub-st-retry');
      if (retry) retry.onclick = () => ensureStorage(true);
      return;
    }

    const s = local.storage;
    const disks = s.disks || [];
    const groups = s.groups || [];
    const tab = local.storageTab;

    const diskCardsHtml = disks.slice(0, 3).map((dk) => {
      const pct = dk.total ? (100 * dk.used) / dk.total : 0;
      const warn = pct >= 85;
      return `
        <div class="hub-kpi-card">
          <div class="hub-kpi-top">
            <span class="hub-kpi-label">${esc(dk.label)} 盘可用</span>
            <span class="fp-badge" data-tone="${warn ? 'warn' : 'muted'}">已用 ${pct.toFixed(1)}%</span>
          </div>
          <strong class="hub-kpi-val num" data-tone="${warn ? 'warn' : ''}">${dk.total ? esc(fmtBytes(dk.free)) : '暂不可用'}</strong>
          <div class="hub-disk-meter">
            <div class="capsule-track"><div class="capsule-fill" data-warn="${warn}" style="width:${Math.min(100, pct).toFixed(1)}%"></div></div>
          </div>
          <span class="hub-kpi-sub">总容量 ${dk.total ? esc(fmtBytes(dk.total)) : '—'} · 卷容量非仅 Agent 占用</span>
        </div>
      `;
    }).join('');

    const dupCardHtml = `
      <button type="button" class="hub-kpi-card" data-accent="${tab === 'duplicates'}" id="hub-st-dup-kpi">
        <div class="hub-kpi-top"><span class="hub-kpi-label">跨项目重复</span><span class="hub-kpi-arrow">↗</span></div>
        <strong class="hub-kpi-val num" data-tone="accent">${esc(fmtNum(groups.length))} 组</strong>
        <span class="hub-kpi-sub">历史 SHA-256 与大小一致 · 不执行清理</span>
      </button>
    `;

    let bodyHtml = '';
    if (tab === 'roles' || tab === 'agents' || tab === 'cache') {
      const list = s[tab] || [];
      const total = list.reduce((acc, x) => acc + Number(x.b || 0), 0);
      bodyHtml = `
        <div class="hub-bar-list">
          ${list.length ? list.map((x) => {
            const pct = total > 0 ? (100 * Number(x.b || 0)) / total : 0;
            return `
              <div class="hub-bar-item">
                <span class="hub-bar-label" title="${esc(x.label)}">${esc(x.label)}</span>
                <div class="capsule-track"><div class="capsule-fill" style="width:${Math.min(100, pct).toFixed(1)}%"></div></div>
                <span class="hub-bar-num num">${esc(fmtNum(x.n))} 项</span>
                <span class="hub-bar-bytes num">${esc(fmtBytes(x.b))}</span>
                <span class="hub-bar-pct num">${pct.toFixed(1)}%</span>
              </div>
            `;
          }).join('') : '<div class="empty-state">当前视角下暂无统计数据</div>'}
        </div>
      `;
    } else if (tab === 'growth') {
      const tl = s.timeline || {};
      const pts = [...(tl.points || [])].reverse();
      const firstB = tl.first ? Number(tl.first.b || 0) : 0;
      const srcName = { manual: '命令行', console: '管理台', daily: '每日定时', upstream: '上游导入' };
      bodyHtml = `
        <div class="hub-chart-box">
          <div class="hub-card-head">
            <span class="hub-sub-note">索引逻辑大小演变（${tl.dayCount || 1} 个观测日 · 跟随四季主题色）</span>
            <span class="fp-badge" data-tone="accent">最新 ${esc(fmtBytes(tl.last?.b))}</span>
          </div>
          <canvas id="hub-growth-canvas" class="hub-growth-canvas"></canvas>
        </div>
        <div class="hub-table-wrap">
          <table class="hub-table">
            <thead>
              <tr>
                <th>完成时间</th>
                <th>触发来源</th>
                <th class="right">文件数</th>
                <th class="right">逻辑大小</th>
                <th class="right">相对基线变化</th>
              </tr>
            </thead>
            <tbody>
              ${pts.map((p) => {
                const diff = Number(p.b || 0) - firstB;
                return `
                  <tr>
                    <td class="num">${esc(fmtTime(p.at))}</td>
                    <td><span class="fp-badge" data-tone="muted">${esc(srcName[p.source] || p.source)}</span></td>
                    <td class="right num">${esc(fmtNum(p.n))}</td>
                    <td class="right num">${esc(fmtBytes(p.b))}</td>
                    <td class="right num">${diff > 0 ? '+' : ''}${esc(fmtBytes(diff))}</td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        </div>
      `;
    } else if (tab === 'duplicates') {
      const df = local.dupFilter;
      const dq = local.dupQuery.trim().toLowerCase();
      const shown = groups.filter((g) => {
        if (df === 'P0' && g.level !== 'P0') return false;
        if (df === 'P1' && g.level !== 'P1') return false;
        if (df === 'changed' && !g.result.startsWith('存在')) return false;
        if (dq && !JSON.stringify(g).toLowerCase().includes(dq)) return false;
        return true;
      });
      bodyHtml = `
        <div class="hub-toolbar">
          <label class="search-pill">
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
            <input id="hub-dup-q" type="search" placeholder="搜索文件名、路径、组号或项目编号" value="${esc(local.dupQuery)}" autocomplete="off" />
          </label>
          <select id="hub-dup-f" class="fp-select">
            <option value="all" ${df === 'all' ? 'selected' : ''}>全部关系 (${groups.length})</option>
            <option value="P0" ${df === 'P0' ? 'selected' : ''}>含 P0 保护</option>
            <option value="P1" ${df === 'P1' ? 'selected' : ''}>P1 保留核实</option>
            <option value="changed" ${df === 'changed' ? 'selected' : ''}>存在变化或未核路径</option>
          </select>
        </div>
        <div class="hub-table-wrap">
          <table class="hub-table">
            <thead>
              <tr>
                <th>代表文件 / 建议</th>
                <th>保护</th>
                <th>核查结果</th>
                <th class="right">组号</th>
                <th class="right">路径数</th>
                <th class="right">单份大小</th>
              </tr>
            </thead>
            <tbody id="hub-dup-tbody">
              ${shown.length ? shown.map((g, idx) => `
                <tr data-clickable="true" data-dup-idx="${idx}" tabindex="0">
                  <td>
                    <div class="fp-model-pair" style="max-width:340px">
                      <span class="fp-model-main">${esc(g.name)}</span>
                      <span class="fp-model-sub">${esc(g.advice)}</span>
                    </div>
                  </td>
                  <td><span class="fp-badge" data-tone="${levelTone(g.level)}">${esc(g.level)}</span></td>
                  <td><span class="fp-badge" data-tone="${g.result.startsWith('存在') ? 'warn' : 'ok'}">${esc(g.result)}</span></td>
                  <td class="right num">#${esc(g.id)}</td>
                  <td class="right num">${esc(g.n)}</td>
                  <td class="right num">${esc(fmtBytes(g.b))}</td>
                </tr>
              `).join('') : `<tr><td colspan="6"><div class="empty-state">无匹配重复组</div></td></tr>`}
            </tbody>
          </table>
        </div>
      `;
    }

    root.innerHTML = `
      <div class="hub-kpi-grid">${diskCardsHtml}${dupCardHtml}</div>
      <section class="hub-card">
        <div class="hub-card-head">
          <div class="hub-head-left">
            <h2 class="card-title">存储与资产结构分析</h2>
            <div class="fp-seg-bar" role="tablist" aria-label="存储分析视图">
              ${[['roles', '用途分布'], ['agents', '来源分布'], ['growth', '增长趋势'], ['cache', '历史缓存线索'], ['duplicates', '重复核查']].map(([k, lbl]) =>
                `<button type="button" class="fp-seg-btn" role="tab" data-st-tab="${k}" aria-selected="${tab === k}">${lbl}</button>`
              ).join('')}
            </div>
          </div>
          <button type="button" class="soft-btn" id="hub-st-refresh">刷新分析</button>
        </div>
        ${bodyHtml}
        <div class="hub-foot-bar">
          <span>逻辑大小不等于磁盘可释放空间 · 历史缓存与重复关系只核查元数据，不执行任何清理</span>
        </div>
      </section>
    `;

    const dupKpi = $('hub-st-dup-kpi');
    if (dupKpi) dupKpi.onclick = () => { local.storageTab = 'duplicates'; renderStorage(); };
    $('hub-st-refresh').onclick = () => ensureStorage(true);
    root.querySelectorAll('[data-st-tab]').forEach((b) => {
      b.onclick = () => { local.storageTab = b.dataset.stTab; renderStorage(); };
    });
    if (tab === 'growth') requestAnimationFrame(drawGrowthChart);
    if (tab === 'duplicates') {
      const df = local.dupFilter;
      const dq = local.dupQuery.trim().toLowerCase();
      const shown = groups.filter((g) => {
        if (df === 'P0' && g.level !== 'P0') return false;
        if (df === 'P1' && g.level !== 'P1') return false;
        if (df === 'changed' && !g.result.startsWith('存在')) return false;
        if (dq && !JSON.stringify(g).toLowerCase().includes(dq)) return false;
        return true;
      });
      $('hub-dup-q').oninput = (e) => { local.dupQuery = e.target.value; renderStorage(); };
      $('hub-dup-f').onchange = (e) => { local.dupFilter = e.target.value; renderStorage(); };
      $('hub-dup-tbody').onclick = (ev) => {
        const tr = ev.target.closest('tr[data-dup-idx]');
        if (!tr) return;
        const g = shown[Number(tr.dataset.dupIdx)];
        if (g) openDupGroupDrawer(g);
      };
    }
  }

  // -------------------- PAGE 8: DATA & CONNECTION --------------------
  function renderConnect() {
    const root = $('hub-connect-root');
    if (!root) return;
    const d = dataOf();
    const sched = (d && d.schedule) || {};
    const daily0 = (sched.daily || [])[0];
    const modeLabel = local.hub?.mode === 'demo' ? '离线隔离演示' : (local.hub?.mode === 'installed' ? '安装版离线' : (local.hub?.ok ? '本机只读已连接' : '连接异常'));
    const modeTone = local.hub?.mode === 'demo' ? 'accent' : (local.hub?.mode === 'installed' ? 'warn' : (local.hub?.ok ? 'ok' : 'warn'));

    root.innerHTML = `
      ${disconnectedBannerHtml()}
      <section class="hub-card">
        <div class="hub-card-head">
          <div class="hub-head-left">
            <h2 class="card-title">BenchLink · 本机数据与连接边界</h2>
            <span class="fp-badge" data-tone="${modeTone}">${esc(modeLabel)}</span>
          </div>
          <div class="hub-head-actions">
            <button type="button" class="soft-btn" id="hub-conn-opendata">打开 Bench 隔离数据目录</button>
            <button type="button" class="soft-btn primary" id="hub-conn-reload">重新读取索引</button>
          </div>
        </div>
        <div class="hub-info-grid">
          <div class="hub-info-card">
            <h3>Agent Bench 融合壳 <span class="fp-badge" data-tone="ok">四季苔石主题同步</span></h3>
            <p>WebView2 原生窗口与统一 OKLab 四季主题引擎。AgentHub 工作台自动继承「个性化」中的春/夏/秋/冬主题配色，不叠加冗余特效。</p>
          </div>
          <div class="hub-info-card">
            <h3>AgentHub 2.3 索引桥接 <span class="fp-badge" data-tone="${modeTone}">${esc(d ? fmtTime(d.time) : '未连接')}</span></h3>
            <p>通过 SHA-256 钉扎校验的独立 stdin/stdout 桥接接口（provider.py）通信，无常驻监听端口；刷新只重新读取索引元数据，不重扫全盘。</p>
          </div>
          <div class="hub-info-card">
            <h3>每日增量调度 <span class="fp-badge" data-tone="${sched.active ? 'ok' : 'warn'}">${sched.active ? '已启用' : '待核查'}</span></h3>
            <p>${esc(sched.expected || '每天 09:00 · 北京时间')}。${daily0 ? `最近每日批次完成于 ${esc(fmtTime(daily0.finish))}（${daily0.dirs}/${sched.expected_roots || 24} 目录）。` : '尚未观察到每日模式批次，可随时在管理台手动更新。'}</p>
          </div>
          <div class="hub-info-card">
            <h3>只读与最小权限承诺 <span class="fp-badge" data-tone="accent">零删改原件</span></h3>
            <p>不读取文件正文，不访问凭据与密钥，不自动清理重复或缓存；本机任务只追加保存名称、状态与路径元数据，不向任何 Agent 自动派单。</p>
          </div>
        </div>
        <div class="hub-foot-bar">
          <span>快捷键：Ctrl+F 查找文件 · F5 刷新索引 · Esc 关闭抽屉或弹层 · Enter 查看详情</span>
        </div>
      </section>
    `;
    bindRetryButton(root);
    $('hub-conn-opendata').onclick = () => local.openBenchDataDir();
    $('hub-conn-reload').onclick = () => refreshCatalog(true);
  }

  // -------------------- DISPATCH & PUBLIC API --------------------
  function renderPage(page) {
    local.activePage = page;
    if (page === 'hub-home') renderHome();
    else if (page === 'hub-clients') renderClients();
    else if (page === 'hub-tasks') renderTasks();
    else if (page === 'hub-files') renderFiles();
    else if (page === 'hub-projects') renderProjects();
    else if (page === 'hub-results') renderResults();
    else if (page === 'hub-storage') renderStorage();
    else if (page === 'hub-connect') renderConnect();
  }

  function renderCurrent() {
    if (String(local.activePage || '').startsWith('hub-')) {
      renderPage(local.activePage);
    }
  }

  window.BenchHub = {
    init(hubPayload, hooks = {}) {
      if (hooks.onNavigate) local.onNavigate = hooks.onNavigate;
      if (hooks.onToast) local.onToast = hooks.onToast;
      if (hooks.openDrawer) local.openDrawer = hooks.openDrawer;
      if (hooks.closeDrawer) local.closeDrawer = hooks.closeDrawer;
      if (hooks.openBenchDataDir) local.openBenchDataDir = hooks.openBenchDataDir;
      setHubPayload(hubPayload);
    },
    onPush(hubPayload) {
      setHubPayload(hubPayload);
      renderCurrent();
    },
    activate(page) {
      renderPage(page);
    },
    onThemeChange() {
      if (local.activePage === 'hub-storage' && local.storageTab === 'growth') {
        requestAnimationFrame(drawGrowthChart);
      }
    },
    refresh() {
      refreshCatalog(true);
    },
    closeModal,
    isModalOpen() {
      const ov = $('hub-modal-overlay');
      return Boolean(ov && !ov.classList.contains('hidden'));
    },
    focusSearch() {
      if (local.activePage !== 'hub-files') {
        goTo('hub-files');
      }
      setTimeout(() => { const q = $('hub-files-q'); if (q) q.focus(); }, 30);
    },
    async capture(target) {
      closeModal();
      if (target === 'hub-home') { renderPage('hub-home'); return; }
      if (target === 'hub-clients') { renderPage('hub-clients'); return; }
      if (target === 'hub-tasks') { local.tasks.selectedTid = ''; local.tasks.selectedUnit = ''; renderPage('hub-tasks'); return; }
      if (target === 'hub-files') { local.files.source = '当前'; local.files.q = ''; local.files.pid = ''; local.files.agent = ''; local.files.category = ''; local.files.unit = ''; renderPage('hub-files'); await loadFiles(0); return; }
      if (target === 'hub-file-drawer') {
        renderPage('hub-home');
        const first = dataOf()?.outputs?.[0];
        if (first) {
          openFileDrawer(first);
          await new Promise((r) => setTimeout(r, 220));
        }
        return;
      }
      if (target === 'hub-projects') { local.projects.q = ''; local.projects.cat = 'all'; renderPage('hub-projects'); return; }
      if (target === 'hub-results') { local.results.view = 'outputs'; local.results.pid = ''; local.results.q = ''; renderPage('hub-results'); return; }
      if (target === 'hub-storage') { local.storageTab = 'roles'; await ensureStorage(); renderPage('hub-storage'); return; }
      if (target === 'hub-storage-growth') { local.storageTab = 'growth'; await ensureStorage(); renderPage('hub-storage'); await new Promise((r) => setTimeout(r, 80)); return; }
      if (target === 'hub-storage-dup') { local.storageTab = 'duplicates'; await ensureStorage(); renderPage('hub-storage'); return; }
      if (target === 'hub-connect') { renderPage('hub-connect'); return; }
    },
  };
})();
