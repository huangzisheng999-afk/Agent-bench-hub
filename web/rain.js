/* Full-width card rain with anime-minimalist organic water droplets.
 * All paths (including round caps and droplet contours) are exterior by
 * construction, so the same geometry works in Canvas and editable Penpot. */
(() => {
  'use strict';
  const pi = Math.PI, top = 1.5*pi;
  const polar = (r,a) => [r*Math.cos(a), r*Math.sin(a)];
  function smooth(x) {
    const u=Math.max(0,Math.min(x,1));
    return u*u*(3-2*u);
  }
  const mix = (a,b,t) => '#' + [1,3,5].map(i => Math.round(
    parseInt(a.slice(i,i+2),16)*(1-t)+parseInt(b.slice(i,i+2),16)*t
  ).toString(16).padStart(2,'0')).join('');

  function tint(style, season) {
    const colors = {
      summer:['#007d85', '#399fbb', .42],
      autumn:['#995c25', '#7098b1', .62],
      winter:['#325a94', '#5288bc', .5],
    }[season];
    if (!colors) return;
    const [ink,water,weight] = colors;
    for (const p of [style.speed,style.context]) {
      for (const key of ['progress','needle','hub','track','major','minor','label','value','unit','status']) {
        if (p[key]) p[key].color=mix(p[key].color, ink,
          ['progress','hub'].includes(key) ? weight : key==='track' ? .08 : .18);
      }
      for (const key of ['streak','splash','bead','drip','film'])
        p[key].color=mix(p[key].color,water,key==='film' ? .12 : .32);
    }
    style.canvas=mix(style.canvas,water,.04);
  }

  // Counter-based sampling: every pass has its own launch point; nothing
  // resets the entire field. Neighbouring cards share wind but not particles.
  function noise(seed,i,pass=0) {
    let x=seed+Math.imul(i,0x9e3779b1)+Math.imul(pass,0x27d4eb2d);
    x=Math.imul(x^(x>>>16),0x7feb352d);
    x=Math.imul(x^(x>>>15),0x846ca68b);
    return ((x^(x>>>16))>>>0)/4294967296;
  }

  // Exact point-to-segment distance from the origin, matching test assertions.
  function segOriginDist(a,b) {
    const x=a[0], y=a[1], dx=b[0]-x, dy=b[1]-y;
    const f=Math.max(0,Math.min(1,-(x*dx+y*dy)/(dx*dx+dy*dy || 1)));
    return Math.hypot(x+f*dx,y+f*dy);
  }

  // Guarantee every vertex and edge of a closed polygon or polyline stays
  // strictly outside the outer arc (plus stroke margin) and inside card bounds.
  function keepExterior(points, outer, half, margin=.22, closed=true) {
    let pts=points.map(pt=>[pt[0],pt[1]]);
    for(let pass=0; pass<3; pass++) {
      let minDist=Infinity, cx=0, cy=0;
      const n=pts.length;
      for(let i=0;i<n;i++) {
        cx+=pts[i][0]; cy+=pts[i][1];
        if(closed || i<n-1) {
          const d=segOriginDist(pts[i],pts[(i+1)%n]);
          if(d<minDist) minDist=d;
        }
      }
      if(minDist>=outer+margin) break;
      cx/=n; cy/=n;
      const len=Math.hypot(cx,cy) || 1;
      const push=outer+margin+.06-minDist;
      const ux=cx/len, uy=cy/len;
      pts=pts.map(pt=>[pt[0]+ux*push, pt[1]+uy*push]);
    }
    const maxX=half-margin-.8, maxY=135.4-margin;
    for(const pt of pts) {
      if(Math.abs(pt[0])>=maxX || Math.abs(pt[1])>=maxY) return null;
    }
    return pts;
  }

  // Smooth anime teardrop contour. +u points toward the tapered tail along
  // dirAngle; -u is the plump rounded belly.
  function teardropPts(cx, cy, rx, ry, dirAngle, tailLen, bulge=.12, steps=14) {
    const ca=Math.cos(dirAngle), sa=Math.sin(dirAngle);
    const pts=[];
    for(let i=0;i<steps;i++) {
      const th=i*2*pi/steps;
      const c=Math.cos(th), s=Math.sin(th);
      let u, v;
      if(c>=0) {
        u=c*(rx+tailLen);
        const pinch=1-.74*Math.pow(c,1.32);
        v=s*ry*pinch;
      } else {
        u=c*rx*(1+bulge);
        v=s*ry*(1+.08*(-c));
      }
      pts.push([cx+u*ca-v*sa, cy+u*sa+v*ca]);
    }
    return pts;
  }

  // Arc-hugging anime dewdrop / sliding bead mapped directly onto the gauge
  // circle's curvature so its underside nestles smoothly along the rim.
  function arcDropPts(outer, angle, r, stretch, squash, tailDir, tailFactor, steps=14) {
    const rx=r*stretch;
    const ry=r*squash;
    const tail=r*tailFactor;
    const baseLift=.24;
    const pts=[];
    for(let i=0;i<steps;i++) {
      const th=i*2*pi/steps;
      const c=Math.cos(th), s=Math.sin(th);
      // s < 0 is the rim-facing underside (flattened smoothly); s > 0 is the plump dome.
      const dome=s>=0 ? (.96+ry*(.92+1.06*s)) : (.96+ry*(.92+.72*s));
      const lift=Math.max(baseLift, baseLift+(dome-.96));
      let along;
      const onTail=tailDir!==0 && (c*tailDir<0);
      if(onTail && tail>0) {
        const k=Math.abs(c);
        along=c*(rx+tail);
        // Taper the trailing tail gently toward the arc surface.
        const tLift=baseLift+(lift-baseLift)*(1-.55*Math.pow(k,1.25));
        const a=angle+along/outer;
        pts.push(polar(outer+tLift, a));
      } else {
        along=c*rx*(1+(s<0 ? .08 : 0));
        const a=angle+along/outer;
        pts.push(polar(outer+lift, a));
      }
    }
    return pts;
  }

  // Clip the entire capsule against both the card row and an expanded circle.
  // Work in y along x=b-w*y. This is also the geometry Penpot will receive.
  function shaft(scene,p,b,w,y0,y1,half,outer,width,opacity) {
    const bound=half-width/2-2;
    const low=Math.max(-132,y0,(b-bound)/w);
    const high=Math.min(114,y1,(b+bound)/w);
    if(high<=low) return;
    function draw(a,z) {
      if(z-a<.8) return;
      const x=b-w*(a+z)/2;
      const alpha=opacity*smooth((bound-Math.abs(x))/16)*
        smooth((a+133)/14)*smooth((115-z)/16)*smooth((z-a)/7);
      if(alpha<.018) return;
      scene.push({kind:'lines',role:'streak',lines:[[[b-w*a,a],[b-w*z,z]]],
        width,stroke:p.streak.color,opacity:alpha});
    }
    const k=1+w*w;
    const disc=k*(outer+2.25+width/2)**2-b*b;
    if(disc<=0) return draw(low,high);
    const root=Math.sqrt(disc);
    draw(low,Math.min(high,(b*w-root)/k));
    draw(Math.max(low,(b*w+root)/k),high);
  }

  const clamp = (x,lo=0,hi=1) => Math.max(lo,Math.min(x,hi));
  const lerp = (a,b,f) => a+(b-a)*f;
  function drift(key,t) {
    const n=Math.floor(t);
    return lerp(noise(key,n),noise(key,n+1),smooth(t-n));
  }

  // The paired renderer already steps both dials with the same delta. Sample
  // a single rain front moving from the right card to the left. Never sample
  // wall time here: F4, reduced motion, paused frames and export must agree.
  function front(t) {
    const k=Math.floor(t/3.9);
    let wave=0;
    for(let i=k-1;i<=k+1;i++) {
      const dt=t-(3.9*i+.95+1.94*(noise(401,i)-.5));
      if(dt< -1.38 || dt>2.42) continue;
      const duration=dt<0 ? .66+.69*noise(404,i) : 1.32+1.09*noise(407,i);
      const pulse=smooth(1-Math.abs(dt)/duration);
      wave=Math.max(wave,pulse*(.72+.36*noise(411,i)));
    }
    return wave;
  }

  function breeze(q,flow,t) {
    const strength=front(t)+.23*(drift(617,t*1.52)-.5)+.28*(drift(619,t*.43)-.5);
    return Math.max(.02,q.slant*.01+flow.gust*.01*(.52+.022*q.slant)*(strength-.37));
  }

  function density(flow,t) {
    // The heavier sheet follows the leading edge of each gust. The two
    // slower variations leave eddies and partial showers between fronts.
    const rain=1.47*front(t-.24)+.62*drift(721,t*.69)+.39*drift(727,t*1.7);
    return clamp(1+flow.swell*.01*(rain-1.10),.5,1.58);
  }

  function shower(scene,p,q,flow,t,sky,half,outer,seed,active) {
    if(!active) {
      // No surface water in an empty state, only a hint of rain in the wings.
      for(let i=0;i<4;i++) {
        const sign=i%2 ? 1 : -1;
        const phase=t*(.21+.022*i)+noise(seed,i), pass=Math.floor(phase);
        const y=(phase-pass)*275-148;
        const u=.13+.47*Math.floor(i/2)+.24*noise(seed,i,pass);
        const x=sign*(outer+6+(half-outer-13)*u);
        const wind=breeze(q,flow,sky)*.59;
        shaft(scene,p,x+wind*42,wind,y,y+10,half,outer,.96,.29);
      }
      return;
    }
    // A fixed pool of candidates, ranked afresh on each pass. Intensity
    // changes affect visibility smoothly, without respawning an entire row.
    const count=Math.ceil(q.streaks*(half/136)*2.12);
    const flight=t+.15*(drift(361,sky*.78)-.5);
    for(let i=0;i<count;i++) {
      const depth=noise(seed,i), v=q.speed*(.68+.54*depth);
      const phase=flight*v/302+noise(seed+93,i), pass=Math.floor(phase);
      const distance=(phase-pass)*302;
      const y=distance-149;
      if(y< -132 || y>144) continue;
      const u=2*noise(seed+29,i,pass)-1;
      const sample=sky+flow.delay*.00045*u;
      const band=density(flow,sample-.13*depth);
      const reveal=smooth((.645*band+.11-noise(seed+136,i,pass))/.22);
      if(reveal<.025) continue;

      // Integrate the wind over this drop's flight instead of rotating a
      // streak about the horizontal centerline when the gust changes.
      const age=distance/v;
      const jitter=noise(seed+171,i,pass);
      const shear=(jitter-.5)*.043+(.5-depth)*.024;
      const wind=breeze(q,flow,sample);
      const mean=(breeze(q,flow,sample-age)+4*breeze(q,flow,sample-age/2)+wind)/6;
      const x=u*(half+42)+145*q.slant/100-distance*Math.max(.012,mean+shear);
      const w=Math.max(.012,wind+shear);
      const length=(7+10*depth+6*jitter)*(.94+.28*wind);
      const alpha=(.19+.385*depth)*(.86+.14*band)*reveal;
      shaft(scene,p,x+w*y,w,y-length,y,half,outer,.78+.73*depth,alpha);
    }
  }

  // Drawn in absolute event time. Every pass can be reproduced without
  // integrating from frame zero. The smooth offset moves the average beat
  // between showers, while the independent jitter breaks up pairs of drops.
  function arrival(seed,index,period,offset,skyOffset,flow) {
    const base=period*(index+offset);
    const shift=.52*(noise(seed,index)-.5)+.48*(drift(seed+7,index*.27)-.5);
    const advance=(density(flow,base+skyOffset)-1)*Math.min(.24,.12*period);
    return base+period*shift-advance;
  }

  function layers(d,p,radius=105) {
    const {speed,start,end,available,motionTime:t}=d;
    const {style,intensity}=d.theme.instrument;
    const q=style.levels[intensity], flow=style.flow, seed=speed ? 4813 : 9371;
    const outer=radius+p.progress.width/2, half=d.rainHalfWidth || 136;
    const active=available && end>start;
    const offset=(speed ? -.5 : .5)*flow.delay/1000;
    const scene=[];
    const line=(role,points,width,opacity,ink=role)=>scene.push({
      kind:'lines',role,lines:[points],width,opacity,stroke:p[ink].color
    });
    const dot=(role,x,y,r,opacity,ink=role)=>scene.push({
      kind:'circle',role,x,y,r,opacity,fill:p[ink].color
    });

    // Crisp anime-minimalist specular highlight + subtle refracted bottom crescent.
    function animeHighlights(cx, cy, r, opacity, detail=false) {
      if(opacity<.015 || r<.82) return;
      if(r>=1.95 && detail) {
        // Refracted translucent aqua crescent along the lower-right inner belly.
        const caust=[];
        const cr=r*.56;
        for(let i=0;i<5;i++) {
          const a=.18*pi+.46*pi*(i/4);
          caust.push([cx+cr*Math.cos(a), cy+cr*Math.sin(a)]);
        }
        const safeC=keepExterior(caust, outer, half, .38, false);
        if(safeC) {
          scene.push({kind:'lines',role:'wake',lines:[safeC],
            width:Math.max(.65,r*.22),stroke:p.film.color,opacity:opacity*.58});
        }
      }
      if(r>=1.55 && detail) {
        // Curved cel-style primary specular crescent along upper-left edge.
        const gx=cx-r*.08, gy=cy-r*.08, gr=r*.56;
        const arc=[];
        for(let i=0;i<4;i++) {
          const a=1.06*pi+.34*pi*(i/3);
          arc.push([gx+gr*Math.cos(a), gy+gr*Math.sin(a)]);
        }
        const w=Math.max(.55,r*.21);
        const safeG=keepExterior(arc, outer, half, w/2+.16, false);
        if(safeG) {
          scene.push({kind:'lines',role:'glint',lines:[safeG],
            width:w,stroke:p.glint.color,opacity:opacity*.96});
        }
        // Secondary anime sparkle dot just below the crescent.
        const sx=cx-r*.42, sy=cy+r*.08, sr=Math.max(.26,r*.14);
        if(Math.hypot(sx,sy)-sr>outer+.14 && Math.max(Math.abs(sx),Math.abs(sy))+sr<135.4) {
          dot('glint',sx,sy,sr,opacity*.88);
        }
        return;
      }
      const gx=cx-r*.27, gy=cy-r*.31, gr=r*.30;
      if(Math.hypot(gx,gy)-gr>outer+.14 && Math.max(Math.abs(gx),Math.abs(gy))+gr<135.4) {
        dot('glint',gx,gy,gr,opacity*.95);
      }
    }

    // Small pearl / splash / wake droplet.
    function drop(role,x,y,r,opacity) {
      if(opacity<.008 || r<.17) return;
      if(Math.hypot(x,y)-r<outer+.14 || Math.max(Math.abs(x),Math.abs(y))+r>=135.6) return;
      dot(role,x,y,r,opacity,role==='wake' ? 'drip' : role);
      if(r>.92) animeHighlights(x,y,r,opacity,false);
    }

    // Arc-hugging organic anime dewdrop (used for pinned & sliding beads on the rim).
    function arcBead(role, angle, r, opacity, {stretch=1.18, squash=.86, tailDir=0, tailFactor=0, fillColor=null, detail=false, meta=null}={}) {
      if(opacity<.008 || r<.24) return;
      const raw=arcDropPts(outer, angle, r, stretch, squash, tailDir, tailFactor, 12);
      const pts=keepExterior(raw, outer, half, .22, true);
      if(!pts) return;
      const [cx,cy]=polar(outer+r*squash+.24, angle);
      const cmd={kind:'polygon',role,points:pts,opacity,fill:fillColor || p[role].color,x:cx,y:cy,r};
      if(detail) {
        cmd.stroke=p.splash.color;
        cmd.width=.42;
      }
      if(meta) Object.assign(cmd, meta);
      scene.push(cmd);
      animeHighlights(cx, cy, r*Math.min(1,squash+.1), opacity, detail);
    }

    // Free or hanging anime teardrop (used for pooling, necking, and falling drops).
    function tearDrop(role, cx, cy, rx, ry, dirAngle, tailLen, opacity, fillColor, meta=null) {
      if(opacity<.008 || Math.min(rx,ry)<.24) return;
      const raw=teardropPts(cx, cy, rx, ry, dirAngle, tailLen, .14, 14);
      const pts=keepExterior(raw, outer, half, .22, true);
      if(!pts) return;
      const r=Math.max(rx,ry);
      const cmd={kind:'polygon',role,points:pts,opacity,fill:fillColor,stroke:p.splash.color,width:.42,x:cx,y:cy,r};
      if(meta) Object.assign(cmd, meta);
      scene.push(cmd);
      animeHighlights(cx, cy, (rx+ry)*.5, opacity, true);
    }

    function film(a,b,width,alpha) {
      if(Math.abs(b-a)<.001 || alpha<.012) return;
      scene.push({kind:'arc',role:'film',r:outer+width*.5+.25,
        from:Math.min(a,b),to:Math.max(a,b),width,stroke:p.film.color,opacity:alpha});
    }

    shower(scene,p,q,flow,t,t+offset,half,outer,seed,active);
    if(!active || end-start<.055) return scene;

    // On the windward face the whole incoming capsule lies outside the
    // tangent plane. A short arc below this band can collect but not be hit.
    const low=wind=>Math.max(start,pi+Math.atan(wind)+.055);
    const hi=Math.min(end-.012,2*pi-.09);
    function strike(a,age,wind,energy,id,alpha) {
      const life=.295+.112*noise(id,2)+.052*energy;
      if(age<-.95 || age>life || a<low(wind) || a>hi || alpha<.01) return;
      const nx=Math.cos(a), ny=Math.sin(a);
      const at=(lift,along)=>[(outer+lift)*nx-along*ny,(outer+lift)*ny+along*nx];
      const width=1.28+.57*energy;
      const [x,y]=at(width*.5+.24,0);
      const lead=Math.max(0,-age*(q.speed+58+44*energy));
      const limit=Math.min(132+y,(half-3-x)/wind);
      const length=(15+8*energy)*(1-smooth(age/.068));
      const tail=Math.min(limit,lead+length);
      if(tail>lead+.18)
        line('impact',[[x+wind*tail,y-tail],[x+wind*lead,y-lead]],width,
          alpha*.91*smooth((tail-lead)/9),'streak');
      if(age<0) return;

      // A crisp 13-point anime splash crown, then lively rebounding pearls.
      const u=age/life, kick=4*u*(1-u), fan=energy*(1-(1-u)**3);
      const spread=1.1+(8.3+4.4*noise(id,3))*fan;
      const skew=(noise(id,4)-.5)*.8;
      const wave=Array.from({length:13},(_,j)=>{
        const angle=j*pi/12, v=Math.cos(angle);
        return at(1.05+Math.sin(angle)*(.4+4.3*energy*kick)*(1+skew*v),spread*v);
      });
      line('splash',wave,1.74-.94*u,alpha*.94*(1-smooth((u-.22)/.78)));
      for(const sign of [-1,1]) {
        if(sign>0 && noise(id,5)<.29) continue;
        const v=clamp(u*(1+.25*noise(id,6+sign)));
        const r=(1.34+.87*noise(id,9+sign))*energy*(1-.46*v);
        const lift=r+.35+(6.6+5.4*noise(id,12+sign))*energy*4*v*(1-v);
        const along=sign*(1.3+(6.5+5.8*noise(id,15+sign))*v);
        drop('splash',...at(lift,along),r,alpha*smooth(u/.096)*(1-smooth((v-.59)/.41)));
      }
    }

    // Smaller incoming drops settle briefly as arc-hugging dewdrops.
    // The following flow picks up the pinned pearls along its path.
    const slots=q.hits;
    const gap=1.67-.0022*q.speed;
    for(let i=0;i<slots;i++) {
      const spacing=gap*(.93+.26*noise(seed+51,i));
      const clock=Math.floor(t/spacing);
      for(let j=clock-2;j<=clock+2;j++) {
        const id=seed+5903*i+31991*j;
        const at=arrival(seed+357+i,j,spacing,(i*.618034+.28)%1,offset,flow);
        const age=t-at;
        if(age<-.95 || age>.88) continue;
        const wind=breeze(q,flow,at+offset), lo=low(wind);
        if(hi-lo<.052 || (hi-lo)*outer<13*i) continue;
        const wet=density(flow,at+offset);
        const alpha=smooth((hi-lo-.052)/.11)*smooth((wet+.34-noise(id,20))/.25);
        if(alpha<.02) continue;
        const a=lerp(lo,hi,.06+.88*noise(id,21));
        const energy=.51+.36*noise(id,22);
        strike(a,age,wind,energy,id,alpha);
        if(age<=0) continue;
        const u=age/.88, dir=a<top ? -1 : 1;
        const tip=clamp(a+dir*.115*smooth((u-.16)/.84),start,end);
        const fade=alpha*smooth(u/.12)*(1-smooth((u-.48)/.52));
        const r=energy*(1.55+.81*noise(id,23))*(1-.47*u);
        const bounce=1+.18*Math.exp(-age*18)*Math.cos(age*36);
        film(a,tip,1.02,fade*.68);
        arcBead('bead', tip, r, fade, {
          stretch:1.18*bounce, squash:.84/bounce,
          tailDir:dir, tailFactor:.38*smooth((u-.12)/.4)
        });
      }
    }

    // One event owns its incoming streak, impact, attached water, film,
    // neck and falling tip. Pinned drops lose area as the runner gains it.
    function runoff(j,at,right,alpha) {
      const age=t-at;
      if(age< -1.32 || alpha<.012) return;
      const id=seed+37171*j+(right?761:0);
      const wind=breeze(q,flow,at+offset);
      const lo=right ? top+.08 : low(wind);
      const cap=right ? hi : Math.min(hi,top-.05);
      const target=right ? end : start;
      const facing=smooth((cap-lo)/.14);
      const aim=lerp(lo,Math.max(lo,cap),.44+.51*noise(id,30));
      const origin=lerp(right ? top : Math.min(top,end-.01),aim,facing);
      const span=Math.abs(target-origin)*outer;
      if(span<2) return;
      const strength=clamp(.78+.18*noise(id,31)+.16*(density(flow,at+offset)-.75),.7,1.08);
      const stick=.108+.149*noise(id,32);
      const travel=(.37+span*.00535)*(39/q.glide)*(.88+.26*noise(id,33));
      const hold=flow.hold*.001*(.62+.77*noise(id,34));
      const poolAge=age-stick-travel;
      const fallAge=poolAge-hold;
      const fallTime=.39+.115*noise(id,35);
      if(fallAge>fallTime) return;

      if(facing>.01) strike(origin,age,wind,strength,id,alpha*facing);
      const u=clamp((age-stick)/travel);
      // Gravity takes over after the initial pin. Ease into the lower lip
      // over the last few frames to keep the reservoir from snapping still.
      const power=1.42+.47*noise(id,36);
      let progress=.13*u+.87*u**power;
      if(u>.84) {
        const v=(u-.84)/.16;
        const p0=.13*.84+.87*.84**power;
        const m0=.16*(.13+.87*power*.84**(power-1));
        progress=p0+(1-p0)*smooth(v)+m0*v*(1-v)**2;
      }
      const tip=lerp(origin,target,progress);
      const count=Math.min(q.beads,Math.floor(span/31));
      const length=Math.min(span*progress,q.length*(.67+.33*noise(id,37))*
        (1-smooth(poolAge/(hold+.094))));
      const dir=Math.sign(target-origin);
      const tail=tip-dir*length/outer;
      const wet=smooth(age/.088)*alpha;
      // Tapered two-step water film behind the sliding runner.
      const filmW=2.05-.95*smooth(poolAge/hold);
      const midFilm=lerp(tail,tip,.58);
      film(tail,midFilm,filmW*.58,wet*.62);
      film(midFilm,tip,filmW,wet*.86);

      let area=((1.24+(1.46+.33*strength)*smooth(age/stick))+.58*progress)**2;
      let mergePulse=0;
      for(let k=0;k<count;k++) {
        const where=.11+.77*(k+.28+.43*noise(id,40+k))/count;
        const gap=(where-progress)*span;
        const gather=smooth((10-gap)/12);
        const size=(1.74+.87*noise(id,50+k))*strength;
        // Water is already gathering at irregular points before the main
        // impact. Only windward sites can receive a direct feeder strike.
        const lead=.14+.52*noise(id,70+k);
        const ready=smooth((age+lead)/(.16+.16*noise(id,80+k)));
        const site=lerp(origin,target,where);
        if(k===0 && noise(id,90)>.24) {
          const feeder=breeze(q,flow,at+offset-lead);
          if(site>low(feeder)+.055) strike(site,age+lead,feeder,.65,id+310,alpha*.8);
        }
        const small=size*ready*Math.sqrt(1-gather);
        const angle=lerp(origin,target,lerp(where,progress,gather*.59));
        if(gap>0 && gap<12) film(tip,angle,1.65,wet*smooth((12-gap)/5));
        // Pinned feeder pearls stay crisp circles/arc-domes so they read light.
        if(small>=.24) {
          arcBead('bead', angle, small, alpha*.95*ready, {
            stretch:1.14+.22*gather, squash:.88-.08*gather, tailDir:dir, tailFactor:.25*gather
          });
        }
        mergePulse=Math.max(mergePulse, 4*gather*(1-gather));
        area+=size*size*ready*ready*gather;
      }
      if(age<=0) return;

      const pool=smooth(poolAge/hold);
      const r=Math.min(5.58,Math.sqrt(area)+.49*pool);
      const [x,y]=polar(outer+r+.21,tip);
      const color=poolAge>0 ? mix(p.bead.color,p.drip.color,pool) : p.bead.color;
      let px=x, py=y, fade=wet;
      let snap=.395+.065*noise(id,64), vFall=0, ax=x, ay=y;
      if(poolAge>0) {
        const side=right ? 1 : -1;
        const v=clamp(fallAge/fallTime);
        vFall=v;
        const stretch=pool*pool;
        const fall=v*v;
        // The anchor, liquid neck and daughter drop share the same ray.
        // Pull first, pinch, then let the free droplet accelerate and fade.
        const neck=3.35*stretch;
        const reach=Math.min(41+6*noise(id,63),122-y-r);
        px+=side*(1.12*stretch+v*(2.45+2.1*noise(id,60)))-wind*3.1*fall;
        py+=neck+reach*(.27*v+.73*fall);
        fade*=1-smooth((v-.61)/.39);
        const neckAge=clamp(v/snap);
        const base=(1.89+.52*noise(id,61))*(1-smooth((v-.32)/.55));
        [ax,ay]=polar(outer+base+.25,target);
        if(v<snap) {
          const width=Math.min(2*base,3.9*(1-smooth(neckAge)));
          const mid=f=>[lerp(ax,px,f),lerp(ay,py,f)];
          if(width>.08) line('wake',[[ax,ay],mid(.42),[px,py]],width,wet*smooth(pool*3),'drip');
          // A broader shoulder at the pendant tip leaves a tapered thread.
          const shoulder=mid(.51+.31*smooth(neckAge));
          line('wake',[shoulder,[px,py]],Math.min(4.1,1.75+width),wet*smooth(pool*3),'drip');
        }
        // A shrinking pearl stays on the rim after capillary separation.
        drop('wake',ax,ay,base,wet*smooth(pool*3));
        if(v>snap && noise(id,62)>.30) {
          const h=clamp((v-snap)/.54);
          const bead=1.46*(1-.63*h);
          drop('wake',x+side*(1.9+1.35*h),y+5.25+21*h*h,bead,
            wet*smooth(h*5)*(1-smooth((h-.56)/.44)));
        }
      }
      if(fade<.008) return;
      const role=fallAge<0 ? 'bead' : 'drip';
      const stage=fallAge>=0 ? (fallAge<snap*fallTime ? 'neck' : 'fall') :
        poolAge>0 ? 'pool' : age<=stick ? 'hit' : 'slide';
      const meta={event:j,stage,x:px,y:py,r};

      if(poolAge<=0) {
        // On-arc runner: elastic impact bounce, lively merge pulse, and sleek
        // speed-driven teardrop tail hugging the gauge curvature.
        const impactBounce=1+.18*Math.exp(-age*16)*Math.cos(age*34);
        const glideSpeed=u>0 && u<.96 ? smooth(u/.25)*(1-smooth((u-.82)/.18)) : 0;
        const pulse=1+.11*mergePulse;
        const stretch=(1.14+.24*glideSpeed)*impactBounce*pulse;
        const squash=(.88-.06*glideSpeed)/Math.sqrt(impactBounce)*pulse;
        const tailFactor=.28+.78*glideSpeed;
        arcBead(role, tip, r, fade, {
          stretch, squash, tailDir:dir, tailFactor, fillColor:color, detail:true, meta
        });
      } else {
        // Hanging pendant -> pinching neck -> bouncy falling anime teardrop!
        let dirAngle=-pi/2;
        let rx, ry, tailLen;
        if(fallAge<0 || vFall<snap) {
          // Point tail back toward the rim anchor (ax, ay) as gravity pulls down.
          const dx=ax-px, dy=ay-py;
          dirAngle=Math.hypot(dx,dy)>.5 ? Math.atan2(dy,dx) : -pi/2;
          const tension=pool + (fallAge>=0 ? clamp(vFall/snap)*.55 : 0);
          rx=r*(.94+.16*tension);
          ry=r*(.94-.10*tension);
          tailLen=r*(.32+.72*tension);
        } else {
          // Free-fall recoil wobble: brief damped springy squash-stretch after snap.
          const dtSnap=clamp((vFall-snap)/(1-snap));
          const wobble=Math.exp(-dtSnap*6.5)*Math.sin(dtSnap*22);
          dirAngle=-pi/2 - wind*.35;
          rx=r*(1.05+.12*dtSnap-.14*wobble);
          ry=r*(.88-.06*dtSnap+.12*wobble);
          tailLen=r*(.58+.38*dtSnap);
        }
        tearDrop(role, px, py, rx, ry, dirAngle, tailLen, fade, color, meta);
      }
    }

    const period=60/q.drips;
    const beat=Math.floor(t/period);
    // Include complete history for the slowest editable glide and allow
    // adjacent arrivals to overlap. A high right lip becomes a second drain
    // gradually. Side selection is independent of odd/even event numbers.
    const horizon=.80+72/q.glide+flow.hold*.0014;
    const past=Math.ceil(horizon/period)+1;
    for(let j=beat-past;j<=beat+2;j++) {
      const at=arrival(seed+107,j,period,speed ? .58 : .76,offset,flow);
      if(t-at>horizon || t-at< -1.32) continue;
      const eligible=noise(seed+200,j)>.52;
      const right=eligible ? smooth((end-2*pi-.03)/.11) : 0;
      const visible=smooth((end-start-.055)/.17);
      runoff(j,at,false,visible*(1-right));
      if(right) runoff(j,at,true,visible*right);
    }
    return scene;
  }

  window.BenchRain={layers,tint};
})();
