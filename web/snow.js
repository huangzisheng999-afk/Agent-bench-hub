/* Full-width card snow with anime-minimalist cel-shaded snowdrift, crisp
 * 6-point ice crystals and 4-point diamond sparkles. All paths are strictly
 * exterior by construction, so Canvas and editable Penpot share one geometry. */
(() => {
  'use strict';
  const pi = Math.PI, tau = 2 * pi;
  const polar = (r, a) => [r * Math.cos(a), r * Math.sin(a)];
  const clamp = (x, lo = 0, hi = 1) => Math.max(lo, Math.min(x, hi));
  const lerp = (a, b, f) => a + (b - a) * f;
  function smooth(x) {
    const u = clamp(x);
    return u * u * (3 - 2 * u);
  }
  const mix = (a, b, t) => '#' + [1, 3, 5].map(i => Math.round(
    parseInt(a.slice(i, i + 2), 16) * (1 - t) + parseInt(b.slice(i, i + 2), 16) * t
  ).toString(16).padStart(2, '0')).join('');

  function tint(style, season) {
    const colors = {
      summer: ['#1a7485', '#58adc4', .38],
      autumn: ['#8c5b2f', '#7898b4', .48],
      winter: ['#2a528a', '#6496cc', .42],
    }[season];
    if (!colors) return;
    const [ink, ice, weight] = colors;
    for (const p of [style.speed, style.context]) {
      for (const key of ['progress', 'needle', 'hub', 'track', 'major', 'minor', 'label', 'value', 'unit', 'status']) {
        if (p[key]) p[key].color = mix(p[key].color, ink,
          ['progress', 'hub'].includes(key) ? weight : key === 'track' ? .07 : .16);
      }
      for (const key of ['flake', 'crystal', 'shade', 'sparkle']) {
        if (p[key]) p[key].color = mix(p[key].color, ice, key === 'shade' ? .22 : .28);
      }
      if (p.drift) p.drift.color = mix(p.drift.color, ice, .06);
    }
    style.canvas = mix(style.canvas, ice, .04);
  }

  function noise(seed, i, pass = 0) {
    let x = seed + Math.imul(i, 0x9e3779b1) + Math.imul(pass, 0x27d4eb2d);
    x = Math.imul(x ^ (x >>> 16), 0x7feb352d);
    x = Math.imul(x ^ (x >>> 15), 0x846ca68b);
    return ((x ^ (x >>> 16)) >>> 0) / 4294967296;
  }

  function driftNoise(key, t) {
    const n = Math.floor(t);
    return lerp(noise(key, n), noise(key, n + 1), smooth(t - n));
  }

  function segOriginDist(a, b) {
    const x = a[0], y = a[1], dx = b[0] - x, dy = b[1] - y;
    const f = Math.max(0, Math.min(1, -(x * dx + y * dy) / (dx * dx + dy * dy || 1)));
    return Math.hypot(x + f * dx, y + f * dy);
  }

  function keepExterior(points, outer, half, margin = .36, closed = true) {
    let pts = points.map(pt => [pt[0], pt[1]]);
    for (let pass = 0; pass < 3; pass++) {
      let minDist = Infinity, cx = 0, cy = 0;
      const n = pts.length;
      for (let i = 0; i < n; i++) {
        cx += pts[i][0]; cy += pts[i][1];
        if (closed || i < n - 1) {
          const d = segOriginDist(pts[i], pts[(i + 1) % n]);
          if (d < minDist) minDist = d;
        }
      }
      if (minDist >= outer + margin) break;
      cx /= n; cy /= n;
      const len = Math.hypot(cx, cy) || 1;
      const push = outer + margin + .06 - minDist;
      const ux = cx / len, uy = cy / len;
      pts = pts.map(pt => [pt[0] + ux * push, pt[1] + uy * push]);
    }
    const maxX = half - margin - .8, maxY = 135.4 - margin;
    for (const pt of pts) {
      if (Math.abs(pt[0]) >= maxX || Math.abs(pt[1]) >= maxY) return null;
    }
    return pts;
  }

  // Shared serene winter breeze front moving from right card to left card.
  function front(t) {
    const k = Math.floor(t / 5.4);
    let wave = 0;
    for (let i = k - 1; i <= k + 1; i++) {
      const dt = t - (5.4 * i + 1.3 + 2.2 * (noise(503, i) - .5));
      if (dt < -1.8 || dt > 3.1) continue;
      const duration = dt < 0 ? .95 + .8 * noise(509, i) : 1.7 + 1.2 * noise(521, i);
      const pulse = smooth(1 - Math.abs(dt) / duration);
      wave = Math.max(wave, pulse * (.68 + .38 * noise(523, i)));
    }
    return wave;
  }

  function breeze(flow, t) {
    const strength = front(t) + .24 * (driftNoise(701, t * .92) - .5) + .26 * (driftNoise(709, t * .31) - .5);
    return Math.max(.02, .12 + flow.gust * .01 * (.68 * (strength - .32)));
  }

  function density(flow, t) {
    const band = 1.32 * front(t - .35) + .58 * driftNoise(809, t * .48) + .36 * driftNoise(811, t * 1.15);
    return clamp(1 + flow.swell * .01 * (band - 1.05), .55, 1.52);
  }

  // Minimalist 6-point anime ice crystal vector lines (3 diameters + 6 crisp barbs).
  function crystalLines(cx, cy, r, rot) {
    const lines = [];
    for (let k = 0; k < 3; k++) {
      const a = rot + k * (pi / 3);
      const dx = r * Math.cos(a), dy = r * Math.sin(a);
      lines.push([[cx - dx, cy - dy], [cx + dx, cy + dy]]);
    }
    const stem = r * .56, barb = r * .30, spread = .86;
    for (let k = 0; k < 6; k++) {
      const a = rot + k * (pi / 3);
      const bx = cx + stem * Math.cos(a), by = cy + stem * Math.sin(a);
      lines.push([
        [bx + barb * Math.cos(a - spread), by + barb * Math.sin(a - spread)],
        [bx, by],
        [bx + barb * Math.cos(a + spread), by + barb * Math.sin(a + spread)],
      ]);
    }
    return lines;
  }

  // Crisp 4-point concave anime diamond sparkle polygon.
  function sparklePts(cx, cy, r, rot = 0) {
    const inner = r * .28;
    const pts = [];
    for (let i = 0; i < 8; i++) {
      const a = rot + i * (pi / 4);
      const rad = i % 2 === 0 ? r : inner;
      pts.push([cx + rad * Math.cos(a), cy + rad * Math.sin(a)]);
    }
    return pts;
  }

  function arrival(seed, index, period, offset, skyOffset, flow) {
    const base = period * (index + offset);
    const shift = .48 * (noise(seed, index) - .5) + .44 * (driftNoise(seed + 11, index * .24) - .5);
    const advance = (density(flow, base + skyOffset) - 1) * Math.min(.28, .12 * period);
    return base + period * shift - advance;
  }

  function layers(d, p, radius = 105) {
    const { speed, start, end, available, motionTime: t } = d;
    const { style, intensity } = d.theme.instrument;
    const q = style.levels[intensity], flow = style.flow, seed = speed ? 6113 : 8747;
    const outer = radius + p.progress.width / 2, half = d.rainHalfWidth || 136;
    const active = available && end > start;
    const offset = (speed ? -.5 : .5) * flow.delay / 1000;
    const sky = t + offset;
    const scene = [];

    function pushCircle(role, x, y, r, opacity, fill) {
      if (opacity < .015 || r < .22) return false;
      const clearance = role === 'flake' ? 2.15 : .24;
      if (Math.hypot(x, y) - r < outer + clearance) return false;
      if (Math.abs(x) + r >= half - 1.2 || Math.abs(y) + r >= 135.4) return false;
      scene.push({ kind: 'circle', role, x, y, r, opacity, fill });
      return true;
    }

    function pushCrystal(cx, cy, r, rot, width, opacity, clearance = 2.15) {
      if (opacity < .018 || r < 2.2) return false;
      const reach = r + width / 2;
      if (Math.hypot(cx, cy) - reach < outer + clearance) return false;
      if (Math.abs(cx) + reach >= half - 1.5 || Math.abs(cy) + reach >= 135.2) return false;
      scene.push({
        kind: 'lines', role: 'crystal',
        lines: crystalLines(cx, cy, r, rot),
        width, stroke: p.crystal.color, opacity,
      });
      const coreR = Math.max(.65, r * .17);
      if (Math.hypot(cx, cy) - coreR >= outer + clearance) {
        scene.push({ kind: 'circle', role: 'glint', x: cx, y: cy, r: coreR, opacity: opacity * .92, fill: p.glint.color });
      }
      return true;
    }

    function pushSparkle(cx, cy, r, opacity, rot = 0) {
      if (opacity < .025 || r < 1.2) return false;
      const pts = keepExterior(sparklePts(cx, cy, r, rot), outer, half, .55, true);
      if (!pts) return false;
      scene.push({
        kind: 'polygon', role: 'sparkle', points: pts,
        fill: p.glint.color, stroke: p.sparkle.color, width: .58, opacity,
        x: cx, y: cy, r,
      });
      return true;
    }

    // 1. Full-width minimalist anime snowfall (soft cel motes + curated 6-point hero crystals).
    if (!active) {
      // Calm, airy empty state: only a few drifting flakes in the outer wings.
      for (let i = 0; i < 4; i++) {
        const sign = i % 2 ? 1 : -1;
        const phase = t * (.075 + .012 * i) + noise(seed, i);
        const pass = Math.floor(phase);
        const y = (phase - pass) * 256 - 134;
        const u = .18 + .44 * Math.floor(i / 2) + .22 * noise(seed + 17, i, pass);
        const sway = Math.sin(t * 1.1 + i * 2.1) * 4.5;
        const x = sign * (outer + 10 + Math.max(8, half - outer - 18) * u) + sway;
        const alpha = .42 * smooth((y + 132) / 20) * smooth((124 - y) / 22);
        pushCircle('flake', x, y, 1.55 + .45 * (i % 2), alpha, p.flake.color);
      }
      return scene;
    }

    const flakePool = Math.ceil(q.flakes * (half / 136) * 1.45);
    for (let i = 0; i < flakePool; i++) {
      const depth = noise(seed + 13, i);
      const v = q.speed * (.58 + .62 * depth);
      const phase = t * v / 276 + noise(seed + 41, i);
      const pass = Math.floor(phase);
      const dist = (phase - pass) * 276;
      const y = dist - 136;
      if (y < -130 || y > 130) continue;
      const u = 2 * noise(seed + 67, i, pass) - 1;
      const sample = sky + flow.delay * .00042 * u;
      const band = density(flow, sample - .18 * depth);
      const reveal = smooth((.66 * band + .12 - noise(seed + 101, i, pass)) / .24);
      if (reveal < .03) continue;

      const wind = breeze(flow, sample);
      const flutterFreq = .95 + .85 * noise(seed + 131, i);
      const flutterPhase = noise(seed + 149, i, pass) * tau;
      const sway = Math.sin(t * flutterFreq + flutterPhase) * q.sway * (.45 + .55 * depth);
      const x = u * (half + 26) + 46 * wind - dist * wind * (.68 + .35 * depth) + sway;
      const r = 1.05 + 1.55 * depth;
      const edgeFade = smooth((half - 3 - Math.abs(x)) / 18) *
        smooth((y + 131) / 18) * smooth((128 - y) / 22);
      const alpha = (.30 + .46 * depth) * (.85 + .15 * band) * reveal * edgeFade;
      if (pushCircle('flake', x, y, r, alpha, p.flake.color) && r >= 1.85) {
        pushCircle('glint', x - r * .26, y - r * .28, r * .31, alpha * .92, p.glint.color);
      }
    }

    const crystalPool = Math.max(2, Math.ceil(q.crystals * (half / 136)));
    for (let i = 0; i < crystalPool; i++) {
      const depth = .35 + .65 * noise(seed + 211, i);
      const v = q.speed * (.52 + .42 * depth);
      const phase = t * v / 282 + noise(seed + 227, i);
      const pass = Math.floor(phase);
      const dist = (phase - pass) * 282;
      const y = dist - 138;
      if (y < -126 || y > 124) continue;
      const u = 2 * noise(seed + 241, i, pass) - 1;
      const sample = sky + flow.delay * .00042 * u;
      const wind = breeze(flow, sample);
      const sway = Math.sin(t * (.72 + .45 * depth) + noise(seed + 257, i, pass) * tau) * q.sway * .75;
      const x = u * (half + 18) + 38 * wind - dist * wind * .65 + sway;
      const r = 4.2 + 2.8 * depth;
      const rot = noise(seed + 271, i, pass) * tau + t * (.22 + .24 * (i % 2 ? 1 : -1));
      const edgeFade = smooth((half - r - 3 - Math.abs(x)) / 18) *
        smooth((y + 126) / 20) * smooth((124 - y) / 24);
      const alpha = (.46 + .34 * depth) * edgeFade;
      pushCrystal(x, y, r, rot, .92 + .22 * depth, alpha, 2.25);
    }

    if (end - start < .055) return scene;

    // 2. Cel-shaded anime snowdrift hugging the upper filled arc exterior.
    const capStart = Math.max(start + .015, pi - .18);
    const capEnd = Math.min(end - .015, tau - .04);
    const capSpan = capEnd - capStart;
    const capMaxH = Math.min(10.5, q.drift * .1);
    const rBase = outer + .82;

    if (capSpan >= .14) {
      const steps = Math.max(20, Math.ceil(capSpan * 30));
      const mounds = Math.max(2, Math.round(capSpan * 1.55));
      const phaseShift = speed ? .45 : 1.15;
      const driftH = u => {
        const taper = Math.pow(Math.sin(pi * u), .62);
        const pillow = .70 + .30 * Math.sin(u * pi * mounds + phaseShift);
        const breathe = 1 + .035 * Math.sin(t * .85 + u * 3.8 + phaseShift);
        return Math.max(.55, capMaxH * taper * pillow * breathe);
      };
      const topPts = [], botPts = [];
      for (let i = 0; i <= steps; i++) {
        const u = i / steps;
        const a = lerp(capStart, capEnd, u);
        topPts.push(polar(rBase + driftH(u), a));
        botPts.push(polar(rBase, a));
      }
      const poly = [...topPts, ...botPts.reverse()];
      const safeCap = keepExterior(poly, outer, half, .68, true);
      if (safeCap) {
        scene.push({
          kind: 'polygon', role: 'drift', points: safeCap,
          fill: p.drift.color, opacity: .98,
        });
        scene.push({
          kind: 'lines', role: 'shade', lines: [[...safeCap, safeCap[0]]],
          width: 1.18, stroke: p.shade.color, opacity: .96,
        });
      }
      // Crisp cel-shaded pure-white highlight ribbon along the snowdrift upper crest.
      const hiPts = [];
      for (let i = 2; i <= steps - 2; i++) {
        const u = i / steps;
        const a = lerp(capStart, capEnd, u);
        hiPts.push(polar(rBase + driftH(u) * .72, a));
      }
      const safeHi = hiPts.length >= 2 ? keepExterior(hiPts, outer, half, 1.15, false) : null;
      if (safeHi) {
        scene.push({
          kind: 'lines', role: 'glint', lines: [safeHi],
          width: 2.1, stroke: p.glint.color, opacity: .98,
        });
      }
    } else {
      // Clear frost rim accent when progress is still on the lower-left flank.
      scene.push({
        kind: 'arc', role: 'shade', r: outer + 1.45,
        from: start, to: end, width: 2.1, stroke: p.shade.color, opacity: .82,
      });
    }

    // 3. Minimalist anime 6-point frost crystal accent near the active progress tip.
    const tipR = outer + 7.8 + .72 * Math.sin(t * 1.45 + (speed ? 0 : 1.1));
    const [tx, ty] = polar(tipR, end);
    const tipSize = 4.6 + .6 * smooth((end - start) / .8);
    pushCrystal(tx, ty, tipSize, t * .28 + (speed ? 0 : pi / 6), 1.05, .86, .6);

    // 4. Twinkling 4-point anime diamond sparkles along the snowdrift crest & outer rim.
    const glintPeriod = Math.max(1.2, flow.glint * .1);
    for (let i = 0; i < q.sparkles; i++) {
      const u = (i + .5) / q.sparkles;
      const onCap = capSpan >= .2 && i % 2 === 0;
      const a = onCap
        ? lerp(capStart + .08, capEnd - .08, (Math.floor(i / 2) + .5) / Math.max(1, Math.ceil(q.sparkles / 2)))
        : lerp(start + .06, end - .06, u);
      const lift = onCap ? capMaxH + 3.4 + 2.8 * noise(seed + 311, i) : 4.2 + 5.6 * noise(seed + 317, i);
      const [sx, sy] = polar(outer + lift, a);
      const cycle = (t / glintPeriod + noise(seed + 331, i) + (speed ? 0 : .37)) % 1;
      const pulse = Math.pow(Math.sin(cycle * pi), 2.4);
      if (pulse < .06) continue;
      const sr = (2.1 + 1.55 * noise(seed + 347, i)) * (.55 + .45 * pulse);
      pushSparkle(sx, sy, sr, .88 * pulse, .12 * Math.sin(t * .8 + i));
    }

    // 5. Gentle breeze-shed snow puffs detaching from the outer rim.
    const shedPeriod = 60 / Math.max(2, q.sheds);
    const beat = Math.floor(t / shedPeriod);
    const life = 1.65;
    const past = Math.ceil(life / shedPeriod) + 1;
    for (let j = beat - past; j <= beat + 1; j++) {
      const at = arrival(seed + 401, j, shedPeriod, speed ? .41 : .73, offset, flow);
      const age = t - at;
      if (age < 0 || age > life) continue;
      const u = age / life;
      const id = seed + 4493 * j;
      const a = capSpan >= .18
        ? lerp(capStart + .04, capEnd - .04, noise(id, 3))
        : lerp(start + .04, end - .04, noise(id, 3));
      const wind = breeze(flow, at + offset);
      const [ox, oy] = polar(outer + (capSpan >= .18 ? capMaxH + 1.3 : 2.6), a);
      const dx = -wind * 42 * u + Math.sin(age * 3.6 + noise(id, 5) * tau) * 3.2 * u;
      const dy = (14 + 18 * noise(id, 7)) * u * u + 5 * u;
      const px = ox + dx, py = oy + dy;
      const r = (1.35 + .95 * noise(id, 9)) * (1 - .42 * u);
      const alpha = .74 * smooth(u / .14) * (1 - smooth((u - .52) / .48));
      pushCircle('flake', px, py, r, alpha, p.flake.color);
    }

    return scene;
  }

  window.BenchSnow = { layers, tint };
})();
