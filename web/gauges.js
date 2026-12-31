/* Moss & Stone. All geometry uses a 272 unit square, projected at native DPR. */
(function () {
  const DEG = Math.PI / 180;
  function canvasAngle(benchStartDeg, benchSweepDeg, frac) {
    // Bench 200 -> canvas 160 deg; Bench 220 -> canvas 140 deg
    const startCanvas = (360 - benchStartDeg) % 360;
    return (startCanvas + benchSweepDeg * frac) * DEG;
  }

  function polar(cx, cy, r, rad) {
    return [cx + Math.cos(rad) * r, cy + Math.sin(rad) * r];
  }

  function hexToRgb(hex) {
    const h = String(hex).replace('#', '');
    if (h.length !== 6) throw TypeError("Missing theme color");
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
  }

  function rgba(hex, a) {
    const [r, g, b] = hexToRgb(hex);
    return `rgba(${r},${g},${b},${a})`;
  }

  function mixHex(c1, c2, t) {
    const [r1, g1, b1] = hexToRgb(c1);
    const [r2, g2, b2] = hexToRgb(c2);
    const k = Math.max(0, Math.min(1, t));
    const r = Math.round(r1 + (r2 - r1) * k);
    const g = Math.round(g1 + (g2 - g1) * k);
    const b = Math.round(b1 + (b2 - b1) * k);
    return `rgb(${r},${g},${b})`;
  }

  const tau = 2*Math.PI;
  const unit = x => Math.max(0,Math.min(1,x));
  let needleOverlaySeq = 0;

  function niceSpeedMax(peak, baseMax = 200) {
    const floor = Math.max(20, Number(baseMax) || 200);
    const val = Number(peak);
    if (!Number.isFinite(val) || val <= floor) return floor;
    const exp = Math.floor(Math.log10(val));
    const base = Math.pow(10, exp);
    for (const m of [1, 2, 4, 5, 8, 10]) {
      const cand = m * base;
      if (cand >= val) return Math.max(floor, Math.round(cand));
    }
    return Math.max(floor, Math.round(10 * base));
  }

  class WeatherDial {
    constructor(canvas, {mode}) {
      this.canvas=canvas;
      this.ctx=canvas.getContext('2d');
      this._needleFilterId = 'dial-needle-shadow-' + (++needleOverlaySeq);
      this.speed=mode==='speed';
      this.maxValue=200;
      this.seed=this.speed?0.13:0.61;
      this.time=this.seed*10;
      this.motionTime=0;
      this.target=this.shown=this.velocity=0;
      this.available=false;
      this.hasReading=false;
      this.snow=Array.from({length:36},(_,i)=>({
        x:(i*.618+this.seed)%1, y:(i*.291+i*i*.031+this.seed)%1, v: .058+.013*(i%5),
        size:1+i%3*.32, crystal:i%9===1
      }));
      this.bank=Array.from({length:30},(_,i)=>({mass:1+.6*Math.sin(i*3.8+this.time),slip:0}));
    }

    setData({fraction,valueText,unitText,statusText,available=true,hasReading=false,warning=false,active=false,maxValue=null}) {
      if (Number.isFinite(Number(maxValue)) && Number(maxValue) > 0) {
        this.maxValue = Number(maxValue);
      }
      this.target=available?unit(+fraction||0):0;
      this.available=available;
      this.hasReading=Boolean(hasReading);
      this.valueText=valueText;
      this.unitText=unitText;
      this.statusText=statusText;
      this.warning=available && warning;
      this.active=available && active && this.target>0;
      if(!available || this.target===0) this.shown=this.velocity=0;
    }

    setTheme(theme,weather) {
      this.theme=theme;
      this.weather=weather;
    }

    step(dt,still,preview=false) {
      if(!still) {
        this.time+=dt;
        if(this.theme?.instrument) this.motionTime+=dt;
      }
      if(still || preview) {
        this.shown=this.target;
        this.velocity=0;
      } else {
        // Exact critically damped solution, independent of frame rate.
        const d=this.shown-this.target, u=this.velocity+15*d, k=Math.exp(-15*dt);
        this.shown=unit(this.target+(d+u*dt)*k);
        this.velocity=(this.velocity-15*u*dt)*k;
        if(Math.abs(this.shown-this.target)<.0001) {this.shown=this.target;this.velocity=0;}
      }
      this.dt=still?0:dt;
      this.still=still;
    }

    ensureReadoutOverlay() {
      if (this._overlay || !this.canvas.parentElement) return this._overlay;
      const box = document.createElement('div');
      box.className = 'dial-readout-overlay';
      box.setAttribute('aria-hidden', 'true');
      this._overlayLines = {};
      for (const role of ['value', 'unit', 'status']) {
        const line = document.createElement('span');
        line.className = 'dial-readout-line';
        line.dataset.role = role;
        box.appendChild(line);
        this._overlayLines[role] = line;
      }
      this.canvas.parentElement.appendChild(box);
      this._overlay = box;
      return box;
    }

    syncReadoutOverlay(items, w, h, s, offsetY = 0) {
      const box = this.ensureReadoutOverlay();
      if (!box) return;
      const left = this.canvas.offsetLeft, top = this.canvas.offsetTop;
      const byRole = new Map(items.map(it => [it.role, it]));
      const sig = [left, top, w, h, s.toFixed(4), offsetY.toFixed(2),
        ...['value', 'unit', 'status'].map(r => {
          const it = byRole.get(r);
          return it ? `${it.value}|${it.y}|${it.size.toFixed(2)}|${it.weight}|${it.fill}|${it.max}` : '';
        })
      ].join(';');
      if (sig === this._overlaySig) return;
      this._overlaySig = sig;
      box.style.left = left + 'px';
      box.style.top = top + 'px';
      box.style.width = w + 'px';
      box.style.height = h + 'px';
      for (const role of ['value', 'unit', 'status']) {
        const el = this._overlayLines[role];
        const it = byRole.get(role);
        if (!it || !it.value) {
          el.style.display = 'none';
          continue;
        }
        const px = it.size * s;
        const lineH = Math.max(14, Math.round(px * 1.24));
        const cy = h / 2 + offsetY + it.y * s;
        el.style.display = 'flex';
        el.style.top = Math.round(cy - lineH / 2) + 'px';
        el.style.height = lineH + 'px';
        el.style.fontSize = px.toFixed(2) + 'px';
        el.style.fontWeight = String(it.weight);
        el.style.color = it.fill;
        el.style.maxWidth = Math.round((it.max || 156) * s) + 'px';
        if (el.textContent !== it.value) el.textContent = it.value;
      }
    }

    ensureNeedleOverlay() {
      if (this._needleSvg || !this.canvas.parentElement) return this._needleSvg;
      const ns = 'http://www.w3.org/2000/svg';
      const svg = document.createElementNS(ns, 'svg');
      svg.setAttribute('class', 'dial-needle-overlay');
      svg.setAttribute('aria-hidden', 'true');
      svg.setAttribute('shape-rendering', 'geometricPrecision');
      this.canvas.parentElement.appendChild(svg);
      this._needleSvg = svg;
      return svg;
    }

    syncNeedleOverlay(items, w, h, s, offsetY = 0) {
      const svg = this.ensureNeedleOverlay();
      if (!svg) return;
      if (!items || !items.length || !w || !h || !s) {
        if (svg.style.display !== 'none') svg.style.display = 'none';
        this._needleSig = '';
        return;
      }
      const left = this.canvas.offsetLeft, top = this.canvas.offsetTop;
      const fmt = n => Number(n).toFixed(3);
      const sig = [left, top, w, h, s.toFixed(4), offsetY.toFixed(2),
        ...items.map(it => {
          if (it.kind === 'polygon') {
            return `P|${it.role}|${it.fill||''}|${it.roundTip?1:0}|${it.tipRadius||0}|${it.points.map(p => fmt(p[0])+','+fmt(p[1])).join(' ')}`;
          }
          if (it.kind === 'lines') {
            return `L|${it.role}|${it.stroke||''}|${it.width||0}|${it.lines.map(seg => seg.map(p => fmt(p[0])+','+fmt(p[1])).join(' ')).join(';')}`;
          }
          if (it.kind === 'circle') {
            return `C|${it.role}|${it.fill||''}|${it.stroke||''}|${it.width||0}|${fmt(it.x)},${fmt(it.y)},${fmt(it.r)}`;
          }
          return '';
        })
      ].join('#');
      if (sig === this._needleSig) return;
      this._needleSig = sig;
      svg.style.display = 'block';
      svg.style.left = left + 'px';
      svg.style.top = top + 'px';
      svg.style.width = w + 'px';
      svg.style.height = h + 'px';
      const vx = (-w / (2 * s)).toFixed(4);
      const vy = (-(h / 2 + offsetY) / s).toFixed(4);
      const vw = (w / s).toFixed(4);
      const vh = (h / s).toFixed(4);
      svg.setAttribute('viewBox', `${vx} ${vy} ${vw} ${vh}`);
      const ns = 'http://www.w3.org/2000/svg';
      const defs = document.createElementNS(ns, 'defs');
      const filter = document.createElementNS(ns, 'filter');
      filter.setAttribute('id', this._needleFilterId);
      filter.setAttribute('x', '-20%');
      filter.setAttribute('y', '-20%');
      filter.setAttribute('width', '140%');
      filter.setAttribute('height', '140%');
      const shadow = document.createElementNS(ns, 'feDropShadow');
      shadow.setAttribute('dx', '0');
      shadow.setAttribute('dy', '0.8');
      shadow.setAttribute('stdDeviation', '0.9');
      shadow.setAttribute('flood-color', this.theme.ink);
      shadow.setAttribute('flood-opacity', '0.14');
      filter.appendChild(shadow);
      defs.appendChild(filter);
      const group = document.createElementNS(ns, 'g');
      group.setAttribute('filter', `url(#${this._needleFilterId})`);
      for (const it of items) {
        if (it.kind === 'polygon' && it.points && it.points.length === 4) {
          const [p0, p1, p2, p3] = it.points;
          const capR = fmt(it.tipRadius || 1.05);
          const d = it.roundTip
            ? `M ${fmt(p3[0])} ${fmt(p3[1])} L ${fmt(p0[0])} ${fmt(p0[1])} A ${capR} ${capR} 0 0 1 ${fmt(p1[0])} ${fmt(p1[1])} L ${fmt(p2[0])} ${fmt(p2[1])} Z`
            : `M ${fmt(p3[0])} ${fmt(p3[1])} L ${fmt(p0[0])} ${fmt(p0[1])} L ${fmt(p1[0])} ${fmt(p1[1])} L ${fmt(p2[0])} ${fmt(p2[1])} Z`;
          const fill = typeof it.fill === 'string' ? it.fill : 'none';
          const feather = document.createElementNS(ns, 'path');
          feather.setAttribute('d', d);
          feather.setAttribute('fill', 'none');
          feather.setAttribute('stroke', fill);
          feather.setAttribute('stroke-opacity', '0.18');
          feather.setAttribute('stroke-width', '0.9');
          feather.setAttribute('stroke-linejoin', 'round');
          const body = document.createElementNS(ns, 'path');
          body.setAttribute('d', d);
          body.setAttribute('fill', fill);
          if (it.opacity != null && it.opacity !== 1) {
            feather.setAttribute('opacity', String(it.opacity));
            body.setAttribute('opacity', String(it.opacity));
          }
          group.appendChild(feather);
          group.appendChild(body);
        } else if (it.kind === 'lines') {
          const el = document.createElementNS(ns, 'path');
          const d = it.lines.map(seg => seg.map((p, idx) => `${idx ? 'L' : 'M'}${fmt(p[0])} ${fmt(p[1])}`).join(' ')).join(' ');
          el.setAttribute('d', d);
          el.setAttribute('fill', 'none');
          el.setAttribute('stroke', it.stroke || 'none');
          el.setAttribute('stroke-width', String(it.width || 2.6));
          el.setAttribute('stroke-linecap', 'round');
          el.setAttribute('stroke-linejoin', 'round');
          if (it.opacity != null && it.opacity !== 1) el.setAttribute('opacity', String(it.opacity));
          group.appendChild(el);
        } else if (it.kind === 'circle') {
          const el = document.createElementNS(ns, 'circle');
          el.setAttribute('cx', fmt(it.x));
          el.setAttribute('cy', fmt(it.y));
          el.setAttribute('r', fmt(it.r));
          el.setAttribute('fill', typeof it.fill === 'string' ? it.fill : 'none');
          if (it.stroke) {
            el.setAttribute('stroke', it.stroke);
            el.setAttribute('stroke-width', String(it.width || 1));
          }
          if (it.opacity != null && it.opacity !== 1) el.setAttribute('opacity', String(it.opacity));
          group.appendChild(el);
        }
      }
      svg.replaceChildren(defs, group);
    }

    draw() {
      const c=this.canvas, g=this.ctx, th=this.theme;
      const w=c.clientWidth,h=c.clientHeight,s=Math.min(w,h)/272,dpr=Math.max(1,window.devicePixelRatio||1);
      if(!s||!th) return;
      if(c.width!==Math.round(w*dpr)||c.height!==Math.round(h*dpr)){
        c.width=Math.round(w*dpr);c.height=Math.round(h*dpr);
      }
      g.save();
      g.clearRect(0,0,c.width,c.height);
      const offsetY = (this.speed&&!th.instrument?5:0)*s;
      g.translate(c.width/2,c.height/2+offsetY*dpr);
      g.scale(dpr*s,dpr*s);
      g.lineCap=g.lineJoin='round';
      g.textAlign='center';g.textBaseline='middle';
      this.scale=s;
      this.domReadout=Boolean(c.parentElement);
      this.rainHalfWidth=w/(2*s);
      this.start=(this.speed?160:140)*DEG;
      this.sweep=(this.speed?220:260)*DEG;
      this.end=this.start+this.sweep*this.shown;
      if(th.instrument) {
        window.BenchInstruments.draw(g,this);
        g.restore();
        return;
      }
      const {start:a,sweep:b,end:e,time:t}=this;
      const fx=th.fx, r=105, width=th.arcWidth||14;
      const snow=this.weather==='snowy';
      const y=this.speed?49:0;
      const color=this.warning?th.warning:th.gaugePrimary;
      this.arc(r,a,a+b,th.track,width,'轨道');
      this.arc(r-width/2+1,a,a+b,snow?fx.frost:th.surface,1.2,'内缘');
      if(this.available && this.shown>0){
        this.arc(r,a,e,color,width,'进度');
      }
      if(this.available){
        if(snow) this.snowfall(r+width/2);
      }
      // Draw needle via SVG overlay when DOM-mounted so it stays razor-sharp at any DPI.
      if(this.domReadout){
        if(this.speed&&this.available){
          const [ux,uy]=polar(0,0,1,e+Math.PI/2);
          const tipPt=polar(0,0,85,e);
          const baseHalf=2.6, tipHalf=1.05;
          const pts=[
            [tipPt[0]-ux*tipHalf, tipPt[1]-uy*tipHalf],
            [tipPt[0]+ux*tipHalf, tipPt[1]+uy*tipHalf],
            [ux*baseHalf, uy*baseHalf],
            [-ux*baseHalf, -uy*baseHalf],
          ];
          this.syncNeedleOverlay([
            {role:'needle',kind:'polygon',fill:th.gauge.needle,roundTip:true,tipRadius:tipHalf,points:pts},
            {role:'hub',kind:'circle',x:0,y:0,r:5.0,fill:th.gauge.hub},
            {role:'pin',kind:'circle',x:0,y:0,r:1.75,fill:th.gauge.hub_core},
          ], w, h, s, offsetY);
        } else {
          this.syncNeedleOverlay([], w, h, s, offsetY);
        }
      } else if(this.speed&&this.available){
        this.line([[0,0],polar(0,0,85,e)],th.gauge.needle,1.9,'指针');
        this.dot(0,0,5,th.gauge.hub);
        this.dot(0,0,2,th.gauge.hub_core);
      }
      for(let i=0;i<=40;i++){
        const ang=a+b*i/40, major=i%10===0;
        this.line([polar(0,0,94,ang),polar(0,0,major?86:90,ang)],
          major?th.gauge.tick_major:th.gauge.tick_minor,major?1.7:1.1,'刻度');
        if(major&&this.speed){
          const [x,yy]=polar(0,0,71,ang);
          if(Math.abs(this.end-ang)<.26){
            this.dot(x,yy,i?13:9,th.surface,'刻度留白');
          }
          const maxV = Number(this.maxValue) > 0 ? Number(this.maxValue) : 200;
          this.label(String(Math.round(maxV * i / 40)),x,yy,12,11,th.muted,500);
        }
      }
      const valColor = (!this.available && !this.hasReading)?th.faint:this.warning?th.warning:th.ink;
      const valSize = Math.max(this.speed?35:37, 24/this.scale);
      if (this.domReadout) {
        const items = [{role:'value', value:this.valueText||'—', y, size:valSize, weight:700, fill:valColor, max:156}];
        if (this.speed || !this.available) {
          items.push({role:'unit', value:(this.available || this.hasReading)?this.unitText:'暂无采样', y:y+31,
            size:Math.max(14,12/this.scale), weight:500, fill:th.muted, max:156});
        }
        this.syncReadoutOverlay(items, w, h, s, offsetY);
      } else {
        this.label(this.valueText||'—',0,y,this.speed?35:37,24,valColor,700);
        if(this.speed || !this.available)
          this.label((this.available || this.hasReading)?this.unitText:'暂无采样',0,y+31,14,12,th.muted,500);
      }
      g.restore();
    }

    label(text,x,y,size,min,color,weight){
      const g=this.ctx;
      g.font=weight+' '+Math.max(size,min/this.scale)+'px "Noto Sans SC","Microsoft YaHei UI",sans-serif';
      g.fillStyle=color;
      g.fillText(text,x,y,156);
    }
    arc(r,a,b,color,width,name){
      const g=this.ctx;
      g._part=name;g.beginPath();g.arc(0,0,r,a,b);g.strokeStyle=color;g.lineWidth=width;g.stroke();
    }
    line(points,color,width,name){
      const g=this.ctx;
      g._part=name;g.beginPath();g.moveTo(...points[0]);
      for(let j=1;j<points.length;j++)g.lineTo(...points[j]);
      g.strokeStyle=color;g.lineWidth=width;g.stroke();
    }
    dot(x,y,r,color,name='圆芯'){
      const g=this.ctx;
      g._part=name;g.beginPath();g.arc(x,y,r,0,tau);g.fillStyle=color;g.fill();
    }
    crystal(x,y,size,color){
      for(let k=0;k<6;k++){
        const angle=k*tau/6+Math.PI/6,p=polar(x,y,size*.6,angle);
        this.line([[x,y],polar(x,y,size,angle)],color,size>6?1.8:1.15,'六角晶');
        if(size>6) for(const v of [-.8,.8])
          this.line([p,polar(...p,size*.33,angle+v)],color,1.35,'晶枝');
      }
    }
    snowfall(r){
      const {bank,time:t,dt,end:e,theme:{fx}}=this;
      const lo=207*DEG,hi=333*DEG,step=(hi-lo)/bank.length;
      for(const fl of this.snow){
        const prev=fl.y*262-134;
        fl.y=(fl.y+dt*fl.v)%1;
        const x=fl.x*248-124+7*Math.sin(t*.93+fl.x*9)+3*Math.sin(t*.65);
        const y=fl.y*262-134;
        const top=-Math.sqrt(Math.max(0,r*r-x*x));
        const angle=tau+Math.atan2(top,x);
        if(prev<top && y>=top && angle>=lo && angle<Math.min(hi,e)){
          bank[Math.floor((angle-lo)/step)].mass+=fl.size;
          fl.y=0;continue;
        }
        // Reserve a clear field for both the readout and the printed scale.
        if(Math.abs(x)<64 && Math.abs(y-(this.speed?59:0))<(this.speed?35:25))continue;
        if(this.speed && Math.abs(Math.hypot(x,y)-71)<11)continue;
        if(fl.crystal)this.crystal(x,y,4,fx.ice);
        else this.dot(x,y,fl.size,rgba(fx.ice,.62),'飘雪');
      }
      for(let i=0;i<bank.length;i++){
        const cell=bank[i],a=lo+i*step;
        cell.mass*=Math.exp(-dt*.075);
        if(cell.mass>3.2 && !cell.slip){cell.slip=.6;cell.mass*=.35;}
        cell.slip=Math.max(0,cell.slip-dt);
        if(a>=e)continue;
        const depth=(1.1+Math.min(2.7,cell.mass))*(-Math.sin(a));
        this.arc(r-depth/2,a,Math.min(e,a+step),this.warning?this.theme.warningWash:fx.frost,depth,'薄雪');
        if(cell.slip){
          const [x,y]=polar(0,0,r,a);
          this.dot(x,y+100*(.6-cell.slip)**2,1.8,rgba(fx.ice,cell.slip),'滑落');
        }
      }
      this.crystal(...polar(0,0,r+6+Math.sin(t*1.36),e),10,fx.ice);
    }
  }

  function drawSparkline(canvas, values, color, opts = {}) {
    if (!canvas) return;
    const dpr = Math.max(1, window.devicePixelRatio || 1);
    const w = canvas.clientWidth || canvas.width || 112;
    const h = canvas.clientHeight || canvas.height || 24;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const ctx = canvas.getContext('2d');
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    const pts = (values || []).filter((v) => typeof v === 'number' && Number.isFinite(v));
    if (!pts.length) {
      ctx.restore();
      return;
    }
    const lo = opts.min !== undefined ? opts.min : Math.min(...pts);
    const hi = opts.max !== undefined ? opts.max : Math.max(...pts);
    const span = Math.max(1e-6, hi - lo);
    const padX = 3;
    const padY = 4;

    if (typeof opts.refLine === 'number') {
      const ry = padY + (1 - Math.max(0, Math.min(1, (opts.refLine - lo) / span))) * (h - padY * 2);
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = rgba(opts.warning,.52);
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padX, ry);
      ctx.lineTo(w - padX, ry);
      ctx.stroke();
      ctx.restore();
    }

    const coords = pts.map((v, i) => [
      pts.length === 1 ? w / 2 : padX + (i / (pts.length - 1)) * (w - padX * 2),
      hi === lo ? h / 2 : padY + (1 - (v - lo) / span) * (h - padY * 2),
    ]);

    // Soft area fill
    const grad = ctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, rgba(color, 0.22));
    grad.addColorStop(1, rgba(color, 0.01));
    ctx.beginPath();
    ctx.moveTo(coords[0][0], h);
    for (const [x, y] of coords) ctx.lineTo(x, y);
    ctx.lineTo(coords[coords.length - 1][0], h);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // Smooth stroke
    ctx.beginPath();
    coords.forEach(([x, y], idx) => (idx === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.8;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.stroke();

    // End dot
    const [lx, ly] = coords[coords.length - 1];
    ctx.beginPath();
    ctx.arc(lx, ly, 2.4, 0, Math.PI * 2);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.restore();
    return coords; // Penpot export reuses the measured trend points.
  }

  function drawStartupRing(canvas, progress, theme, weatherAccent) {
    if (!canvas) return;
    const dpr = Math.max(1, window.devicePixelRatio || 1);
    const size = 156;
    if (canvas.width !== Math.round(size * dpr)) {
      canvas.width = Math.round(size * dpr);
      canvas.height = Math.round(size * dpr);
    }
    const ctx = canvas.getContext('2d');
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, size, size);

    const cx = size / 2;
    const cy = size / 2;
    const r = 56;
    const a0 = canvasAngle(220, 260, 0);
    const a1 = canvasAngle(220, 260, 1);
    const p = Math.max(0.04, Math.min(1, progress));
    const aVal = canvasAngle(220, 260, p);

    // Ambient halo
    const halo = ctx.createRadialGradient(cx, cy, 12, cx, cy, 72);
    halo.addColorStop(0, rgba(theme.accentWash, 0.9));
    halo.addColorStop(1, rgba(theme.bg, 0));
    ctx.fillStyle = halo;
    ctx.beginPath();
    ctx.arc(cx, cy, 72, 0, Math.PI * 2);
    ctx.fill();

    // 260 deg track
    ctx.lineCap = 'round';
    ctx.beginPath();
    ctx.arc(cx, cy, r, a0, a1, false);
    ctx.strokeStyle = theme.track;
    ctx.lineWidth = 8.5;
    ctx.stroke();

    // Sweeping progress arc
    ctx.beginPath();
    ctx.arc(cx, cy, r, a0, aVal, false);
    ctx.strokeStyle = mixHex(theme.gaugePrimary, weatherAccent, 0.3 * p);
    ctx.lineWidth = 8.5;
    ctx.stroke();

    // Orbiting weather indicator dot
    const [tx, ty] = polar(cx, cy, r, aVal);
    ctx.beginPath();
    ctx.arc(tx, ty, 7.5, 0, Math.PI * 2);
    ctx.fillStyle = rgba(weatherAccent, 0.32);
    ctx.fill();
    ctx.beginPath();
    ctx.arc(tx, ty, 4.2, 0, Math.PI * 2);
    ctx.fillStyle = weatherAccent;
    ctx.fill();

    // Center RM badge
    const bw = 52;
    const bx = cx - bw / 2;
    const by = cy - bw / 2;
    ctx.beginPath();
    ctx.roundRect(bx, by, bw, bw, 13);
    ctx.fillStyle = theme.sourceChipSelected;
    ctx.strokeStyle = theme.sourceSelectionBorder;
    ctx.lineWidth = 1.5;
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = theme.sourceSelectionInk;
    ctx.font = '700 20px "Noto Sans SC", "Segoe UI", sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText('AB', cx, cy + 1);

    ctx.restore();
  }

  window.BenchGauges = { WeatherDial, drawSparkline, drawStartupRing, niceSpeedMax };
})();
