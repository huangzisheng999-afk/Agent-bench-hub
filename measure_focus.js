// Only loaded by verify_focus.py, inside its temporary fixture browser.
(() => {
  const $ = s => document.querySelector(s);
  const tokens = {
    '.six-item':'sixcell', '#six-why':'sixproof',
    '#fp-provider-modal .fp-modal-card':'customapi',
    '#fp-provider-card':'provider', '#fp-provider-drawer button[aria-pressed=true]':'providerpick',
    '.check-status[data-check="budget"]':'meter',
    '#health-alert':'warning','.sidebar':'sidebar', '.brand-badge':'brand', '#sidebar-pill':'nav',
    '.source-bar-card':'source', '.session-banner':'banner', '.gauge-card':'gauge',
    '.kpi-strip':'metrics', '.distribution':'analysis', '.tool-line .capsule-track':'track',
    '.tool-line .capsule-fill':'bar', '#scope-select,.ui-select-scope .ui-select-trigger':'scope', '#page-agent th':'table',
    '.drawer-section':'drawer', '#page-models .agent-card':'model',
  };
  const names = {sixcell:'五项核验 · 项目底色',sixproof:'五项核验 · 依据底色',customapi:'自定义配置底色',provider:'服务商卡片底色',providerpick:'抽屉选中底色',meter:'计量核对底色',sidebar:'导航背景',brand:'应用标志',nav:'导航选中态',source:'数据源栏',banner:'会话概览',
    gauge:'仪表卡',metrics:'关键指标',analysis:'分析面板',track:'占比轨道',bar:'调用占比',
    scope:'Agent 选择框',table:'任务表头',drawer:'详情分区',model:'模型卡'};
  function color(css) {
    if (typeof css !== 'string') return null;
    if (css.startsWith('#')) return css.slice(0,7);
    const a = css.match(/[\d.]+/g)?.map(Number);
    if (!a || a.length<3 || a[3]===0) return null;
    const scale=css.startsWith('color(srgb ')?255:1;
    return '#'+a.slice(0,3).map(v=>Math.round(v*scale).toString(16).padStart(2,'0')).join('');
  }
  // Capture actual vector operations in CSS pixels, including transformed SVG clouds.
  const ctx=CanvasRenderingContext2D.prototype;
  const addStop=CanvasGradient.prototype.addColorStop;
  CanvasGradient.prototype.addColorStop=function(offset,value){
    (this.stops??=[]).push({offset,color:color(value),opacity:alpha(value)});
    return addStop.call(this,offset,value);
  };
  const alpha=v=>/^#[0-9a-f]{8}$/i.test(String(v))?parseInt(v.slice(7),16)/255:String(v).startsWith('rgba')?parseFloat(v.split(',')[3]):1;
  for(const key of ['clearRect','beginPath','moveTo','lineTo','arc','fillText','fill','stroke']){
    const orig=ctx[key];
    ctx[key]=function(...args){
      const result=orig.apply(this,args),el=this.canvas;
      if(!el.matches('.dial-canvas,.mini-spark,.ov-spark'))return result;
      const list=el._design??=[],m=this.getTransform(),dx=m.a/devicePixelRatio,dy=m.d/devicePixelRatio;
      const pt=(x,y)=>[x*dx+m.e/devicePixelRatio,y*dy+m.f/devicePixelRatio];
      const [x,y,r,a,b]=args;
      if(key==='clearRect')list.length=0;
      else if(key==='beginPath')el._path='';
      else if(key==='moveTo'||key==='lineTo')el._path+=(key==='moveTo'?'M':'L')+pt(x,y);
      else if(key==='arc'){
        const point=t=>pt(x+r*Math.cos(t),y+r*Math.sin(t));
        const arc=t=>'A'+r*dx+','+r*dy+' 0 0 1 '+point(t);
        el._path='M'+point(a)+arc((a+b)/2)+arc(b);
      }else if(key==='fillText'){
        const size=parseFloat(this.font.match(/[0-9.]+px/)[0])*dy;
        const [left,mid]=pt(y-this.measureText(x).width/2,r);
        list.push({type:'text',text:x,x:left,y:mid-size*.65,size,
          weight:this.font.startsWith('bold')?700:parseInt(this.font)||500,fill:color(this.fillStyle)});
      }else if((x?.source||el._path?.match(/[AL]/))&&(key==='stroke'||key==='fill')){
        const style=key==='stroke'?this.strokeStyle:this.fillStyle;
        const path=x?.source||el._path;
        const part=this._part||'趋势';
        if(style.stops||color(style))list.push({type:'path',name:el.id+' · '+part,path,
          matrix:x?.source?[dx,dy,...pt(0,0)]:null,skew:x?.source?[m.c/devicePixelRatio,m.b/devicePixelRatio]:null,
          paint:key,scale:dx,strokeWidth:this.lineWidth*Math.hypot(m.a,m.b)/devicePixelRatio,
          [key]:color(style),alpha:alpha(style)*this.globalAlpha,stops:style.stops,part});
      }
      return result;
    }
  }

  window.measureFocus = (title,selector) => {
    const root=$(selector), box=root.getBoundingClientRect(), layers=[];
    const rect = (r,props) => ({x:r.left-box.left,y:r.top-box.top,w:r.width,h:r.height,...props});
    const text=(s,r,c) => {
      if(s.trim() && r.width && r.height) layers.push(rect(r,{type:'text',text:s.trim(),
        fill:color(c.color),size:parseFloat(c.fontSize),weight:parseInt(c.fontWeight)}));
    };
    function walk(el) {
      const c=getComputedStyle(el), r=el.getBoundingClientRect();
      if(!r.width||!r.height||c.visibility!=='visible'||+c.opacity===0||r.top>=box.bottom||
         el.matches('.window-resize-edges,.startup-veil,.toast-bar,.qoder-drawer-overlay')) return;
      const token=Object.entries(tokens).find(([sel])=>el.matches(sel))?.[1];
      const name=names[token]||el.id||el.classList[0]||el.tagName;
      const fill=color(c.backgroundColor);
      const stroke=parseFloat(c.borderLeftWidth)?color(c.borderLeftColor):null;
      const radius=Math.min(r.width/2,r.height/2,parseFloat(c.borderTopLeftRadius)||0);
      if(fill||stroke) layers.push(rect(r,{type:'rect',name,fill,stroke,radius,token}));
      if (el.matches('.session-banner-meta,.agent-kv-table,td,.drawer-header,.foot-metric,.gauge-card-foot,.kpi-cell')) {
        for(const side of ['Top','Bottom','Left']) {
          if(!parseFloat(c['border'+side+'Width'])) continue;
          const vert=side==='Left';
          layers.push(rect({left:r.left,top:side==='Bottom'?r.bottom-1:r.top,width:vert?1:r.width,height:vert?r.height:1},
            {type:'rect',name:'分隔线',fill:color(c['border'+side+'Color'])}));
        }
      }
      if(el.id==='sidebar-pill') layers.push(rect({left:r.left+7,top:r.top+11,width:3,height:r.height-22},
        {type:'rect',name:'导航强调线',fill:color(getComputedStyle(el,'::before').backgroundColor),radius:2}));
      if(el.matches('canvas')) {
        for (const layer of el._design||[]) layers.push({...layer,x:r.left-box.left+(layer.x||0),y:r.top-box.top+(layer.y||0)});
        return;
      }
      if(el.matches('img')) {
        if(el.complete && el.naturalWidth) layers.push(rect(r,{type:'asset',id:el.src.split('/').pop().split('.')[0]}));
        return;
      }
      if(el.matches('svg')) {
        for (const child of el.querySelectorAll('path,polyline,polygon,rect,circle,line')) {
          const matrix=child.getScreenCTM(),n=Math.max(2,Math.ceil(child.getTotalLength()));
          const points=[];
          for(let i=0;i<=n;i++) {
            const p=child.getPointAtLength(child.getTotalLength()*i/n).matrixTransform(matrix);
            points.push((p.x-r.left).toFixed(2)+','+(p.y-r.top).toFixed(2));
          }
          layers.push(rect(r,{type:'path',name:'图标 · '+name,path:'M'+points.join('L'),
            stroke:color(c.stroke)||color(c.color),strokeWidth:parseFloat(c.strokeWidth)*matrix.a}));
        }
        return;
      }
      if(el.matches('input,select')) {
        const s=el.matches('select')?el.selectedOptions[0]?.text:el.value||el.placeholder;
        if(s) text(s,{left:r.left+parseFloat(c.paddingLeft)+2,top:r.top+(r.height-16)/2,width:r.width-10,height:16},c);
        if(el.matches('select')) text('⌄',{left:r.right-18,top:r.top+6,width:12,height:16},c);
        return;
      }
      for(const child of el.childNodes) {
        if(child.nodeType===1) walk(child);
        if(child.nodeType!==3||!child.textContent.trim()) continue;
        const range=new Range();
        range.selectNodeContents(child);
        text(child.textContent,range.getBoundingClientRect(),c);
      }
    }
    walk(root);
    return {title,width:box.width,height:box.height,bg:color(getComputedStyle(document.body).backgroundColor),layers};
  };
})()
