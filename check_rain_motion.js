/* Offline motion checks against the shipped renderer. Run with Node. */
'use strict';
const assert=require('node:assert/strict');
global.window=global;require('./web/rain.js');
const style=require('./instrument-design.json').rainy;
function rain(speed,level,fraction,t,half=280) {
 const p=style[speed?'speed':'context'];
 const start=(speed?160:140)*Math.PI/180;
 const end=start+(speed?220:260)*fraction*Math.PI/180;
 return BenchRain.layers({speed,available:true,start,end,rainHalfWidth:half,motionTime:t,theme:{instrument:{style,intensity:level}}},p);
}

const mean=arr=>arr.reduce((a,b)=>a+b,0)/arr.length;
const sd=arr=>{const m=mean(arr);return Math.sqrt(mean(arr.map(x=>(x-m)**2)));};
const round=x=>Math.round(x*1000)/1000;
function cross(left,right,lag) {
  const x=left.slice(lag), y=right.slice(0,x.length);
  const a=mean(x), b=mean(y);
  let num=0,xx=0,yy=0;
  for(let i=0;i<x.length;i++){
    const dx=x[i]-a,dy=y[i]-b;
    num+=dx*dy;xx+=dx*dx;yy+=dy*dy;
  }
  return num/Math.sqrt(xx*yy);
}
function range(list) {
  return [Math.min(...list),mean(list),Math.max(...list)].map(round);
}

const sampleHz=30, seconds=100;
function motion(level,speed) {
  const slant=[],density=[],last=new Map();
  let duplicates=0,prev='',maxStep=0,usedSide=new Set(),joins=0,complete=0;
  const gaps=[],contacts=[],falls=[],swells=[];
  for(let frame=0;frame<sampleHz*seconds;frame++) {
    const t=frame/sampleHz;
    const commands=rain(speed,level,speed ? .382:.88,t);
    const rainLines=commands.filter(c=>c.role==='streak');
    assert(rainLines.length>0);
    const path=rainLines.map(c=>c.lines[0]);
    const key=path[0].toString();
    if(prev===key) duplicates++;
    prev=key;
    slant.push(mean(path.map(([a,b])=>(a[0]-b[0])/(b[1]-a[1]))));
    density.push(rainLines.reduce((a,b)=>a+b.opacity,0));
    for(const c of commands.filter(c=>c.stage)) {
      const row=last.get(c.event);
      if(!row){
        if(c.stage==='hit') contacts.push(t);
        last.set(c.event,{head:c,frame,stages:[c.stage]});
        continue;
      }
      const prev=row.head;
      assert.equal(row.frame+1,frame,'no vanished bead');
      const delta=Math.hypot(c.x-prev.x,c.y-prev.y);
      maxStep=Math.max(maxStep,delta);
      assert(delta<16,'teleport '+delta);
      if(c.stage==='slide') {
        // The radius grows outward at the crown. Compare rim contact points.
        assert(c.y/Math.hypot(c.x,c.y)>=prev.y/Math.hypot(prev.x,prev.y)-1e-9);
        if(row.stages[0]==='hit' && prev.stage==='slide' && !row.joined) {
          const gain=c.r*c.r-prev.r*prev.r;
          // The smooth background film adds under 0.26 square units per
          // sample at this speed. Count the sharper increase during union.
          if(gain>.42){row.joined=true;joins++;}
        }
      }
      if(prev.stage!==c.stage) {
        row.stages.push(c.stage);
        if(c.stage==='pool') row.pooled=t;
        if(c.stage==='neck' && row.pooled) {
          falls.push(t);
          swells.push(t-row.pooled);
          usedSide.add(Math.sign(c.x));
          if(row.stages[0]==='hit') {
            assert(row.stages.join(',')==='hit,slide,pool,neck');
            assert(c.r>3.4);
            assert(delta<2.1,'disjoint release');
          }
        }
        if(c.stage==='fall' && row.stages[0]==='hit') complete++;
      }
      if(c.stage==='neck'||c.stage==='fall') assert(c.y>=prev.y);
      Object.assign(row,{head:c,frame});
    }
  }
  for(let i=1;i<contacts.length;i++) gaps.push(contacts[i]-contacts[i-1]);
  assert.equal(duplicates,0);
  assert(complete>20 && joins>=complete*.65, [level,speed,complete,joins]);
  assert(sd(gaps)/mean(gaps)>.105);
  assert(Math.max(...swells)-Math.min(...swells)>.07);
  assert.equal(usedSide.size,speed?1:2);
  return {slant,density,falls,report:{complete,meanGap:round(mean(gaps)),gapCV:round(sd(gaps)/mean(gaps)),
    arrivalRange:range(gaps),poolTime:range(swells),maxStep:round(maxStep),eventsWithPickup:joins,
    drainSides:[...usedSide],opacitySum:range(density),slantRange:range(slant)}};
}

function summarize(level) {
  const left=motion(level,true),right=motion(level,false);
  const aligned=Array.from({length:26},(_,j)=>cross(left.slant,right.slant,j));
  const peak=Math.max(...aligned), lag=aligned.indexOf(peak);
  const rainDensity=cross(left.density,right.density,lag);
  const simultaneous=mean(left.falls.map(t=>+right.falls.some(u=>Math.abs(u-t)<.1)));
  assert(peak>.9 && lag>=8 && lag<=15,'shared gust');
  assert(rainDensity>.25,'paired density');
  assert(simultaneous<.32,'independent runoff');
  return {lagSeconds:round(lag/sampleHz),windCorrelation:round(peak),densityCorrelation:round(rainDensity),
    simultaneousFraction:round(simultaneous),speed:left.report,context:right.report};
}
const report={sampleHz,seconds,frames:sampleHz*seconds*2*3};
for(const level of ['light','moderate','heavy']) report[level]=summarize(level);
console.log(JSON.stringify(report,null,2));
