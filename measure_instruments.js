/* Test-only WebView2 fixture. Loaded only by verify_instruments.py; not under web/. */
(() => {
  const {key,mode} = window.probeSetup;
  const el = id=>document.getElementById(id);
  const all = selector=>[...document.querySelectorAll(selector)];
  const wait = ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const post = data=>fetch(key, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const errors=[], mounted={}, trends={}, paints={}, checks=[], samples={};
  const check=(ok,label)=>{ if(!ok) throw new Error(label); checks.push(label); };
  const near=(x,y)=>Math.abs(x-y)<.001;
  const sendError=e=>post({error:String(e?.stack || e)});
  addEventListener('error',e=>errors.push(String(e.message)));
  addEventListener('unhandledrejection',e=>errors.push(String(e.reason)));

  // Override media queries in the temporary host only, not Windows settings.
  const match=window.matchMedia.bind(window);
  const reduced = new EventTarget();
  const rainBoards=['rain','compact','dpi125','dpi150'].includes(mode);
  const snowBoards=mode==='snow';
  reduced.matches = mode==='boards' || rainBoards || snowBoards;
  window.matchMedia=s=>s==='(prefers-reduced-motion: reduce)' ? reduced : match(s);
  const reduce = value=>{
    reduced.matches=value;
    reduced.dispatchEvent(Object.assign(new Event('change'),{matches:value}));
  };
  const draw=BenchGauges.WeatherDial.prototype.draw;
  BenchGauges.WeatherDial.prototype.draw=function(...args) {
    const id=this.canvas.id;
    mounted[id]=this;
    paints[id]=(paints[id]||0)+1;
    return draw.apply(this,args);
  };
  const spark=BenchGauges.drawSparkline;
  BenchGauges.drawSparkline=(canvas,values,color,opts)=>{
    const coords=spark(canvas,values,color,opts);
    if (canvas?.id) trends[canvas.id]={coords:coords || [],color,opts};
    return coords;
  };
  function hex(str) {
    if (!str || str==='transparent'||str==='rgba(0, 0, 0, 0)') return null;
    if (str[0]==='#') return str;
    const c=document.createElement('canvas').getContext('2d');
    c.fillStyle=str;
    if (c.fillStyle[0]==='#') return c.fillStyle;
    c.fillRect(0,0,1,1);
    return '#'+[...c.getImageData(0,0,1,1).data].slice(0,3).map(n=>n.toString(16).padStart(2,'0')).join('');
  }
  const current = (preview=false)=>['speed','context'].map(key=>mounted[(preview?'pers-':'')+'gauge-'+key]);
  const scene = dial=>BenchInstruments.compose(dial);
  const role = (dial,tag)=>scene(dial).find(x=>x.role===tag);
  const val = dial=>role(dial,'value').value;

  function measure(target) {
    const preview=target.startsWith('personalize');
    const box=document.querySelector(preview?'.hero-stage-card':'.dual-gauge-grid');
    const bounds=box.getBoundingClientRect();
    const [speed,context]=current(preview);
    const container = preview?box:document.querySelector('.main-shell');
    const record={target,w:bounds.width,h:bounds.height,weather:speed.weather,
      variant:speed.theme.instrument.variant, dials:[], layers:[],bg:hex(getComputedStyle(container).backgroundColor)};
    function rect(el) {
      const b=el.getBoundingClientRect();
      return {x:b.x-bounds.x,y:b.y-bounds.y,w:b.width,h:b.height};
    }
    function surface(el,name,mode) {
      const css=getComputedStyle(el), b=rect(el);
      if (!b.w || !b.h) return;
      record.layers.push({kind:'box',name,mode,...b,r:parseFloat(css.borderTopLeftRadius)||0,
        fill:hex(css.backgroundColor),stroke:hex(css.borderTopColor),line:parseFloat(css.borderTopWidth)||0});
    }
    function label(el) {
      const css=getComputedStyle(el), b=rect(el);
      if (!b.w || !b.h || !el.textContent.trim()) return;
      const range=new Range(); range.selectNodeContents(el);
      const r=range.getBoundingClientRect();
      record.layers.push({kind:'text',text:el.textContent.trim(), x:r.x-bounds.x,y:r.y-bounds.y,
        w:r.width,h:r.height, size:parseFloat(css.fontSize), weight:Number(css.fontWeight),fill:hex(css.color)});
    }
    function line(el,side) {
      const css=getComputedStyle(el), b=rect(el);
      const w=parseFloat(css['border'+side+'Width']);
      if (w) record.layers.push({kind:'line',...b, vertical:side==='Left',line:w,stroke:hex(css['border'+side+'Color'])});
    }
    if (preview) {
      surface(box,'个性化 · 仪表预览');
      surface(box.querySelector('.hero-stage-divider'),'面板分隔线');
      for (const b of box.querySelectorAll('.hero-stage-left button')) surface(b,b.textContent.trim()+' · 按钮');
      for (const t of box.querySelectorAll('.hero-theme-title,.cloud-layout-title,.hero-stage-left button')) label(t);
    }
    for (const [i,d] of [speed,context].entries()) {
      const side=i?'context':'speed', card=d.canvas.closest(preview?'.hero-dial-card':'.gauge-card');
      surface(card,i?'上下文占用卡片':'模型输出速度卡片',side);
      for(const t of card.querySelectorAll('.card-title,.dial-caption,.trend-caption,.foot-label,.foot-value,.hero-dial-head span')) label(t);
      if(!preview){
        line(card.querySelector('.gauge-card-foot'),'Top');
        for (const metric of card.querySelectorAll('.foot-metric')) line(metric,'Left');
        const chart=card.querySelector('.mini-spark');
        record.layers.push({kind:'spark',...rect(chart),...trends[chart.id]});
      }
      record.dials.push({...rect(d.canvas),width:Math.min(d.canvas.clientWidth,d.canvas.clientHeight),side,scene:scene(d),
        available:d.available,warning:d.warning,shown:d.shown,motionTime:d.motionTime});
    }
    return record;
  }
  let prepare;
  const show = async target=>{
    await prepare(target); await wait(210);
  };
  const keydown = key=>document.body.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true,cancelable:true}));
  const paintCount = id=>paints[id]||0;
  const click = id=>el(id).click();

  // Sample the mounted dial while automatic playback is held. Keep the
  // original vector commands alongside the close-up of its WebView2 pixels.
  async function sequence() {
    const [dial]=current(), saved=dial.motionTime, frames=[];
    const canvas=document.createElement('canvas'), g=canvas.getContext('2d');
    const times=[.835,1.015,1.355,1.725,2.08,2.27,2.45];
    const names=['接近','撞击','汇聚','滑落','悬停','拉丝','滴落'];
    const card=252, gap=12;
    canvas.width=(card+gap)*times.length+gap;
    canvas.height=578;
    g.fillStyle='#e6f1f3';g.fillRect(0,0,canvas.width,canvas.height);
    g.textAlign='center';
    try {
      for (const [i,time] of times.entries()) {
        dial.motionTime=time;
        dial.draw();
        const x=gap+i*(card+gap);
        const source=dial.canvas, mid=source.width/2;
        frames.push({time,title:names[i],side:'speed',scene:scene(dial),width:272});
        g.fillStyle=dial.theme.instrument.style.speed.card.color;
        g.beginPath();g.roundRect(x,12,card,554,15);g.fill();
        g.fillStyle='#244e4c'; g.font='700 24px "Microsoft YaHei UI",sans-serif';
        g.fillText(names[i],x+card/2,55);
        g.drawImage(source,mid-324,12,240,464,x+6,76,240,464);
      }
      const body=await new Promise(resolve=>canvas.toBlob(resolve));
      const res=await fetch(key+'/sequence',{method:'POST',body});
      if(!res.ok) throw Error('sequence');
    } finally {dial.motionTime=saved;dial.draw();}
    return frames;
  }

  window.startProbe = () => {
    prepare = window.__benchPrepareCapture;
    if (rainBoards || snowBoards) {
      window.__benchPrepareCapture=async target=>{
        try {
          if(target.startsWith('spring-') || target==='heavy-warning') {
            const level=target==='heavy-warning'?'heavy':target.slice(7);
            document.querySelector('[data-rain="'+level+'"]').click();
            await prepare(target==='heavy-warning'?'warning':'normal');
          } else if(target==='winter-heavy') {
            document.querySelector('[data-season="winter"]').click();
            await prepare('normal');
          } else if(target.startsWith('personalize')) {
            await prepare('personalize');
            if(target==='personalize-tokens') click('btn-pers-tokens');
          } else await prepare(target);
          await wait(145);
          const rec=measure(target);
          rec.viewport=[innerWidth,innerHeight,devicePixelRatio];
          rec.intensity=current(target.startsWith('personalize'))[0].theme.instrument.intensity;
          if(rainBoards && target==='spring-heavy') rec.sequence=await sequence();
          if(errors.length) throw Error(errors.join(';'));
          await post(rec);
        } catch(e){await sendError(e);}
      };
    } else if (mode==='boards') {
      window.__benchPrepareCapture = async target=>{
        try {
          reduce(!target.startsWith('personalize'));
          await prepare(target);
          await wait(210);
          await post(measure(target));
        } catch(e) {await sendError(e);}
      };
    } else {
      (async()=>{
        for (let i=0;i<120 && !window.__benchReady;i++) await wait(50);
        check(window.__benchReady,'temporary WebView2 ready');
        await document.fonts.ready;
        await wait(250);
        if (mode==='film') await film();
        else if (mode==='clip') await clip();
        else if (mode==='raincheck') {
          await raincheck();
          check(!errors.length,errors.join(';') || 'no JS errors');
          await post({passed:true,checks,samples});
        }
        else {
          await layout();
          if (mode==='review') await review();
          check(!errors.length,'JavaScript: '+(errors.join('; ')||'no errors'));
          await post({passed:true,checks,samples});
        }
      })().catch(sendError).finally(()=>click('btn-win-close'));
    }
  };

  async function layout() {
    // Test each arrangement, the minimum window and both personalization dials.
    samples.viewport=[innerWidth,innerHeight,devicePixelRatio];
    for (const target of ['weather-clear-day','cloud-c','cloud-a','cloud-b','personalize-sample']) {
      await show(target);
      const preview=target.startsWith('personalize');
      const rec=measure(target), [s,c]=rec.dials;
      const cards=all(preview?'.hero-dial-card':'.gauge-card');
      const rects=cards.map(card=>card.getBoundingClientRect());
      const label=target+' '+innerWidth+': ';
      check(cards.every(card=>card.scrollWidth<=card.clientWidth+1),label+'cards fit');
      check(rects.every(r=>r.left>=0 && r.right<=innerWidth+1),label+'no window clipping');
      check(Math.abs(s.y-c.y)<1 && Math.abs(s.w-c.w)<1 && Math.abs(s.h-c.h)<1,label+'dial centers aligned');
      check(s.w>=184 && Math.abs(s.h-s.w)<1 && Math.abs(c.h-c.w)<1,label+'square dials');
      check(rects.every(r=>r.height>c.h+14) && Math.abs(rects[0].height-rects[1].height)<1,label+'equal cards');
      check(rec.dials.every(dial=>dial.scene.filter(cmd=>cmd.kind==='text').every(cmd=>
        cmd.y+cmd.size/2<118 && cmd.y-cmd.size/2>-94)),label+'text safe area');
      if (!preview) {
        const foot=all('.gauge-card-foot');
        check(foot.every(row=>row.getBoundingClientRect().top>
          row.parentElement.querySelector('canvas.dial-canvas').getBoundingClientRect().bottom-18),label+'stats below dials');
        check(all('.foot-value,.foot-label').every(n=>n.scrollWidth<=n.clientWidth+1),label+'statistics fit');
      } else {
        check(val(current(true)[0])==='81.2' && val(current(true)[1])==='18.4%',label+'reference pair');
        check(all('[data-cloud]').every(b=>b.offsetHeight>22 && b.getBoundingClientRect().right<=innerWidth),label+'all options fit');
        const n=all('[data-cloud][aria-pressed=true]');
        check(n.length===1 && n[0].dataset.cloud==='b',label+'selection survives navigation');
      }
      samples[target]=[s.w,c.w,rec.w,rec.h];
    }
    await show('cloud-c');
    await show('warning');
    const feet=all('.gauge-card-foot');
    const bottom=Math.max(...feet.map(node=>node.parentElement.getBoundingClientRect().bottom));
    samples.alertBottom=bottom;
    check(bottom<=innerHeight+1,'alert and complete statistics visible at '+innerWidth+'x'+innerHeight+' (bottom '+bottom+')');
    await show('normal');
  }

  async function review() {
    await show('personalize-sample');
    // Switch using the actual segmented buttons, not capture-only assignments.
    for (const key of ['a','b','c']) {
      document.querySelector('[data-cloud="'+key+'"]').click();
      await wait(120);
      const [s,c]=current(true);
      check(s.theme.instrument.variant===key && c.theme.instrument.variant===key,'paired arrangement '+key);
      const list=scene(s).map(c=>c.role);
      check(list.indexOf('behind')>0 && list.indexOf('behind')<list.indexOf('progress') &&
        list.indexOf('front')>list.indexOf('progress') && list.indexOf('value')>list.indexOf('front'),'cloud depth '+key);
      const boot=await (await fetch('/api/bootstrap')).json();
      check(boot.cloudVariant===key,'layout saved to isolated state '+key);
    }
    const pId='pers-gauge-speed';
    const count=async (id,ms)=>{const before=paintCount(id);await wait(ms);return paintCount(id)-before;};
    const drift=await count(pId,500);
    samples.cloudPreviewHz=drift*2;
    check(drift>=2,'cloud preview runs');
    click('btn-pers-pause'); await wait(90);
    check(await count(pId,300)===0,'pause has zero scheduled redraws');
    click('btn-pers-warn'); await wait(160);
    check(current(true)[1].warning && val(current(true)[1])==='88.0%','paused warning preview');
    click('btn-pers-warn'); click('btn-pers-pause'); await wait(120);
    check(await count(pId,250)>0,'preview resumes');
    reduce(true); await wait(160);
    const frozen=JSON.stringify(current(true).map(scene));
    const pair=current(true).map(val);
    check(pair[0]==='81.2' && pair[1]==='18.4%', 'reduced motion freezes on reference sample: '+JSON.stringify([pair,el('btn-pers-pause').innerText,current(true).map(d=>[d.still,d.target,d.weather]),errors]));
    check(await count(pId,220)===0 && JSON.stringify(current(true).map(scene))===frozen,'reduced motion freezes the current paired preview');
    await show('cloud-c');
    let [speed,ctx]=current();
    check(near(speed.target,.382) && near(ctx.target,.372),'monitor uses live payload not reference illustration');
    check(await count('gauge-speed',250)===0,'reduced monitor stable');
    reduce(false); await wait(120);
    samples.cloudMonitorHz=2*await count('gauge-speed',500);
    check(samples.cloudMonitorHz>6,'monitor cloud drift');
    window.dispatchEvent(new Event('blur')); await wait(130);
    const hiddenPhase=speed.motionTime;
    check(await count('gauge-speed',250)===0 && speed.motionTime===hiddenPhase,'blur pauses decorative motion');
    window.dispatchEvent(new Event('focus')); await wait(160);
    check(speed.motionTime>hiddenPhase && speed.motionTime-hiddenPhase<.26,'focus resumes without catching up');
    keydown('F9'); await wait(320);
    check(speed.weather==='clear-day' && ctx.weather==='clear-day','F9 clear day');
    samples.sunMonitorHz=2*await count('gauge-speed',500);
    check(samples.sunMonitorHz>=4 && samples.sunMonitorHz<22,'settled sun cadence');
    const ray=role(speed,'sun-rays'), ring=role(ctx,'sun-rays');
    check(near((ring.angle-ray.angle),Math.PI/8),'rays 22.5 degrees out of phase');
    const firstTime=speed.motionTime;
    speed.motionTime+=20;
    const second=role(speed,'sun-rays');
    check(near(second.angle-ray.angle,2*Math.PI) && near(second.x,ray.x) && near(second.y,ray.y),'20s rotation around fixed core');
    speed.motionTime=firstTime;
    check(near(Math.hypot(ray.x,ray.y),121.5),'sun sits outside cap');
    check(role(speed,'beam-inner') && !role(ctx,'beam-outer'),'only the speed needle casts light');
    const beam=role(speed,'beam-outer').points;
    const distance=(a,b)=>Math.hypot(a[0]-b[0],a[1]-b[1]);
    check(near(distance(beam[0],beam[3]),distance(beam[1],beam[2])) &&
      near(distance(beam[0],beam[3]),10.08),'parallel beam sides');
    for (const weather of ['weather-clear-day','cloud-c']) {
      await show(weather);
      await show('zero');
      check(val(speed)==='0.0' && val(ctx)==='0.0%' && !role(ctx,'progress'),weather+' zero measurement');
      check(Boolean(role(speed,'sun-core'))===(weather==='weather-clear-day') && !role(ctx,'front'),weather+' empty arc decorations');
      await show('missing');
      check([speed,ctx].every(d=>!d.available && val(d)==='—' && !role(d,'needle') && !role(d,'progress') &&
        !role(d,'sun-core') && !role(d,'beam-inner') && !role(d,'front')),weather+' missing is not zero');
      check(await count('gauge-speed',240)===0,weather+' missing is idle');
      await show('warning');
      check(ctx.warning && val(ctx)==='88.0%' && role(ctx,'progress').stroke===ctx.theme.warning &&
          role(ctx,'value').fill===ctx.theme.warning && role(ctx,'status').value.includes('80%'),weather+' warning stays legible');
      await show('normal');
    }
    await show('cloud-c');
    const startTime=speed.motionTime,y0=role(speed,'front').y;
    speed.motionTime+=3;
    check(near(y0,role(speed,'front').y),'3s seamless cloud loop');
    speed.motionTime=startTime;
    const points=scene(speed).filter(x=>x.role==='front'||x.role==='behind');
    const savedEnd=speed.end;
    speed.end=speed.start+.002;
    check(!role(speed,'front')&&!role(speed,'behind'),'no pile-up on short fills');
    speed.end=speed.start+speed.sweep;
    const full=scene(speed).filter(x=>x.role==='front'||x.role==='behind');
    check(full.length>points.length && near(points[0].x,full[0].x),'anchors stay put on changing data');
    speed.end=savedEnd;
    await show('weather-rainy');
    check(speed.theme.instrument && document.documentElement.hasAttribute('data-instruments'),'rain pair');
    for(const w of ['snowy']) {
      await show('weather-'+w);
      check([speed,ctx].every(d=>d.weather===w && d.theme.instrument && role(d,'progress')) &&
          document.documentElement.hasAttribute('data-instruments'), w+' paired instruments');
      // Exercise the real legacy renderer too, as on an older bootstrap without snow styles.
      const resolve=window.BenchInstruments.resolve;
      try {
        window.BenchInstruments.resolve=(data,weather,...args)=>resolve(
          weather==='snowy'?{...data,styles:{...data.styles,snowy:null}}:data,weather,...args);
        await show('weather-rainy');
        await show('weather-'+w);
      check(speed.weather===w && !speed.theme.instrument && !document.documentElement.hasAttribute('data-instruments'),w+' original renderer');
      } finally { window.BenchInstruments.resolve=resolve; }
    }
    await show('cloud-c');
    let picker=false;
    el('focus-file').addEventListener('click',e=>{e.preventDefault();picker=true;},{once:true});
    keydown('F4');
    check(picker,'F4 opens standard file control');
    const file=await (await fetch(key+'/variation')).blob();
    const dt=new DataTransfer();
    dt.items.add(new File([file],'variation.penpot'));
    el('focus-file').files=dt.files;
    el('focus-file').dispatchEvent(new Event('change',{bubbles:true}));
    for(let i=0;i<50 && speed.theme.instrument.style.fps!==30;i++) await wait(50);
    check(speed.theme.instrument.style.fps===30 && near(role(speed,'front').opacity,.65),'F4 cloud cadence and opacity');
    check(role(speed,'unit').fill==='#235277' && getComputedStyle(ctx.canvas.closest('.gauge-card')).backgroundColor==='rgb(239, 247, 255)','F4 text and card colors');
    keydown('F9'); await wait(420);
    check(role(speed,'progress').width===18 && role(speed,'progress').stroke.b==='#ce5a24' &&
      speed.theme.instrument.style.speed.period.seconds===12 && near(role(speed,'beam-inner').opacity,34/255),'F4 gradient, width, period, beam opacity');
    keydown('F8'); await wait(420);
    check(speed.weather==='cloudy' && ctx.weather==='cloudy','F8 cloudy');
    const fresh=await (await fetch('/api/bootstrap')).json();
    check(fresh.instruments.styles.cloudy.fps===60 &&
      fresh.instruments.styles['clear-day'].speed.period.seconds===20,'F4 stays in this window');
  }

  async function raincheck() {
    const count=async (id,ms)=>{const before=paintCount(id);await wait(ms);return paintCount(id)-before;};
    await show('personalize-sample');
    check(all('[data-weather]').length===4 && new Set(all('[data-weather]').map(b=>b.offsetTop)).size===1,'four cards on one row');
    const [s,c]=current(true);
    for(const level of ['light','moderate','heavy']) {
      document.querySelector('[data-rain="'+level+'"]').click();
      await wait(180);
      check(s.theme.instrument.intensity===level && c.theme.instrument.intensity===level,'both dials: '+level);
      check((await (await fetch('/api/bootstrap')).json()).rainIntensity===level,'server: '+level);
      check(all('[data-rain][aria-pressed=true]').length===1,'one selected');
    }
    // At 18.4% the short arc can dry out between droplets. Pause during
    // actual runoff and verify that both command streams stay unchanged.
    for(let i=0;i<100 && !(role(s,'bead') && role(c,'film'));i++) await wait(25);
    check(role(s,'bead') && role(c,'film'),'water present before pause');
    click('btn-pers-pause');await wait(140);
    const frozen=JSON.stringify([scene(s),scene(c)]);
    check(await count(s.canvas.id,300)===0 && role(s,'bead') && role(c,'film') &&
      frozen===JSON.stringify([scene(s),scene(c)]),'static beads and film on pause');
    click('btn-pers-pause');reduce(true);await wait(160);
    check(await count(s.canvas.id,240)===0 && role(c,'bead') && role(s,'streak'),'reduced motion');
    click('btn-pers-tokens');await wait(100);
    check(el('pers-token-drawer').textContent.includes(s.theme.instrument.style.speed.bead.color),'water tokens');
    // First sample the normal mounted renderer. Repeated getImageData below
    // can switch a WebView2 canvas to software; measure that separately too.
    await show('warning');
    const [d,ctx]=current();
    reduce(false);
    await wait(460);
    const startHz=performance.now();
    samples.warningHz=1000*await count(d.canvas.id,2000)/(performance.now()-startHz);
    reduce(true);
    await wait(170);
    check([d,ctx].every(o=>o.canvas.clientWidth>1.8*o.canvas.clientHeight),'card-wide canvas');
    check(ctx.warning && role(ctx,'progress').stroke===ctx.theme.warning && val(ctx)==='88.0%','warning');
    // Compare the real warning canvases with rain temporarily suppressed.
    // Only pixels completely inside the rim are counted (no boundary AA).
    samples.dryPixels=[];
    for (const dial of [d,ctx]) {
      const {width:w,height:h}=dial.canvas;
      const pixels=()=>new Uint32Array(dial.ctx.getImageData(0,0,w,h).data.buffer);
      const layers=BenchRain.layers;
      // The first readback can migrate the canvas to a CPU raster surface.
      // Check a repeated wet control and dry pass after the same warm-up.
      const first=pixels();
      dial.draw();pixels();
      dial.draw();const control=pixels();
      dial.draw();const full=pixels();
      let dry;
      try {
        BenchRain.layers=()=>[];
        dial.draw();
        dry=pixels();
      } finally { BenchRain.layers=layers; dial.draw(); }
      const radius=(105+role(dial,'progress').width/2)*Math.min(w,h)/272;
      let inside=0,changed=0,outside=0,warmup=0,repeat=0;
      for(let i=0;i<w*h;i++){
        if(Math.hypot(i%w+.5-w/2,Math.floor(i/w)+.5-h/2)<radius-1){
          inside++;
          if(first[i]!==full[i]) warmup++;
          if(control[i]!==full[i]) repeat++;
          if(full[i]!==dry[i]) changed++;
        } else if(full[i]!==dry[i]) outside++;
      }
      samples.dryPixels.push({inside,changed,outside,warmup,repeat});
      check(changed===0 && repeat===0 && outside>30,dial.canvas.id+' rain entirely exterior: '+JSON.stringify(samples.dryPixels));
      // Check every stage of a complete impact/runoff plus later gusts.
      // Compare only pixels wholly inside the exterior (allow 1 physical
      // pixel for the antialias boundary) and separately count dial faces.
      const saved=dial.motionTime, inner=(105-role(dial,'progress').width/2)*Math.min(w,h)/272;
      const rings=new Uint8Array(w*h);
      let facePixels=0;
      for(let y=0;y<h;y++) for(let x=0;x<w;x++){
        const distance=(x+.5-w/2)**2+(y+.5-h/2)**2;
        if(distance<(radius-1)**2) rings[y*w+x]=1;
        if(distance<inner**2){rings[y*w+x]=2;facePixels++;}
      }
      let rimChanges=0,faceChanges=0,seen=new Set();
      const times=[.35,.51,.835,.92,1.015,1.355,1.725,1.94,2.08,2.27,2.45,2.6,3.8,4.92,8.17,12.61];
      try {
        for(const t of times) {
          dial.motionTime=t;dial.draw();
          const sample=pixels();
          for(let i=0;i<rings.length;i++) if(rings[i] && sample[i]!==dry[i]){
            if(rings[i]===2) faceChanges++;
            else rimChanges++;
          }
          for(const o of scene(dial)) if(o.stage) seen.add(o.stage);
        }
      } finally {dial.motionTime=saved;dial.draw();}
      Object.assign(samples.dryPixels.at(-1),{times,facePixels,faceChanges,rimChanges,stages:[...seen]});
      check(!rimChanges && !faceChanges && seen.size>=4, dial.canvas.id+' multi-frame dry face & rim '+[faceChanges,rimChanges,...seen]);
    }
    for(const target of ['missing','zero']){
      await show(target);
      check(current().every(o=>!role(o,'progress')&&!role(o,'needle')&&!role(o,'film')&&!role(o,'splash')&&role(o,'streak')&&!role(o,'bead')&&!role(o,'drip')&&!role(o,'impact')),target+' ambient only');
    }
    await show('normal');reduce(false);await wait(180);
    const before=performance.now();
    samples.afterReadbackHz=(await count(d.canvas.id,1800))*1000/(performance.now()-before);
    check(samples.warningHz>20 && samples.afterReadbackHz>12,'heavy rain moves');
    for(const [name,stop,resume] of [
      ['blur',()=>dispatchEvent(new Event('blur')),()=>dispatchEvent(new Event('focus'))],
      ['drawer',()=>click('session-detail'),()=>click('btn-drawer-close')],
      ['hidden',()=>{Object.defineProperty(document,'hidden',{value:true,configurable:true});document.dispatchEvent(new Event('visibilitychange'));},
        ()=>{delete document.hidden;document.dispatchEvent(new Event('visibilitychange'));}]
    ]) {
      stop();await wait(180);
      const phase=d.motionTime;
      check(await count(d.canvas.id,330)===0 && d.motionTime===phase,name+' stopped');
      resume();await wait(180);
      check(d.motionTime>phase && d.motionTime-phase<.29,name+' no catch-up');
    }
    let picker=false;
    el('focus-file').addEventListener('click',e=>{e.preventDefault();picker=true;},{once:true});
    keydown('F4');check(picker,'F4 chooser');
    const input=new DataTransfer();
    input.items.add(new File([await (await fetch(key+'/variation')).blob()],'rain.penpot'));
    el('focus-file').files=input.files;
    el('focus-file').dispatchEvent(new Event('change',{bubbles:true}));
    for(let i=0;i<120 && d.theme.instrument.style.fps!==30;i++) await wait(60);
    check([d,ctx].every(dial=>{
      const flow=dial.theme.instrument.style.flow;
      return flow.gust===9 && flow.swell===15 && flow.delay===160 && flow.hold===420;
    }),'F4 changes gust, density modulation, cross-card delay and hang time together');
    check(role(d,'bead').fill==='#558899' && role(d,'streak').stroke==='#387e9f' &&
      role(d,'film').stroke==='#90d5ed' && d.theme.instrument.style.speed.splash.color==='#489bbc' && d.theme.instrument.style.levels.heavy.streaks===30 &&
      d.theme.instrument.style.fps===30,'temporary F4 changes');
    const fresh=(await (await fetch('/api/bootstrap')).json()).instruments.styles.rainy;
    check(fresh.flow.gust===22 && fresh.flow.swell===42 && fresh.flow.delay===380 && fresh.flow.hold===225,
      'F4 leaves the default flow unchanged');
    check(fresh.fps===60 && fresh.speed.bead.color!=='#558899' && fresh.levels.heavy.streaks===34,'no writeback');
  }

  async function film() {
    // Sample the mounted WebView2 monitor canvases at 60 fps.
    reduce(true);
    const out=document.createElement('canvas');
    out.width=1920;out.height=640;
    const g=out.getContext('2d');
    const font='"Microsoft YaHei UI",sans-serif';
    let frame=0;
    const seconds=[6,8,10];
    for(const [j,title] of ['小雨','中雨','大雨'].entries()) {
      all('[data-rain]')[j].click();
      await show(j===2?'warning':'normal');
      const pair=current();
      for(let i=0;i<seconds[j]*60;i++,frame++){
        g.fillStyle=pair[0].theme.instrument.style.canvas;
        g.fillRect(0,0,out.width,out.height);
        g.fillStyle='#234b49';g.textAlign='left';
        g.font='700 31px '+font;
        g.fillText('风过双表   /   '+title,32,56);
        for (const [k,level] of ['小雨','中雨','大雨'].entries()) {
          g.fillStyle=k===j?'#2f746f':'#c8deda';
          g.beginPath();g.roundRect(1612+k*92,37,82,7,4);g.fill();
        }
        for(const [index,d] of pair.entries()){
          d.motionTime=frame/60;
          d.draw();
          const card=d.theme.instrument.style[index?'context':'speed'].card;
          const x=24+948*index,w=924;
          g.fillStyle=card.color;g.strokeStyle=card.border;g.lineWidth=2;
          g.beginPath();g.roundRect(x,86,w,530,20);g.fill();g.stroke();
          g.fillStyle='#203d38';g.font='700 24px '+font;
          g.fillText(index?'上下文占用':'模型输出速度',x+32,131);
          if(index && d.warning){
            g.fillStyle=d.theme.warning;g.font='600 21px '+font;
            g.fillText('告警线 80%',x+w-165,130);
          }
          const scale=Math.min((w-42)/d.canvas.width,450/d.canvas.height);
          const dw=d.canvas.width*scale,dh=d.canvas.height*scale;
          g.drawImage(d.canvas,x+(w-dw)/2,370-dh/2,dw,dh);
        }
        const blob=await new Promise(resolve=>out.toBlob(resolve,'image/png'));
        const res=await fetch(key+'/frame/'+frame,{method:'POST',body:blob});
        if (!res.ok) throw Error('Frame '+frame+' failed');
      }
    }
    await post({frames:frame,fps:60,seconds:24,segments:seconds,
      source:'Mounted WebView2 monitor canvases with synthetic readings. Card framing and titles added for the video.'});
  }

  async function clip() {
    // Keyframe only the synthetic *data*. Every frame uses the attached
    // WebView2 dials, their actual weather paths, gradients and font metrics.
    const themes={};
    for (const variant of ['weather-clear-day','cloud-c','cloud-a','cloud-b']) {
      await show(variant);
      themes[variant]=current()[0].theme;
    }
    await show('personalize-sample');
    reduce(true); await wait(140);
    const pair=current(true);
    const out=document.createElement('canvas');
    out.width=1152;out.height=1112;
    const g=out.getContext('2d');
    const keys=[[0,.406,.184],[1.6,.406,.184],[4.6,.79,.64],[5.3,.79,.64],
      [7.8,.086,.056],[8.1,.086,.056],[9.8,.406,.184],[11,.406,.184],
      [12.4,.64,.49],[13.9,.075,.04],[14.1,.075,.04],[16.7,.716,.63],
      [17.4,.716,.63],[19.7,.406,.184],[20,.406,.184]];
    const label=(txt,x,y,bold,color)=>{
      g.font=(bold?'700 26':'500 20')+'px "Noto Sans SC","Microsoft YaHei UI",sans-serif';
      g.fillStyle=color;
      g.fillText(txt,x,y);
    };
    for(let i=0;i<600;i++){
      const t=i/30;
      const hi=keys.findIndex(a=>a[0]>t), a=keys[hi-1], b=keys[hi];
      const u=(1-Math.cos(Math.PI*(t-a[0])/(b[0]-a[0])))/2;
      const tag=t<8?'cloud-c':t<14?'cloud-a':'cloud-b';
      for (let row=0;row<2;row++) {
        const base=row*556;
        const actual=themes[row?tag:'weather-clear-day'];
        const weather=row?'cloudy':'clear-day';
        g.fillStyle=actual.instrument.style.speed.card.color;
        g.fillRect(0,base,out.width,556);
        const title=row?'多云 '+tag.slice(-1).toUpperCase()+'  ·  '+actual.instrument.layout[0]:'晴天  ·  伴飞暖阳';
        label(title,44,base+56,true,'#242119');
        label(row?'云朵浮动   /   3 秒':'光芒旋转   /   20 秒',914,base+54,false,'#595042');
        for (const [index,d] of pair.entries()) {
          const fraction = a[index+1]+u*(b[index+1]-a[index+1]);
          d.setTheme(actual,weather);
          d.setData({fraction,available:true,active:true,warning:false,
            valueText:index?(fraction*100).toFixed(1)+'%':(fraction*200).toFixed(1),
            unitText:index?'上下文占用':'token/s',statusText:index?'模拟请求':'模拟输出'});
          d.step(0,false,true);
          d.motionTime=t;
          d.draw();
          g.drawImage(d.canvas,50+index*576,base+72,476,476);
        }
      }
      g.fillStyle='#dce6da';g.fillRect(0,555,out.width,2);
      const frame=await new Promise(resolve=>out.toBlob(resolve,'image/png'));
      const res=await fetch(key+'/frame/'+i,{method:'POST',body:frame});
      if (!res.ok) throw Error('Frame '+i+' failed');
    }
    await post({frames:600,fps:30,seconds:20,source:'mounted WebView2 personalization canvases, synthetic readings'});
  }
})();
