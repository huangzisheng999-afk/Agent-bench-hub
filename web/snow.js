/* Full-width card snow with anime-minimalist cel-shaded snowdrift, crisp
 * 6-point ice crystals and 4-point diamond sparkles. Supports an optional
 * default-on minimalist anime Christmas dress-up across all three intensities.
 * All paths are strictly exterior by construction. */
(() => {
  'use strict';
  const pi = Math.PI, tau = 2 * pi, deg = pi / 180;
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

  function rgba(hex, a) {
    const h = String(hex).replace('#', '');
    return `rgba(${parseInt(h.slice(0, 2), 16)},${parseInt(h.slice(2, 4), 16)},${parseInt(h.slice(4, 6), 16)},${a})`;
  }

  // Minimalist anime Christmas palettes per season (OKLab-disciplined light paper + spruce + holly crimson + champagne gold)
  const CHRISTMAS_THEMES = {
    winter: {
      bg: '#f1f5f2', surface: '#fffefb', surfaceAlt: '#e5eee8', sidebar: '#e5eee8', raised: '#fffefb',
      border: '#c7d8cd', borderStrong: '#92b29f', divider: '#d7e4dc',
      ink: '#1a2c24', muted: '#415c4f', faint: '#5a7467',
      primary: '#cfe3d7', primaryStrong: '#1c4732', primaryHover: '#c2d9cb', primaryActive: '#9ebca9',
      primarySoft: '#e5eee8', primarySubtle: '#f1f5f2', onAccent: '#163526',
      navActive: '#daebe0', navActiveBorder: '#b2cdb9', navHover: '#eaf2ec',
      sourceSurface: '#eef4f0', sourceChip: '#fffefb', sourceChipHover: '#e5eee8',
      sourceChipSelected: '#daebe0', sourceChipSelectedHover: '#cde2d5', sourceChipPressed: '#bfd7c8',
      sourceChipBorder: '#c7d8cd', sourceSelectionBorder: '#92b29f', sourceFocus: '#1e5038',
      sourceSelectionInk: '#163526', sourceCountSurface: '#e5eee8', sourceCountSelected: '#fffefb',
      accent: '#2d6b4e', accentText: '#1e5038', accentSoft: '#cfe3d7', accentWash: '#e1efe6',
      track: '#dbe7df', tableHead: '#e5eee8', selected: '#daebe0',
      success: '#2d6b4e', warning: '#b52f24', warningWash: '#fbeae7',
      dialPaper: '#fffefb', dialLine: '#cfdcd3', sky: '#c43c3a',
      berry: '#c43c3a', berryDeep: '#922423', berrySoft: '#faecea', berryBorder: '#e0b4af',
      gold: '#e6ae3c', goldDeep: '#af7617', goldLight: '#fff4cc',
      swatches: ['#FFFEFB', '#E5EEE8', '#2D6B4E', '#C43C3A', '#E6AE3C'],
    },
    spring: {
      bg: '#f3f7f1', surface: '#fffefb', surfaceAlt: '#e6f0e4', sidebar: '#e6f0e4', raised: '#fffefb',
      border: '#c8d9c4', borderStrong: '#95b48f', divider: '#d8e5d4',
      ink: '#1c2e22', muted: '#445e4b', faint: '#5d7663',
      primary: '#d1e5ce', primaryStrong: '#1d4830', primaryHover: '#c4dbc0', primaryActive: '#a2bf9d',
      primarySoft: '#e6f0e4', primarySubtle: '#f3f7f1', onAccent: '#163724',
      navActive: '#dcecd9', navActiveBorder: '#b5cfb0', navHover: '#ebf3e9',
      sourceSurface: '#f0f5ee', sourceChip: '#fffefb', sourceChipHover: '#e6f0e4',
      sourceChipSelected: '#dcecd9', sourceChipSelectedHover: '#cfe3cb', sourceChipPressed: '#c2d8be',
      sourceChipBorder: '#c8d9c4', sourceSelectionBorder: '#95b48f', sourceFocus: '#225438',
      sourceSelectionInk: '#163724', sourceCountSurface: '#e6f0e4', sourceCountSelected: '#fffefb',
      accent: '#33724f', accentText: '#225438', accentSoft: '#d1e5ce', accentWash: '#e3f0e0',
      track: '#dce8d9', tableHead: '#e6f0e4', selected: '#dcecd9',
      success: '#316a46', warning: '#b52f24', warningWash: '#fbeae7',
      dialPaper: '#fffefb', dialLine: '#d1dfd0', sky: '#cb413d',
      berry: '#cb413d', berryDeep: '#972724', berrySoft: '#fbece9', berryBorder: '#e2b5af',
      gold: '#ebb544', goldDeep: '#b47d19', goldLight: '#fff5cf',
      swatches: ['#FFFEFB', '#E6F0E4', '#33724F', '#CB413D', '#EBB544'],
    },
    summer: {
      bg: '#eef6f5', surface: '#fdfefd', surfaceAlt: '#e0efed', sidebar: '#e0efed', raised: '#fdfefd',
      border: '#bfd7d3', borderStrong: '#8ab3ac', divider: '#d0e3e0',
      ink: '#162c2b', muted: '#3a5b58', faint: '#537471',
      primary: '#c7e2de', primaryStrong: '#13433d', primaryHover: '#b8d8d3', primaryActive: '#93bdb6',
      primarySoft: '#e0efed', primarySubtle: '#eef6f5', onAccent: '#10342f',
      navActive: '#d4eae6', navActiveBorder: '#a8ccc6', navHover: '#e6f2f0',
      sourceSurface: '#ebf4f3', sourceChip: '#fdfefd', sourceChipHover: '#e0efed',
      sourceChipSelected: '#d4eae6', sourceChipSelectedHover: '#c6e1dc', sourceChipPressed: '#b8d7d1',
      sourceChipBorder: '#bfd7d3', sourceSelectionBorder: '#8ab3ac', sourceFocus: '#174e47',
      sourceSelectionInk: '#10342f', sourceCountSurface: '#e0efed', sourceCountSelected: '#fdfefd',
      accent: '#246b62', accentText: '#174e47', accentSoft: '#c7e2de', accentWash: '#dcefeb',
      track: '#d3e6e3', tableHead: '#e0efed', selected: '#d4eae6',
      success: '#246b62', warning: '#b52f24', warningWash: '#fbeae7',
      dialPaper: '#fdfefd', dialLine: '#c8dcd9', sky: '#c4434a',
      berry: '#c4434a', berryDeep: '#90262c', berrySoft: '#fae9eb', berryBorder: '#dfb1b6',
      gold: '#e5b752', goldDeep: '#ad7d1f', goldLight: '#fff6d4',
      swatches: ['#FDFEFD', '#E0EFED', '#246B62', '#C4434A', '#E5B752'],
    },
    autumn: {
      bg: '#f7f3ed', surface: '#fffdf9', surfaceAlt: '#ede6dc', sidebar: '#ede6dc', raised: '#fffdf9',
      border: '#d8ccb9', borderStrong: '#b39f84', divider: '#e5dccf',
      ink: '#2a231c', muted: '#594c3e', faint: '#736455',
      primary: '#d8e3d1', primaryStrong: '#244026', primaryHover: '#ccd9c4', primaryActive: '#abbca1',
      primarySoft: '#ede6dc', primarySubtle: '#f7f3ed', onAccent: '#1d341f',
      navActive: '#e2eadc', navActiveBorder: '#bccbb3', navHover: '#f0ece4',
      sourceSurface: '#f4efe7', sourceChip: '#fffdf9', sourceChipHover: '#ede6dc',
      sourceChipSelected: '#e2eadc', sourceChipSelectedHover: '#d5e0cd', sourceChipPressed: '#c9d6bf',
      sourceChipBorder: '#d8ccb9', sourceSelectionBorder: '#b39f84', sourceFocus: '#2d4d2f',
      sourceSelectionInk: '#1d341f', sourceCountSurface: '#ede6dc', sourceCountSelected: '#fffdf9',
      accent: '#446846', accentText: '#2d4d2f', accentSoft: '#d8e3d1', accentWash: '#e8efe3',
      track: '#e3ddd2', tableHead: '#ede6dc', selected: '#e2eadc',
      success: '#446846', warning: '#b02f22', warningWash: '#fae9e6',
      dialPaper: '#fffdf9', dialLine: '#dcd2c2', sky: '#b93a35',
      berry: '#b93a35', berryDeep: '#89231f', berrySoft: '#f9ebe8', berryBorder: '#deb3ac',
      gold: '#dd9f35', goldDeep: '#a46d14', goldLight: '#fff2c7',
      swatches: ['#FFFDF9', '#EDE6DC', '#446846', '#B93A35', '#DD9F35'],
    },
  };

  const XMAS_LEVELS = {
    light:    { lights: 1, goldMotes: 3,  treeScale: 0.84, gifts: 0, holly: 1, arcGifts: 1, arcFlakes: 3 },
    moderate: { lights: 2, goldMotes: 6,  treeScale: 0.96, gifts: 1, holly: 1, arcGifts: 2, arcFlakes: 4 },
    heavy:    { lights: 3, goldMotes: 11, treeScale: 1.05, gifts: 2, holly: 2, arcGifts: 3, arcFlakes: 6 },
  };

  // Preload bespoke Bench-adapted cel-shaded Christmas tree cutout (browser only; Node tests fall back to vector).
  let BENCH_TREE_IMG = null;
  if (typeof Image !== 'undefined') {
    const img = new Image();
    img.decoding = 'async';
    img.src = '/static/xmas-tree-bench.png';
    BENCH_TREE_IMG = img;
  }

  function christmasTheme(baseTheme, season) {
    const pal = CHRISTMAS_THEMES[season] || CHRISTMAS_THEMES.winter;
    const base = baseTheme || {};
    return {
      ...base,
      ...pal,
      gaugePrimary: pal.accent,
      gaugeSecondary: pal.accentText,
      gaugeCost: pal.berry,
      gaugePeak: pal.accentText,
      gauge: {
        ...(base.gauge || {}),
        track: pal.track,
        track_rim: pal.dialPaper,
        tick_major: mix(pal.muted, pal.border, 0.28),
        tick_minor: mix(pal.border, pal.track, 0.25),
        needle: pal.primaryStrong,
        hub: pal.berry,
        hub_core: pal.goldLight,
      },
      fx: {
        ...(base.fx || {}),
        ice: mix(pal.accent, '#7fb5ab', 0.45),
        frost: '#f2f8f4',
      },
    };
  }

  function tint(style, season, christmas = false) {
    if (christmas) {
      const pal = CHRISTMAS_THEMES[season] || CHRISTMAS_THEMES.winter;
      const flakeCol = mix(pal.accent, '#b8d7cf', 0.65);
      const crystalCol = mix(pal.accent, '#7fb5ab', 0.45);
      const shadeCol = mix(pal.accent, '#9ec4b2', 0.56);
      const majorCol = mix(pal.muted, pal.border, 0.28);
      const minorCol = mix(pal.border, pal.track, 0.25);
      for (const p of [style.speed, style.context]) {
        if (!p) continue;
        if (p.card) { p.card.color = pal.dialPaper; p.card.border = pal.dialLine; }
        if (p.track) p.track.color = pal.track;
        if (p.rim) p.rim.color = '#fafdf9';
        if (p.major) p.major.color = majorCol;
        if (p.minor) p.minor.color = minorCol;
        if (p.progress) p.progress.color = pal.accent;
        if (p.needle) p.needle.color = pal.primaryStrong;
        if (p.hub) {
          p.hub.color = pal.berry;
          p.hub.stroke = pal.berryDeep;
          p.hub.strokeWidth = 0.95;
          p.hub.r = 5.4;
        }
        p.pin = { color: pal.goldLight, r: 2.05 };
        if (p.label) p.label.color = pal.muted;
        if (p.value) p.value.color = pal.ink;
        if (p.unit) p.unit.color = pal.muted;
        if (p.status) p.status.color = pal.faint;
        if (p.flake) p.flake.color = flakeCol;
        if (p.crystal) p.crystal.color = crystalCol;
        if (p.drift) p.drift.color = '#f2f8f4';
        if (p.shade) p.shade.color = shadeCol;
        if (p.sparkle) p.sparkle.color = pal.goldDeep;
        if (p.glint) p.glint.color = '#ffffff';
        if (p.alert) p.alert.color = pal.warning;
      }
      style.canvas = pal.bg;
      style.christmasPalette = pal;
      return;
    }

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

  function star5Pts(cx, cy, rOuter, rInner, rot = -pi / 2) {
    const pts = [];
    for (let i = 0; i < 10; i++) {
      const a = rot + i * (pi / 5);
      const r = i % 2 === 0 ? rOuter : rInner;
      pts.push([cx + r * Math.cos(a), cy + r * Math.sin(a)]);
    }
    return pts;
  }

  function arrival(seed, index, period, offset, skyOffset, flow) {
    const base = period * (index + offset);
    const shift = .48 * (noise(seed, index) - .5) + .44 * (driftNoise(seed + 11, index * .24) - .5);
    const advance = (density(flow, base + skyOffset) - 1) * Math.min(.28, .12 * period);
    return base + period * shift - advance;
  }

  // =========================================================================
  // MINIMALIST ANIME CHRISTMAS CRAFT PRIMITIVES (strictly exterior Canvas2D)
  // =========================================================================
  function drawAnimeHolly(g, x, y, scale, rot, pal) {
    g.save();
    g.translate(x, y);
    g.rotate(rot);
    g.scale(scale, scale);
    const leafFill1 = pal.accent;
    const leafFill2 = mix(pal.accent, '#143825', 0.22);
    const leafStroke = pal.primaryStrong;

    g.beginPath();
    g.moveTo(0, 0);
    g.quadraticCurveTo(-5, -5.8, -11.5, -3.2);
    g.quadraticCurveTo(-8.4, -0.4, -9.8, 2.8);
    g.quadraticCurveTo(-4.8, 2.8, 0, 0);
    g.closePath();
    g.fillStyle = leafFill1;
    g.fill();
    g.strokeStyle = leafStroke;
    g.lineWidth = 1.05;
    g.stroke();

    g.beginPath();
    g.moveTo(0, 0);
    g.quadraticCurveTo(5, -5.8, 11.5, -3.2);
    g.quadraticCurveTo(8.4, -0.4, 9.8, 2.8);
    g.quadraticCurveTo(4.8, 2.8, 0, 0);
    g.closePath();
    g.fillStyle = leafFill2;
    g.fill();
    g.strokeStyle = leafStroke;
    g.lineWidth = 1.05;
    g.stroke();

    g.beginPath();
    g.moveTo(-2.2, -0.6); g.lineTo(-8.2, -1.7);
    g.moveTo(2.2, -0.6); g.lineTo(8.2, -1.7);
    g.strokeStyle = mix(leafFill1, '#ffffff', 0.45);
    g.lineWidth = 0.85;
    g.stroke();

    for (const [bx, by, br] of [[-2.1, 1.3, 2.35], [2.2, 1.4, 2.25], [0, -1.5, 2.45]]) {
      g.beginPath();
      g.arc(bx, by, br, 0, tau);
      g.fillStyle = pal.berry;
      g.fill();
      g.strokeStyle = pal.berryDeep;
      g.lineWidth = 0.95;
      g.stroke();
      g.beginPath();
      g.arc(bx - br * 0.34, by - br * 0.34, br * 0.32, 0, tau);
      g.fillStyle = '#ffffff';
      g.fill();
    }
    g.restore();
  }

  function drawCelGift(g, x, y, w, h, variant, rot, scale, pal) {
    g.save();
    g.translate(x, y);
    g.rotate(rot);
    g.scale(scale, scale);

    const theme = variant === 'gold'
      ? { box: pal.gold, shade: mix(pal.gold, '#8a580c', 0.24), stroke: pal.goldDeep, ribbon: pal.berry, bow: pal.berry, bowStroke: pal.berryDeep }
      : variant === 'ivory'
      ? { box: '#fffaf2', shade: '#e8e2d5', stroke: pal.primaryStrong, ribbon: pal.accent, bow: pal.berry, bowStroke: pal.berryDeep }
      : { box: pal.berry, shade: mix(pal.berry, '#5c1413', 0.26), stroke: pal.berryDeep, ribbon: pal.goldLight, bow: pal.gold, bowStroke: pal.goldDeep };

    const lidH = Math.max(2.1, h * 0.30);
    const lidW = w + 1.4;
    const bodyTop = -h + lidH - 0.3;

    g.beginPath();
    g.roundRect(-w / 2, bodyTop, w, h - lidH + 0.3, 1.2);
    g.fillStyle = theme.box;
    g.fill();

    g.save();
    g.clip();
    g.fillStyle = theme.shade;
    g.fillRect(w * 0.16, bodyTop, w * 0.36, h);
    g.fillStyle = rgba(theme.stroke, 0.22);
    g.fillRect(-w / 2, bodyTop, w, 1.15);
    g.fillStyle = theme.ribbon;
    g.fillRect(-w * 0.11, bodyTop, w * 0.22, h);
    g.restore();

    g.beginPath();
    g.roundRect(-w / 2, bodyTop, w, h - lidH + 0.3, 1.2);
    g.strokeStyle = theme.stroke;
    g.lineWidth = 0.92;
    g.stroke();

    g.beginPath();
    g.roundRect(-lidW / 2, -h, lidW, lidH, 1.05);
    g.fillStyle = mix(theme.box, '#ffffff', 0.14);
    g.fill();
    g.save();
    g.clip();
    g.fillStyle = theme.shade;
    g.fillRect(lidW * 0.18, -h, lidW * 0.35, lidH);
    g.fillStyle = theme.ribbon;
    g.fillRect(-w * 0.11, -h, w * 0.22, lidH);
    g.restore();
    g.beginPath();
    g.roundRect(-lidW / 2, -h, lidW, lidH, 1.05);
    g.strokeStyle = theme.stroke;
    g.lineWidth = 0.9;
    g.stroke();

    const bowY = -h - 1.15;
    g.beginPath();
    g.ellipse(-w * 0.19, bowY, w * 0.20, 1.35, -0.32, 0, tau);
    g.ellipse(w * 0.19, bowY, w * 0.20, 1.35, 0.32, 0, tau);
    g.fillStyle = theme.bow;
    g.fill();
    g.strokeStyle = theme.bowStroke;
    g.lineWidth = 0.78;
    g.stroke();

    g.beginPath();
    g.arc(0, -h - 0.55, 1.15, 0, tau);
    g.fillStyle = theme.bow;
    g.fill();
    g.strokeStyle = theme.bowStroke;
    g.lineWidth = 0.72;
    g.stroke();
    g.beginPath();
    g.arc(-w * 0.27, -h + lidH * 0.48, 0.55, 0, tau);
    g.fillStyle = '#ffffff';
    g.fill();
    g.restore();
  }

  function drawChristmasFlake(g, x, y, r, rot, styleType, pal) {
    g.save();
    g.translate(x, y);
    g.rotate(rot);

    const strokeCol = styleType === 'gold'
      ? pal.gold
      : styleType === 'berry'
      ? mix(pal.accent, '#5da68a', 0.35)
      : mix(pal.accent, '#6fb2ad', 0.48);
    const coreFill = styleType === 'gold'
      ? pal.goldLight
      : styleType === 'berry'
      ? pal.berry
      : '#ffffff';
    const coreStroke = styleType === 'gold'
      ? pal.goldDeep
      : styleType === 'berry'
      ? pal.berryDeep
      : strokeCol;

    g.beginPath();
    g.arc(0, 0, r * 1.12, 0, tau);
    g.fillStyle = rgba(styleType === 'gold' ? pal.gold : '#ffffff', styleType === 'gold' ? 0.12 : 0.35);
    g.fill();

    g.beginPath();
    for (let k = 0; k < 6; k++) {
      const a = k * (pi / 3);
      const ca = Math.cos(a), sa = Math.sin(a);
      g.moveTo(0, 0);
      g.lineTo(r * ca, r * sa);
      const bx = r * 0.54 * ca, by = r * 0.54 * sa;
      const barb = r * 0.32;
      g.moveTo(bx + barb * Math.cos(a - 0.85), by + barb * Math.sin(a - 0.85));
      g.lineTo(bx, by);
      g.lineTo(bx + barb * Math.cos(a + 0.85), by + barb * Math.sin(a + 0.85));
    }
    g.strokeStyle = strokeCol;
    g.lineWidth = Math.max(0.9, r * 0.19);
    g.lineCap = 'round';
    g.stroke();

    for (let k = 0; k < 6; k++) {
      const a = k * (pi / 3);
      g.beginPath();
      g.arc(r * 0.96 * Math.cos(a), r * 0.96 * Math.sin(a), Math.max(0.58, r * 0.11), 0, tau);
      g.fillStyle = styleType === 'gold' ? pal.goldLight : '#ffffff';
      g.fill();
    }

    g.beginPath();
    g.arc(0, 0, Math.max(1.25, r * 0.27), 0, tau);
    g.fillStyle = coreFill;
    g.fill();
    g.strokeStyle = coreStroke;
    g.lineWidth = 0.72;
    g.stroke();
    g.beginPath();
    g.arc(-r * 0.08, -r * 0.08, Math.max(0.42, r * 0.09), 0, tau);
    g.fillStyle = '#ffffff';
    g.fill();
    g.restore();
  }

  function drawTipStar(g, x, y, r, t, pal) {
    g.save();
    g.translate(x, y);
    const pulse = 0.5 + 0.5 * Math.sin(t * 3.4);
    const breathe = 1 + 0.075 * Math.sin(t * 3.2);
    const spin = t * 1.45;

    g.beginPath();
    g.arc(0, 0, r * (1.42 + 0.24 * pulse), 0, tau);
    g.fillStyle = rgba(pal.gold, 0.14 + 0.12 * pulse);
    g.fill();

    const flare = sparklePts(0, 0, r * (1.38 + 0.14 * pulse), -t * 0.7);
    g.beginPath();
    g.moveTo(flare[0][0], flare[0][1]);
    for (let i = 1; i < flare.length; i++) g.lineTo(flare[i][0], flare[i][1]);
    g.closePath();
    g.fillStyle = rgba(pal.goldLight, 0.55 + 0.25 * pulse);
    g.fill();

    g.save();
    g.scale(breathe, breathe);
    const pts = star5Pts(0, 0, r, r * 0.46, spin);
    g.beginPath();
    g.moveTo(pts[0][0], pts[0][1]);
    for (let i = 1; i < pts.length; i++) g.lineTo(pts[i][0], pts[i][1]);
    g.closePath();
    g.fillStyle = pal.gold;
    g.fill();
    g.strokeStyle = pal.goldDeep;
    g.lineWidth = 1.15;
    g.lineJoin = 'round';
    g.stroke();

    const inner = star5Pts(0, 0, r * 0.46, r * 0.21, spin);
    g.beginPath();
    g.moveTo(inner[0][0], inner[0][1]);
    for (let i = 1; i < inner.length; i++) g.lineTo(inner[i][0], inner[i][1]);
    g.closePath();
    g.fillStyle = pal.goldLight;
    g.fill();
    g.restore();

    for (let k = 0; k < 2; k++) {
      const oa = t * 2.15 + k * pi;
      const ox = Math.cos(oa) * (r * 1.48), oy = Math.sin(oa) * (r * 1.48);
      const tw = 0.4 + 0.6 * Math.pow(Math.sin(t * 3.1 + k * 1.8), 2);
      const sp = sparklePts(ox, oy, 2.2 * tw, oa);
      g.beginPath();
      g.moveTo(sp[0][0], sp[0][1]);
      for (let i = 1; i < sp.length; i++) g.lineTo(sp[i][0], sp[i][1]);
      g.closePath();
      g.fillStyle = pal.goldLight;
      g.fill();
      g.strokeStyle = pal.gold;
      g.lineWidth = 0.55;
      g.stroke();
    }
    g.restore();
  }

  function drawTipBauble(g, x, y, r, t, warning, pal) {
    g.save();
    const freq = warning ? 4.4 : 2.9;
    const amp = warning ? 0.52 : 0.40;
    const swing = amp * Math.sin(t * freq + 0.5) + 0.08 * Math.sin(t * freq * 2.0);
    const bobY = 0.9 * Math.sin(t * 2.2);
    const fill = warning ? '#d8382c' : pal.berry;
    const stroke = warning ? '#891b14' : pal.berryDeep;
    const pulse = 0.5 + 0.5 * Math.sin(t * (warning ? 4.8 : 2.8));

    const pivotOffsetY = -r - 2.0;
    g.translate(x, y + bobY + pivotOffsetY);
    g.rotate(swing);
    g.translate(0, -pivotOffsetY);

    g.beginPath();
    g.arc(0, 0.6, r * (1.42 + 0.22 * pulse), 0, tau);
    g.fillStyle = rgba(warning ? '#e64935' : pal.gold, (warning ? 0.18 : 0.12) + 0.10 * pulse);
    g.fill();

    g.beginPath();
    g.arc(0, -r - 1.9, 1.55, 0, tau);
    g.strokeStyle = pal.goldDeep;
    g.lineWidth = 0.98;
    g.stroke();

    g.beginPath();
    g.roundRect(-2.4, -r - 0.85, 4.8, 2.4, 0.85);
    g.fillStyle = pal.gold;
    g.fill();
    g.strokeStyle = pal.goldDeep;
    g.lineWidth = 0.85;
    g.stroke();

    g.beginPath();
    g.arc(0, 0.6, r, 0, tau);
    g.fillStyle = fill;
    g.fill();

    g.save();
    g.clip();
    g.beginPath();
    g.arc(r * 0.28, 0.6 + r * 0.34, r * 0.95, 0, tau);
    g.fillStyle = rgba(stroke, 0.28);
    g.fill();
    g.beginPath();
    g.moveTo(-r, 0.8);
    g.quadraticCurveTo(0, 2.7, r, 0.8);
    g.strokeStyle = pal.goldLight;
    g.lineWidth = 1.3;
    g.stroke();
    const sheenX = -r * 0.28 + Math.sin(t * freq + 0.5) * (r * 0.45);
    g.beginPath();
    g.ellipse(sheenX, -r * 0.12, r * 0.26, r * 0.55, -0.35, 0, tau);
    g.fillStyle = 'rgba(255,255,255,0.34)';
    g.fill();
    g.restore();

    g.beginPath();
    g.arc(0, 0.6, r, 0, tau);
    g.strokeStyle = stroke;
    g.lineWidth = 1.12;
    g.stroke();

    g.beginPath();
    g.arc(-r * 0.36, 0.6 - r * 0.34, r * 0.24, 0, tau);
    g.fillStyle = '#ffffff';
    g.fill();
    g.restore();

    const chTw = Math.pow(Math.sin(t * 2.9 + 0.9), 2);
    if (chTw > 0.12) {
      const sx = x + r * 1.35 * Math.cos(swing * 0.8), sy = y - r * 0.65 + bobY;
      const sp = sparklePts(sx, sy, 2.5 * (0.45 + 0.55 * chTw), t * 0.8);
      g.beginPath();
      g.moveTo(sp[0][0], sp[0][1]);
      for (let i = 1; i < sp.length; i++) g.lineTo(sp[i][0], sp[i][1]);
      g.closePath();
      g.fillStyle = pal.goldLight;
      g.fill();
      g.strokeStyle = pal.gold;
      g.lineWidth = 0.55;
      g.stroke();
    }
  }

  function drawAnimePineTier(g, yTop, yBot, w, fillLit, fillShade, outline, snowDepth) {
    const trace = () => {
      g.beginPath();
      g.moveTo(0, yTop);
      g.quadraticCurveTo(w * 0.42, lerp(yTop, yBot, 0.58), w, yBot - 0.6);
      g.quadraticCurveTo(w * 0.68, yBot + 2.1, w * 0.32, yBot + 0.9);
      g.quadraticCurveTo(0, yBot + 2.6, -w * 0.32, yBot + 0.9);
      g.quadraticCurveTo(-w * 0.68, yBot + 2.1, -w, yBot - 0.6);
      g.quadraticCurveTo(-w * 0.42, lerp(yTop, yBot, 0.58), 0, yTop);
      g.closePath();
    };
    trace();
    g.fillStyle = fillLit;
    g.fill();

    g.save();
    g.clip();
    g.beginPath();
    g.moveTo(w * 0.08, yTop - 1);
    g.quadraticCurveTo(w * 0.28, lerp(yTop, yBot, 0.52), w * 0.18, yBot + 4);
    g.lineTo(w + 3, yBot + 4);
    g.lineTo(w + 3, yTop - 1);
    g.closePath();
    g.fillStyle = fillShade;
    g.fill();

    if (snowDepth > 0) {
      const sy = lerp(yTop, yBot, snowDepth);
      const sw = w * 0.72;
      g.beginPath();
      g.moveTo(-sw, yTop - 2);
      g.lineTo(sw, yTop - 2);
      g.lineTo(sw, sy + 1.3);
      g.quadraticCurveTo(sw * 0.48, sy + 3.0, sw * 0.12, sy + 1.4);
      g.quadraticCurveTo(-sw * 0.22, sy + 3.1, -sw * 0.55, sy + 1.5);
      g.quadraticCurveTo(-sw * 0.82, sy + 2.6, -sw, sy + 1.1);
      g.closePath();
      g.fillStyle = '#dcece5';
      g.fill();

      g.beginPath();
      g.moveTo(-sw, yTop - 2);
      g.lineTo(sw, yTop - 2);
      g.lineTo(sw, sy + 0.2);
      g.quadraticCurveTo(sw * 0.48, sy + 1.9, sw * 0.12, sy + 0.3);
      g.quadraticCurveTo(-sw * 0.22, sy + 2.0, -sw * 0.55, sy + 0.4);
      g.quadraticCurveTo(-sw * 0.82, sy + 1.5, -sw, sy);
      g.closePath();
      g.fillStyle = '#ffffff';
      g.fill();
    }
    g.restore();

    trace();
    g.strokeStyle = outline;
    g.lineWidth = 1.05;
    g.lineJoin = 'round';
    g.stroke();
  }

  function drawCornerWinterTree(g, baseX, baseY, sc, gifts, t, pal, mirrorX = 1, drawH = 0) {
    if (drawH > 0 && BENCH_TREE_IMG && BENCH_TREE_IMG.complete && BENCH_TREE_IMG.naturalWidth > 0) {
      const aspect = BENCH_TREE_IMG.naturalWidth / BENCH_TREE_IMG.naturalHeight;
      const drawW = drawH * aspect;
      const tw = 0.5 + 0.5 * Math.sin(t * 2.6 + baseX * 0.06);
      g.save();
      g.translate(baseX, baseY);

      // Soft cel-shaded snow hillock grounding the bespoke tree seamlessly into the card
      const hillRX = drawW * 0.52;
      const hillRY = Math.max(3.6, drawH * 0.048);
      g.beginPath();
      g.ellipse(0, 1.0, hillRX, hillRY, 0, 0, tau);
      g.fillStyle = mix(pal.dialPaper, pal.accent, 0.09);
      g.fill();
      g.beginPath();
      g.ellipse(0, -0.2, hillRX * 0.88, hillRY * 0.68, 0, pi, tau);
      g.fillStyle = '#ffffff';
      g.fill();
      g.beginPath();
      g.ellipse(0, 0.3, hillRX * 0.92, hillRY * 0.78, 0, pi * 1.06, pi * 1.94);
      g.strokeStyle = mix(pal.border, pal.accent, 0.22);
      g.lineWidth = 0.9;
      g.stroke();

      // Animated warm champagne-gold glow behind the star topper
      const starY = -drawH * 0.915;
      const glowR = Math.max(6.5, drawH * 0.095) + 1.6 * tw;
      g.beginPath();
      g.arc(0, starY, glowR, 0, tau);
      g.fillStyle = rgba(pal.gold, 0.14 + 0.16 * tw);
      g.fill();

      // Render crisp Bench-adapted transparent Christmas tree artwork (mirrored inward per gauge card)
      g.save();
      g.scale(mirrorX, 1);
      g.imageSmoothingEnabled = true;
      g.imageSmoothingQuality = 'high';
      g.drawImage(BENCH_TREE_IMG, -drawW / 2, -drawH + 2.2, drawW, drawH);
      g.restore();

      // Subtle animated 4-point starlight sparkle beside the star crown
      const spX = mirrorX * drawW * 0.22;
      const spY = starY - drawH * 0.02 + Math.sin(t * 2.1 + baseX) * 0.8;
      const spPts = sparklePts(spX, spY, (2.2 + 1.2 * tw) * (drawH / 110), t * 0.35);
      g.beginPath();
      g.moveTo(spPts[0][0], spPts[0][1]);
      for (let i = 1; i < spPts.length; i++) g.lineTo(spPts[i][0], spPts[i][1]);
      g.closePath();
      g.fillStyle = rgba(pal.goldLight, 0.6 + 0.38 * tw);
      g.fill();
      g.strokeStyle = rgba(pal.gold, 0.72);
      g.lineWidth = 0.5;
      g.stroke();

      g.restore();
      return;
    }

    g.save();
    g.translate(baseX, baseY);
    g.scale(sc * mirrorX, sc);
    const outline = pal.primaryStrong;
    const pineLit1 = mix(pal.accent, '#4a966f', 0.24);
    const pineLit2 = mix(pal.accent, '#62ad85', 0.30);
    const pineLit3 = mix(pal.accent, '#7bc29b', 0.34);
    const pineShade = mix(pal.accent, '#123322', 0.30);

    const hillCX = gifts >= 2 ? 9.5 : gifts === 1 ? 4.5 : 0;
    const hillRX = gifts >= 2 ? 26.5 : gifts === 1 ? 20.5 : 16.5;
    g.beginPath();
    g.ellipse(hillCX, 1.8, hillRX, 4.4, 0, 0, tau);
    g.fillStyle = mix(pal.dialPaper, pal.accent, 0.08);
    g.fill();
    g.beginPath();
    g.ellipse(hillCX, 0.7, hillRX * 0.88, 3.0, 0, pi, tau);
    g.fillStyle = '#ffffff';
    g.fill();
    g.beginPath();
    g.ellipse(hillCX, 1.2, hillRX * 0.92, 3.6, 0, pi * 1.06, pi * 1.94);
    g.strokeStyle = mix(pal.border, pal.accent, 0.24);
    g.lineWidth = 0.92;
    g.stroke();

    if (gifts >= 2) {
      g.save();
      g.translate(23.5, 0.2);
      g.scale(0.56, 0.56);
      g.globalAlpha = 0.90;
      g.beginPath();
      g.roundRect(-2.0, -5.2, 4.0, 5.6, 1);
      g.fillStyle = '#8b6548';
      g.fill();
      drawAnimePineTier(g, -17.5, -4.5, 12.2, mix(pineLit1, '#ffffff', 0.18), mix(pineShade, '#ffffff', 0.22), mix(outline, '#ffffff', 0.24), 0.44);
      drawAnimePineTier(g, -27.0, -13.0, 8.8, mix(pineLit2, '#ffffff', 0.18), mix(pineShade, '#ffffff', 0.22), mix(outline, '#ffffff', 0.24), 0.46);
      g.restore();
    }

    g.beginPath();
    g.roundRect(-2.7, -6.2, 5.4, 6.8, 1.2);
    g.fillStyle = '#825739';
    g.fill();
    g.fillStyle = '#5e3c24';
    g.fillRect(0.5, -6.2, 2.2, 6.6);
    g.strokeStyle = '#482d1a';
    g.lineWidth = 0.95;
    g.stroke();

    drawAnimePineTier(g, -17.2, -5.2, 14.2, pineLit1, pineShade, outline, 0.36);
    drawAnimePineTier(g, -25.6, -13.4, 11.2, pineLit2, pineShade, outline, 0.40);
    drawAnimePineTier(g, -33.2, -21.2, 7.9,  pineLit3, pineShade, outline, 0.46);

    g.save();
    g.lineCap = 'round';
    for (const [x1, y1, cx, cy, x2, y2] of [
      [-8.8, -9.2, -0.5, -6.2, 9.0, -10.8],
      [-6.6, -17.2, 0.2, -14.6, 6.8, -18.5],
    ]) {
      g.beginPath();
      g.moveTo(x1, y1);
      g.quadraticCurveTo(cx, cy, x2, y2);
      g.strokeStyle = pal.goldDeep;
      g.lineWidth = 1.65;
      g.stroke();
      g.strokeStyle = pal.goldLight;
      g.lineWidth = 0.95;
      g.stroke();
    }
    g.restore();

    for (const [ox, oy, fill, strk, or] of [
      [-5.4, -8.5, pal.berry, pal.berryDeep, 1.75],
      [4.8,  -8.2, pal.gold,  pal.goldDeep,  1.65],
      [-0.2, -15.4, pal.berry, pal.berryDeep, 1.7],
      [-4.2, -16.8, '#fffdf7', pal.borderStrong, 1.35],
      [3.6,  -16.4, pal.gold,  pal.goldDeep,  1.55],
      [1.2,  -23.4, pal.berry, pal.berryDeep, 1.45],
    ]) {
      g.beginPath();
      g.arc(ox, oy, or, 0, tau);
      g.fillStyle = fill;
      g.fill();
      g.strokeStyle = strk;
      g.lineWidth = 0.65;
      g.stroke();
      g.beginPath();
      g.arc(ox - or * 0.34, oy - or * 0.34, or * 0.30, 0, tau);
      g.fillStyle = '#ffffff';
      g.fill();
    }

    const tw = 0.5 + 0.5 * Math.sin(t * 2.6 + baseX * 0.08);
    g.beginPath();
    g.arc(0, -35.6, 5.4 + 0.9 * tw, 0, tau);
    g.fillStyle = rgba(pal.gold, 0.16 + 0.14 * tw);
    g.fill();
    const st = star5Pts(0, -35.6, 4.1 + 0.3 * tw, 1.9, -pi / 2 + 0.12 * Math.sin(t * 1.6));
    g.beginPath();
    g.moveTo(st[0][0], st[0][1]);
    for (let i = 1; i < st.length; i++) g.lineTo(st[i][0], st[i][1]);
    g.closePath();
    g.fillStyle = pal.gold;
    g.fill();
    g.strokeStyle = pal.goldDeep;
    g.lineWidth = 0.85;
    g.lineJoin = 'round';
    g.stroke();
    g.beginPath();
    g.arc(-0.4, -36.1, 0.85, 0, tau);
    g.fillStyle = '#ffffff';
    g.fill();

    if (gifts >= 1) drawCelGift(g, 11.4, 0.6, 8.6, 7.6, 'berry', 0.02, 1.0, pal);
    if (gifts >= 2) drawCelGift(g, 19.2, 1.2, 6.8, 6.2, 'gold', -0.05, 1.0, pal);
    g.restore();
  }

  function layers(d, p, radius = 105) {
    const { speed, start, end, available, motionTime: t, warning } = d;
    const { style, intensity, christmas } = d.theme.instrument;
    const isXmas = Boolean(christmas);
    const pal = style.christmasPalette || CHRISTMAS_THEMES.winter;
    const xq = XMAS_LEVELS[intensity] || XMAS_LEVELS.moderate;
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

    function pushCrystal(cx, cy, r, rot, width, opacity, clearance = 2.15, strokeOverride = null, coreOverride = null) {
      if (opacity < .018 || r < 2.2) return false;
      const reach = r + width / 2;
      if (Math.hypot(cx, cy) - reach < outer + clearance) return false;
      if (Math.abs(cx) + reach >= half - 1.5 || Math.abs(cy) + reach >= 135.2) return false;
      scene.push({
        kind: 'lines', role: 'crystal',
        lines: crystalLines(cx, cy, r, rot),
        width, stroke: strokeOverride || p.crystal.color, opacity,
      });
      const coreR = Math.max(.65, r * .17);
      if (Math.hypot(cx, cy) - coreR >= outer + clearance) {
        scene.push({ kind: 'circle', role: 'glint', x: cx, y: cy, r: coreR, opacity: opacity * .92, fill: coreOverride || p.glint.color });
      }
      return true;
    }

    function pushSparkle(cx, cy, r, opacity, rot = 0, fillOverride = null, strokeOverride = null) {
      if (opacity < .025 || r < 1.2) return false;
      const pts = keepExterior(sparklePts(cx, cy, r, rot), outer, half, .55, true);
      if (!pts) return false;
      scene.push({
        kind: 'polygon', role: 'sparkle', points: pts,
        fill: fillOverride || p.glint.color, stroke: strokeOverride || p.sparkle.color, width: .58, opacity,
        x: cx, y: cy, r,
      });
      return true;
    }

    // 1. Full-width minimalist anime snowfall (soft cel motes + curated 6-point hero crystals).
    if (!active) {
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

    // 1a. Christmas bespoke Bench-adapted pine tree (strictly exterior bottom-outer wing, mirrored cleanly inward).
    if (isXmas) {
      const mirrorX = speed ? 1 : -1;
      const sc = xq.treeScale * (half < 142 ? 0.88 : 1);
      const wing = Math.max(0, half - outer);
      const wide = half >= 188 && wing >= 68;
      const drawH = wide
        ? clamp(wing * 0.88, 72, 128) * (0.90 + 0.10 * xq.treeScale) * (speed ? 1.0 : 0.94)
        : 42 * sc;
      const drawW = drawH * (292 / 480);
      const cornerY = wide ? 102 : 106;
      const cornerX = wide
        ? mirrorX * -(outer + Math.min(half - outer - drawW * 0.5 - 8, Math.max(drawW * 0.5 + 16, wing * 0.56)))
        : mirrorX * -Math.min(half - 22, 124);
      const centerY = wide ? cornerY - drawH * 0.48 : cornerY - 16;
      const boundR = wide ? Math.min(drawW * 0.42, 28) : 16 * sc;
      if (Math.hypot(cornerX, centerY) - boundR >= outer + 2.0) {
        scene.push({
          kind: 'custom', role: 'christmas-tree',
          x: cornerX, y: centerY, r: boundR, opacity: 1,
          draw: g => drawCornerWinterTree(g, cornerX, cornerY, sc, xq.gifts, t, pal, mirrorX, drawH),
        });
      }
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
      const isGoldCrystal = isXmas && (i % 3 === 1);
      pushCrystal(x, y, r, rot, .92 + .22 * depth, alpha, 2.25,
        isGoldCrystal ? pal.gold : null, isGoldCrystal ? pal.goldLight : null);
    }

    // 1b. Christmas drifting champagne-gold 4-point starlight motes across card wings.
    if (isXmas) {
      const motePool = Math.ceil(xq.goldMotes * (half / 136));
      for (let i = 0; i < motePool; i++) {
        const depth = .4 + .6 * noise(seed + 511, i);
        const v = q.speed * (.38 + .35 * depth);
        const phase = t * v / 260 + noise(seed + 523, i);
        const pass = Math.floor(phase);
        const dist = (phase - pass) * 260;
        const y = dist - 130;
        const u = 2 * noise(seed + 541, i, pass) - 1;
        const sway = Math.sin(t * 1.1 + i * 1.7) * q.sway * 0.6;
        const x = u * (half + 8) + sway;
        const sr = 2.0 + 1.45 * depth;
        if (Math.hypot(x, y) - sr < outer + 5.5) continue;
        const twinkle = 0.38 + 0.62 * Math.pow(Math.sin(t * (1.8 + depth) + i * 2.3), 2);
        const edgeFade = smooth((half - sr - 3 - Math.abs(x)) / 14) * smooth((y + 128) / 18) * smooth((126 - y) / 22);
        const alpha = 0.72 * twinkle * edgeFade;
        pushSparkle(x, y, sr, alpha, 0.14 * Math.sin(t + i), pal.goldLight, pal.gold);
      }
    }

    if (end - start < .055) return scene;

    // 2. Cel-shaded anime snowdrift hugging the upper filled arc exterior.
    const capStart = Math.max(start + .015, pi - .18);
    const capEnd = Math.min(end - .015, tau - .04);
    const capSpan = capEnd - capStart;
    const capMaxH = Math.min(isXmas ? 9.2 : 10.5, q.drift * (isXmas ? .096 : .1));
    const rBase = outer + .82;
    const mounds = Math.max(2, Math.round(capSpan * 1.55));
    const phaseShift = speed ? .45 : 1.15;
    const driftH = u => {
      const taper = Math.pow(Math.sin(pi * u), .62);
      const pillow = .70 + .30 * Math.sin(u * pi * mounds + phaseShift);
      const breathe = 1 + .035 * Math.sin(t * .85 + u * 3.8 + phaseShift);
      return Math.max(.55, capMaxH * taper * pillow * breathe);
    };

    if (capSpan >= .14) {
      const steps = Math.max(20, Math.ceil(capSpan * 30));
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

      // 2b. Christmas minimal dew-light beads (no cord) + symmetric shoulder holly sprigs.
      if (isXmas && capSpan >= 0.30) {
        const dewSlots = xq.lights === 1 ? [0.50] : xq.lights === 2 ? [0.34, 0.68] : [0.24, 0.52, 0.78];
        const dewCols = [pal.gold, pal.berry, pal.gold];
        for (let b = 0; b < dewSlots.length; b++) {
          const u = dewSlots[b];
          const a = lerp(capStart, capEnd, u);
          if (end - a < 0.16) continue;
          const [bx, by] = polar(rBase + driftH(u) * 0.45 + 1.0, a);
          if (Math.hypot(bx, by) - 3.6 < outer + 0.2 || Math.abs(bx) > half - 5 || Math.abs(by) > 128) continue;
          const col = dewCols[(b + (speed ? 0 : 1)) % dewCols.length];
          const glow = 0.45 + 0.55 * Math.pow(Math.sin(t * 2.0 + b * 1.6), 2);
          scene.push({
            kind: 'custom', role: 'christmas-dew', x: bx, y: by, r: 3.6, opacity: 1,
            draw: g => {
              g.beginPath(); g.arc(bx, by, 2.8 + 0.9 * glow, 0, tau);
              g.fillStyle = rgba(col, 0.14 + 0.14 * glow); g.fill();
              g.beginPath(); g.arc(bx, by, 1.45, 0, tau);
              g.fillStyle = col; g.fill();
              g.beginPath(); g.arc(bx - 0.4, by - 0.4, 0.45, 0, tau);
              g.fillStyle = '#ffffff'; g.fill();
            },
          });
        }

        const candidateAngles = xq.holly >= 2 ? [222 * deg, 326 * deg] : [222 * deg];
        for (const ha of candidateAngles) {
          if (ha < capStart + 0.12 || ha > capEnd - 0.18) continue;
          const hu = (ha - capStart) / capSpan;
          const [hx, hy] = polar(rBase + driftH(hu) + 2.1, ha);
          const sc = intensity === 'heavy' ? 0.74 : 0.66;
          if (Math.hypot(hx, hy) - 5.2 >= outer && Math.abs(hx) < half - 11 && hy > -122 && hy < 122) {
            scene.push({
              kind: 'custom', role: 'christmas-holly', x: hx, y: hy, r: 5.2, opacity: 1,
              draw: g => drawAnimeHolly(g, hx, hy, sc, ha + pi / 2, pal),
            });
          }
        }
      }
    } else {
      scene.push({
        kind: 'arc', role: 'shade', r: outer + 1.45,
        from: start, to: end, width: 2.1, stroke: p.shade.color, opacity: .82,
      });
    }

    // 2c. Christmas outer-arc rotating snowflakes & mini wrapped gifts (bloom smoothly behind the passing tip).
    if (isXmas) {
      const flakeSlotsAll = speed
        ? [
            { a: 176 * deg, rOff: 10.6, size: 5.4, style: 'gold',  dir: 1  },
            { a: 236 * deg, rOff: 12.2, size: 5.5, style: 'ice',   dir: -1 },
            { a: 274 * deg, rOff: 11.0, size: 5.1, style: 'gold',  dir: 1  },
            { a: 296 * deg, rOff: 11.8, size: 5.3, style: 'berry', dir: -1 },
            { a: 210 * deg, rOff: 12.6, size: 4.9, style: 'ice',   dir: 1  },
            { a: 338 * deg, rOff: 11.0, size: 5.2, style: 'gold',  dir: -1 },
          ]
        : [
            { a: 168 * deg, rOff: 10.8, size: 5.3, style: 'ice',   dir: -1 },
            { a: 232 * deg, rOff: 12.2, size: 5.5, style: 'gold',  dir: 1  },
            { a: 270 * deg, rOff: 11.0, size: 5.0, style: 'ice',   dir: -1 },
            { a: 294 * deg, rOff: 11.8, size: 5.3, style: 'berry', dir: 1  },
            { a: 206 * deg, rOff: 12.6, size: 4.9, style: 'gold',  dir: -1 },
            { a: 340 * deg, rOff: 11.0, size: 5.2, style: 'berry', dir: 1  },
          ];
      const activeFlakes = flakeSlotsAll.slice(0, xq.arcFlakes);
      for (let i = 0; i < activeFlakes.length; i++) {
        const slot = activeFlakes[i];
        if (slot.a < start + 0.06 || end - slot.a < 0.14) continue;
        const rev = smooth((end - slot.a - 0.14) / 0.18);
        if (rev <= 0.02) continue;
        const bob = 1.0 * Math.sin(t * 1.8 + i * 1.9);
        const [fx, fy] = polar(outer + slot.rOff + bob, slot.a);
        const rad = slot.size * (0.62 + 0.38 * rev);
        if (Math.hypot(fx, fy) - rad < outer + 1.8) continue;
        if (Math.abs(fx) + rad >= half - 2.5 || Math.abs(fy) + rad >= 131) continue;
        const rot = t * (0.48 * slot.dir) + i * 0.9;
        scene.push({
          kind: 'custom', role: 'christmas-flake', x: fx, y: fy, r: rad, opacity: 0.92 * rev,
          draw: g => drawChristmasFlake(g, fx, fy, rad, rot, slot.style, pal),
        });
      }

      const giftSlotsAll = speed
        ? [
            { a: 192 * deg, rOff: 8.6, w: 9.2, h: 8.0, variant: 'berry' },
            { a: 254 * deg, rOff: 9.4, w: 8.6, h: 7.5, variant: 'gold'  },
            { a: 314 * deg, rOff: 9.2, w: 8.4, h: 7.4, variant: 'ivory' },
          ]
        : [
            { a: 186 * deg, rOff: 8.8, w: 9.2, h: 8.0, variant: 'berry' },
            { a: 250 * deg, rOff: 9.4, w: 8.6, h: 7.5, variant: 'gold'  },
            { a: 312 * deg, rOff: 9.2, w: 8.4, h: 7.4, variant: 'ivory' },
          ];
      const activeGifts = giftSlotsAll.slice(0, xq.arcGifts);
      for (let i = 0; i < activeGifts.length; i++) {
        const slot = activeGifts[i];
        if (slot.a < start + 0.08 || end - slot.a < 0.15) continue;
        const rev = smooth((end - slot.a - 0.15) / 0.18);
        if (rev <= 0.02) continue;
        const bob = 0.7 * Math.sin(t * 2.1 + i * 2.2);
        const [gx, gy] = polar(outer + slot.rOff + bob, slot.a);
        const pop = 0.45 + 0.55 * rev;
        const boundR = 4.6 * pop;
        if (Math.hypot(gx, gy) - boundR < outer + 0.5) continue;
        if (Math.abs(gx) + 7.5 >= half - 2 || gy - slot.h - 3 < -131 || gy + 4 > 131) continue;
        const naturalTilt = (slot.a < 270 * deg ? -0.14 : 0.14) + 0.07 * Math.sin(t * 1.9 + i * 1.5);
        scene.push({
          kind: 'custom', role: 'christmas-gift', x: gx, y: gy, r: boundR, opacity: Math.min(1, rev * 1.15),
          draw: g => drawCelGift(g, gx, gy + slot.h * 0.48, slot.w, slot.h, slot.variant, naturalTilt, pop, pal),
        });
      }
    }

    // 3. Progress tip hero charm: spinning Star / swinging Bauble (Christmas) or 6-point frost crystal (standard).
    const tipLift = isXmas ? 11.0 : 7.8;
    const tipR = outer + tipLift + (isXmas ? .75 * Math.sin(t * 1.55 + (speed ? 0 : 1.1)) : .72 * Math.sin(t * 1.45 + (speed ? 0 : 1.1)));
    const [tx, ty] = polar(tipR, end);
    if (isXmas) {
      if (Math.abs(tx) < half - 10 && Math.abs(ty) < 126 && Math.hypot(tx, ty) - 6.8 >= outer) {
        if (speed) {
          const starR = 6.4 + 0.4 * smooth((end - start) / .8);
          scene.push({
            kind: 'custom', role: 'christmas-star', x: tx, y: ty, r: starR, opacity: 1,
            draw: g => drawTipStar(g, tx, ty, starR, t, pal),
          });
        } else {
          scene.push({
            kind: 'custom', role: 'christmas-bauble', x: tx, y: ty, r: 5.6, opacity: 1,
            draw: g => drawTipBauble(g, tx, ty, 5.2, t, Boolean(warning), pal),
          });
        }
      }
    } else {
      const tipSize = 4.6 + .6 * smooth((end - start) / .8);
      pushCrystal(tx, ty, tipSize, t * .28 + (speed ? 0 : pi / 6), 1.05, .86, .6);
    }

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
      const goldSp = isXmas && i % 2 === 0;
      pushSparkle(sx, sy, sr, .88 * pulse, .12 * Math.sin(t * .8 + i),
        goldSp ? pal.goldLight : null, goldSp ? pal.gold : null);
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

  window.BenchSnow = { layers, tint, christmasTheme, CHRISTMAS_THEMES };
})();
