/* Clear, overcast & rain: one 272-unit drawing for monitor, preview and editable
 * export. Commands contain no external assets; all weather paths are bundled. */
(() => {
  'use strict';
  const tau = 2 * Math.PI, deg = tau / 360;
  const radius = 105;
  const point = (r, angle) => [r * Math.cos(angle), r * Math.sin(angle)];
  const clamp = x => Math.max(0, Math.min(1, x));
  const gradient = (from, to, a, b, alpha = 1) => ({from, to, a, b, alpha});
  const paths = new Map();

  // Build once per theme change. F4's older workbench overrides still work;
  // a gauge-only file takes precedence without changing the rest of the shell.
  function resolve(data, weather, variant, overrides, preview, intensity='moderate', season='spring', christmas=false) {
    if (!data?.styles[weather]) return null;
    const style = structuredClone(preview?.[weather] || data.styles[weather]);
    const snowChristmas = weather === 'snowy' && Boolean(christmas);
    for (const side of ['speed', 'context']) {
      const d = style[side];
      if (!preview?.[weather]) {
        if (weather==='rainy' && overrides.rain) d.streak.color=overrides.rain;
        if (weather==='snowy' && overrides.ice) d.crystal.color=overrides.ice;
        if (overrides.arc) d.progress.color = overrides.arc;
        if (overrides.width) d.progress.width = overrides.width;
        if (overrides.gauge) d.card.color = overrides.gauge;
        if (weather === 'clear-day') {
          if (overrides.sun) d['sun-core'].bottom = d['sun-rays'].color = overrides.sun;
          if (overrides.sunlight) d['sun-core'].top = overrides.sunlight;
          if (side === 'speed' && overrides.beam != null) {
            for (const key of ['beam-inner', 'beam-outer'])
              d[key].alpha = Math.min(1, d[key].alpha * overrides.beam / .73);
          }
        }
      }
    }
    if (weather === 'cloudy' && overrides.cloud && !preview?.cloudy) {
      for (const layer of Object.values(style.clouds[variant]))
        layer.top = layer.bottom = overrides.cloud;
    }
    if (weather === 'rainy') window.BenchRain.tint(style,season);
    if (weather === 'snowy') window.BenchSnow.tint(style,season,snowChristmas);
    return {style, intensity, variant, christmas:snowChristmas, layout:data.variants[variant], cloud:data.cloud, rays:data.rays};
  }

  // The logo has a 128-unit viewBox. Anchors belong to the arc, not to the
  // moving tip: a short sample only reveals the clouds it actually passes.
  function clouds(scene, dial, settings, depth) {
    const {start, end, motionTime, speed} = dial;
    const {style, layout:[,repeat,slots], variant, cloud} = settings;
    const paint = style.clouds[variant][depth], step = Math.min(1, radius/112);
    const distance = (end - start)*radius/step;
    const phase = motionTime/3 + (speed ? 0 : .21);
    for (let band=0; band<=Math.floor(distance/repeat); band++) {
      for (let i=0; i<slots.length; i++) {
        const [slot, offset, size, layer] = slots[i];
        if (layer !== depth) continue;
        const pos = slot + band*repeat, reveal = clamp((distance-pos-5)/12);
        if (reveal <= 0) continue;
        const [x,y] = point(radius+offset, start+pos*step/radius);
        const scale = size/128;
        const lift = -1.5*(1-Math.cos(tau*(phase + (i+band*slots.length)*.17)))*scale;
        scene.push({role:depth, kind:'svg', source:cloud, x, y:y+lift, scale, angle:0,
          fill:gradient([64,39],[64,89],paint.top,paint.bottom),
          stroke:paint.outline, width:1, opacity:reveal*paint.alpha, reveal});
      }
    }
  }

  function sunny(scene, dial, settings, p, width) {
    const {end, motionTime, speed} = dial;
    const [x,y] = point(radius + width/2 + 9.5, end);
    const scale = 28/128, core = p['sun-core'], r = 20.5*scale;
    const period = settings.style.speed.period.seconds;
    const angle = tau*(motionTime/period + (speed ? 0 : 1/16));
    if (speed) {
      const [tx,ty] = point(radius,end);
      for (const [role,ratio] of [['beam-outer',.36],['beam-inner',.23]]) {
        const [dx,dy] = point(width*ratio,end+tau/4);
        const {color,alpha} = p[role];
        scene.push({role, kind:'polygon', points:[[-dx,-dy],[tx-dx,ty-dy],[tx+dx,ty+dy],[dx,dy]],
          fill:gradient([0,0],[tx,ty],color,color,0), opacity:alpha});
      }
    }
    scene.push({role:'sun-rays', kind:'svg', source:settings.rays, x, y, scale, angle,
      fill:p['sun-rays'].color});
    scene.push({role:'sun-core', kind:'circle', x, y, r,
      fill:gradient([x,y-r],[x,y+r],core.top,core.bottom), stroke:core.outline, width:3.5*scale});
  }

  function labelCenter(start,sweep,i) {
    return point(i===0 || i===4 ? 77 : 80,start+sweep*i/4);
  }

  // Cut the physical needle at numeral bounds, instead of stroking the text.
  // Distances along the unit ray preserve the original taper on both sides.
  function needleSections(start,sweep,end,tip) {
    const unit=point(1,end);
    for(let i=0;i<5;i++) {
      const center=labelCenter(start,sweep,i);
      const half=[i===0 ? 7 : i===1 ? 11 : 15,9];
      let enter=0, leave=tip;
      for(let axis=0;axis<2;axis++) {
        const v=unit[axis], c=center[axis], h=half[axis];
        if(Math.abs(v)<1e-8) {
          if(Math.abs(c)>h) leave=0;
          continue;
        }
        const a=(c-h)/v, b=(c+h)/v;
        enter=Math.max(enter,Math.min(a,b));
        leave=Math.min(leave,Math.max(a,b));
      }
      if(leave>enter) return leave<tip-.5 ? [[0,enter],[leave,tip]] : [[0,enter]];
    }
    return [[0,tip]];
  }

  function compose(dial) {
    const {theme, speed, start, end, sweep, available, warning, scale} = dial;
    const settings = theme.instrument, clear = dial.weather === 'clear-day';
    const p = speed ? settings.style.speed : settings.style.context;
    const rain = dial.weather === 'rainy' ? window.BenchRain.layers(dial,p,radius) : null;
    const snow = dial.weather === 'snowy' ? window.BenchSnow.layers(dial,p,radius) : null;
    const weatherFx = rain || snow;
    const alert = p.alert?.color || theme.warning;
    const w = p.progress.width, scene = [];
    const arc = (role, r, from, to, stroke, width) =>
      scene.push({role,kind:'arc',r,from,to,stroke,width});
    const text = (role, value, x, y, size, weight, fill, max, halo) =>
      scene.push({role,kind:'text',value,x,y,size,weight,fill,max,halo});
    arc('track', radius, start, start+sweep, p.track.color, w);
    arc('rim', radius-1.6, start, start+sweep, p.rim.color, 1);

    for (const major of [false,true]) {
      const lines = [], role = major ? 'major' : 'minor';
      const r = radius - (speed ? 5.5 : 4);
      const len = speed ? (major ? 8.6 : 4) : (major ? 5.2 : 2.8);
      for (let i=0; i<=44; i++) {
        if ((i%11 === 0) !== major) continue;
        const angle = start+sweep*i/44;
        lines.push([point(r,angle),point(r-len,angle)]);
      }
      scene.push({role,kind:'lines',lines,stroke:p[role].color,width:major ? 1.35 : .85});
    }

    if (available && end > start) {
      if (!clear && !weatherFx) clouds(scene,dial,settings,'behind');
      const base = warning ? alert : p.progress.color;
      if (clear && !warning && p.progress.tip) {
        // A chord-aligned gradient alone can tint the start of a long sweep.
        const fade = end - Math.min(52*deg, (end-start)*.55);
        const ramp = gradient(point(radius,fade),point(radius,end),base,p.progress.tip);
        let lead = start;
        if (end-start > Math.PI) {
          arc('lead',radius,start,fade,base,w);
          lead = fade;
        }
        arc('progress',radius,lead,end,ramp,w);
      } else arc('progress',radius,start,end,base,w);
    }

    if (weatherFx) scene.push(...weatherFx);
    if (speed && available && (!weatherFx || end>start)) {
      const [ux,uy] = point(1,end+tau/4);
      const baseHalf = 2.6, tipHalf = 1.05;
      scene.push({role:'counterweight',kind:'lines',stroke:p.needle.color,width:2.6,
        lines:[[[0,0],point(-Math.min(9,(radius-9)*.085),end)]]});
      const tip=radius-9;
      function edge(r,sign) {
        const [x,y]=point(r,end);
        const half=baseHalf+(tipHalf-baseHalf)*(r/tip);
        return [x+ux*sign*half,y+uy*sign*half];
      }
      for(const [lo,hi] of needleSections(start,sweep,end,tip)) {
        const points=[edge(hi,-1),edge(hi,1),edge(lo,1),edge(lo,-1)];
        scene.push({role:'needle',kind:'polygon',fill:p.needle.color,roundTip:hi===tip,tipRadius:tipHalf,points});
      }
      const hubObj = {role:'hub',kind:'circle',x:0,y:0,r:p.hub.r || 5.0,fill:p.hub.color};
      if (p.hub.stroke) { hubObj.stroke = p.hub.stroke; hubObj.width = p.hub.strokeWidth || 0.95; }
      scene.push(hubObj);
      scene.push({role:'pin',kind:'circle',x:0,y:0,r:p.pin?.r || 1.75,fill:p.pin?.color || '#fbf6e8'});
    }
    if (available) {
      if (clear) sunny(scene,dial,settings,p,w);
      else if (!weatherFx) clouds(scene,dial,settings,'front');
    }

    const small = role => Math.max(p[role].size, 11/scale);
    if (speed) {
      const maxV = Number(dial.maxValue) > 0 ? Number(dial.maxValue) : 200;
      for (let i=0; i<5; i++) {
        const a = start+sweep*i/4;
        const [x,y] = labelCenter(start,sweep,i);
        const halo = !weatherFx && available && Math.abs(end-a)<.28 ? p.card.color : null;
        text('label', String(Math.round(maxV * i / 4)), x,y, Math.min(14,small('label')),p.label.weight,p.label.color,27,halo);
      }
    }
    const y = speed ? 35.7 : -4.76;
    const ink = (!available && !dial.hasReading) ? theme.faint : warning ? alert : p.value.color;
    text('value', dial.valueText || '—', 0,y,Math.max(p.value.size,22/scale),p.value.weight,ink,speed ? 106 : 159);
    text('unit',dial.unitText,0,y+32,small('unit'),p.unit.weight,p.unit.color,142);
    text('status',dial.statusText || (available ? (speed ? '已采样' : '最近一次请求') : '暂无采样'),
      0,y+54,small('status'),p.status.weight,warning ? alert : p.status.color,153);
    return scene;
  }

  function paint(g, spec) {
    if (typeof spec === 'string') return spec;
    const fill = g.createLinearGradient(...spec.from,...spec.to);
    fill.addColorStop(0,spec.alpha === 0 ? spec.a+'00' : spec.a);
    fill.addColorStop(1,spec.b);
    return fill;
  }

  const DOM_READOUT_ROLES = new Set(['value', 'unit', 'status']);
  const DOM_NEEDLE_ROLES = new Set(['counterweight', 'needle', 'hub', 'pin']);

  function draw(g, dial) {
    const domItems = dial.domReadout ? [] : null;
    const needleItems = dial.domReadout && typeof dial.syncNeedleOverlay === 'function' ? [] : null;
    for (const item of compose(dial)) {
      g._part = item.role;
      if (needleItems && DOM_NEEDLE_ROLES.has(item.role)) {
        needleItems.push(item);
        continue;
      }
      if (item.kind === 'text') {
        if (domItems && DOM_READOUT_ROLES.has(item.role)) {
          domItems.push(item);
          continue;
        }
        g.font = item.weight + ' ' + item.size + 'px "Noto Sans SC","Microsoft YaHei UI",sans-serif';
        if (item.halo) {
          g.strokeStyle=item.halo; g.lineWidth=4;
          g.strokeText(item.value,item.x,item.y,item.max);
        }
        g.fillStyle=item.fill;
        g.fillText(item.value,item.x,item.y,item.max);
        continue;
      }
      if (item.kind === 'custom') {
        if (typeof item.draw === 'function') {
          g.save();
          g.globalAlpha = item.opacity ?? 1;
          item.draw(g);
          g.restore();
          g.globalAlpha = 1;
        }
        continue;
      }
      g.globalAlpha=item.opacity ?? 1;
      let path;
      if (item.kind === 'svg') {
        g.save();
        g.translate(item.x,item.y);
        g.rotate(item.angle);
        g.scale(item.scale,item.scale);
        g.translate(-64,-64);
        if (!paths.has(item.source)) {
          const vector=new Path2D(item.source);
          vector.source=item.source;
          paths.set(item.source,vector);
        }
        path=paths.get(item.source);
      } else {
        g.beginPath();
        switch (item.kind) {
          case 'arc': g.arc(0,0,item.r,item.from,item.to); break;
          case 'circle': g.arc(item.x,item.y,item.r,0,tau); break;
          case 'lines':
            // Rain crowns and liquid bridges can have several segments.
            // Follow the same polyline that goes to the editable board.
            for (const points of item.lines) {
              g.moveTo(...points[0]);
              for (let i=1;i<points.length;i++) g.lineTo(...points[i]);
            }
            break;
          case 'polygon':
            g.moveTo(...item.points[0]);
            for (let i=1;i<item.points.length;i++) g.lineTo(...item.points[i]);
            g.closePath();
            break;
        }
      }
      if (item.fill) {
        g.fillStyle=paint(g,item.fill);
        if (path) g.fill(path); else g.fill();
      }
      if (item.stroke) {
        g.lineWidth=item.width;
        g.strokeStyle=paint(g,item.stroke);
        if (path) g.stroke(path); else g.stroke();
      }
      if (path) g.restore();
      g.globalAlpha=1;
    }
    if (needleItems) {
      dial.syncNeedleOverlay(needleItems, dial.canvas.clientWidth, dial.canvas.clientHeight, dial.scale, 0);
    }
    if (domItems) {
      dial.syncReadoutOverlay(domItems, dial.canvas.clientWidth, dial.canvas.clientHeight, dial.scale, 0);
    }
  }

  window.BenchInstruments = {resolve, compose, draw};
})();
