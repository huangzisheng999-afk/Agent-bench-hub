/* Bench Moss & Stone Custom Animated Dropdowns (Top-to-Bottom Unfold)
 *
 * Progressively enhances native <select> controls across Agent Bench
 * views while keeping the underlying <select> element synchronized in DOM so
 * all existing state code, form semantics, and automated checks work seamlessly.
 */
(function () {
  const CHEVRON_SVG =
    '<svg class="ui-select-chevron" viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">' +
    '<path d="M4.25 6.25L8 10l3.75-3.75" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>' +
    '</svg>';
  const CHECK_SVG =
    '<svg class="ui-select-check" viewBox="0 0 16 16" width="13" height="13" fill="none" aria-hidden="true">' +
    '<path d="M3.5 8.2L6.6 11.2L12.5 4.8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>' +
    '</svg>';
  const SEARCH_SVG =
    '<svg class="ui-select-search-icon" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>' +
    '</svg>';

  const selectDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
  const instances = new WeakMap();
  let activeInst = null;
  let portalMenu = null;
  let closeTimer = null;

  function ensurePortal() {
    if (portalMenu) return portalMenu;
    portalMenu = document.createElement('div');
    portalMenu.className = 'ui-select-menu';
    portalMenu.setAttribute('role', 'listbox');
    portalMenu.dataset.open = 'false';
    portalMenu.hidden = true;
    document.body.appendChild(portalMenu);
    return portalMenu;
  }

  function closeMenu(returnFocus) {
    if (!activeInst || !portalMenu) return;
    const prev = activeInst;
    activeInst = null;
    prev.setOpen(false);
    portalMenu.dataset.open = 'false';
    clearTimeout(closeTimer);
    closeTimer = setTimeout(() => {
      if (!activeInst && portalMenu) portalMenu.hidden = true;
    }, 200);
    if (returnFocus && prev.focusTarget) {
      prev.focusTarget.focus({ preventScroll: true });
    }
  }

  function positionMenu(anchorEl, menuEl) {
    const rect = anchorEl.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const gap = 5;
    const minW = Math.max(rect.width, 148);
    const maxW = Math.min(Math.max(rect.width + 64, 240), vw - 16);
    menuEl.style.minWidth = `${Math.round(minW)}px`;
    menuEl.style.maxWidth = `${Math.round(maxW)}px`;

    const spaceBelow = vh - rect.bottom - gap - 10;
    const spaceAbove = rect.top - gap - 10;
    const openAbove = spaceBelow < 150 && spaceAbove > spaceBelow;
    const availH = Math.max(120, Math.min(288, openAbove ? spaceAbove : spaceBelow));
    menuEl.style.maxHeight = `${Math.round(availH)}px`;
    menuEl.dataset.placement = openAbove ? 'top' : 'bottom';

    const menuW = Math.min(maxW, Math.max(minW, menuEl.offsetWidth || minW));
    let left = rect.left;
    if (left + menuW > vw - 8) left = Math.max(8, rect.right - menuW);
    menuEl.style.left = `${Math.round(left)}px`;

    if (openAbove) {
      menuEl.style.top = 'auto';
      menuEl.style.bottom = `${Math.round(vh - rect.top + gap)}px`;
    } else {
      menuEl.style.bottom = 'auto';
      menuEl.style.top = `${Math.round(rect.bottom + gap)}px`;
    }
  }

  function openMenu(inst) {
    if (inst.select.disabled) return;
    if (activeInst === inst) {
      closeMenu(true);
      return;
    }
    if (activeInst) closeMenu(false);

    const menu = ensurePortal();
    if (inst.select.closest('#fp-pane-specific')) {
      menu.dataset.size = 'spec';
    } else {
      delete menu.dataset.size;
    }
    clearTimeout(closeTimer);
    activeInst = inst;
    inst.setOpen(true);

    const opts = Array.from(inst.select.options);
    const showSearch = opts.length > 12;
    menu.innerHTML = '';

    let filterInput = null;
    if (showSearch) {
      const searchWrap = document.createElement('div');
      searchWrap.className = 'ui-select-search-wrap';
      const searchField = document.createElement('label');
      searchField.className = 'ui-select-search-field';
      searchField.insertAdjacentHTML('beforeend', SEARCH_SVG);
      filterInput = document.createElement('input');
      filterInput.type = 'search';
      filterInput.className = 'ui-select-search';
      filterInput.placeholder = `筛选 ${opts.length} 个选项…`;
      filterInput.setAttribute('aria-label', '筛选下拉选项');
      searchField.appendChild(filterInput);
      searchWrap.appendChild(searchField);
      menu.appendChild(searchWrap);
    }

    const listWrap = document.createElement('div');
    listWrap.className = 'ui-select-list';
    menu.appendChild(listWrap);

    function renderOptions(query) {
      const q = String(query || '').trim().toLowerCase();
      listWrap.innerHTML = '';
      let matched = 0;
      opts.forEach((opt, idx) => {
        const text = opt.textContent || opt.label || '';
        if (q && !text.toLowerCase().includes(q) && !String(opt.value || '').toLowerCase().includes(q)) {
          return;
        }
        matched += 1;
        const item = document.createElement('button');
        item.type = 'button';
        item.className = 'ui-select-option';
        item.setAttribute('role', 'option');
        const isSel = opt.selected || opt.value === inst.select.value;
        item.setAttribute('aria-selected', String(isSel));
        item.dataset.index = String(idx);
        item.disabled = opt.disabled;
        const labelSpan = document.createElement('span');
        labelSpan.className = 'ui-select-option-label';
        labelSpan.textContent = text;
        const mark=window.BenchIcons.option(inst.select.id,opt.value);
        if (mark) item.appendChild(mark);
        item.appendChild(labelSpan);
        if (isSel) {
          item.insertAdjacentHTML('beforeend', CHECK_SVG);
        }
        item.addEventListener('click', (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          if (opt.disabled) return;
          const changed = inst.select.value !== opt.value;
          selectDesc.set.call(inst.select, opt.value);
          inst.sync();
          closeMenu(true);
          if (changed) {
            inst.select.dispatchEvent(new Event('input', { bubbles: true }));
            inst.select.dispatchEvent(new Event('change', { bubbles: true }));
          }
        });
        listWrap.appendChild(item);
      });
      if (!matched) {
        const empty = document.createElement('div');
        empty.className = 'ui-select-empty';
        empty.textContent = '无匹配选项';
        listWrap.appendChild(empty);
      }
    }

    renderOptions('');
    if (filterInput) {
      filterInput.addEventListener('input', () => renderOptions(filterInput.value));
      filterInput.addEventListener('keydown', (ev) => {
        if (ev.key === 'ArrowDown') {
          ev.preventDefault();
          listWrap.querySelector('.ui-select-option:not(:disabled)')?.focus();
        } else if (ev.key === 'Escape') {
          ev.preventDefault();
          closeMenu(true);
        }
      });
    }

    menu.hidden = false;
    menu.dataset.open = 'false';
    positionMenu(inst.anchorEl, menu);
    // Force layout flush so the top-to-bottom reveal transition always animates cleanly
    void menu.offsetHeight;
    menu.dataset.open = 'true';

    requestAnimationFrame(() => {
      if (activeInst !== inst) return;
      const selBtn = listWrap.querySelector('.ui-select-option[aria-selected="true"]');
      if (selBtn) selBtn.scrollIntoView({ block: 'nearest' });
      if (filterInput) {
        filterInput.focus({ preventScroll: true });
      } else if (selBtn) {
        selBtn.focus({ preventScroll: true });
      } else {
        listWrap.querySelector('.ui-select-option:not(:disabled)')?.focus({ preventScroll: true });
      }
    });
  }

  function enhanceSessionPicker(select) {
    const label = select.closest('.session-picker');
    if (!label || instances.has(select)) return;
    select.dataset.uiSelectBound = '1';
    select.tabIndex = -1;
    select.style.pointerEvents = 'none';
    label.tabIndex = 0;
    label.setAttribute('role', 'button');
    label.setAttribute('aria-haspopup', 'listbox');
    label.setAttribute('aria-expanded', 'false');

    const inst = {
      select,
      anchorEl: label,
      focusTarget: label,
      setOpen(open) {
        label.setAttribute('aria-expanded', String(open));
        label.dataset.open = String(open);
      },
      sync() {
        label.dataset.disabled = String(select.disabled);
      },
    };
    instances.set(select, inst);

    label.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      if (!select.disabled && select.options.length > 0) openMenu(inst);
    });
    label.addEventListener('keydown', (ev) => {
      if (['Enter', ' ', 'ArrowDown'].includes(ev.key)) {
        ev.preventDefault();
        if (!select.disabled && select.options.length > 0) openMenu(inst);
      }
    });
    inst.sync();
  }

  function enhanceSelect(select) {
    if (!select || select.tagName !== 'SELECT' || select.multiple || select.size > 1) return;
    if (select.dataset.nativeSelect === 'true' || instances.has(select)) return;
    if (select.closest('.session-picker')) {
      enhanceSessionPicker(select);
      return;
    }

    select.dataset.uiSelectBound = '1';
    const wrap = document.createElement('div');
    wrap.className = 'ui-select-wrap';
    if (select.classList.contains('soft-btn')) wrap.classList.add('ui-select-soft');
    if (select.classList.contains('collab-filter')) wrap.classList.add('ui-select-collab');
    if (select.id === 'scope-select') wrap.classList.add('ui-select-scope');
    if (select.style.width) wrap.style.width = select.style.width;
    if (select.style.minWidth) wrap.style.minWidth = select.style.minWidth;

    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = 'ui-select-trigger';
    if (select.classList.contains('soft-btn')) trigger.classList.add('soft-btn');
    trigger.setAttribute('aria-haspopup', 'listbox');
    trigger.setAttribute('aria-expanded', 'false');
    const ariaLabel = select.getAttribute('aria-label');
    if (ariaLabel) trigger.setAttribute('aria-label', ariaLabel);

    const textSpan = document.createElement('span');
    textSpan.className = 'ui-select-value';
    trigger.appendChild(textSpan);
    trigger.insertAdjacentHTML('beforeend', CHEVRON_SVG);

    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(select);
    wrap.appendChild(trigger);

    select.classList.add('ui-select-native');
    select.tabIndex = -1;
    select.setAttribute('aria-hidden', 'true');

    const inst = {
      select,
      wrap,
      trigger,
      anchorEl: trigger,
      focusTarget: trigger,
      setOpen(open) {
        trigger.setAttribute('aria-expanded', String(open));
        wrap.dataset.open = String(open);
      },
      sync() {
        const selOpt = select.options[select.selectedIndex] || Array.from(select.options).find((o) => o.value === select.value);
        textSpan.textContent = selOpt ? selOpt.textContent : '';
        trigger.title = textSpan.textContent;
        const mark=window.BenchIcons.option(select.id,select.value);
        const old=trigger.querySelector('img.bench-brand');
        if (old?.src!==mark?.src) {
          old?.remove();
          if (mark) trigger.prepend(mark);
        }
        trigger.disabled = select.disabled;
        wrap.classList.toggle('hidden', select.classList.contains('hidden'));
      },
    };
    instances.set(select, inst);

    // Keep label in sync whenever external scripts set select.value programmatically
    if (selectDesc && selectDesc.set && selectDesc.get) {
      try {
        Object.defineProperty(select, 'value', {
          configurable: true,
          get() {
            return selectDesc.get.call(this);
          },
          set(v) {
            selectDesc.set.call(this, v);
            inst.sync();
          },
        });
      } catch {
        // Fallback relies on MutationObserver and change listeners
      }
    }

    const optObserver = new MutationObserver(() => inst.sync());
    optObserver.observe(select, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled', 'class'] });

    select.addEventListener('change', () => inst.sync());
    select.addEventListener('input', () => inst.sync());

    trigger.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      openMenu(inst);
    });
    trigger.addEventListener('keydown', (ev) => {
      if (['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(ev.key)) {
        ev.preventDefault();
        openMenu(inst);
      }
    });

    // Clicking a <label for="selectId"> focuses/opens the custom trigger cleanly
    if (select.id) {
      document.querySelectorAll(`label[for="${CSS.escape(select.id)}"]`).forEach((lbl) => {
        lbl.addEventListener('click', (ev) => {
          ev.preventDefault();
          trigger.focus({ preventScroll: true });
          openMenu(inst);
        });
      });
    }

    inst.sync();
  }

  function scanRoot(root) {
    if (!root) return;
    if (root.tagName === 'SELECT') {
      enhanceSelect(root);
      return;
    }
    if (root.querySelectorAll) {
      root.querySelectorAll('select').forEach(enhanceSelect);
    }
  }

  function init() {
    scanRoot(document.body);

    const domObserver = new MutationObserver((mutations) => {
      for (const m of mutations) {
        for (const node of m.addedNodes) {
          if (node.nodeType === 1) scanRoot(node);
        }
      }
    });
    domObserver.observe(document.body, { childList: true, subtree: true });

    document.addEventListener('click', (ev) => {
      if (!activeInst || !portalMenu) return;
      if (portalMenu.contains(ev.target) || activeInst.anchorEl.contains(ev.target)) return;
      closeMenu(false);
    });

    document.addEventListener('keydown', (ev) => {
      if (!activeInst || !portalMenu) return;
      if (ev.key === 'Escape') {
        ev.preventDefault();
        closeMenu(true);
        return;
      }
      if (!portalMenu.contains(document.activeElement)) return;
      if (document.activeElement.classList.contains('ui-select-search')) return;
      const items = Array.from(portalMenu.querySelectorAll('.ui-select-option:not(:disabled)'));
      if (!items.length) return;
      const curIdx = items.indexOf(document.activeElement);
      if (ev.key === 'ArrowDown') {
        ev.preventDefault();
        items[(curIdx + 1) % items.length].focus();
      } else if (ev.key === 'ArrowUp') {
        ev.preventDefault();
        items[(curIdx - 1 + items.length) % items.length].focus();
      } else if (ev.key === 'Home') {
        ev.preventDefault();
        items[0].focus();
      } else if (ev.key === 'End') {
        ev.preventDefault();
        items[items.length - 1].focus();
      } else if (ev.key === 'Tab') {
        closeMenu(false);
      }
    });

    window.addEventListener('resize', () => {
      if (activeInst && portalMenu) positionMenu(activeInst.anchorEl, portalMenu);
    });
    window.addEventListener('scroll', (ev) => {
      if (!activeInst || !portalMenu) return;
      if (portalMenu.contains(ev.target)) return;
      closeMenu(false);
    }, true);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  window.BenchSelect = {
    refresh(el) {
      if (el) {
        const inst = instances.get(el);
        if (inst) inst.sync();
        else enhanceSelect(el);
      } else {
        scanRoot(document.body);
      }
    },
    close() {
      closeMenu(false);
    },
  };
})();
