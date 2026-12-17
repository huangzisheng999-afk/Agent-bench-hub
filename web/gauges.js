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
  const cloudPaths = Object.fromEntries(Object.entries(window.benchClouds).map(([key,paths]) =>
    [key,paths.map(d=>Object.assign(new Path2D(d),{source:d}))]));

  class WeatherDial {
    constructor(canvas, {mode}) {
      this.canvas=canvas;
      this.ctx=canvas.getContext('2d');
      this.speed=mode==='speed';
      this.seed=this.speed?0.13:0.61;
      this.time=this.seed*10;
      this.target=this.shown=this.velocity=0;
      this.available=false;
      this.snow=Array.from({length:36},(_,i)=>({
        x:(i*.618+this.seed)%1, y:(i*.291+i*i*.031+this.seed)%1, v: .058+.013*(i%5),
        size:1+i%3*.32, crystal:i%9===1
      }));
      this.bank=Array.from({length:30},(_,i)=>({mass:1+.6*Math.sin(i*3.8+this.time),slip:0}));
      this.strike=-1;
      this.nextStrike=this.time+1.4;
      this.water=0;
    }

    setData({fraction,valueText,unitText,available=true,warning=false,active=false}) {
      this.target=available?unit(+fraction||0):0;
      this.available=available;
      this.valueText=valueText;
      this.unitText=unitText;
      this.warning=available && warning;
      this.active=available && active && this.target>0;
      if(!available || this.target===0) this.shown=this.velocity=0;
    }

    setTheme(theme,weather) {
      this.theme=theme;
      this.weather=weather;
    }

    step(dt,still,preview=false) {
      if(!still) this.time+=dt;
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

    draw() {
      const c=this.canvas, g=this.ctx, th=this.theme;
      const w=c.clientWidth,h=c.clientHeight,s=Math.min(w,h)/272,dpr=Math.max(1,devicePixelRatio);
      if(!s||!th) return;
      if(c.width!==Math.round(w*dpr)||c.height!==Math.round(h*dpr)){
        c.width=Math.round(w*dpr);c.height=Math.round(h*dpr);
      }
      g.save();
      g.clearRect(0,0,c.width,c.height);
      g.translate(c.width/2,c.height/2+(this.speed?5:0)*s*dpr);
      g.scale(dpr*s,dpr*s);
      g.lineCap=g.lineJoin='round';
      g.textAlign='center';g.textBaseline='middle';
      this.scale=s;
      this.start=(this.speed?160:140)*DEG;
      this.sweep=(this.speed?220:260)*DEG;
      this.end=this.start+this.sweep*this.shown;
      const {start:a,sweep:b,end:e,time:t}=this;
      const fx=th.fx, r=105, width=th.arcWidth||14;
      const fog=this.weather==='foggy', rain=this.weather==='rainy', snow=this.weather==='snowy';
      const y=this.speed?49:0;
      const color=this.warning?th.warning:th.gaugePrimary;
      this.arc(r,a,a+b,th.track,width,'轨道');
      this.arc(r-width/2+1,a,a+b,snow?fx.frost:th.surface,1.2,'内缘');
      if(rain)this.water=0;
      if(this.available && this.shown>0){
        this.arc(r,a,e,color,width,'进度');
        if(rain) this.rain(r,width);
      }
      if(this.available){
        if(fog) this.fog(y);
        if(snow) this.snowfall(r+width/2);
        if(this.weather==='clear-day') this.sun();
        if(this.weather==='cloudy') this.clouds();
        if(rain||this.weather==='thunderstorm') this.storm(rain);
      }
      // Draw needle below ticks and labels, never above numbers.
      if(this.speed&&this.available){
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
          this.label(String(i*5),x,yy,12,11,th.muted,500);
        }
      }
      this.label(this.valueText||'—',0,y,this.speed?35:37,24,
        !this.available?th.faint:this.warning?th.warning:fog?fx.lamp:th.ink,700);
      if(this.speed || !this.available)
        this.label(this.available?this.unitText:'暂无采样',0,y+31,14,12,th.muted,500);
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
    wash(x,y,rx,ry,color,alpha,name){
      const g=this.ctx;
      g.save();g.translate(x,y);g.scale(1,ry/rx);
      const grad=g.createRadialGradient(0,0,0,0,0,rx);
      grad.addColorStop(0,rgba(color,alpha));grad.addColorStop(1,rgba(color,0));
      this.dot(0,0,rx,grad,name);g.restore();
    }
    sun(){
      const {end:e,time:t,theme:{fx}}=this;
      const [x,y]=polar(0,0,115,e);
      this.wash(x,y,18,18,fx.sun,.28,'日晕');
      for(const k of [-1,1]){
        const a=e+k*(.14+.016*Math.sin(t*1.1));
        this.line([polar(0,0,113,a),polar(0,0,119,a)],rgba(fx.sun,fx.beam??.73),3,'伴飞光束');
      }
      this.dot(x,y,8,fx.sun,'暖阳');
      const core=this.ctx.createRadialGradient(x-1,y-1,1,x,y,7);
      core.addColorStop(0,fx.sunCore);core.addColorStop(1,fx.sun);
      this.dot(x,y,7,core,'日芯');
    }
    clouds(){
      const {end:e,time:t,theme:{fx}}=this;
      const [x,y]=polar(0,0,114,e);
      const k=this.shown ? .98 : .69;
      for(const i of [-1,1]){
        const u=x+i*(6+1.6*Math.sin(.85*t)), v=y+i*3;
        this.silhouette(u,v, i===1?34*k:28*k,i===1?fx.cloud:fx.cloudLine,fx.cloudLine,'extreme',i===1?'前云':'后云');
      }
    }
    silhouette(x,y,size,fill,stroke,variant='extreme',name='乌云'){
      const g=this.ctx;
      g.save();g.translate(x,y);g.scale(size/128,size/128);g.translate(-64,-62);
      g.lineWidth=1.15*128/size;
      for(const path of cloudPaths[variant]){
        g._part=name;g.strokeStyle=stroke;g.stroke(path);g.fillStyle=fill;g.fill(path);
      }
      g.restore();
    }
    rain(r,width){
      // Unroll the glass channel into angle (downstream) and radius (cross-stream).
      const {start:a,end:e,sweep:b,shown:f,time:t,theme:th}=this;
      const water=this.warning?th.warning:th.fx.rain;
      const h=width/2-1;
      this.arc(r,a,e,this.warning?th.warningWash:th.fx.cloud,width-2,'玻璃内腔');
      this.dot(...polar(0,0,r,a),h,water,'瓶底');
      this.arc(r+h-1,a,e,rgba(th.white,.68),1.1,'玻璃反光');
      this.water=Math.min(f,Math.max(.05,f/8));
      const level=a+b*this.water;
      // Meniscus follows a travelling wave across the bore.
      for(let i=-h+1;i<=h-1;i+=1.4){
        const angle=Math.min(e,level+.012*Math.sin(2.7*t+i*.52));
        this.arc(r+i,a,angle,water,1.8,'水面');
      }
      if(e<=level) return;
      for(let i=0;i<12;i++){
        const u=(t*(.34+(i%3)*.061)+i*.619+this.seed)%1;
        const tip=e-(e-level)*u*u;
        const tail=Math.min(e,tip+.018+.11*u);
        const side=i%2?1:-1;
        const radial=side*(h-1.6)*Math.sin(unit(u/.32)*Math.PI/2);
        const pts=[];
        for(let j=0;j<=6;j++){
          const v=j/6;
          pts.push(polar(0,0,r+radial*(1-v*(u<.32 ? .45 : 0)),tip+(tail-tip)*v));
        }
        this.line(pts,rgba(water,.7),1.6+u,'沿壁汇流');
        this.dot(...pts[0],1.6,water,'雨滴');
      }
    }
    fog(y){
      const {time:t,theme:th}=this;
      for(let layer=0;layer<2;layer++){
        if(layer) this.wash(0,y,76,46,th.fx.mist,.63,'雾灯');
        for(let i=0;i<4;i++){
          const x=(i%2?1:-1)*43+12*Math.sin(t*.49+i+layer);
          const v=(i-1.5)*31+9*Math.cos(t*.33+i)+layer*16;
          this.wash(x,v,66,16+i*2,layer?th.white:th.fx.cloudLine,layer ? .67 : .21,'流雾');
        }
      }
    }
    storm(rain){
      const {time:t,end:e,theme:th}=this,fx=th.fx;
      const [x,y]=polar(0,0,113,e);
      this.silhouette(x,y,46,th.muted,th.ink,rain?'extreme-drizzle':'extreme');
      if(rain||!this.speed||!this.active||this.still){
        this.strike=-1;this.nextStrike=Math.max(this.nextStrike,t+.9);return;
      }
      if(t>=this.nextStrike){
        this.strike=t;
        this.nextStrike=t+3.7+Math.random()*4.9;
      }
      const u=t-this.strike;
      if(this.strike<0||u>.48) return;
      this.wash(x,y,12,7,fx.core,.6*Math.sin(u/.48*Math.PI),'云内微光');
      const pose=Math.floor(u*18);
      const point=(j,branch=0)=>{
        const r=100-j*6, offset=Math.sin(j*1.7+pose*.9)*2.7+Math.sin(j*.73)*4+branch;
        return [r*Math.cos(e)-offset*Math.sin(e),r*Math.sin(e)+offset*Math.cos(e)];
      };
      const end=u<.1?3:15;
      const fade=unit((.48-u)/.20);
      for(let i=0;i<end;i++){
        if(u>.28 && ((i*7+pose)%11)/11>fade)continue;
        const pts=[point(i),point(i+1)];
        this.line(pts,rgba(fx.bolt,fade),u<.1?1.2:3.4-i*.1,'主放电');
        this.line(pts,rgba(fx.core,fade),1.15,'电弧内核');
        if(u>.16 && [3,8,11].includes(i)){
          const side=i===8?-1:1;
          this.line([point(i),point(i+1,6*side),point(i+2,9*side),point(i+2.6,18*side)],
            rgba(fx.bolt,fade),1.45,'分支');
        }
      }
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

  window.BenchGauges = { WeatherDial, drawSparkline, drawStartupRing };
})();
