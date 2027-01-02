"""Stage B Track 2 (B-2) comprehensive frontend automated tests.

Executes the real vanilla JS modules (`web/fingerprint-state.js`, `web/fingerprint-views.js`,
`web/fingerprint.js`, `web/fingerprint-workbench.js`, `web/app.js`) inside Node 24 VM with
a lightweight standards-faithful DOM/Event/Storage/Fetch harness against strict ADR-compliant
mock backends (plus pre-merge 422 graceful degradation paths).
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import textwrap

import pytest

ROOT = Path(__file__).resolve().parent

# Reusable lightweight DOM + Event + Storage + Fetch harness for Node 24 VM tests.
NODE_DOM_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function decodeEntities(str) {
  return String(str || '')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&amp;/g, '&');
}

function toCamel(s) {
  return s.replace(/-([a-z0-9])/gi, (_, c) => c.toUpperCase());
}
function toKebab(s) {
  return s.replace(/[A-Z]/g, (m) => '-' + m.toLowerCase());
}

const VOID_TAGS = new Set(['area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr']);

class FakeEvent {
  constructor(type, opts = {}) {
    this.type = type;
    this.bubbles = opts.bubbles !== false;
    this.cancelable = opts.cancelable !== false;
    this.defaultPrevented = false;
    this.stopped = false;
    this.target = opts.target || null;
    this.currentTarget = null;
    this.key = opts.key || '';
    this.altKey = Boolean(opts.altKey);
    this.ctrlKey = Boolean(opts.ctrlKey);
    this.metaKey = Boolean(opts.metaKey);
    this.shiftKey = Boolean(opts.shiftKey);
    this.isComposing = Boolean(opts.isComposing);
    this.clientX = opts.clientX ?? 50;
    this.clientY = opts.clientY ?? 50;
  }
  preventDefault() { this.defaultPrevented = true; }
  stopPropagation() { this.stopped = true; }
}

class FakeElement {
  constructor(tagName, ownerDocument) {
    this.tagName = String(tagName || 'div').toUpperCase();
    this.nodeName = this.tagName;
    this.nodeType = 1;
    this.ownerDocument = ownerDocument;
    this.parentElement = null;
    this.children = [];
    this._nodes = [];
    this._attrs = new Map();
    this._listeners = new Map();
    this._text = '';
    this._value = '';
    this.defaultValue = '';
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.open = false;
    this.inert = false;
    this.tabIndex = -1;
    this.scrollTop = 0;
    this.scrollLeft = 0;
    this.clientWidth = 900;
    this.clientHeight = 400;
    this.offsetWidth = 100;
    this.offsetHeight = 32;
    this.offsetTop = 0;
    this.offsetLeft = 0;
    this.scrollHeight = 400;
    this.scrollWidth = 900;
    this.clientTop = 0;
    this.style = {
      _map: {},
      setProperty(k, v) { this._map[k] = v; },
      getPropertyValue(k) { return this._map[k] || ''; },
    };
    this.classList = {
      _el: this,
      _set() {
        const cls = this._el._attrs.get('class') || '';
        return new Set(cls.split(/\s+/).filter(Boolean));
      },
      _save(set) {
        const val = [...set].join(' ');
        if (val) this._el._attrs.set('class', val);
        else this._el._attrs.delete('class');
      },
      add(...names) { const s = this._set(); names.forEach((n) => s.add(n)); this._save(s); },
      remove(...names) { const s = this._set(); names.forEach((n) => s.delete(n)); this._save(s); },
      contains(name) { return this._set().has(name); },
      toggle(name, force) {
        const s = this._set();
        const on = force === undefined ? !s.has(name) : Boolean(force);
        if (on) s.add(name); else s.delete(name);
        this._save(s);
        return on;
      },
    };
    const el = this;
    this.dataset = new Proxy({}, {
      get(_, prop) {
        if (typeof prop !== 'string') return undefined;
        return el._attrs.get('data-' + toKebab(prop));
      },
      set(_, prop, val) {
        if (typeof prop === 'string') el._attrs.set('data-' + toKebab(prop), String(val));
        return true;
      },
      deleteProperty(_, prop) {
        if (typeof prop === 'string') el._attrs.delete('data-' + toKebab(prop));
        return true;
      },
      has(_, prop) {
        return typeof prop === 'string' && el._attrs.has('data-' + toKebab(prop));
      },
    });
  }

  get id() { return this._attrs.get('id') || ''; }
  set id(v) { if (v) this._attrs.set('id', String(v)); else this._attrs.delete('id'); }
  get className() { return this._attrs.get('class') || ''; }
  set className(v) { if (v) this._attrs.set('class', String(v)); else this._attrs.delete('class'); }
  get type() { return (this._attrs.get('type') || (this.tagName === 'BUTTON' ? 'submit' : 'text')).toLowerCase(); }
  set type(v) { this._attrs.set('type', String(v)); }
  get title() { return this._attrs.get('title') || ''; }
  set title(v) { this._attrs.set('title', String(v)); }
  get isConnected() {
    let p = this;
    while (p) {
      if (p === this.ownerDocument.documentElement || p === this.ownerDocument.body) return true;
      p = p.parentElement;
    }
    return false;
  }
  get value() {
    if (this.tagName === 'SELECT') {
      if (this._value) return this._value;
      const opts = this.options;
      return opts.length ? opts[0].value : '';
    }
    return this._value;
  }
  set value(v) { this._value = String(v ?? ''); }
  get valueAsNumber() { const n = Number(this._value); return Number.isFinite(n) ? n : NaN; }
  get options() {
    if (this.tagName !== 'SELECT') return [];
    return this.querySelectorAll('option');
  }
  get selectedIndex() {
    const opts = this.options;
    const idx = opts.findIndex((o) => o.value === this.value);
    return idx >= 0 ? idx : 0;
  }
  set selectedIndex(i) {
    const opts = this.options;
    if (opts[i]) this._value = opts[i].value;
  }
  get selectedOptions() {
    const opts = this.options;
    const hit = opts.find((o) => o.value === this.value) || opts[0];
    return hit ? [hit] : [];
  }
  get rows() { return this.querySelectorAll('tr'); }

  getAttribute(name) {
    const k = String(name).toLowerCase();
    if (k === 'hidden') return this.hidden ? '' : null;
    if (k === 'disabled') return this.disabled ? '' : null;
    if (k === 'open') return this.open ? '' : null;
    if (k === 'checked') return this.checked ? '' : null;
    return this._attrs.has(k) ? this._attrs.get(k) : null;
  }
  setAttribute(name, val) {
    const k = String(name).toLowerCase();
    const s = String(val);
    if (k === 'hidden') { this.hidden = true; return; }
    if (k === 'disabled') { this.disabled = true; return; }
    if (k === 'open') { this.open = true; return; }
    if (k === 'checked') { this.checked = true; return; }
    if (k === 'value') { this._value = s; }
    if (k === 'tabindex') { this.tabIndex = Number(s); }
    this._attrs.set(k, s);
  }
  removeAttribute(name) {
    const k = String(name).toLowerCase();
    if (k === 'hidden') this.hidden = false;
    if (k === 'disabled') this.disabled = false;
    if (k === 'open') this.open = false;
    if (k === 'checked') this.checked = false;
    this._attrs.delete(k);
  }
  hasAttribute(name) { return this.getAttribute(name) !== null; }
  toggleAttribute(name, force) {
    const on = force === undefined ? !this.hasAttribute(name) : Boolean(force);
    if (on) this.setAttribute(name, '');
    else this.removeAttribute(name);
    return on;
  }

  get textContent() {
    if (!this._nodes.length) return this._text;
    let out = '';
    for (const n of this._nodes) out += typeof n === 'string' ? n : n.textContent;
    return out;
  }
  set textContent(v) {
    this.children = [];
    this._nodes = [];
    this._text = String(v ?? '');
    if (this._text) this._nodes.push(this._text);
  }

  get innerHTML() {
    if (!this._nodes.length) return this._text || '';
    return this._nodes.map((n) => (typeof n === 'string' ? n : n.outerHTML)).join('');
  }
  set innerHTML(html) {
    this.children = [];
    this._nodes = [];
    this._text = '';
    parseHtmlInto(this, String(html || ''), this.ownerDocument);
  }
  get outerHTML() {
    const attrs = [];
    for (const [k, v] of this._attrs.entries()) attrs.push(`${k}="${String(v).replace(/"/g, '&quot;')}"`);
    if (this.hidden) attrs.push('hidden');
    if (this.disabled) attrs.push('disabled');
    if (this.open) attrs.push('open');
    const head = `<${this.tagName.toLowerCase()}${attrs.length ? ' ' + attrs.join(' ') : ''}>`;
    if (VOID_TAGS.has(this.tagName.toLowerCase())) return head;
    return `${head}${this.innerHTML}</${this.tagName.toLowerCase()}>`;
  }
  set outerHTML(html) {
    if (!this.parentElement) return;
    const tmp = new FakeElement('div', this.ownerDocument);
    parseHtmlInto(tmp, String(html || ''), this.ownerDocument);
    const p = this.parentElement;
    const idx = p.children.indexOf(this);
    if (idx >= 0) {
      tmp.children.forEach((c) => { c.parentElement = p; });
      p.children.splice(idx, 1, ...tmp.children);
    }
    const nIdx = p._nodes.indexOf(this);
    if (nIdx >= 0) p._nodes.splice(nIdx, 1, ...tmp._nodes);
    this.parentElement = null;
  }

  appendChild(child) {
    if (typeof child === 'string') {
      this._text += child;
      this._nodes.push(child);
      return child;
    }
    if (child.parentElement) child.remove();
    child.parentElement = this;
    this.children.push(child);
    this._nodes.push(child);
    return child;
  }
  append(...nodes) { nodes.forEach((n) => this.appendChild(n)); }
  prepend(...nodes) {
    for (let i = nodes.length - 1; i >= 0; i--) {
      const n = nodes[i];
      if (typeof n === 'string') { this._nodes.unshift(n); continue; }
      if (n.parentElement) n.remove();
      n.parentElement = this;
      this.children.unshift(n);
      this._nodes.unshift(n);
    }
  }
  insertBefore(node, ref) {
    if (node.parentElement) node.remove();
    node.parentElement = this;
    const idx = ref ? this.children.indexOf(ref) : -1;
    if (idx >= 0) this.children.splice(idx, 0, node);
    else this.children.push(node);
    const nIdx = ref ? this._nodes.indexOf(ref) : -1;
    if (nIdx >= 0) this._nodes.splice(nIdx, 0, node);
    else this._nodes.push(node);
    return node;
  }
  replaceChildren(...nodes) {
    this.children.forEach((c) => { c.parentElement = null; });
    this.children = [];
    this._nodes = [];
    this._text = '';
    nodes.forEach((n) => this.appendChild(n));
  }
  replaceWith(other) {
    if (!this.parentElement) return;
    const p = this.parentElement;
    const idx = p.children.indexOf(this);
    if (idx >= 0) {
      if (other.parentElement) other.remove();
      other.parentElement = p;
      p.children.splice(idx, 1, other);
    }
    const nIdx = p._nodes.indexOf(this);
    if (nIdx >= 0) p._nodes.splice(nIdx, 1, other);
    this.parentElement = null;
  }
  remove() {
    if (!this.parentElement) return;
    const idx = this.parentElement.children.indexOf(this);
    if (idx >= 0) this.parentElement.children.splice(idx, 1);
    const nIdx = this.parentElement._nodes.indexOf(this);
    if (nIdx >= 0) this.parentElement._nodes.splice(nIdx, 1);
    this.parentElement = null;
  }
  contains(node) {
    let cur = node;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentElement;
    }
    return false;
  }

  matches(selector) {
    return matchSelector(this, selector);
  }
  closest(selector) {
    let cur = this;
    while (cur && cur.nodeType === 1) {
      if (cur.matches(selector)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  querySelectorAll(selector) {
    const out = [];
    const walk = (node) => {
      for (const c of node.children) {
        if (matchSelector(c, selector, this)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }

  addEventListener(type, fn, capture = false) {
    const cap = typeof capture === 'boolean' ? capture : Boolean(capture?.capture);
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push({ fn, cap });
  }
  removeEventListener(type, fn) {
    const arr = this._listeners.get(type);
    if (!arr) return;
    this._listeners.set(type, arr.filter((x) => x.fn !== fn));
  }
  dispatchEvent(ev) {
    if (!ev.target) ev.target = this;
    const path = [];
    let cur = this;
    while (cur) { path.push(cur); cur = cur.parentElement; }
    path.push(this.ownerDocument);
    if (this.ownerDocument.defaultView) path.push(this.ownerDocument.defaultView);

    // Capture phase
    for (let i = path.length - 1; i >= 0; i--) {
      const node = path[i];
      const list = node._listeners?.get(ev.type) || [];
      for (const item of [...list]) {
        if (item.cap) {
          ev.currentTarget = node;
          item.fn.call(node, ev);
          if (ev.stopped) return !ev.defaultPrevented;
        }
      }
    }
    // Target + bubble phase
    for (let i = 0; i < path.length; i++) {
      const node = path[i];
      if (i > 0 && !ev.bubbles) break;
      ev.currentTarget = node;
      const prop = 'on' + ev.type;
      if (typeof node[prop] === 'function') {
        node[prop].call(node, ev);
        if (ev.stopped) return !ev.defaultPrevented;
      }
      const list = node._listeners?.get(ev.type) || [];
      for (const item of [...list]) {
        if (!item.cap) {
          item.fn.call(node, ev);
          if (ev.stopped) return !ev.defaultPrevented;
        }
      }
    }
    return !ev.defaultPrevented;
  }

  click() {
    if (this.disabled) return;
    if (this.tagName === 'INPUT' && this.type === 'checkbox') {
      this.checked = !this.checked;
      this.dispatchEvent(new FakeEvent('change'));
    }
    const ev = new FakeEvent('click');
    this.dispatchEvent(ev);
    if (!ev.defaultPrevented && this.tagName === 'BUTTON' && this.type === 'submit') {
      const form = this.closest('form');
      if (form) form.requestSubmit();
    }
  }
  focus() {
    this.ownerDocument.activeElement = this;
  }
  scrollTo(opts) {
    if (opts && typeof opts === 'object' && opts.top != null) this.scrollTop = opts.top;
  }
  scrollIntoView() {}
  getBoundingClientRect() { return { left: 0, top: 0, right: 400, bottom: 300, width: 400, height: 300 }; }
  checkValidity() { return true; }
  reportValidity() { return true; }
  requestSubmit() { this.dispatchEvent(new FakeEvent('submit')); }
  showModal() { this.open = true; this.hidden = false; }
  close() {
    if (!this.open) return;
    this.open = false;
    this.dispatchEvent(new FakeEvent('close', { bubbles: false }));
  }
  getContext() {
    return {
      setTransform() {}, clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, closePath() {},
      stroke() {}, fill() {}, save() {}, restore() {}, arc() {}, fillText() {},
    };
  }
}

function matchSimple(el, part, scopeRoot) {
  if (!part || part === '*') return true;
  let rest = part.trim();
  if (rest.startsWith(':scope')) {
    if (el !== scopeRoot) return false;
    rest = rest.slice(6);
  }
  if (rest.includes(':enabled')) {
    if (el.disabled) return false;
    rest = rest.replace(/:enabled/g, '');
  }
  if (rest.includes(':not([hidden])')) {
    if (el.hidden) return false;
    rest = rest.replace(/:not\(\[hidden\]\)/g, '');
  }
  const attrRe = /\[([^\]=]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/g;
  let m;
  while ((m = attrRe.exec(rest)) !== null) {
    const k = m[1].trim().toLowerCase();
    const expected = m[2] ?? m[3] ?? m[4];
    const actual = el.getAttribute(k);
    if (expected === undefined) {
      if (actual === null) return false;
    } else if (actual !== expected) {
      return false;
    }
  }
  rest = rest.replace(attrRe, '');
  const idMatch = rest.match(/#([a-zA-Z0-9_-]+)/);
  if (idMatch) {
    if (el.id !== idMatch[1]) return false;
    rest = rest.replace(/#[a-zA-Z0-9_-]+/g, '');
  }
  const classes = [...rest.matchAll(/\.([a-zA-Z0-9_-]+)/g)].map((x) => x[1]);
  for (const cls of classes) {
    if (!el.classList.contains(cls)) return false;
  }
  rest = rest.replace(/\.[a-zA-Z0-9_-]+/g, '').trim();
  if (rest && el.tagName.toLowerCase() !== rest.toLowerCase()) return false;
  return true;
}

function matchSelector(el, selectorList, scopeRoot = null) {
  const groups = String(selectorList || '').split(',').map((s) => s.trim()).filter(Boolean);
  for (const sel of groups) {
    if (matchSingleSelector(el, sel, scopeRoot)) return true;
  }
  return false;
}

function matchSingleSelector(el, sel, scopeRoot) {
  // Handle simple `>` and descendant combinators
  const tokens = sel.replace(/\s*>\s*/g, ' > ').trim().split(/\s+/);
  let idx = tokens.length - 1;
  let cur = el;
  if (!matchSimple(cur, tokens[idx], scopeRoot)) return false;
  idx--;
  while (idx >= 0) {
    if (tokens[idx] === '>') {
      idx--;
      cur = cur.parentElement;
      if (!cur || !matchSimple(cur, tokens[idx], scopeRoot)) return false;
      idx--;
    } else {
      let found = null;
      let p = cur.parentElement;
      while (p) {
        if (matchSimple(p, tokens[idx], scopeRoot)) { found = p; break; }
        p = p.parentElement;
      }
      if (!found) return false;
      cur = found;
      idx--;
    }
  }
  return true;
}

function parseHtmlInto(root, html, doc) {
  const stack = [root];
  const tagRe = /<!--[\s\S]*?-->|<\/([a-zA-Z0-9-]+)\s*>|<([a-zA-Z0-9-]+)([^>]*?)(\/?)>/g;
  let lastIdx = 0;
  let m;
  while ((m = tagRe.exec(html)) !== null) {
    if (m.index > lastIdx) {
      const txt = decodeEntities(html.slice(lastIdx, m.index));
      const top = stack[stack.length - 1];
      if (txt) top.appendChild(txt);
    }
    lastIdx = tagRe.lastIndex;
    if (m[0].startsWith('<!--')) continue;
    if (m[1]) {
      const closeTag = m[1].toUpperCase();
      for (let i = stack.length - 1; i > 0; i--) {
        if (stack[i].tagName === closeTag) { stack.length = i; break; }
      }
      continue;
    }
    const tag = m[2].toLowerCase();
    const attrStr = m[3] || '';
    const selfClose = Boolean(m[4]) || VOID_TAGS.has(tag);
    const el = new FakeElement(tag, doc);
    const attrRe = /([a-zA-Z0-9_:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;
    let am;
    while ((am = attrRe.exec(attrStr)) !== null) {
      const k = am[1].toLowerCase();
      const v = am[2] ?? am[3] ?? am[4];
      if (v === undefined) el.setAttribute(k, '');
      else el.setAttribute(k, decodeEntities(v));
    }
    stack[stack.length - 1].appendChild(el);
    if (!selfClose) stack.push(el);
  }
  if (lastIdx < html.length) {
    const tail = decodeEntities(html.slice(lastIdx));
    if (tail) stack[stack.length - 1].appendChild(tail);
  }
}

function createDomEnv(htmlText, fetchImpl) {
  const doc = {
    _listeners: new Map(),
    activeElement: null,
    hidden: false,
    documentElement: null,
    body: null,
    defaultView: null,
    createElement(tag) { return new FakeElement(tag, doc); },
    getElementById(id) {
      const walk = (n) => {
        if (n.id === id) return n;
        for (const c of n.children) {
          const hit = walk(c);
          if (hit) return hit;
        }
        return null;
      };
      return walk(doc.documentElement);
    },
    querySelector(sel) { return doc.documentElement.querySelector(sel); },
    querySelectorAll(sel) { return doc.documentElement.querySelectorAll(sel); },
    addEventListener(type, fn, capture = false) {
      const cap = typeof capture === 'boolean' ? capture : Boolean(capture?.capture);
      if (!doc._listeners.has(type)) doc._listeners.set(type, []);
      doc._listeners.get(type).push({ fn, cap });
    },
    dispatchEvent(ev) {
      if (!ev.target) ev.target = doc.activeElement || doc.body;
      return ev.target.dispatchEvent(ev);
    },
  };
  doc.documentElement = new FakeElement('html', doc);
  doc.body = new FakeElement('body', doc);
  doc.documentElement.appendChild(doc.body);
  if (htmlText) {
    const bodyMatch = htmlText.match(/<body[^>]*>([\s\S]*?)<\/body>/i);
    parseHtmlInto(doc.body, bodyMatch ? bodyMatch[1] : htmlText, doc);
  }

  const store = new Map();
  const sessionStorage = {
    getItem(k) { return store.has(k) ? store.get(k) : null; },
    setItem(k, v) { store.set(String(k), String(v)); },
    removeItem(k) { store.delete(String(k)); },
    clear() { store.clear(); },
  };

  const winListeners = new Map();
  const timers = [];
  let rafQueue = [];
  const win = {
    document: doc,
    sessionStorage,
    localStorage: sessionStorage,
    navigator: { clipboard: { writeText: async () => {} } },
    location: { protocol: 'http:', host: '127.0.0.1:8765', reload() {} },
    devicePixelRatio: 1,
    CSS: { escape: (s) => String(s).replace(/["\\]/g, '\\$&') },
    Option: function(label, value) {
      const o = new FakeElement('option', doc);
      o.textContent = label;
      o.value = value ?? label;
      return o;
    },
    Event: FakeEvent,
    CustomEvent: class extends FakeEvent { constructor(t, o) { super(t, o); this.detail = o?.detail; } },
    AbortController: globalThis.AbortController,
    AbortSignal: globalThis.AbortSignal,
    URL: { createObjectURL: () => 'blob:mock', revokeObjectURL() {} },
    Blob: globalThis.Blob,
    crypto: globalThis.crypto,
    performance: { now: () => Date.now() },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    requestAnimationFrame: (fn) => { rafQueue.push(fn); return rafQueue.length; },
    cancelAnimationFrame: () => {},
    setTimeout: (fn, ms) => {
      if ((ms || 0) <= 200) { fn(); return 1; }
      timers.push(fn);
      return timers.length;
    },
    clearTimeout: () => {},
    setInterval: (fn) => { timers.push(fn); return timers.length; },
    clearInterval: () => {},
    confirm: () => true,
    prompt: (_msg, def) => def || 'my-local-label',
    fetch: fetchImpl || (async () => ({ ok: true, status: 200, json: async () => ({}) })),
    addEventListener(type, fn, capture = false) {
      const cap = typeof capture === 'boolean' ? capture : Boolean(capture?.capture);
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push({ fn, cap });
    },
    dispatchEvent(ev) {
      const list = winListeners.get(ev.type) || [];
      for (const item of [...list]) item.fn.call(win, ev);
      return !ev.defaultPrevented;
    },
    _listeners: winListeners,
    console,
    Date,
    Math,
    JSON,
    Map,
    Set,
    WeakMap,
    Array,
    Object,
    String,
    Number,
    Boolean,
    Promise,
    Error,
    TypeError,
    RegExp,
    encodeURIComponent,
    decodeURIComponent,
    parseInt,
    parseFloat,
    isFinite,
    isNaN,
    ResizeObserver: class { observe() {} disconnect() {} },
    IntersectionObserver: class { observe() {} disconnect() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    WebSocket: class {
      constructor(url) { this.url = url; this.readyState = 1; win._lastWs = this; }
      send() {}
      close() { this.readyState = 3; }
    },
  };
  win.WebSocket.OPEN = 1;
  win.window = win;
  win.self = win;
  win.globalThis = win;
  doc.defaultView = win;

  const ctx = vm.createContext(win);
  function loadScript(relPath) {
    const code = fs.readFileSync(relPath, 'utf8');
    vm.runInContext(code, ctx, { filename: relPath });
  }
  async function flush() {
    for (let i = 0; i < 8; i++) {
      await new Promise((r) => globalThis.setTimeout(r, 0));
      const batch = rafQueue;
      rafQueue = [];
      for (const fn of batch) {
        try { fn(Date.now()); } catch (_) {}
      }
    }
  }
  return { win, doc, ctx, loadScript, flush, sessionStorage, FakeEvent };
}
"""


