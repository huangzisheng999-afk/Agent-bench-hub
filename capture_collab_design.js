(() => {
  const root = document.getElementById('collab-root');
  const view = root.getBoundingClientRect();
  const layers = [];
  // All coordinates and colors are measured from the same actual WebView frontend.
  const visible = (node) => {
    const b = node.getBoundingClientRect(), c = getComputedStyle(node);
    return b.width > 0 && b.height > 0 && c.display !== 'none' && c.visibility === 'visible';
  };
  function box(r, extra) {
    return {x:r.left - view.left,y:r.top - view.top,w:r.width,h:r.height,...extra};
  }
  function color(css) {
    const arr = css.match(/[\d.]+/g)?.map(Number);
    if (!arr || arr.length < 3 || arr[3] === 0) return null;
    const scale = css.startsWith('color(srgb ') ? 255 : 1;
    return '#' + arr.slice(0,3).map((v) => Math.round(v*scale).toString(16).padStart(2,'0')).join('');
  }
  function addLine(text, r, c) {
    if (!text.trim() || r.width < 1) return;
    layers.push(box(r,{type:'text',text:text.trim(),fill:color(c.color),size:parseFloat(c.fontSize),
      weight:parseInt(c.fontWeight,10) || 400}));
  }
  function background(el, c, r) {
    const name = el.dataset.design || (el.matches('th') ? '表头单元格' : '选中工单');
    const fill = color(c.backgroundColor);
    const stroke = parseFloat(c.borderLeftWidth) ? color(c.borderLeftColor) : null;
    if (!fill && !stroke) return;
    layers.push(box(r,{type:'rect',name,fill,stroke,radius:Math.min(parseFloat(c.borderTopLeftRadius) || 0,r.height/2),token:el.dataset.style}));
  }
  function dot(el, c, r) {
    const pseudo = getComputedStyle(el,'::before');
    if (!parseFloat(pseudo.width) || !parseFloat(pseudo.height)) return;
    const w = parseFloat(pseudo.width), h = parseFloat(pseudo.height);
    const classic = el.classList.contains('collab-badge');
    const x = r.left + (classic ? parseFloat(c.paddingLeft) : 0);
    const y = r.top + (classic ? (r.height-h)/2 : 12);
    layers.push(box({left:x,top:y,width:w,height:h},{type:'rect',name:'状态点',fill:color(pseudo.backgroundColor),
      radius:w/2,token:classic ? null : 'accent'}));
  }
  function walk(el) {
    if (!visible(el)) return;
    const r = el.getBoundingClientRect(), c = getComputedStyle(el);
    if (el.matches('[data-design], th, tr[data-selected="true"]')) background(el,c,r);
    if (el.matches('.collab-badge, .collab-event')) dot(el,c,r);
    if (el.matches('.collab-table td, .collab-event, .collab-detail h4')) {
      const side = el.matches('h4') ? 'Top' : 'Bottom';
      const w = parseFloat(c['border'+side+'Width']);
      const y = side === 'Top' ? r.top : r.bottom-w;
      if (w) layers.push(box({left:r.left,top:y,width:r.width,height:w},{
        type:'rect',name:'分隔线',fill:color(c['border'+side+'Color']),radius:0,token:el.matches('h4')?'divider':null
      }));
    }
    if (el.matches('input, select')) {
      const v = el.matches('select') ? el.options[el.selectedIndex]?.text : el.value || el.placeholder;
      if (v) addLine(v,{left:r.left+parseFloat(c.paddingLeft),top:r.top+(r.height-parseFloat(c.fontSize)*1.35)/2,
        width:r.width-12,height:parseFloat(c.fontSize)*1.35},el.matches('input')&&!el.value?getComputedStyle(el,'::placeholder'):c);
      if(el.matches('select')) addLine('⌄',{left:r.right-17,top:r.top+7,width:13,height:15},c);
      return;
    }
    if (el.matches('.collab-brand svg')) {
      for (const child of el.children) {
        if (child.tagName === 'path') {
          layers.push(box(r,{type:'path',name:'协作连线',path:child.getAttribute('d'),stroke:color(c.stroke),strokeWidth:1.6}));
        } else {
          const xy = (k) => Number(child.getAttribute(k));
          layers.push(box({left:r.left+xy('x'),top:r.top+xy('y'),width:xy('width'),height:xy('height')},
            {type:'rect',name:'协作节点',stroke:color(c.stroke),strokeWidth:1.6,radius:xy('rx')}));
        }
      }
      return;
    }
    if (el.matches('.collab-avatar img')) {
      const kind = el.getAttribute('src').split('/').pop().split('.')[0];
      if (el.complete && el.naturalWidth) layers.push(box(r,{type:'asset',id:kind}));
      return;
    }
    for (const child of el.childNodes) {
      if (child.nodeType === Node.ELEMENT_NODE) { walk(child); continue; }
      if (child.nodeType !== Node.TEXT_NODE || !child.textContent.trim()) continue;
      const range = new Range();
      let start = 0, lastY = null;
      const s = child.textContent;
      const line = (a,b) => {range.setStart(child,a);range.setEnd(child,b);addLine(s.slice(a,b),range.getBoundingClientRect(),c);};
      for (let i=0;i<s.length;i++) {
        range.setStart(child,i);range.setEnd(child,i+1);
        const cr = range.getBoundingClientRect();
        if (!cr.height) continue;
        if (lastY !== null && Math.abs(lastY-cr.top) > 2) { line(start,i); start=i; }
        lastY = cr.top;
      }
      if (lastY !== null) line(start,s.length);
    }
  }
  walk(root);
  return {width:view.width,height:view.height,bg:color(getComputedStyle(document.body).backgroundColor),layers};
})()