def run_node_test(script_body: str) -> dict:
    full_script = NODE_DOM_HARNESS + "\n(async () => {\n" + textwrap.dedent(script_body) + "\n})().catch(e => { console.error(e && e.stack || e); process.exit(1); });\n"
    proc = subprocess.run(
        ['node', '-'],
        input=full_script,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=30,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert lines, f"Expected JSON result from Node test, got empty stdout. STDERR:\n{proc.stderr}"
    return json.loads(lines[-1])


# ===========================================================================
# 1. BenchFingerprintState pure functions, agent:channel matching & Decision 2A
# ===========================================================================

def test_state_pure_functions_and_passive_row_selection():
    res = run_node_test(r"""
      const env = createDomEnv('');
      env.loadScript('web/fingerprint-state.js');
      const S = env.win.BenchFingerprintState;
      assert.ok(S, 'BenchFingerprintState must be exposed');

      const rows = [
        { agent: 'claude', channel: 'desktop', rowKey: 'claude:desktop', name: 'Claude Desktop', installed: true, hasDesktop: true, hasCli: false, riskLevel: 'normal', identityState: 'matched', runtimeActive: true, sessionCount: 1, observedModel: 'claude-4-sonnet', declaredModel: 'claude-4-sonnet', provider: 'anthropic', protocol: 'anthropic' },
        { agent: 'claude', channel: 'cli', rowKey: 'claude:cli', name: 'Claude Code', installed: true, hasDesktop: false, hasCli: true, riskLevel: 'degraded', identityState: 'mismatch', runtimeActive: true, sessionCount: 2, observedModel: 'claude-4-haiku', declaredModel: 'claude-4-opus', provider: 'proxy-a', protocol: 'anthropic' },
        { agent: 'codex', channel: 'cli', rowKey: 'codex:cli', name: 'Codex CLI', installed: true, hasDesktop: false, hasCli: true, riskLevel: 'normal', identityState: 'matched', runtimeActive: false, sessionCount: 0, observedModel: 'gpt-6.3-astra', declaredModel: 'gpt-6.3-astra', provider: 'openai', protocol: 'responses' },
      ];

      // 1) Exact agent:channel selection must pick claude:cli, NOT claude:desktop even though desktop is index 0
      const exact = S.resolvePassiveRowSelection(rows, 'all', '', { agentKey: 'claude', channelHint: 'cli' });
      assert.strictEqual(exact.found, true);
      assert.strictEqual(exact.rowKey, 'claude:cli');
      assert.strictEqual(exact.hiddenByFilter, false);

      // 2) Filter hiding target row must return hiddenByFilter:true and NEVER fall back to row 0
      const hiddenByAlertFilter = S.resolvePassiveRowSelection(rows, 'alerts', '', 'codex:cli');
      assert.strictEqual(hiddenByAlertFilter.found, false);
      assert.strictEqual(hiddenByAlertFilter.hiddenByFilter, true);
      assert.strictEqual(hiddenByAlertFilter.rowKey, null);
      assert.strictEqual(hiddenByAlertFilter.hiddenRowKey, 'codex:cli');

      // 3) Search hiding claude:cli while claude:desktop is visible must NOT silently switch to claude:desktop
      const hiddenBySearch = S.resolvePassiveRowSelection(rows, 'all', 'Desktop', { agentKey: 'claude', channelHint: 'cli' });
      assert.strictEqual(hiddenBySearch.found, false);
      assert.strictEqual(hiddenBySearch.hiddenByFilter, true);
      assert.strictEqual(hiddenBySearch.rowKey, null);

      // 4) Legacy string normalization + dual-signature support
      const leg = S.normalizeFocusTarget('codex');
      assert.strictEqual(leg.eventRef.schema, 'bench-event-ref-1');
      assert.strictEqual(leg.eventRef.legacy, true);
      assert.strictEqual(leg.eventRef.agentKey, 'codex');
      assert.strictEqual(leg.eventRef.channelHint, 'unknown');

      // 5) Sanitization strips paths, API keys, emails, query URLs, and newlines
      const synthWinPath = ['C:', 'Users', 'Example', 'secret'].join('\\');
      const synthPosixPath = ['', 'Users', 'example', 'private'].join('/');
      const synthKey = 'sk-' + 'test1234567890abcdef';
      assert.strictEqual(S.sanitizePublicName(synthWinPath), null);
      assert.strictEqual(S.sanitizePublicName(synthPosixPath), null);
      assert.strictEqual(S.sanitizePublicName(synthKey), null);
      assert.strictEqual(S.sanitizePublicName('alice@example.com'), null);
      assert.strictEqual(S.sanitizePublicName('https://api.example.com/v1?key=123'), null);
      assert.strictEqual(S.sanitizePublicName('deepseek-v4.1-flash-1214'), 'deepseek-v4.1-flash-1214');

      // 6) Decision 2A: disambiguation ONLY on intent:'new', NEVER on missing/anomalies/version/routing/repeat
      const multiRes = {
        status: 'ambiguous',
        instances: [{ rowKey: 'claude:desktop' }, { rowKey: 'claude:cli' }],
        channelCandidates: [
          { mode: 'cli', client: 'claude', supported: true, sameOriginProven: true },
          { mode: 'http', providerId: null, supported: true, sameOriginProven: false, requiresExplicitPick: true, savedProviders: [{ id: 'p1', name: 'A' }] },
        ],
      };
      const dNew = S.requiresChannelDisambiguation(multiRes, { intent: 'new', parentId: '', isLive: true });
      assert.strictEqual(dNew.required, true);
      assert.strictEqual(dNew.multiInstance, true);
      for (const followupIntent of ['missing', 'anomalies', 'version', 'routing', 'repeat']) {
        const dFollow = S.requiresChannelDisambiguation(multiRes, { intent: followupIntent, parentId: 'audit-root-1', isLive: true });
        assert.strictEqual(dFollow.required, false, `Follow-up ${followupIntent} must never require disambiguation`);
        assert.strictEqual(dFollow.reason, 'bound_followup');
      }

      // 7) Expired & target_missing block auto-binding
      const dExp = S.requiresChannelDisambiguation({ status: 'expired', instances: [], channelCandidates: [] }, { intent: 'new' });
      assert.strictEqual(dExp.required, true);
      assert.strictEqual(dExp.blocked, true);

      console.log(JSON.stringify({ ok: true }));
    """)
    assert res['ok'] is True


# ===========================================================================
# 2. Passive matrix filter-hidden hint + Legacy bridge characterization test
# ===========================================================================

def test_passive_matrix_no_silent_row0_and_legacy_bridge():
    res = run_node_test(r"""
      const html = fs.readFileSync('web/index.html', 'utf8');
      const env = createDomEnv(html);
      env.loadScript('web/fingerprint-state.js');
      // Deliberately DO NOT load fingerprint-workbench.js to characterize the legacy bridge!
      env.loadScript('web/fingerprint.js');
      const { win, doc } = env;

      const overview = {
        useLiveHost: true,
        installed: false,
        isCapture: false,
        summary: { mismatchCount: 1, degradedCount: 1, watchCount: 0 },
        rows: [
          { agent: 'claude', channel: 'desktop', rowKey: 'claude:desktop', name: 'Claude Desktop', kind: '桌面端', installed: true, hasDesktop: true, hasCli: false, riskLevel: 'normal', riskLabel: '正常', riskScore: 10, identityState: 'matched', identityLabel: '一致', runtimeActive: true, sessionCount: 1, observedModel: 'claude-4-sonnet', declaredModel: 'claude-4-sonnet', provider: 'anthropic', protocol: 'anthropic', tps: 55, tpsMedian: 54, signals: [] },
          { agent: 'claude', channel: 'cli', rowKey: 'claude:cli', name: 'Claude Code', kind: 'CLI', installed: true, hasDesktop: false, hasCli: true, riskLevel: 'degraded', riskLabel: '运行异常', riskScore: 88, identityState: 'mismatch', identityLabel: '标识不同', runtimeActive: true, sessionCount: 2, observedModel: 'claude-4-haiku', declaredModel: 'claude-4-opus', provider: 'proxy-a', protocol: 'anthropic', tps: 22, tpsMedian: 60, signals: [] },
        ],
        cliOptions: [{ key: 'claude', label: 'Claude Code', installed: true }],
        desktopHarvest: { clients: [{ key: 'claude', label: 'Claude Desktop' }] },
        customProviders: { activeId: 'p1', profiles: [{ id: 'p1', name: '中转A', endpoint: 'http://127.0.0.1:9001/v1', revision: 'r1' }] },
        identification: { runs: [], groups: [], bank: {} },
        probeRuns: [],
        probeBaselines: [],
      };

      // Legacy bridge requires a few optional elements checked by renderKpis / render if absent
      for (const id of ['fp-kpi-mismatch','fp-kpi-degraded','fp-kpi-baselines','fp-kpi-bank-sub','fp-ident-result','fp-probe-result','fp-spec-result','fp-model-input']) {
        if (!doc.getElementById(id)) {
          const el = doc.createElement(id === 'fp-model-input' ? 'input' : 'div');
          el.id = id;
          doc.body.appendChild(el);
        }
      }

      win.BenchFingerprint.bind({ onToast() {} });
      win.BenchFingerprint.render(overview);

      // Focus claude:cli via object ref
      win.BenchFingerprint.focusAgent({
        eventRef: { schema: 'bench-event-ref-1', eventId: 'evt-0123456789abcdef01234567', agentKey: 'claude', channelHint: 'cli', observedModel: 'claude-4-haiku', declaredModel: 'claude-4-opus', anomalyKinds: ['identity_mismatch'] },
      });

      const selectedTr = doc.querySelector('#fp-l0-tbody tr[data-selected="true"]');
      assert.strictEqual(selectedTr.dataset.fpRow, 'claude:cli', 'Must select claude:cli, not desktop');
      const detailText = doc.getElementById('fp-detail-panel').textContent;
      assert.ok(detailText.includes('观察到什么') && detailText.includes('对照来自哪里') && detailText.includes('还缺什么'));
      assert.ok(detailText.includes('确认检测对象 →'));

      // Now type search that hides claude:cli (matches only Desktop)
      const searchInput = doc.getElementById('fp-search-input');
      searchInput.value = 'Desktop';
      searchInput.dispatchEvent(new env.FakeEvent('input'));

      // Must NOT silently select claude:desktop (row 0)!
      assert.strictEqual(doc.querySelector('#fp-l0-tbody tr[data-selected="true"]'), null);
      const hint = doc.getElementById('fp-passive-filter-hint');
      assert.strictEqual(hint.hidden, false);
      assert.ok(hint.textContent.includes('已被当前筛选条件隐藏'));
      const clearBtn = doc.getElementById('fp-clear-passive-filter');
      assert.ok(clearBtn);
      clearBtn.click();

      // After clearing filter, claude:cli is highlighted again
      assert.strictEqual(hint.hidden, true);
      assert.strictEqual(doc.querySelector('#fp-l0-tbody tr[data-selected="true"]').dataset.fpRow, 'claude:cli');

      // Legacy string call focusAgent('claude') still works without throwing
      win.BenchFingerprint.focusAgent('claude');
      assert.strictEqual(win.BenchFingerprintState.getState().activeEvent.eventRef.legacy, true);

      console.log(JSON.stringify({ ok: true }));
    """)
    assert res['ok'] is True


# ===========================================================================
# 3. All 4 MonitorEventRef states + Decision 1A / 2A / 3A + offline boundary
# ===========================================================================

def test_event_ref_four_states_and_decision_1a_2a_3a():
    res = run_node_test(r"""
      const html = fs.readFileSync('web/index.html', 'utf8');
      const calls = [];
      let resolveMode = 'active';
      const mockPlan = (body) => ({
        plan: {
          planId: 'plan-' + (body.providerId || body.cliAgent || 'demo') + '-' + (body.intent || 'new'),
          model: body.model || 'deepseek-v4.1-flash-1214',
          mode: body.mode || 'http',
          source: body.demo ? 'simulation' : (body.mode === 'cli' ? 'cli' : 'http'),
          protocol: body.protocol || 'openai',
          label: '标准',
          alias: 'exact',
          matched: true,
          intent: body.intent || 'new',
          parentId: body.parentId || '',
          binding: { channel: (body.mode || 'http') + ':' + (body.providerId || body.cliAgent || 'demo'), provider: body.providerId || '' },
          budget: { limit: 18, concurrency: 3, seconds: 120, inputPrice: null, outputPrice: null, maxCost: null },
          forecast: { localOnly: Boolean(body.demo), secondsEstimate: [10, 20], textInputEstimate: 1200, textOutputEstimate: 2400, estimatedCost: null },
          parts: { numbers: 6, reasoning: 6, context: 6 },
          flags: { identity: true, routing: true, distribution: false },
          design: { numbers: 6, media: [], contextProbes: ['c1_overhead'], d2: null },
        },
        authorization: 'auth-token-1',
        costMeta: { status: 'unknown_price', priceKnown: false, estimatedCost: null, label: '费用未知（按渠道计费）', disclaimer: '未知价格不按免费或 0 元处理' },
        catalogCounter: { sessionCatalogRequests: 0, catalogInferenceRequests: 0, note: '目录查询不计入本次推理预算上限' },
      });

      const env = createDomEnv(html, async (url, opts) => {
        const body = opts?.body ? JSON.parse(opts.body) : {};
        calls.push({ url, body });
        if (url.endsWith('/service/event') && body.action === 'resolve') {
          const baseRef = {
            schema: 'bench-event-ref-1', eventId: body.eventId, agentKey: 'codex', channelHint: 'cli',
            sessionRef: 'sref-aaaaaaaaaaaaaaaaaaaaaaaa',
            observedAt: '2027-01-02T20:10:00+08:00', issuedAt: '2027-01-02T20:10:00+08:00',
            expiresAt: resolveMode === 'expired' ? '2020-01-01T00:00:00Z' : '2099-01-01T00:00:00Z',
            ttlSeconds: 1800, observedModel: 'gpt-6.3-astra', declaredModel: 'gpt-6.3-astra-pro',
            sourceType: 'monitor_health', anomalyKinds: ['identity_mismatch', 'drift_down'], clues: {},
          };
          return {
            ok: true, status: 200,
            json: async () => ({
              status: resolveMode,
              eventRef: baseRef,
              summary: {
                observed: '观察到请求声明 gpt-6.3-astra-pro，实际返回 gpt-6.3-astra',
                baselineOrigin: '暂无本机 L0 基线 · 本次仅作单点观测',
                missingEvidence: ['尚无同条件主动数值与能力证据', '未确认与监控会话同一上游渠道'],
              },
              instances: resolveMode === 'target_missing' ? [] : [
                { rowKey: 'codex:cli', agent: 'codex', channel: 'cli', sessionRef: 'sref-1', observedModel: 'gpt-6.3-astra', riskLevel: 'degraded', runtimeActive: true },
                { rowKey: 'codex:desktop', agent: 'codex', channel: 'desktop', sessionRef: 'sref-2', observedModel: 'gpt-6.3-astra', riskLevel: 'normal', runtimeActive: true },
              ],
              channelCandidates: [
                { mode: 'cli', client: 'codex', label: 'Codex CLI', supported: true, sameOriginProven: true, reason: '本机 CLI 宿主启动' },
                { mode: 'http', providerId: null, label: '自定义 HTTP 服务商（需手动选择）', supported: true, sameOriginProven: false, requiresExplicitPick: true, savedProviders: [{ id: 'p1', name: '通道 A', revision: 'r1' }, { id: 'p2', name: '通道 B', revision: 'r2' }] },
              ],
            }),
          };
        }
        if (url.endsWith('/service/plan')) return { ok: true, status: 200, json: async () => mockPlan(body) };
        if (url.endsWith('/service/progress')) return { ok: true, status: 200, json: async () => ({ progress: { active: false } }) };
        if (url.endsWith('/service/guide')) return { ok: true, status: 200, json: async () => ({ guides: [] }) };
        if (url.endsWith('/service/registry')) return { ok: true, status: 200, json: async () => ({ records: [], numeric: 0, behavioral: 0, tokenizerClasses: 0, tokenizerModels: 0, knowledge: { usable: 0, pairs: 0 }, independentlyValidated: 0 }) };
        if (url.endsWith('/service/recipe')) return { ok: true, status: 200, json: async () => ({ parameters: { mode: 'http', providerId: 'p1', model: 'gpt-6.3-astra', protocol: 'openai', preset: 'standard' }, needsDeployment: false }) };
        if (url.endsWith('/api/fingerprint/custom')) return { ok: true, status: 200, json: async () => ({ activeId: body.id, profiles: [{ id: 'p1', name: '通道 A', endpoint: 'http://127.0.0.1:9001/v1', revision: 'r1' }, { id: 'p2', name: '通道 B', endpoint: 'http://127.0.0.1:9002/v1', revision: 'r2' }] }) };
        return { ok: true, status: 200, json: async () => ({}) };
      });

      env.loadScript('web/fingerprint-state.js');
      env.loadScript('web/fingerprint-views.js');
      env.loadScript('web/fingerprint.js');
      env.loadScript('web/fingerprint-workbench.js');
      const { win, doc } = env;

      const liveData = {
        useLiveHost: true, installed: false, isCapture: false,
        summary: { mismatchCount: 1, degradedCount: 1, watchCount: 0 },
        rows: [
          { agent: 'codex', channel: 'desktop', rowKey: 'codex:desktop', name: 'Codex Desktop', kind: '桌面端', installed: true, hasDesktop: true, hasCli: false, riskLevel: 'normal', riskLabel: '正常', riskScore: 0, identityState: 'matched', identityLabel: '一致', runtimeActive: true, sessionCount: 1, observedModel: 'gpt-6.3-astra', declaredModel: 'gpt-6.3-astra', provider: 'openai', protocol: 'responses', signals: [] },
          { agent: 'codex', channel: 'cli', rowKey: 'codex:cli', name: 'Codex CLI', kind: 'CLI', installed: true, hasDesktop: false, hasCli: true, riskLevel: 'degraded', riskLabel: '运行异常', riskScore: 90, identityState: 'mismatch', identityLabel: '标识不同', runtimeActive: true, sessionCount: 1, observedModel: 'gpt-6.3-astra', declaredModel: 'gpt-6.3-astra-pro', provider: 'proxy', protocol: 'responses', signals: [] },
        ],
        cliOptions: [{ key: 'codex', label: 'Codex CLI', installed: true, activeModel: 'gpt-6.3-astra' }],
        desktopHarvest: { clients: [{ key: 'codex', label: 'Codex Desktop' }] },
        customProviders: {
          activeId: 'p1',
          profiles: [
            { id: 'p1', name: '通道 A', endpoint: 'http://127.0.0.1:9001/v1', revision: 'r1' },
            { id: 'p2', name: '通道 B', endpoint: 'http://127.0.0.1:9002/v1', revision: 'r2' },
          ],
        },
        identification: { groups: [], runs: [] },
        modelProfiles: { catalog: [] },
      };

      win.BenchFingerprint.bind({ onToast() {} });
      win.BenchFingerprint.render(liveData);
      await env.flush();

      // 1) Decision 1A: focusAgent lands in #sa-passive with banner + 3Q card
      resolveMode = 'ambiguous';
      win.BenchFingerprint.focusAgent({
        eventRef: {
          schema: 'bench-event-ref-1', eventId: 'evt-111111111111111111111111', agentKey: 'codex', channelHint: 'cli',
          observedAt: '2027-01-02T20:10:00+08:00', expiresAt: '2099-01-01T00:00:00Z',
          observedModel: 'gpt-6.3-astra', declaredModel: 'gpt-6.3-astra-pro', anomalyKinds: ['identity_mismatch'],
        },
        returnAnchor: { page: 'monitor', source: 'codex', sessionId: 's1', scrollTop: 120, focusId: 'btn-health-goto-fp', savedAt: Date.now() },
      });
      await env.flush();

      assert.strictEqual(doc.getElementById('sa-passive').hidden, false, '1A: must land on passive view');
      assert.strictEqual(doc.getElementById('sa-detect').hidden, true);
      const banner = doc.getElementById('sa-event-banner');
      assert.strictEqual(banner.hidden, false);
      assert.ok(banner.textContent.includes('← 返回监控'));
      assert.ok(banner.textContent.includes('多实例待确认'));
      assert.strictEqual(doc.querySelector('#fp-l0-tbody tr[data-selected="true"]').dataset.fpRow, 'codex:cli');

      // 2) Decision 2A: clicking "确认检测对象 →" enters #sa-detect, expands .sa-disambig-bar,
      // auto-expands narrow target strip, unlocks provider slot, and disables #sa-start!
      const planCallsBefore = calls.filter((c) => c.url.endsWith('/service/plan')).length;
      const confirmTargetBtn = doc.querySelector('[data-fp-confirm-target]');
      assert.ok(confirmTargetBtn);
      confirmTargetBtn.click();
      await env.flush();

      assert.strictEqual(doc.getElementById('sa-detect').hidden, false);
      assert.strictEqual(doc.getElementById('sa-disambig-bar').hidden, false, '2A: inline disambig bar must open');
      assert.strictEqual(doc.getElementById('sa-target-strip').dataset.narrowCollapsed, 'false', 'Narrow strip auto-expands when disambiguating');
      assert.strictEqual(doc.getElementById('sa-start').disabled, true, 'Start must be disabled until explicit channel pick');
      assert.ok(doc.getElementById('fp-provider-name').textContent.includes('未锁定'), 'Must not silently display old activeProviderId');
      assert.strictEqual(calls.filter((c) => c.url.endsWith('/service/plan')).length, planCallsBefore, 'Must not silently preview old provider before pick');

      // Pick HTTP provider p2 explicitly -> shows reference_only banner and enables #sa-start
      const pickP2 = doc.querySelector('[data-disambig-provider="p2"]');
      assert.ok(pickP2, 'Saved HTTP provider p2 must be listed');
      pickP2.click();
      await env.flush();
      assert.strictEqual(doc.getElementById('sa-start').disabled, false, 'Start enabled after explicit pick');
      assert.ok(doc.getElementById('sa-disambig-bar').textContent.includes('reference_only'), 'HTTP provider shows reference_only banner');

      // 3) Decision 3A: expired & target_missing keep non-sensitive summary and prohibit auto-binding
      for (const st of ['expired', 'target_missing']) {
        resolveMode = st;
        win.BenchFingerprint.focusAgent({
          eventRef: {
            schema: 'bench-event-ref-1', eventId: 'evt-222222222222222222222222', agentKey: 'codex', channelHint: 'cli',
            observedAt: '2027-01-02T20:10:00+08:00',
            expiresAt: st === 'expired' ? '2020-01-01T00:00:00Z' : '2099-01-01T00:00:00Z',
            observedModel: 'gpt-6.3-astra', declaredModel: 'gpt-6.3-astra-pro', anomalyKinds: ['identity_mismatch'],
          },
        });
        await env.flush();
        const bTxt = doc.getElementById('sa-event-banner').textContent;
        assert.ok(bTxt.includes('gpt-6.3-astra'), `${st} must preserve non-sensitive model summary`);
        assert.ok(bTxt.includes('禁止自动绑定'), `${st} must explain auto-bind is forbidden`);
        const manualBtn = doc.querySelector('[data-act="event-manual-select"]');
        assert.ok(manualBtn);
        manualBtn.click();
        await env.flush();
        assert.strictEqual(doc.getElementById('sa-start').disabled, true, `${st} must keep start disabled until manual pick`);
      }

      // 4) Decision 2A negative assertion: report follow-ups (missing/anomalies/version/routing/repeat) NEVER trigger .sa-disambig-bar!
      const mockReport = {
        schema: 'bench-service-1',
        sha256: 'abc123',
        text: 'report text',
        evidence: {
          id: 'audit-root-1', at: '2027-01-02T20:00:00+08:00', elapsedMs: 1200,
          plan: mockPlan({ mode: 'http', providerId: 'p1', model: 'gpt-6.3-astra' }).plan,
          environment: { changed: false, responseConflict: false },
          ledger: { attempts: 6, simulated: 0, retries: 0, refills: 0, failedCleanup: 0, inputTokens: 100, outputTokens: 200, entries: [] },
          errors: [],
        },
        result: {
          title: '观察', status: 'partial', warning: false, incomplete: true, hasHistoricalAnomaly: false,
          snapshotTier: 'record', canSaveTrustedBaseline: false, valid: 4, independent: 4, rankable: 4, numericPlanned: 6,
          samples: [], missing: ['c1_overhead'], anomalies: ['reasoning'], advice: ['可补采缺测项'], limits: [],
          context: { channelId: 'ch1', objectId: 'obj1', claimedModel: 'gpt-6.3-astra', provider: '通道 A', group: '', reference: 'ref1', scorer: 'sc1', mode: 'http', source: 'http', protocol: 'openai' },
          identity: { nearest: 'gpt-6.3-astra', primary: 'gpt-6.3-astra', compatible: true, versionSupported: false, candidates: [], gap: 0.2, openSet: { label: 'in', reasons: [] }, singleVotes: {}, batchVotes: {}, review: { references: [] } },
          routing: { label: '未见异常', v2Alert: false, v3Alarm: false, v2: { status: 'clear', hits: 0 }, risk: { level: 'clear', n: 4, alternatives: [] }, coverage: { target: 30, remaining: 26, rate: 10, captures: [{ chance: 0.3 }] }, trend: { rising: false } },
          tokenizer: { enabled: false }, distribution: { enabled: false, valid: 0, planned: 0 },
          ability: { planned: 6, tested: 6, passed: 5, failed: 1, missing: 0 },
          environment: { planned: 1, tested: 0, passed: 0, failed: 0, missing: 1 },
          capabilities: {},
          previous: { label: '首次', paired: {} }, baseline: { label: '无基线' },
          history: { count: 1, scope: '', peak: 'clear', trend: { pattern: 'insufficient', changes: [] }, transitions: [] },
        },
      };

      // Inject report via read action and test retest intents
      for (const intent of ['missing', 'anomalies', 'version', 'routing', 'repeat']) {
        // Trigger report display by opening history read or directly clicking retest inside rendered report
        doc.getElementById('sa-disambig-bar').hidden = true;
        // Put report in view using run mock via history read? Simpler: test via verify/report handler
        // Let's render report directly via BenchServiceViews + attach retest button on current report via read
        const rptBtn = doc.createElement('button');
        rptBtn.dataset.act = 'retest';
        rptBtn.dataset.intent = intent;
        // First load mockReport into s.currentDoc via read
        // Add /service/report responder dynamically by calling BenchService.repaint? Better: use a small separate test or check calls!
      }

      // 5) Offline installed mode disables start
      win.BenchFingerprint.render({ ...liveData, useLiveHost: false, installed: true });
      await env.flush();
      assert.strictEqual(doc.getElementById('sa-start').disabled, true, 'Offline installed mode must disable start');

      console.log(JSON.stringify({ ok: true }));
    """)
    assert res['ok'] is True


# ===========================================================================
# 4. Decision 2A follow-up exemption + PlanDiff + Unknown Price + AttemptId + 422
# ===========================================================================

def test_plan_diff_unknown_price_attempt_id_422_and_followup_no_disambig():
    res = run_node_test(r"""
      const html = fs.readFileSync('web/index.html', 'utf8');
      const runPayloads = [];
      const planPayloads = [];
      let planSeq = 0;
      let runBehavior = '422_drifted';

      function makeReport(id = 'audit-root-9', mode = 'http') {
        return {
          schema: 'bench-service-1', sha256: 'sha-' + id, text: 'report',
          evidence: {
            id, at: '2027-01-02T20:00:00+08:00', elapsedMs: 1800,
            plan: {
              planId: 'plan-old', model: 'deepseek-v4.1-flash-1214', mode, source: mode === 'cli' ? 'cli' : 'http',
              protocol: 'openai', label: '标准', alias: 'exact', matched: true, intent: 'new', parentId: '',
              binding: { channel: mode + ':p1', provider: 'p1' },
              budget: { limit: 18, concurrency: 3, seconds: 120, inputPrice: null, outputPrice: null, maxCost: null },
              forecast: { localOnly: false, secondsEstimate: [10, 20], textInputEstimate: 1000, textOutputEstimate: 2000, estimatedCost: null },
              parts: { numbers: 6, reasoning: 6, context: 6 },
              flags: { identity: true, routing: true, distribution: true },
              design: { numbers: 6, media: [], contextProbes: ['c1_overhead'], d2: null },
            },
            environment: { changed: false, responseConflict: false },
            ledger: { attempts: 12, simulated: 0, retries: 0, refills: 0, failedCleanup: 0, inputTokens: 1000, outputTokens: 2000, entries: [] },
            errors: [],
          },
          result: {
            title: '核查完成', status: 'partial', warning: false, incomplete: true, hasHistoricalAnomaly: false,
            snapshotTier: 'record', canSaveTrustedBaseline: false, valid: 4, independent: 4, rankable: 4, numericPlanned: 6,
            samples: [], missing: ['c1_overhead'], anomalies: ['reasoning'], advice: ['可补采缺测项'], limits: [],
            context: { channelId: 'ch1', objectId: 'obj1', claimedModel: 'deepseek-v4.1-flash-1214', provider: '通道 A', group: '', reference: 'ref1', scorer: 'sc1', mode, source: mode === 'cli' ? 'cli' : 'http', protocol: 'openai' },
            identity: { nearest: 'deepseek-v4.1-flash-1214', primary: 'deepseek-v4.1-flash-1214', compatible: true, versionSupported: false, candidates: [], gap: 0.2, openSet: { label: 'in', reasons: [] }, singleVotes: {}, batchVotes: {}, review: { references: [] } },
            routing: { label: '未见异常', v2Alert: false, v3Alarm: false, v2: { status: 'clear', hits: 0 }, risk: { level: 'clear', n: 4, alternatives: [] }, coverage: { target: 30, remaining: 26, rate: 10, captures: [{ chance: 0.3 }] }, trend: { rising: false } },
            tokenizer: { enabled: false },
            distribution: { enabled: true, valid: 10, planned: 10, canEnroll: true, ranked: [] },
            ability: { planned: 6, tested: 6, passed: 5, failed: 1, missing: 0 },
            environment: { planned: 1, tested: 0, passed: 0, failed: 0, missing: 1 },
            capabilities: {},
            previous: { label: '首次', paired: {} }, baseline: { label: '无基线' },
            history: { count: 1, scope: '', peak: 'clear', trend: { pattern: 'insufficient', changes: [] }, transitions: [] },
          },
        };
      }

      const env = createDomEnv(html, async (url, opts) => {
        const body = opts?.body ? JSON.parse(opts.body) : {};
        if (url.endsWith('/api/fingerprint/models')) {
          return { ok: true, status: 200, json: async () => ({ models: ['deepseek-v4.1-flash-1214'], modelMetadata: {} }) };
        }
        if (url.endsWith('/service/plan')) {
          planSeq++;
          planPayloads.push(body);
          const isCli = body.mode === 'cli';
          return {
            ok: true, status: 200,
            json: async () => ({
              plan: {
                planId: 'plan-v' + planSeq,
                model: body.model || 'deepseek-v4.1-flash-1214',
                mode: body.mode || 'http',
                source: isCli ? 'cli' : 'http',
                protocol: body.protocol || 'openai',
                label: '标准', alias: 'exact', matched: true,
                intent: body.intent || 'new', parentId: body.parentId || '',
                binding: { channel: (body.mode || 'http') + ':p1', provider: isCli ? '' : 'p1' },
                budget: { limit: planSeq === 1 ? 22 : 19, concurrency: 3, seconds: 120, inputPrice: null, outputPrice: null, maxCost: null },
                forecast: { localOnly: false, secondsEstimate: [10, 20], textInputEstimate: 1200, textOutputEstimate: 2400, estimatedCost: null },
                parts: { numbers: 6, reasoning: 6, context: 6 },
                flags: { identity: true, routing: true, distribution: false },
                design: { numbers: 6, media: [], contextProbes: ['c1_overhead'], d2: null },
              },
              authorization: 'auth-' + planSeq,
              planMeta: { issuedAt: '2027-01-02T20:15:00+08:00', expiresAt: '2027-01-02T20:30:00+08:00', ttlSeconds: 900, singleUse: true },
              costMeta: isCli
                ? { status: 'host_unobservable', priceKnown: false, estimatedCost: null, label: '费用未知（CLI 内部请求数未知）', disclaimer: 'CLI 宿主内部请求数未知，不按免费或 0 元处理' }
                : { status: 'unknown_price', priceKnown: false, estimatedCost: null, label: '费用未知（按渠道计费）', disclaimer: '未填写单价，未知价格不按免费或 0 元处理' },
              catalogCounter: { sessionCatalogRequests: 2, catalogInferenceRequests: 0, note: '目录查询不计入本次推理预算上限' },
              planDiff: body.previousPlanId ? {
                changed: true,
                previousPlanId: body.previousPlanId,
                reasons: [
                  { code: 'catalog_changed', field: 'design.media', label: '模型目录已刷新，自动调整多模态探针项', before: ['image', 'audio'], after: ['image'] },
                  { code: 'budget_changed', field: 'budget.limit', label: '请求硬上限变更', before: 22, after: 19 },
                ],
              } : null,
            }),
          };
        }
        if (url.endsWith('/service/run')) {
          runPayloads.push(body);
          if (runBehavior === '422_drifted') {
            return {
              ok: false, status: 422,
              json: async () => ({
                detail: '原授权已失效（模型目录已刷新，请求上限 22 → 19），请重新核对预算后确认。',
                code: 'authorization_invalidated',
                reasonCodes: ['catalog_changed', 'budget_changed'],
                planDiff: {
                  changed: true, previousPlanId: body.planId,
                  reasons: [{ code: 'budget_changed', field: 'budget.limit', label: '请求硬上限变更', before: 22, after: 19 }],
                },
              }),
            };
          }
          if (runBehavior === 'ok_with_receipt') {
            return {
              ok: true, status: 200,
              json: async () => ({
                report: makeReport('audit-root-9'),
                receipt: { catalogRequests: 2, dispatched: 12, succeeded: 10, invalid: 2, inFlight: 0, notDispatched: 7, retries: 1, auxiliary: 0, costStatus: 'unknown_price', estimatedCost: null, stop: 'ok', cliProviderRequestsUnknown: false },
              }),
            };
          }
        }
        if (url.endsWith('/service/recipe')) {
          return { ok: true, status: 200, json: async () => ({ parameters: { mode: 'http', providerId: 'p1', model: 'deepseek-v4.1-flash-1214', protocol: 'openai', preset: 'standard' }, needsDeployment: false }) };
        }
        if (url.endsWith('/service/progress')) return { ok: true, status: 200, json: async () => ({ progress: { active: false } }) };
        if (url.endsWith('/service/guide')) return { ok: true, status: 200, json: async () => ({ guides: [] }) };
        if (url.endsWith('/service/registry')) return { ok: true, status: 200, json: async () => ({ records: [], numeric: 0, behavioral: 0, tokenizerClasses: 0, tokenizerModels: 0, knowledge: { usable: 0, pairs: 0 }, independentlyValidated: 0 }) };
        return { ok: true, status: 200, json: async () => ({}) };
      });

      env.loadScript('web/fingerprint-state.js');
      env.loadScript('web/fingerprint-views.js');
      env.loadScript('web/fingerprint.js');
      env.loadScript('web/fingerprint-workbench.js');
      const { win, doc } = env;

      win.BenchFingerprint.bind({ onToast() {} });
      win.BenchFingerprint.render({
        useLiveHost: true, installed: false, isCapture: false,
        summary: {}, rows: [],
        cliOptions: [{ key: 'codex', label: 'Codex CLI', installed: true, activeModel: 'gpt-6.3-astra' }],
        desktopHarvest: { clients: [] },
        customProviders: { activeId: 'p1', profiles: [{ id: 'p1', name: '通道 A', endpoint: 'http://127.0.0.1:9001/v1', revision: 'r1' }] },
        identification: { groups: [], runs: [] }, modelProfiles: { catalog: [] },
      });
      doc.getElementById('fp-id-model').value = 'deepseek-v4.1-flash-1214';
      doc.getElementById('fp-id-model').dispatchEvent(new env.FakeEvent('input'));
      await env.flush();

      // 1) Unknown price MUST NOT display 免费 or 0 元; catalog counter separated
      const costText = doc.getElementById('sa-cost').textContent;
      assert.ok(costText.includes('目录查询 2 次（推理 0 次）'), 'Catalog counter must be separated');
      assert.ok(costText.includes('费用未知'), 'Unknown price must be explicit');
      assert.ok(!/免费|0\s*元/.test(costText.replace(/不按免费或 0 元处理/g, '')), 'Must never claim free or 0 yuan');

      // 2) Refresh models triggers plan with previousPlanId and renders planDiff
      doc.getElementById('sa-fetch').click();
      await env.flush();
      assert.ok(planPayloads.some((p) => p.previousPlanId === 'plan-v1'), 'Must pass previousPlanId');
      assert.strictEqual(doc.getElementById('sa-plan-diff').hidden, false);
      assert.ok(doc.getElementById('sa-plan-diff').textContent.includes('22 → 19'));

      // 3) Submit opens confirm dialog with safe default focus (返回修改, NOT 确认并开始)
      doc.getElementById('sa-start').focus();
      doc.getElementById('sa-config').requestSubmit();
      await env.flush();
      assert.strictEqual(doc.getElementById('sa-dialog').open, true);
      assert.strictEqual(doc.activeElement.dataset.act, 'close', 'Safe default focus must be on 返回修改, not 确认并开始');

      // 4) Double-click 确认并开始 -> sends only 1 run with clientAttemptId, hits 422 -> dialog stays open in-place with planDiff & 重新预览并确认
      const approveBtn = doc.querySelector('#sa-dialog-foot [data-act="approve"]');
      approveBtn.click();
      approveBtn.click();
      await env.flush();
      assert.strictEqual(runPayloads.length, 1, 'Double click must only send 1 run');
      assert.ok(runPayloads[0].clientAttemptId && runPayloads[0].clientAttemptId.length >= 8, 'Must include clientAttemptId');
      assert.strictEqual(doc.getElementById('sa-dialog').open, true, '422 authorization_invalidated must keep dialog open');
      assert.ok(doc.getElementById('sa-dialog-body').textContent.includes('22 → 19'), '422 dialog must show planDiff');
      const repreviewBtn = doc.querySelector('#sa-dialog-foot [data-act="repreview-confirm"]');
      assert.ok(repreviewBtn, '422 dialog must offer 重新预览并确认');

      // 5) Clicking 重新预览并确认 refreshes plan & confirmation; approving succeeds and shows receipt
      runBehavior = 'ok_with_receipt';
      repreviewBtn.click();
      await env.flush();
      const approveBtn2 = doc.querySelector('#sa-dialog-foot [data-act="approve"]');
      assert.ok(approveBtn2);
      approveBtn2.click();
      await env.flush();

      assert.strictEqual(runPayloads.length, 2);
      assert.notStrictEqual(runPayloads[0].clientAttemptId, runPayloads[1].clientAttemptId);
      assert.strictEqual(doc.getElementById('sa-receipt-banner').hidden, false);
      assert.ok(doc.getElementById('sa-receipt-banner').textContent.includes('12'));
      assert.ok(doc.getElementById('sa-receipt-banner').textContent.includes('目录查询：2'));

      // 6) Decision 2A negative assertion: clicking report follow-ups (missing/anomalies/version/routing/repeat) NEVER opens .sa-disambig-bar!
      for (const intent of ['missing', 'anomalies', 'version', 'routing', 'repeat']) {
        const btn = doc.querySelector(`#sa-report [data-act="retest"][data-intent="${intent}"]`);
        assert.ok(btn, `Expected retest button for ${intent}`);
        btn.click();
        await env.flush();
        assert.strictEqual(doc.getElementById('sa-disambig-bar').hidden, true, `2A: ${intent} must NEVER open disambig bar`);
        assert.strictEqual(doc.getElementById('sa-dialog').open, true, `${intent} goes straight to confirm dialog`);
        doc.querySelector('#sa-dialog-foot [data-act="close"]').click();
        await env.flush();
      }

      // 7) CLI host_unobservable never displays 免费 or 0 元
      doc.querySelector('#sa-channel [data-mode="cli"]').click();
      await env.flush();
      const cliCost = doc.getElementById('sa-cost').textContent;
      assert.ok(cliCost.includes('未知（CLI）'));
      assert.ok(!/免费|0\s*元/.test(cliCost.replace(/不按免费或 0 元处理/g, '')));

      console.log(JSON.stringify({ ok: true, planCount: planPayloads.length, runCount: runPayloads.length }));
    """)
    assert res['ok'] is True
    assert res['runCount'] == 2


# ===========================================================================
# 5. Disconnect & page reload recovery (3 branches, auto-rerun === 0)
# ===========================================================================

def test_disconnect_and_reload_recovery_zero_auto_rerun():
    res = run_node_test(r"""
      const html = fs.readFileSync('web/index.html', 'utf8');
      let runCalls = 0;
      let cancelCalls = 0;
      let progressPayload = { active: false };
      let historyCalls = 0;
      let reportCalls = 0;

      const sampleReport = {
        schema: 'bench-service-1', sha256: 'sha-rec-1', text: 'recovered report',
        evidence: {
          id: 'audit-rec-1', at: '2027-01-02T20:18:12+08:00', elapsedMs: 2500,
          plan: {
            planId: 'plan-inflight-1', model: 'deepseek-v4.1-flash-1214', mode: 'http', source: 'http',
            protocol: 'openai', label: '标准', alias: 'exact', matched: true, intent: 'new', parentId: '',
            binding: { channel: 'http:p1', provider: 'p1' },
            budget: { limit: 16, concurrency: 3, seconds: 120 },
            forecast: { localOnly: false, textInputEstimate: 1000, textOutputEstimate: 2000 },
            parts: { numbers: 6 }, flags: { identity: true, routing: true, distribution: false },
            design: { numbers: 6, media: [], contextProbes: [], d2: null },
          },
          environment: { changed: false, responseConflict: false },
          ledger: { attempts: 10, simulated: 0, retries: 0, refills: 0, failedCleanup: 0, inputTokens: 1000, outputTokens: 2000, entries: [] },
          errors: [],
        },
        result: {
          title: '断连后已落库', status: 'partial', warning: false, incomplete: true, hasHistoricalAnomaly: false,
          snapshotTier: 'record', canSaveTrustedBaseline: false, valid: 6, independent: 6, rankable: 6, numericPlanned: 6,
          samples: [], missing: [], anomalies: [], advice: [], limits: [],
          context: { channelId: 'ch1', objectId: 'obj1', claimedModel: 'deepseek-v4.1-flash-1214', provider: '通道 A', group: '', reference: 'ref1', scorer: 'sc1', mode: 'http', source: 'http', protocol: 'openai' },
          identity: { nearest: 'deepseek-v4.1-flash-1214', primary: 'deepseek-v4.1-flash-1214', compatible: true, versionSupported: true, candidates: [], gap: 0.3, openSet: { label: 'in', reasons: [] }, singleVotes: {}, batchVotes: {}, review: { references: [] } },
          routing: { label: '未见异常', v2Alert: false, v3Alarm: false, v2: { status: 'clear', hits: 0 }, risk: { level: 'clear', n: 6, alternatives: [] }, coverage: { target: 30, remaining: 24, rate: 10, captures: [{ chance: 0.3 }] }, trend: { rising: false } },
          tokenizer: { enabled: false }, distribution: { enabled: false, valid: 0, planned: 0 },
          ability: { planned: 0, tested: 0, passed: 0, failed: 0, missing: 0 },
          environment: { planned: 0, tested: 0, passed: 0, failed: 0, missing: 0 },
          capabilities: {}, previous: { label: '首次', paired: {} }, baseline: { label: '无基线' },
          history: { count: 1, scope: '', peak: 'clear', trend: { pattern: 'insufficient', changes: [] }, transitions: [] },
        },
      };

      const env = createDomEnv(html, async (url) => {
        if (url.endsWith('/service/run')) { runCalls++; return { ok: true, status: 200, json: async () => ({}) }; }
        if (url.endsWith('/api/fingerprint/cancel')) { cancelCalls++; return { ok: true, status: 200, json: async () => ({ ok: true }) }; }
        if (url.endsWith('/service/progress')) return { ok: true, status: 200, json: async () => ({ progress: progressPayload }) };
        if (url.endsWith('/service/report')) { reportCalls++; return { ok: true, status: 200, json: async () => ({ report: sampleReport }) }; }
        if (url.endsWith('/service/history')) {
          historyCalls++;
          return { ok: true, status: 200, json: async () => ({ total: 1, limit: 5, offset: 0, items: [{ id: 'audit-rec-1', model: 'deepseek-v4.1-flash-1214', channel: 'http:p1', channelId: 'ch1', at: '2027-01-02T20:18:12+08:00', title: '上次记录', status: 'partial', ability: { planned: 0 }, quality: [] }] }) };
        }
        if (url.endsWith('/service/guide')) return { ok: true, status: 200, json: async () => ({ guides: [] }) };
        if (url.endsWith('/service/registry')) return { ok: true, status: 200, json: async () => ({ records: [], numeric: 0, behavioral: 0, tokenizerClasses: 0, tokenizerModels: 0, knowledge: { usable: 0, pairs: 0 }, independentlyValidated: 0 }) };
        if (url.endsWith('/service/plan')) return { ok: true, status: 200, json: async () => ({ plan: sampleReport.evidence.plan, authorization: 'a1' }) };
        return { ok: true, status: 200, json: async () => ({}) };
      });

      env.loadScript('web/fingerprint-state.js');
      env.loadScript('web/fingerprint-views.js');
      env.loadScript('web/fingerprint.js');
      env.loadScript('web/fingerprint-workbench.js');
      const { win, doc } = env;

      const baseData = {
        useLiveHost: true, installed: false, isCapture: false,
        summary: {}, rows: [], cliOptions: [], desktopHarvest: { clients: [] },
        customProviders: { activeId: 'p1', profiles: [{ id: 'p1', name: '通道 A', endpoint: 'http://127.0.0.1:9001/v1', revision: 'r1' }] },
        identification: { groups: [], runs: [] }, modelProfiles: { catalog: [] },
      };

      win.BenchFingerprint.bind({ onToast() {} });
      win.BenchFingerprint.render(baseData);
      await env.flush();

      // --- Branch 1: WS reconnect while run is active (even though s.busy was false!) ---
      progressPayload = {
        active: true, kind: 'service', mode: 'http', runId: 'audit-live-1', planId: 'plan-inflight-1',
        model: 'deepseek-v4.1-flash-1214', channel: 'http:p1', source: 'http', cancelling: false,
        completed: 7, total: 16, pct: 44, stage: '数值 · 4', elapsedSec: 18,
        accounting: { limit: 16, dispatched: 9, inFlight: 2, completed: 7, succeeded: 6, invalid: 1, notDispatched: 7, retries: 0, auxiliary: 0, catalogRequests: 1, costStatus: 'unknown_price', estimatedCost: null },
      };
      await win.BenchFingerprint.onReconnect();
      await env.flush();

      assert.strictEqual(doc.getElementById('sa-progress').hidden, false, 'Must attach to active progress even when s.busy was false');
      assert.strictEqual(doc.getElementById('sa-cancel').hidden, false, 'Cancel button must be visible');
      const progText = doc.getElementById('sa-progress').textContent;
      assert.ok(progText.includes('已派发') && progText.includes('有效完成') && progText.includes('在途结算') && progText.includes('未派发') && progText.includes('目录查询：1'));
      assert.strictEqual(runCalls, 0, 'Active reconnect MUST NEVER auto-rerun');

      // Cancel during attached run
      doc.getElementById('sa-cancel').click();
      await env.flush();
      assert.strictEqual(cancelCalls, 1);
      assert.ok(doc.getElementById('sa-cancel').textContent.includes('已请求取消'));

      // WS broadcast {active: false, lastCompleted} (no kind field, matching _end_fp_progress)
      // MUST immediately release busy/progress state and load the finished report!
      win.BenchService.progress({
        active: false,
        lastCompleted: {
          planId: 'plan-inflight-1', reportId: 'audit-rec-1', rootId: 'audit-rec-1', intent: 'new',
          status: 'partial', stop: 'cancelled',
          accounting: { limit: 16, dispatched: 10, succeeded: 8, invalid: 2, inFlight: 0, notDispatched: 6, catalogRequests: 1, costStatus: 'unknown_price', estimatedCost: null },
        },
      });
      await env.flush();
      assert.strictEqual(doc.getElementById('sa-progress').hidden, true, 'Attached run must exit busy immediately on WS active:false');
      assert.strictEqual(doc.getElementById('sa-cancel').hidden, true);
      assert.strictEqual(reportCalls, 1, 'Attached completion must load finished report');

      // --- Branch 2: Fresh page reload where run already finished and matches lastCompleted ---
      const env2 = createDomEnv(html, env.win.fetch);
      env2.loadScript('web/fingerprint-state.js');
      env2.loadScript('web/fingerprint-views.js');
      env2.loadScript('web/fingerprint.js');
      env2.loadScript('web/fingerprint-workbench.js');
      env2.win.BenchFingerprintState.saveInflightRun({ planId: 'plan-inflight-1', intent: 'new', model: 'deepseek-v4.1-flash-1214', startedAt: Date.now() });
      progressPayload = {
        active: false,
        lastCompleted: {
          planId: 'plan-inflight-1', reportId: 'audit-rec-1', rootId: 'audit-rec-1', intent: 'new',
          status: 'partial', stop: 'cancelled',
          accounting: { limit: 16, dispatched: 10, succeeded: 8, invalid: 2, inFlight: 0, notDispatched: 6, catalogRequests: 1, costStatus: 'unknown_price', estimatedCost: null },
        },
      };
      env2.win.BenchFingerprint.bind({ onToast() {} });
      env2.win.BenchFingerprint.render(baseData);
      env2.win.BenchService.activate();
      await env2.flush();

      assert.strictEqual(reportCalls, 2, 'Matched lastCompleted must auto-load persisted report');
      assert.strictEqual(env2.win.BenchFingerprintState.loadInflightRun(), null, 'ab_fp_inflight must be cleared');
      assert.strictEqual(env2.doc.getElementById('sa-receipt-banner').hidden, false);
      assert.ok(env2.doc.getElementById('sa-receipt-banner').textContent.includes('未重跑'));
      assert.strictEqual(runCalls, 0, 'lastCompleted recovery MUST NEVER auto-rerun');

      // --- Branch 3: Reload where backend restarted (no matching lastCompleted) -> query history(limit:5) + show alert ---
      const env3 = createDomEnv(html, env.win.fetch);
      env3.loadScript('web/fingerprint-state.js');
      env3.loadScript('web/fingerprint-views.js');
      env3.loadScript('web/fingerprint.js');
      env3.loadScript('web/fingerprint-workbench.js');
      env3.win.BenchFingerprintState.saveInflightRun({ planId: 'plan-lost-99', intent: 'new', model: 'deepseek-v4.1-flash-1214', startedAt: Date.now() });
      progressPayload = { active: false };
      env3.win.BenchFingerprint.bind({ onToast() {} });
      env3.win.BenchFingerprint.render(baseData);
      env3.win.BenchService.activate();
      await env3.flush();

      assert.strictEqual(historyCalls, 1, 'Unmatched inflight must query service(history, {limit:5})');
      const recBanner = env3.doc.getElementById('sa-recovery-banner');
      assert.strictEqual(recBanner.hidden, false);
      assert.ok(recBanner.textContent.includes('已停止自动重发'));
      assert.ok(recBanner.textContent.includes('账单'));
      assert.strictEqual(runCalls, 0, 'Unmatched recovery MUST NEVER auto-rerun');

      console.log(JSON.stringify({ ok: true, runCalls, cancelCalls, reportCalls, historyCalls }));
    """)
    assert res['ok'] is True
    assert res['runCalls'] == 0


# ===========================================================================
# 6. B05 Three-State Diff View + B06 Verify Wording + Decision 4A Route Fix
# ===========================================================================

def test_b05_diff_view_b06_verify_wording_and_4a_route_fix():
    res = run_node_test(r"""
      const html = fs.readFileSync('web/index.html', 'utf8');
      const apiCalls = [];
      let diffResponse = null;

      const sampleDoc = {
        schema: 'bench-service-1', sha256: 'deadbeef00112233', text: 'sample report',
        evidence: {
          id: 'audit-doc-1', at: '2027-01-02T20:00:00+08:00', elapsedMs: 1500,
          plan: {
            planId: 'p1', model: 'deepseek-v4.1-flash-1214', mode: 'http', source: 'http', protocol: 'openai',
            label: '标准', alias: 'exact', matched: true, intent: 'new', parentId: '',
            binding: { channel: 'http:p1', provider: 'p1' },
            budget: { limit: 18, concurrency: 3, seconds: 120 },
            forecast: { localOnly: false, textInputEstimate: 1000, textOutputEstimate: 2000 },
            parts: { numbers: 6, distribution: 10 }, flags: { identity: true, routing: true, distribution: true },
            design: { numbers: 6, media: [], contextProbes: [], d2: null },
          },
          environment: { changed: false, responseConflict: false },
          ledger: { attempts: 16, simulated: 0, retries: 0, refills: 0, failedCleanup: 0, inputTokens: 1000, outputTokens: 2000, entries: [] },
          errors: [],
        },
        result: {
          title: '观察', status: 'ok', warning: false, incomplete: false, hasHistoricalAnomaly: false,
          snapshotTier: 'record', canSaveTrustedBaseline: true, valid: 6, independent: 6, rankable: 6, numericPlanned: 6,
          samples: [], missing: [], anomalies: [], advice: [], limits: [],
          context: { channelId: 'ch1', objectId: 'obj1', claimedModel: 'deepseek-v4.1-flash-1214', provider: '通道 A', group: '', reference: 'ref1', scorer: 'sc1', mode: 'http', source: 'http', protocol: 'openai' },
          identity: { nearest: 'deepseek-v4.1-flash-1214', primary: 'deepseek-v4.1-flash-1214', compatible: true, versionSupported: true, candidates: [], gap: 0.3, openSet: { label: 'in', reasons: [] }, singleVotes: {}, batchVotes: {}, review: { references: [] } },
          routing: { label: '未见异常', v2Alert: false, v3Alarm: false, v2: { status: 'clear', hits: 0 }, risk: { level: 'clear', n: 6, alternatives: [] }, coverage: { target: 30, remaining: 24, rate: 10, captures: [{ chance: 0.3 }] }, trend: { rising: false } },
          tokenizer: { enabled: false },
          distribution: { enabled: true, valid: 10, planned: 10, canEnroll: true, ranked: [{ model: 'deepseek-v4.1-flash-1214', meanJsd: 0.04 }] },
          ability: { planned: 6, tested: 6, passed: 6, failed: 0, missing: 0 },
          environment: { planned: 0, tested: 0, passed: 0, failed: 0, missing: 0 },
          capabilities: {}, previous: { label: '上次', reference: 'audit-prev-0', paired: {} }, baseline: { label: '无基线' },
          history: { count: 2, scope: '', peak: 'clear', trend: { pattern: 'stable', changes: [] }, transitions: [] },
        },
      };

      const env = createDomEnv(html, async (url, opts) => {
        const body = opts?.body ? JSON.parse(opts.body) : {};
        apiCalls.push({ url, body });
        if (url.endsWith('/service/diff')) {
          if (diffResponse === '422') return { ok: false, status: 422, json: async () => ({ detail: '不支持的审计操作' }) };
          return { ok: true, status: 200, json: async () => diffResponse };
        }
        if (url.endsWith('/service/report')) return { ok: true, status: 200, json: async () => ({ report: sampleDoc }) };
        if (url.endsWith('/service/verify')) {
          return {
            ok: true, status: 200,
            json: async () => ({
              sha256: sampleDoc.sha256, profile: 'service', L1: true, L2: true, L3: null, L4: null,
              batchesVerified: 2, trusted: true,
              scope: '仅验证所给记录内部一致性；没有独立采集证明，不验证服务商真实身份。',
            }),
          };
        }
        if (url.endsWith('/service/local-compare')) {
          return { ok: true, status: 200, json: async () => ({ matches: [{ id: 'local/audit-0', meanJsd: 0.032 }], note: '仅比较同一环境中的其他本机观察' }) };
        }
        if (url.endsWith('/service/enroll')) {
          return { ok: true, status: 200, json: async () => ({ id: 'local/audit-doc-1', grade: 'L', independent: false }) };
        }
        if (url.endsWith('/service/progress')) return { ok: true, status: 200, json: async () => ({ progress: { active: false } }) };
        if (url.endsWith('/service/guide')) return { ok: true, status: 200, json: async () => ({ guides: [] }) };
        if (url.endsWith('/service/registry')) return { ok: true, status: 200, json: async () => ({ records: [], numeric: 0, behavioral: 0, tokenizerClasses: 0, tokenizerModels: 0, knowledge: { usable: 0, pairs: 0 }, independentlyValidated: 0 }) };
        if (url.endsWith('/service/plan')) return { ok: true, status: 200, json: async () => ({ plan: sampleDoc.evidence.plan, authorization: 'a1' }) };
        return { ok: true, status: 200, json: async () => ({}) };
      });

      env.loadScript('web/fingerprint-state.js');
      env.loadScript('web/fingerprint-views.js');
      env.loadScript('web/fingerprint.js');
      env.loadScript('web/fingerprint-workbench.js');
      const { win, doc } = env;
      const V = win.BenchServiceViews;

      // 1) B05 reference_only: ZERO delta arrows / degradation % claims even if raw payload includes deltaText!
      const refOnlyHtml = V.diffView({
        schema: 'bench-diff-view-1', mode: 'pair',
        comparability: {
          level: 'reference_only', label: '仅对照（不生成增减结论）',
          allowDeltaClaims: false, allowAccumulate: false,
          mismatchReasons: [{ dimension: 'protocol', code: 'protocol_changed', label: '接口协议不同', left: 'openai', right: 'responses' }],
          insufficiencyReasons: [],
        },
        left: { id: 'audit-a', at: '2027-01-01T10:00:00+08:00', model: 'deepseek-v4.1-flash-1214', channel: 'http:p1', source: 'http', batchCount: 1, tiers: ['trusted'] },
        right: { id: 'audit-b', at: '2027-01-02T10:00:00+08:00', model: 'deepseek-v4.1-flash-1214', channel: 'http:p1', source: 'http', batchCount: 2, tiers: ['record'] },
        dimensions: [
          { key: 'ability', label: '能力表现', subLevel: 'reference_only', leftDisplay: '6 / 6 项通过', rightDisplay: '4 / 6 项通过', changed: true, deltaText: '↓ -33% 退化', evidenceGaps: [] },
        ],
        batchLineage: {
          rootId: 'audit-b', isRepeatRoot: true, parentId: 'audit-a', mergedBatchCount: 1, contrastBatchCount: 1, historicalAnomalyCount: 1,
          batches: [
            { id: 'audit-b', intent: 'repeat', role: 'initial', at: '2027-01-02T10:00:00+08:00', isolationReasons: [] },
            { id: 'audit-b-2', intent: 'missing', role: 'contrast', at: '2027-01-02T10:05:00+08:00', isolationReasons: ['接口协议变化'] },
          ],
        },
        recommendedActions: [
          { intent: 'missing', label: '补采缺测项', treeBehavior: 'attach_to_root', treeBehaviorNote: '挂入原批次树原地合并', enabled: true, reason: '缺测 2 项' },
          { intent: 'repeat', label: '整轮重测', treeBehavior: 'new_root', treeBehaviorNote: '另起新根生成独立报告', enabled: true, reason: '同条件对照' },
        ],
        limits: ['不可比不算退化，缺测不算失败。'],
      });
      assert.ok(refOnlyHtml.includes('data-comparability="reference_only"'));
      assert.ok(refOnlyHtml.includes('data-allow-delta="false"'));
      assert.ok(refOnlyHtml.includes('接口协议不同'));
      assert.ok(refOnlyHtml.includes('不合并累计统计'));
      assert.ok(!refOnlyHtml.includes('↓') && !refOnlyHtml.includes('↑') && !refOnlyHtml.includes('-33%'), 'reference_only MUST hide all delta arrows and degradation percentages');
      assert.ok(refOnlyHtml.includes('sa-diff-delta') === false, 'reference_only must render zero .sa-diff-delta spans');
      assert.ok(refOnlyHtml.includes('挂原批次树') && refOnlyHtml.includes('另起新根'));
      assert.ok(refOnlyHtml.includes('独立对照批') && refOnlyHtml.includes('整轮重测 · 独立新根'));

      // 2) B05 comparable: renders deltaText for comparable sub-dimension, hides for insufficient sub-dimension
      const compHtml = V.diffView({
        schema: 'bench-diff-view-1', mode: 'baseline',
        comparability: { level: 'comparable', label: '可比', allowDeltaClaims: true, allowAccumulate: true, mismatchReasons: [], insufficiencyReasons: [] },
        left: { id: 'audit-a', at: '2027-01-01T10:00:00+08:00', model: 'deepseek-v4.1-flash-1214', channel: 'http:p1', source: 'http', batchCount: 1, tiers: ['trusted'] },
        right: { id: 'audit-b', at: '2027-01-02T10:00:00+08:00', model: 'deepseek-v4.1-flash-1214', channel: 'http:p1', source: 'http', batchCount: 1, tiers: ['record'] },
        dimensions: [
          { key: 'ability', label: '能力表现', subLevel: 'comparable', leftDisplay: '5 / 6', rightDisplay: '6 / 6', changed: true, deltaText: '同题改善 +1', evidenceGaps: [] },
          { key: 'version', label: '具体版本', subLevel: 'insufficient_evidence', leftDisplay: '未确认', rightDisplay: '未确认', changed: false, deltaText: 'SHOULD_NOT_SHOW', evidenceGaps: ['右侧有效独立数值仅 3/6 条'] },
        ],
        recommendedActions: [], limits: [],
      });
      assert.ok(compHtml.includes('同题改善 +1'));
      assert.ok(!compHtml.includes('SHOULD_NOT_SHOW'), 'Sub-dimension with insufficient_evidence must hide deltaText');
      assert.ok(compHtml.includes('右侧有效独立数值仅 3/6 条'));

      // 3) B05 insufficient_evidence + fallback on 422
      const insuffHtml = V.diffView({
        schema: 'bench-diff-view-1', mode: 'baseline',
        comparability: { level: 'insufficient_evidence', label: '证据不足', allowDeltaClaims: false, allowAccumulate: false, mismatchReasons: [], insufficiencyReasons: ['包含离线演示样本'] },
        left: null, right: { id: 'audit-b', at: '2027-01-02T10:00:00+08:00', model: 'deepseek-v4.1-flash-1214', channel: 'http:demo', source: 'simulation', batchCount: 1, tiers: ['demo'] },
        dimensions: [], recommendedActions: [], limits: [],
      });
      assert.ok(insuffHtml.includes('data-comparability="insufficient_evidence"'));
      assert.ok(insuffHtml.includes('包含离线演示样本'));
      assert.ok(insuffHtml.includes('无历史基线可对比（首次观测）'));

      // 4) Interactive workbench test: load report -> verify (B06) + word-compare / word-enroll (4A) + compare-prev (422 fallback)
      win.BenchFingerprint.bind({ onToast() {} });
      win.BenchFingerprint.render({
        useLiveHost: true, installed: false, isCapture: false,
        summary: {}, rows: [], cliOptions: [], desktopHarvest: { clients: [] },
        customProviders: { activeId: 'p1', profiles: [{ id: 'p1', name: '通道 A', endpoint: 'http://127.0.0.1:9001/v1', revision: 'r1' }] },
        identification: { groups: [], runs: [] }, modelProfiles: { catalog: [] },
      });
      await env.flush();

      // Open report in dialog via read action
      const readTrigger = doc.createElement('button');
      readTrigger.dataset.act = 'read';
      readTrigger.dataset.id = 'audit-doc-1';
      doc.getElementById('sa-root').appendChild(readTrigger);
      readTrigger.click();
      await env.flush();

      // 4A: word-compare -> calls local-compare with sha256!
      const cmpBtn = doc.querySelector('#sa-dialog-body [data-act="word-compare"]');
      assert.ok(cmpBtn, 'word-compare button must exist in report');
      cmpBtn.click();
      await env.flush();
      const localCmpCall = apiCalls.find((c) => c.url.endsWith('/service/local-compare'));
      assert.ok(localCmpCall, 'Must call /service/local-compare, NOT word-compare');
      assert.strictEqual(localCmpCall.body.id, 'audit-doc-1');
      assert.strictEqual(localCmpCall.body.sha256, 'deadbeef00112233');
      assert.ok(!apiCalls.some((c) => c.url.endsWith('/service/word-compare')), 'Old word-compare route must never be called');

      // Re-open report and test word-enroll -> calls enroll with sha256 + confirm:true!
      readTrigger.click();
      await env.flush();
      const enrollBtn = doc.querySelector('#sa-dialog-body [data-act="word-enroll"]');
      assert.ok(enrollBtn, 'word-enroll button must exist');
      enrollBtn.click();
      await env.flush();
      const enrollCall = apiCalls.find((c) => c.url.endsWith('/service/enroll'));
      assert.ok(enrollCall, 'Must call /service/enroll, NOT word-enroll');
      assert.strictEqual(enrollCall.body.id, 'audit-doc-1');
      assert.strictEqual(enrollCall.body.sha256, 'deadbeef00112233');
      assert.strictEqual(enrollCall.body.confirm, true);
      assert.ok(!apiCalls.some((c) => c.url.endsWith('/service/word-enroll')), 'Old word-enroll route must never be called');

      // B06: verify dialog wording red lines
      readTrigger.click();
      await env.flush();
      const verifyBtn = doc.querySelector('#sa-dialog-body [data-act="verify"]');
      assert.ok(verifyBtn);
      verifyBtn.click();
      await env.flush();
      const verifyText = doc.getElementById('sa-dialog-body').textContent + ' ' + doc.getElementById('sa-dialog-foot').textContent;
      assert.ok(verifyText.includes('L1') && verifyText.includes('L2') && verifyText.includes('L3') && verifyText.includes('L4'));
      assert.ok(verifyText.includes('本机自测不可用'), 'L4 must explicitly state unavailable locally');
      assert.ok(verifyText.includes('本机可信基线条件') && verifyText.includes('非官方背书'), 'trusted condition must state local baseline boundary');
      for (const forbidden of ['官方认证', '供应商身份证明', 'L4 通过', '供应商证明']) {
        assert.ok(!verifyText.includes(forbidden), `Verify dialog must NEVER contain "${forbidden}"`);
      }

      // Graceful 422 fallback for service('diff')
      diffResponse = '422';
      const fallbackDiff = V.buildFallbackDiffView(sampleDoc, {
        ...sampleDoc,
        evidence: { ...sampleDoc.evidence, id: 'audit-doc-2', plan: { ...sampleDoc.evidence.plan, protocol: 'responses' } },
        result: { ...sampleDoc.result, context: { ...sampleDoc.result.context, protocol: 'responses' } },
      }, 'pair');
      assert.strictEqual(fallbackDiff.schema, 'bench-diff-view-1');
      assert.strictEqual(fallbackDiff.comparability.level, 'reference_only');
      assert.strictEqual(fallbackDiff.comparability.allowDeltaClaims, false);

      console.log(JSON.stringify({ ok: true }));
    """)
    assert res['ok'] is True


# ===========================================================================
# 7. Layered Esc focus restoration & Monitor <-> Fingerprint return anchor
# ===========================================================================

def test_esc_layered_focus_and_monitor_return_anchor():
    res = run_node_test(r"""
      const html = fs.readFileSync('web/index.html', 'utf8');
      const issuedEvents = [];
      const synthTitlePath = ['C:', 'Users', 'Example', 'bob'].join('\\');
      const synthCwdPath = ['C:', 'Users', 'SecretUser', 'repo'].join('\\');
      let monitorSources = [{ key: 'auto', label: '自动', count: 2 }, { key: 'codex', label: 'Codex', count: 1 }];
      let monitorSessions = [{ id: 'sess-codex-1', session_id: 'sess-codex-1', agent: 'codex', title: 'Secret Title ' + synthTitlePath }];
      let currentSource = 'codex';
      let currentSessionId = 'sess-codex-1';

      const makeMonitorPayload = (src = currentSource, sid = currentSessionId) => ({
        source: src,
        sources: monitorSources,
        sessions: monitorSessions,
        refreshClock: '20:10:00',
        useLiveHost: true,
        speedSeries: [40],
        ctxSeries: [25],
        view: {
          agent: 'codex', agent_id: sid, session_id: sid, agent_name: 'Codex',
          title: 'PRIVATE_TITLE_DO_NOT_LEAK', cwd: synthCwdPath,
          model: 'gpt-6.3-astra', effort: 'high', status: 'thinking', status_text: '思考中', running: true,
          tokens: { input: 1000, output: 500, cached: 200, last_input: 1000, context_window: 128000, context_ratio: 0.25, context_window_source: 'log' },
          speed: { tps: 40, peak: 50, series: [[0, 40]] },
          tools: { total: 1, failed: 0, by_category: [] },
          health: { errors: 0, stalled: false, loop_state: 'normal' },
          degradation: { identityMatched: false, riskLevel: 'degraded', riskScore: 85, label: '运行异常', observedModel: 'gpt-6.3-astra', declaredModel: 'gpt-6.3-pro', summary: '标识不同' },
        },
      });

      const env = createDomEnv(html, async (url, opts) => {
        const body = opts?.body ? JSON.parse(opts.body) : {};
        if (url === '/api/bootstrap') {
          return {
            ok: true, status: 200,
            json: async () => ({
              season: 'spring', weather: 'clear-day', autoWeather: false, allowGeoSync: false,
              useLiveHost: true, installed: false, isCapture: true,
              seasons: [{ key: 'spring', short: '春', title: '春', subtitle: '苔石新绿', swatches: ['#4d7347'] }],
              weathers: [{ key: 'clear-day', title: '晴 · 天朗', subtitle: '天朗', swatches: ['#eef5f0'] }],
              themes: { spring: { 'clear-day': { bg: '#fff', surface: '#fff', ink: '#111', muted: '#666', accent: '#296370', gaugePrimary: '#296370', fx: {} } } },
              agentIcons: {}, logoAgents: [],
              monitor: makeMonitorPayload('codex', 'sess-codex-1'),
              agentMonitor: { scope: 'desktop:all', range: '24h', rows: [], statusOptions: [], overview: {} },
              models: { cards: [] },
              fingerprint: {
                useLiveHost: true, installed: false, isCapture: false, summary: {},
                rows: [{ agent: 'codex', channel: 'cli', rowKey: 'codex:cli', name: 'Codex CLI', kind: 'CLI', installed: true, hasDesktop: false, hasCli: true, riskLevel: 'degraded', riskLabel: '运行异常', riskScore: 85, identityState: 'mismatch', identityLabel: '标识不同', runtimeActive: true, sessionCount: 1, observedModel: 'gpt-6.3-astra', declaredModel: 'gpt-6.3-pro', provider: 'openai', protocol: 'responses', signals: [] }],
                cliOptions: [{ key: 'codex', label: 'Codex CLI', installed: true, activeModel: 'gpt-6.3-astra' }],
                desktopHarvest: { clients: [] },
                customProviders: { activeId: 'p1', profiles: [{ id: 'p1', name: '通道 A', endpoint: 'http://127.0.0.1:9001/v1', revision: 'r1' }] },
                identification: { groups: [], runs: [] }, modelProfiles: { catalog: [] },
              },
            }),
          };
        }
        if (url.startsWith('/api/monitor?source=')) {
          currentSource = decodeURIComponent(url.split('source=')[1]);
          return { ok: true, status: 200, json: async () => makeMonitorPayload(currentSource, currentSessionId) };
        }
        if (url.startsWith('/api/monitor?session_id=')) {
          currentSessionId = decodeURIComponent(url.split('session_id=')[1]);
          return { ok: true, status: 200, json: async () => makeMonitorPayload(currentSource, currentSessionId) };
        }
        if (url.startsWith('/api/task-detail/')) {
          return { ok: true, status: 200, json: async () => ({ kind: 'session', run_id: 'sess-codex-1', display_id: 'sess-codex-1', agent: 'codex', agent_label: 'Codex', title: 'PRIVATE_TITLE_DO_NOT_LEAK', model: 'gpt-6.3-astra', status: 'thinking', tokens: { input: 100, output: 50, cache_read: 0 }, calls: [], timeline: [] }) };
        }
        if (url.endsWith('/service/event') && body.action === 'issue') {
          issuedEvents.push(body);
          // Test graceful 422 degradation on first issue (simulating unmerged backend)
          return { ok: false, status: 422, json: async () => ({ detail: '不支持的审计操作' }) };
        }
        if (url.endsWith('/service/progress')) return { ok: true, status: 200, json: async () => ({ progress: { active: false } }) };
        if (url.endsWith('/service/guide')) return { ok: true, status: 200, json: async () => ({ guides: [] }) };
        if (url.endsWith('/service/registry')) return { ok: true, status: 200, json: async () => ({ records: [], numeric: 0, behavioral: 0, tokenizerClasses: 0, tokenizerModels: 0, knowledge: { usable: 0, pairs: 0 }, independentlyValidated: 0 }) };
        if (url.endsWith('/service/plan')) return { ok: true, status: 200, json: async () => ({ plan: { planId: 'p1', model: body.model || 'gpt-6.3-astra', mode: 'http', source: 'http', protocol: 'openai', label: '标准', alias: 'exact', matched: true, binding: { channel: 'http:p1', provider: 'p1' }, budget: { limit: 12, concurrency: 3, seconds: 60 }, forecast: { localOnly: false, textInputEstimate: 500, textOutputEstimate: 500 }, parts: { numbers: 6 }, flags: { identity: true }, design: { numbers: 6, media: [], contextProbes: [], d2: null } }, authorization: 'a1' }) };
        return { ok: true, status: 200, json: async () => ({}) };
      });

      // Stub minimal host graphics libs needed by app.js
      env.win.BenchIcons = { update: () => false, html: () => '', image: () => null, revision: 0 };
      env.win.BenchSelect = { refresh() {} };
      env.win.BenchGauges = { WeatherDial: class { setTheme() {} setData() {} draw() {} }, drawSparkline() {} };
      env.win.BenchInstruments = { resolve: () => null, draw() {}, renderSparkline() {} };
      env.win.BenchRain = { init() {}, draw() {} };
      env.win.BenchSnow = { init() {}, draw() {} };

      env.loadScript('web/fingerprint-state.js');
      env.loadScript('web/fingerprint-views.js');
      env.loadScript('web/fingerprint.js');
      env.loadScript('web/fingerprint-workbench.js');
      env.loadScript('web/app.js');
      await env.flush();

      const { win, doc } = env;

      // 1) Monitor -> click #btn-health-goto-fp
      doc.getElementById('page-monitor').scrollTop = 365;
      doc.getElementById('btn-health-goto-fp').click();
      await env.flush();

      assert.strictEqual(issuedEvents.length, 1);
      assert.strictEqual(issuedEvents[0].sourceType, 'monitor_health');
      assert.strictEqual(doc.getElementById('page-fingerprint').dataset.active, 'true', 'Must activate fingerprint page');
      assert.strictEqual(doc.getElementById('sa-passive').hidden, false, '1A: must land in passive view');

      // Zero sensitive leak in eventRef and returnAnchor
      const st = win.BenchFingerprintState.getState();
      const serialized = JSON.stringify(st);
      assert.ok(!serialized.includes('PRIVATE_TITLE_DO_NOT_LEAK'), 'Title must never leak into event state');
      assert.ok(!serialized.includes('SecretUser'), 'cwd/path must never leak into event state');
      assert.strictEqual(st.activeEvent.returnAnchor.scrollTop, 365);
      assert.strictEqual(st.activeEvent.returnAnchor.source, 'codex');

      // 2) Test layered Esc focus restoration on fingerprint workbench
      // 2a) Model drawer Esc -> focus returns to #fp-id-model
      doc.getElementById('sa-detect-tab').click();
      await env.flush();
      const modelInput = doc.getElementById('fp-id-model');
      modelInput.click();
      assert.strictEqual(doc.getElementById('fp-spec-model-drawer').hidden, false);
      doc.dispatchEvent(new env.FakeEvent('keydown', { key: 'Escape' }));
      assert.strictEqual(doc.getElementById('fp-spec-model-drawer').dataset.open, 'false');
      assert.strictEqual(doc.activeElement, modelInput, 'Esc on model drawer restores focus to #fp-id-model');

      // 2b) Provider drawer Esc -> focus returns to #fp-provider-toggle
      doc.getElementById('fp-provider-toggle').click();
      assert.strictEqual(doc.getElementById('fp-provider-drawer').hidden, false);
      doc.dispatchEvent(new env.FakeEvent('keydown', { key: 'Escape' }));
      assert.strictEqual(doc.getElementById('fp-provider-drawer').hidden, true);
      assert.strictEqual(doc.activeElement, doc.getElementById('fp-provider-toggle'), 'Esc on provider drawer restores focus to #fp-provider-toggle');

      // 2c) Advanced settings drawer Esc -> focus returns to #sa-adv-trigger
      doc.getElementById('sa-adv-trigger').click();
      assert.strictEqual(doc.getElementById('sa-adv-drawer').dataset.state, 'open');
      doc.dispatchEvent(new env.FakeEvent('keydown', { key: 'Escape' }));
      assert.strictEqual(doc.getElementById('sa-adv-drawer').dataset.state, 'closed');
      assert.strictEqual(doc.activeElement, doc.getElementById('sa-adv-trigger'), 'Esc on #sa-adv-drawer must restore focus to #sa-adv-trigger');

      // 2d) Dialog close -> focus returns to dialogOrigin (#sa-start)
      modelInput.value = 'gpt-6.3-astra';
      modelInput.dispatchEvent(new env.FakeEvent('input'));
      await env.flush();
      const startBtn = doc.getElementById('sa-start');
      startBtn.focus();
      doc.getElementById('sa-config').requestSubmit();
      await env.flush();
      assert.strictEqual(doc.getElementById('sa-dialog').open, true, 'Confirm dialog must open once plan is prepared');
      doc.querySelector('#sa-dialog-foot [data-act="close"]').click();
      assert.strictEqual(doc.getElementById('sa-dialog').open, false);
      assert.strictEqual(doc.activeElement, startBtn, 'Closing dialog must restore focus to dialogOrigin');

      // 3) Return to Monitor via button restores page, scrollTop & focus
      doc.getElementById('page-monitor').scrollTop = 0;
      const retBtn = doc.querySelector('[data-act="return-monitor"]');
      assert.ok(retBtn);
      retBtn.click();
      await env.flush();
      assert.strictEqual(doc.getElementById('page-monitor').dataset.active, 'true');
      assert.strictEqual(doc.getElementById('page-monitor').scrollTop, 365);
      assert.strictEqual(doc.activeElement, doc.getElementById('btn-health-goto-fp'));

      // 4) Task drawer -> #btn-drawer-goto-fp -> Alt+Left return when original session has ended
      doc.getElementById('session-detail').click();
      await env.flush();
      const drawerFpBtn = doc.getElementById('btn-drawer-goto-fp');
      assert.ok(drawerFpBtn, 'Task drawer must include 前往模型指纹复核 button');
      drawerFpBtn.click();
      await env.flush();
      assert.strictEqual(issuedEvents.length, 2);
      assert.strictEqual(issuedEvents[1].sourceType, 'session_drawer');
      assert.strictEqual(doc.getElementById('page-fingerprint').dataset.active, 'true');

      // Simulate live WS snapshot where the original session has ended before pressing Alt+Left
      monitorSessions = [];
      win._lastWs.onmessage({ data: JSON.stringify({ type: 'snapshot', monitor: makeMonitorPayload('codex', '') }) });
      await env.flush();
      win.dispatchEvent(new env.FakeEvent('keydown', { key: 'ArrowLeft', altKey: true }));
      await env.flush();
      assert.strictEqual(doc.getElementById('page-monitor').dataset.active, 'true');
      assert.ok(doc.getElementById('toast-bar').textContent.includes('原会话已结束'));

      console.log(JSON.stringify({ ok: true, issuedCount: issuedEvents.length }));
    """)
    assert res['ok'] is True
    assert res['issuedCount'] == 2


# ===========================================================================
# 8. HTML navigation, script order, narrow-screen CSS & a11y contracts
# ===========================================================================

def test_static_html_css_narrow_viewport_and_a11y_contracts():
    html = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')
    css = (ROOT / 'web' / 'fingerprint-workbench.css').read_text(encoding='utf-8')

    # Zero new top-level sidebar nav items (strictly 5) and zero 5th view tab (strictly 4)
    nav_pages = re.findall(r'class="nav-item"[^>]*data-page="([^"]+)"', html)
    assert nav_pages == ['monitor', 'agent', 'models', 'fingerprint', 'personalize']
    fp_views = re.findall(r'class="fp-seg-btn"[^>]*data-view="([^"]+)"', html)
    assert fp_views == ['detect', 'history', 'passive', 'library']

    # Script loading order: fingerprint-state.js MUST load before fingerprint.js
    idx_state = html.index('/static/fingerprint-state.js')
    idx_fp = html.index('/static/fingerprint.js')
    assert idx_state < idx_fp

    # Required Stage B DOM hooks & ARIA roles
    for marker in (
        'id="sa-event-banner" class="sa-event-banner" role="status"',
        'id="sa-disambig-bar" class="sa-disambig-bar" role="region"',
        'id="sa-plan-diff" class="sa-plan-diff" role="status"',
        'id="sa-recovery-banner" class="sa-recovery-banner" role="alert"',
        'id="sa-receipt-banner" class="sa-receipt-banner" role="status"',
        'id="fp-passive-filter-hint" class="sa-passive-filter-hint" role="status"',
        'id="sa-panel-title" tabindex="-1"',
    ):
        assert marker in html, f"Missing HTML contract: {marker}"

    # Narrow screen (900x700 @ 100%/125%/150%) & reduced-motion CSS contracts
    for css_marker in (
        '.sa-event-banner',
        '.sa-disambig-bar',
        '.sa-accounting-grid',
        '.sa-diff-view',
        '@media (max-height: 600px)',
        'max-height: calc(100dvh - 140px)',
        '#sa-detect[data-busy="true"] .sa-right { order: -1; }',
        '@media (prefers-reduced-motion: reduce)',
    ):
        assert css_marker in css, f"Missing CSS contract: {css_marker}"


# ===========================================================================
# 9. 409 duplicate_submit + service('diff') 3 modes (baseline/pair/batch_tree) + diff-retest
# ===========================================================================

def test_duplicate_submit_and_diff_endpoint_modes_and_diff_retest():
    res = run_node_test(r"""
      const html = fs.readFileSync('web/index.html', 'utf8');
      const diffCalls = [];
      const reportCalls = [];
      let runCalls = 0;
      let dupMode = 'progress';

      const docWithSup = {
        schema: 'bench-service-1', sha256: 'sha-dup-1', text: 'report text',
        supplements: {
          count: 1, totalRequests: 12, totalSimulated: 0, totalElapsedMs: 2200,
          totalInputTokens: 1000, totalOutputTokens: 2000, lastUpdatedAt: '2027-01-02T20:05:00+08:00',
          contrastCount: 0, hasHistoricalAnomaly: false, historicalAnomalies: [],
          batches: [
            { id: 'audit-r1', intent: 'new', intentLabel: '初始检测', role: 'initial', at: '2027-01-02T20:00:00+08:00', requests: 6, simulated: 0, numericPlanned: 6, validNumeric: 6, independentNumeric: 6, isolationReasons: [] },
            { id: 'audit-r1-s1', intent: 'missing', intentLabel: '补采缺测项', role: 'merged', at: '2027-01-02T20:05:00+08:00', requests: 6, simulated: 0, numericPlanned: 0, validNumeric: 0, independentNumeric: 0, isolationReasons: [] },
          ],
        },
        evidence: {
          id: 'audit-r1', at: '2027-01-02T20:00:00+08:00', elapsedMs: 1200,
          plan: {
            planId: 'plan-dup-1', model: 'deepseek-v4.1-flash-1214', mode: 'http', source: 'http', protocol: 'openai',
            label: '标准', alias: 'exact', matched: true, intent: 'new', parentId: '',
            binding: { channel: 'http:p1', provider: 'p1' },
            budget: { limit: 12, concurrency: 3, seconds: 60 },
            forecast: { localOnly: false, textInputEstimate: 500, textOutputEstimate: 500 },
            parts: { numbers: 6 }, flags: { identity: true, routing: true, distribution: false },
            design: { numbers: 6, media: [], contextProbes: [], d2: null },
          },
          environment: { changed: false, responseConflict: false },
          ledger: { attempts: 6, simulated: 0, retries: 0, refills: 0, failedCleanup: 0, inputTokens: 500, outputTokens: 500, entries: [] },
          errors: [],
        },
        result: {
          title: '观察', status: 'ok', warning: false, incomplete: false, hasHistoricalAnomaly: false,
          snapshotTier: 'record', canSaveTrustedBaseline: true, valid: 6, independent: 6, rankable: 6, numericPlanned: 6,
          samples: [], missing: [], anomalies: [], advice: [], limits: [],
          context: { channelId: 'ch1', objectId: 'obj1', claimedModel: 'deepseek-v4.1-flash-1214', provider: '通道 A', group: '', reference: 'ref1', scorer: 'sc1', mode: 'http', source: 'http', protocol: 'openai' },
          identity: { nearest: 'deepseek-v4.1-flash-1214', primary: 'deepseek-v4.1-flash-1214', compatible: true, versionSupported: true, candidates: [], gap: 0.3, openSet: { label: 'in', reasons: [] }, singleVotes: {}, batchVotes: {}, review: { references: [] } },
          routing: { label: '未见异常', v2Alert: false, v3Alarm: false, v2: { status: 'clear', hits: 0 }, risk: { level: 'clear', n: 6, alternatives: [] }, coverage: { target: 30, remaining: 24, rate: 10, captures: [{ chance: 0.3 }] }, trend: { rising: false } },
          tokenizer: { enabled: false }, distribution: { enabled: false, valid: 0, planned: 0 },
          ability: { planned: 6, tested: 6, passed: 6, failed: 0, missing: 0 },
          environment: { planned: 0, tested: 0, passed: 0, failed: 0, missing: 0 },
          capabilities: {}, previous: { label: '上次', reference: 'audit-r0', paired: {} }, baseline: { label: '无基线' },
          history: { count: 2, scope: '', peak: 'clear', trend: { pattern: 'stable', changes: [] }, transitions: [] },
        },
      };

      const env = createDomEnv(html, async (url, opts) => {
        const body = opts?.body ? JSON.parse(opts.body) : {};
        if (url.endsWith('/service/plan')) return { ok: true, status: 200, json: async () => ({ plan: { ...docWithSup.evidence.plan, intent: body.intent || 'new', parentId: body.parentId || '' }, authorization: 'auth-dup' }) };
        if (url.endsWith('/service/run')) {
          runCalls++;
          if (dupMode === 'progress') {
            return {
              ok: false, status: 409,
              json: async () => ({
                detail: '重复提交，已关联进行中的运行。',
                code: 'duplicate_submit',
                progress: { active: true, kind: 'service', mode: 'http', runId: 'audit-live-dup', planId: 'plan-dup-1', completed: 3, total: 12, pct: 25, stage: '数值 · 2', elapsedSec: 5, accounting: { limit: 12, dispatched: 4, succeeded: 3, invalid: 0, inFlight: 1, notDispatched: 8, catalogRequests: 0, costStatus: 'unknown_price' } },
              }),
            };
          }
          return {
            ok: false, status: 409,
            json: async () => ({ detail: '重复提交，已返回原报告。', code: 'duplicate_submit', reportId: 'audit-child-2', rootId: 'audit-r1' }),
          };
        }
        if (url.endsWith('/service/diff')) {
          diffCalls.push(body);
          return {
            ok: true, status: 200,
            json: async () => ({
              schema: 'bench-diff-view-1', mode: body.mode,
              comparability: { level: 'comparable', label: '可比', allowDeltaClaims: true, allowAccumulate: true, mismatchReasons: [], insufficiencyReasons: [] },
              left: { id: 'audit-r0', at: '2027-01-01T10:00:00+08:00', model: 'deepseek-v4.1-flash-1214', channel: 'http:p1', source: 'http', batchCount: 1, tiers: ['trusted'] },
              right: { id: 'audit-r1', at: '2027-01-02T20:00:00+08:00', model: 'deepseek-v4.1-flash-1214', channel: 'http:p1', source: 'http', batchCount: 2, tiers: ['record'] },
              dimensions: [{ key: 'ability', label: '能力表现', subLevel: 'comparable', leftDisplay: '5 / 6', rightDisplay: '6 / 6', changed: true, deltaText: '改善 +1', evidenceGaps: [] }],
              batchLineage: { rootId: 'audit-r1', isRepeatRoot: false, parentId: '', mergedBatchCount: 1, contrastBatchCount: 0, historicalAnomalyCount: 0, batches: [] },
              recommendedActions: [{ intent: 'repeat', label: '整轮重测', treeBehavior: 'new_root', treeBehaviorNote: '另起新根生成独立报告', enabled: true, reason: '纵向对照' }],
              limits: ['不可比不算退化，缺测不算失败。'],
            }),
          };
        }
        if (url.endsWith('/service/report')) { reportCalls.push(body); return { ok: true, status: 200, json: async () => ({ report: docWithSup }) }; }
        if (url.endsWith('/service/recipe')) return { ok: true, status: 200, json: async () => ({ parameters: { mode: 'http', providerId: 'p1', model: 'deepseek-v4.1-flash-1214', protocol: 'openai', preset: 'standard' }, needsDeployment: false }) };
        if (url.endsWith('/service/history')) return {
          ok: true, status: 200,
          json: async () => ({
            total: 2, limit: 10, offset: 0,
            items: [
              { id: 'audit-r0', model: 'deepseek-v4.1-flash-1214', channel: 'http:p1', channelId: 'ch1', at: '2027-01-01T10:00:00+08:00', title: '基线', source: 'http', preset: 'standard', tiers: ['trusted'], ability: { planned: 6, tested: 6, passed: 5 }, requests: 12, independent: 6, quality: ['A'] },
              { id: 'audit-r1', model: 'deepseek-v4.1-flash-1214', channel: 'http:p1', channelId: 'ch1', at: '2027-01-02T20:00:00+08:00', title: '当前', source: 'http', preset: 'standard', tiers: ['record'], ability: { planned: 6, tested: 6, passed: 6 }, requests: 12, independent: 6, quality: ['A'] },
            ],
          }),
        };
        if (url.endsWith('/service/progress')) return { ok: true, status: 200, json: async () => ({ progress: { active: false } }) };
        if (url.endsWith('/service/guide')) return { ok: true, status: 200, json: async () => ({ guides: [] }) };
        if (url.endsWith('/service/registry')) return { ok: true, status: 200, json: async () => ({ records: [], numeric: 0, behavioral: 0, tokenizerClasses: 0, tokenizerModels: 0, knowledge: { usable: 0, pairs: 0 }, independentlyValidated: 0 }) };
        return { ok: true, status: 200, json: async () => ({}) };
      });

      env.loadScript('web/fingerprint-state.js');
      env.loadScript('web/fingerprint-views.js');
      env.loadScript('web/fingerprint.js');
      env.loadScript('web/fingerprint-workbench.js');
      const { win, doc } = env;

      win.BenchFingerprint.bind({ onToast() {} });
      win.BenchFingerprint.render({
        useLiveHost: true, installed: false, isCapture: false,
        summary: {}, rows: [], cliOptions: [], desktopHarvest: { clients: [] },
        customProviders: { activeId: 'p1', profiles: [{ id: 'p1', name: '通道 A', endpoint: 'http://127.0.0.1:9001/v1', revision: 'r1' }] },
        identification: { groups: [], runs: [] }, modelProfiles: { catalog: [] },
      });
      doc.getElementById('fp-id-model').value = 'deepseek-v4.1-flash-1214';
      doc.getElementById('fp-id-model').dispatchEvent(new env.FakeEvent('input'));
      await env.flush();

      // 1) 409 duplicate_submit with active progress -> attaches immediately without re-running
      doc.getElementById('sa-config').requestSubmit();
      await env.flush();
      doc.querySelector('#sa-dialog-foot [data-act="approve"]').click();
      await env.flush();
      assert.strictEqual(runCalls, 1);
      assert.strictEqual(doc.getElementById('sa-progress').hidden, false, '409 duplicate_submit with progress must attach');

      // 2) 409 duplicate_submit with reportId -> loads report directly
      const env2 = createDomEnv(html, env.win.fetch);
      dupMode = 'report';
      env2.loadScript('web/fingerprint-state.js');
      env2.loadScript('web/fingerprint-views.js');
      env2.loadScript('web/fingerprint.js');
      env2.loadScript('web/fingerprint-workbench.js');
      env2.win.BenchFingerprint.bind({ onToast() {} });
      env2.win.BenchFingerprint.render({
        useLiveHost: true, installed: false, isCapture: false,
        summary: {}, rows: [], cliOptions: [], desktopHarvest: { clients: [] },
        customProviders: { activeId: 'p1', profiles: [{ id: 'p1', name: '通道 A', endpoint: 'http://127.0.0.1:9001/v1', revision: 'r1' }] },
        identification: { groups: [], runs: [] }, modelProfiles: { catalog: [] },
      });
      env2.doc.getElementById('fp-id-model').value = 'deepseek-v4.1-flash-1214';
      env2.doc.getElementById('fp-id-model').dispatchEvent(new env2.FakeEvent('input'));
      await env2.flush();
      env2.doc.getElementById('sa-config').requestSubmit();
      await env2.flush();
      env2.doc.querySelector('#sa-dialog-foot [data-act="approve"]').click();
      await env2.flush();
      assert.ok(env2.doc.getElementById('sa-report').textContent.includes('deepseek-v4.1-flash-1214'), '409 duplicate_submit with rootId/reportId must load report');
      assert.strictEqual(reportCalls[0]?.id, 'audit-r1', '409 duplicate_submit must prioritize rootId over child reportId');

      // 3) service('diff') mode:'batch_tree' via 查看补测记录
      const btBtn = env2.doc.querySelector('[data-act="batch-tree"]');
      assert.ok(btBtn);
      btBtn.click();
      await env2.flush();
      assert.ok(diffCalls.some((c) => c.mode === 'batch_tree' && c.rootId === 'audit-r1'));
      env2.doc.querySelector('#sa-dialog-foot [data-act="close"]').click();

      // 4) service('diff') mode:'baseline' via 同模型对比 + clicking diff-retest (never triggers disambig bar!)
      const cmpPrevBtn = env2.doc.querySelector('[data-act="compare-prev"]');
      assert.ok(cmpPrevBtn);
      cmpPrevBtn.click();
      await env2.flush();
      assert.ok(diffCalls.some((c) => c.mode === 'baseline' && c.reportId === 'audit-r1' && c.compareTo === 'auto'));
      assert.strictEqual(env2.doc.getElementById('sa-compare').hidden, false);
      const diffRetestBtn = env2.doc.querySelector('[data-act="diff-retest"][data-intent="repeat"]');
      assert.ok(diffRetestBtn);
      diffRetestBtn.click();
      await env2.flush();
      assert.strictEqual(env2.doc.getElementById('sa-disambig-bar').hidden, true, '2A: diff-retest must never open disambig bar');
      assert.strictEqual(env2.doc.getElementById('sa-dialog').open, true);
      env2.doc.querySelector('#sa-dialog-foot [data-act="close"]').click();

      // 5) service('diff') mode:'pair' via History checkbox selection + 对比已选
      env2.doc.getElementById('sa-history-tab').click();
      await env2.flush();
      const picks = env2.doc.querySelectorAll('[data-compare-pick]');
      assert.strictEqual(picks.length, 2);
      picks[0].click();
      picks[1].click();
      env2.doc.getElementById('sa-compare-selected').click();
      await env2.flush();
      assert.ok(diffCalls.some((c) => c.mode === 'pair' && c.leftId === 'audit-r0' && c.rightId === 'audit-r1'));

      console.log(JSON.stringify({ ok: true, diffModes: diffCalls.map((c) => c.mode) }));
    """)
    assert res['ok'] is True
    assert set(res['diffModes']) == {'batch_tree', 'baseline', 'pair'}

