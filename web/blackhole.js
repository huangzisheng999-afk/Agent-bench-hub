/* Agent Bench · Gargantua Black Hole WebGL + Multi-Stream Matter Particle Engine
 *
 * Production module implementing:
 * - Zero idle surrounding particles + unmistakable Keplerian flowing accretion disk
 * - 4-stream staggered physical matter particle ingestion on probe grading
 * - Polished hyperbolic interdimensional spacetime vortex extraction on destroy
 * - Reverse vortex re-emergence on new pack creation
 * - Automatic theme luminance sync, prefers-reduced-motion & WebGL fallback,
 *   and zero-CPU idle suspension when hidden or vanished.
 */
(() => {
  'use strict';

  const TEXTURE_URL = '/static/blackhole-gargantua.png';
  const ACCRETION_SPEED = 1.24;
  const STREAM_COUNT = 4;
  const CANVAS_PX = 144; // HiDPI backing resolution for 64px overflow stage around 44px emblem

  const VERT_SRC = `
    attribute vec2 aPos;
    varying vec2 vUv;
    void main() {
      vUv = vec2(aPos.x * 0.5 + 0.5, 0.5 - aPos.y * 0.5);
      gl_Position = vec4(aPos, 0.0, 1.0);
    }
  `;

  const FRAG_SRC = `
    precision highp float;
    varying vec2 vUv;

    uniform sampler2D uTex;
    uniform float uTime;
    uniform float uSpeed;
    uniform float uHover;
    uniform float uImpact;
    uniform float uImpactAng;
    uniform float uCollapse;
    uniform float uIsLight;

    const float PI = 3.14159265;
    const vec2 CORE = vec2(0.4961, 0.4883);
    const vec2 AX = vec2(0.9583, -0.2859);
    const vec2 NM = vec2(0.2859,  0.9583);

    float sq(float x) { return x * x; }
    float gauss(float x, float s) {
      float d = x / max(s, 0.0005);
      return exp(-d * d);
    }
    float safePow(float x, float p) {
      return pow(max(x, 0.0001), p);
    }
    float angDiff(float a, float b) {
      float d = a - b;
      return atan(sin(d), cos(d));
    }

    float hash21(vec2 p) {
      p = fract(p * vec2(123.34, 456.21));
      p += dot(p, p + 45.32);
      return fract(p.x * p.y);
    }
    float vnoise(vec2 p) {
      vec2 i = floor(p);
      vec2 f = fract(p);
      vec2 u = f * f * (3.0 - 2.0 * f);
      return mix(
        mix(hash21(i + vec2(0.0, 0.0)), hash21(i + vec2(1.0, 0.0)), u.x),
        mix(hash21(i + vec2(0.0, 1.0)), hash21(i + vec2(1.0, 1.0)), u.x),
        u.y
      );
    }
    float fbm(vec2 p) {
      float v = 0.0;
      float a = 0.55;
      for (int i = 0; i < 3; i++) {
        v += a * vnoise(p);
        p = p * 2.06 + vec2(17.1, 31.7);
        a *= 0.48;
      }
      return v;
    }

    vec4 sampleSafe(vec2 uv) {
      if (uv.x < 0.002 || uv.x > 0.998 || uv.y < 0.002 || uv.y > 0.998) return vec4(0.0);
      return texture2D(uTex, uv);
    }

    mat2 rot2(float a) {
      float c = cos(a), s = sin(a);
      return mat2(c, -s, s, c);
    }

    vec2 warpVortexExtraction(vec2 p, float c) {
      if (c <= 0.0005) return p;
      float r = length(p);
      float ang = atan(p.y, p.x);

      float p1 = smoothstep(0.0, 0.26, c);
      float p2 = smoothstep(0.18, 0.80, c);
      float p3 = smoothstep(0.64, 0.86, c);

      float wave3 = sin(3.0 * ang - 15.0 * c + r * 9.0);
      float wave2 = sin(2.0 * ang + 9.0 * c - r * 14.0);
      float spatialFold = 1.0 + (0.28 * wave3 + 0.11 * wave2) * p1 * (1.0 - 0.35 * p3);

      float torque = (1.9 * p1 + 6.8 * safePow(p2, 1.55)) / (r + 0.11);
      float recoil = 1.0 - 0.10 * sin(clamp(c / 0.24, 0.0, 1.0) * PI);
      float suction = recoil * (1.0 + 18.0 * safePow(p2, 2.35) + 52.0 * safePow(p3, 2.8));

      vec2 q = rot2(torque) * p;
      return q * (suction * spatialFold);
    }

    vec4 renderGargantuaDisk(vec2 p, float t, float speedMul, float impactAmt, float impactAng) {
      float r = length(p);
      float ang = atan(p.y, p.x);

      float swell = 1.0 - 0.065 * impactAmt * exp(-r * 3.2);
      vec2 ps = p * swell;
      float rs = length(ps);
      float us = dot(ps, AX);
      float vs = dot(ps, NM);

      float vBridge = vs - (0.062 - 0.042 * clamp((us * us) / 0.18, 0.0, 1.0));
      float frontBand = exp(-(vBridge * vBridge) / (2.0 * 0.049 * 0.049)) * smoothstep(0.46, 0.17, abs(us));
      float coreShadow = smoothstep(0.111, 0.091, rs) * (1.0 - smoothstep(0.22, 0.66, frontBand));
      float lensArch = smoothstep(0.104, 0.134, rs) * smoothstep(0.282, 0.185, rs) * (1.0 - 0.74 * frontBand);
      float photonRing = gauss(rs - 0.116, 0.0145);

      vec2 tangOrb = vec2(-ps.y, ps.x) / max(rs, 0.055);
      vec2 flowDirFront = AX * (1.0 - 0.38 * abs(us) / 0.42) + NM * (-us * 0.34);
      vec2 flowDirLens  = tangOrb * (vs < 0.0 ? -1.0 : 1.0);
      vec2 flowVec = flowDirFront * frontBand * 0.125 + flowDirLens * lensArch * 0.095;

      float fRate = t * 0.88 * speedMul;
      float ph0 = fract(fRate);
      float ph1 = fract(fRate + 0.5);
      float fBlend = abs(2.0 * ph0 - 1.0);

      vec4 s0 = sampleSafe(ps + CORE - flowVec * (ph0 - 0.5));
      vec4 s1 = sampleSafe(ps + CORE - flowVec * (ph1 - 0.5));
      vec4 base = mix(s0, s1, fBlend);

      vec4 rawCenter = sampleSafe(ps + CORE);
      base = mix(base, rawCenter, coreShadow * 0.90);

      if (base.a < 0.004) return vec4(0.0);
      vec3 col = base.rgb;
      float diskAlpha = base.a * (1.0 - coreShadow);

      float laneFast = fbm(vec2(us * 10.2 - t * 3.1 * speedMul, vBridge * 25.0 + us * 3.2));
      float laneMid  = fbm(vec2(us * 6.0  - t * 2.0 * speedMul, vBridge * 14.0 - us * 2.2));
      float frontWave = (laneFast * 0.62 + laneMid * 0.38) * 2.0 - 1.0;

      float streak1 = sin(us * 17.0 - t * 5.4 * speedMul + vBridge * 27.0);
      float streak2 = sin(us * 26.0 - t * 7.4 * speedMul - vBridge * 19.0);
      float frontFlow = clamp(frontWave * 0.60 + streak1 * 0.44 + streak2 * 0.26, -1.0, 1.0);

      float archDir = vs < 0.0 ? 1.0 : -1.0;
      float archWave1 = sin(ang * 3.0 + archDir * (t * 3.35 * speedMul) + rs * 23.0);
      float archWave2 = sin(ang * 5.0 + archDir * (t * 4.8 * speedMul) - rs * 16.0);
      float archNoise = fbm(vec2(ang * 2.3 + t * 1.35 * speedMul, rs * 16.0)) * 2.0 - 1.0;
      float lensFlow = clamp(archWave1 * 0.48 + archWave2 * 0.28 + archNoise * 0.42, -1.0, 1.0);

      float contrastGain = mix(0.52, 0.60, uIsLight);
      float modFront = 1.0 + frontFlow * contrastGain * frontBand;
      float modLens  = 1.0 + lensFlow  * (contrastGain * 0.90) * lensArch;
      col *= mix(1.0, modFront * modLens, clamp(diskAlpha, 0.0, 1.0));

      float doppler = smoothstep(0.18, -0.32, us);
      vec3 hotCol = mix(vec3(1.0, 0.64, 0.26), vec3(0.84, 0.96, 1.0), doppler * 0.66);
      float posFront = max(0.0, frontFlow);
      float posLens  = max(0.0, lensFlow);
      col += hotCol * (sq(posFront) * frontBand * 0.56 + sq(posLens) * lensArch * 0.42) * diskAlpha;

      float c1 = 0.5 + 0.5 * cos(ang - t * 4.2 * speedMul);
      float c2 = 0.5 + 0.5 * cos(ang * 2.0 + t * 2.7 * speedMul + 1.2);
      float photonShimmer = (0.30 + 0.72 * sq(sq(c1)) * c1 + 0.38 * sq(sq(c2))) * photonRing;
      col += vec3(1.0, 0.90, 0.70) * (photonShimmer * 0.50);

      if (impactAmt > 0.005) {
        float d1 = angDiff(ang, impactAng);
        float d2 = angDiff(ang, impactAng + 2.15);
        float d3 = angDiff(ang, impactAng - 2.15);
        float spots = gauss(d1, 0.42) + 0.68 * gauss(d2, 0.36) + 0.55 * gauss(d3, 0.34);
        float wakeRad = gauss(rs - 0.136, 0.036);
        float shockGlow = spots * wakeRad * impactAmt * (1.0 - coreShadow);
        col += vec3(1.0, 0.80, 0.46) * shockGlow * 0.95;
        col += vec3(1.0, 0.92, 0.74) * photonRing * impactAmt * 0.98;
      }

      col *= (1.0 - coreShadow * 0.97);
      float alpha = clamp(base.a + photonRing * impactAmt * 0.42, 0.0, 1.0);
      return vec4(clamp(col, 0.0, 1.5), alpha);
    }

    void main() {
      vec2 pRaw = (vUv - 0.5) / 0.70 + (0.5 - CORE);
      float rRaw = length(pRaw);
      float angRaw = atan(pRaw.y, pRaw.x);

      float c = clamp(uCollapse, 0.0, 1.0);
      float impactAmt = clamp(uImpact, 0.0, 1.0);
      float speedMul = uSpeed * (1.0 + uHover * 1.12 + impactAmt * 1.40);

      vec4 bh = vec4(0.0);
      if (c < 0.87) {
        vec2 pWarp = warpVortexExtraction(pRaw, c);

        float splitAmt = smoothstep(0.03, 0.26, c) * smoothstep(0.85, 0.48, c);
        if (splitAmt > 0.01) {
          vec2 dirOut = normalize(pRaw + vec2(0.0001));
          vec2 dirTan = vec2(-dirOut.y, dirOut.x);
          vec2 off = (dirTan * 0.72 + dirOut * 0.68) * (0.028 * splitAmt);

          vec4 bhR = renderGargantuaDisk(pWarp + off, uTime, speedMul, impactAmt, uImpactAng);
          vec4 bhG = renderGargantuaDisk(pWarp,       uTime, speedMul, impactAmt, uImpactAng);
          vec4 bhB = renderGargantuaDisk(pWarp - off, uTime, speedMul, impactAmt, uImpactAng);

          vec3 disp = vec3(bhR.r, bhG.g, bhB.b);
          float a = max(bhG.a, max(bhR.a, bhB.a) * 0.84);
          float phaseShift = smoothstep(0.28, 0.78, c);
          vec3 dimColor = mix(vec3(0.68, 0.46, 1.0), vec3(0.38, 0.90, 1.0), 0.5 + 0.5 * sin(angRaw * 3.0 - c * 12.0));
          vec3 shifted = mix(disp, dimColor * (length(disp) * 1.05 + 0.12), phaseShift * 0.62);
          bh = vec4(shifted, a);
        } else {
          bh = renderGargantuaDisk(pWarp, uTime, speedMul, impactAmt, uImpactAng);
        }

        float snapOut = 1.0 - smoothstep(0.75, 0.86, c);
        bh.a *= snapOut;
      }

      vec3 outRgb = bh.rgb;
      float outA = bh.a;

      if (c > 0.12) {
        float throatLife = smoothstep(0.14, 0.42, c) * (1.0 - smoothstep(0.78, 0.86, c));
        float throatR = mix(0.26, 0.004, safePow(smoothstep(0.20, 0.84, c), 1.35));

        float spiralArms = 0.5 + 0.5 * sin(3.0 * angRaw + 5.2 * log(max(rRaw, 0.03)) - c * 18.0);
        float armFilaments = sq(sq(spiralArms)) * gauss(rRaw - throatR * 1.18, 0.055) * throatLife;

        float throatRim = gauss(rRaw - throatR, 0.016) * throatLife;
        float voidRim   = gauss(rRaw - throatR * 1.12, 0.028) * throatLife * mix(0.45, 0.72, uIsLight);

        float snapCore  = gauss(c - 0.825, 0.038) * gauss(rRaw, 0.068);
        float snapCross = gauss(c - 0.825, 0.034) * gauss(dot(pRaw, AX), 0.15) * gauss(dot(pRaw, NM), 0.011);

        vec3 voidCol = vec3(0.06, 0.03, 0.14);
        float vA = clamp(voidRim * 0.75, 0.0, 0.78);
        outRgb = mix(outRgb, voidCol, vA * (1.0 - throatRim));
        outA = clamp(max(outA, vA), 0.0, 1.0);

        vec3 portalCol = vec3(0.54, 0.30, 1.00) * (armFilaments * 1.25 + throatRim * 0.85)
                       + vec3(0.24, 0.86, 1.00) * (throatRim * 0.95 + armFilaments * 0.45)
                       + vec3(1.00, 0.98, 1.00) * (snapCore * 1.95 + snapCross * 1.45 + throatRim * 0.55);
        float portalA = clamp(armFilaments * 0.85 + throatRim + snapCore + snapCross, 0.0, 1.0);
        outRgb = outRgb * (1.0 - portalA * 0.25) + portalCol;
        outA = clamp(max(outA, portalA), 0.0, 1.0);

        float ripT = smoothstep(0.78, 1.0, c);
        if (ripT > 0.001 && ripT < 0.999) {
          float ripR1 = mix(0.02, 0.46, safePow(ripT, 0.62));
          float ripR2 = mix(0.01, 0.30, safePow(ripT, 0.78));
          float rA1 = gauss(rRaw - ripR1, 0.018) * (1.0 - ripT) * 0.62;
          float rA2 = gauss(rRaw - ripR2, 0.012) * sq(1.0 - ripT) * 0.45;
          vec3 ripCol1 = mix(vec3(0.48, 0.76, 1.0), vec3(0.32, 0.28, 0.66), uIsLight);
          vec3 ripCol2 = mix(vec3(0.76, 0.54, 1.0), vec3(0.46, 0.32, 0.78), uIsLight);
          outRgb = outRgb + ripCol1 * rA1 + ripCol2 * rA2;
          outA = clamp(max(outA, max(rA1, rA2)), 0.0, 1.0);
        }
      }

      outRgb = clamp(outRgb, 0.0, 1.0);
      gl_FragColor = vec4(outRgb * outA, outA);
    }
  `;

  function detectLightTheme() {
    try {
      const probe = document.getElementById('fp-spec-pack-info') || document.body || document.documentElement;
      const bg = getComputedStyle(probe).backgroundColor || getComputedStyle(document.documentElement).getPropertyValue('--bg') || '';
      const m = bg.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/i);
      if (m) {
        const lum = (0.299 * Number(m[1]) + 0.587 * Number(m[2]) + 0.114 * Number(m[3])) / 255;
        return lum > 0.45;
      }
      const hex = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
      if (/^#[0-9a-f]{6}$/i.test(hex)) {
        const r = parseInt(hex.slice(1, 3), 16);
        const g = parseInt(hex.slice(3, 5), 16);
        const b = parseInt(hex.slice(5, 7), 16);
        return (0.299 * r + 0.587 * g + 0.114 * b) / 255 > 0.45;
      }
    } catch (_) {}
    return true;
  }

  function isReducedMotion() {
    try {
      return Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    } catch (_) {
      return false;
    }
  }

  function matterColor(rNorm, flavor, isLight) {
    const heat = Math.max(0, Math.min(1, 1.0 - Math.pow(rNorm, 0.68)));
    let oR, oG, oB;
    if (flavor === 0) {
      oR = isLight ? 72 : 175; oG = isLight ? 28 : 68; oB = isLight ? 26 : 44;
    } else if (flavor === 1) {
      oR = isLight ? 112 : 210; oG = isLight ? 48 : 96; oB = isLight ? 24 : 38;
    } else {
      oR = isLight ? 52 : 138; oG = isLight ? 58 : 168; oB = isLight ? 78 : 206;
    }
    const mR = 248, mG = 118, mB = 34;
    const hR = 255, hG = 246, hB = 218;
    let r, g, b;
    if (heat < 0.52) {
      const u = heat / 0.52;
      r = oR + (mR - oR) * u;
      g = oG + (mG - oG) * u;
      b = oB + (mB - oB) * u;
    } else {
      const u = (heat - 0.52) / 0.48;
      r = mR + (hR - mR) * u;
      g = mG + (hG - mG) * u;
      b = mB + (hB - mB) * u;
    }
    return { r: Math.round(r), g: Math.round(g), b: Math.round(b), heat };
  }

  class GargantuaController {
    constructor() {
      this.el = document.createElement('span');
      this.el.className = 'fp-bh-emblem';
      this.el.setAttribute('aria-hidden', 'true');
      this.el.dataset.destroyed = 'false';
      this.el.dataset.mode = 'fallback';

      this.stage = document.createElement('span');
      this.stage.className = 'fp-bh-stage';

      this.fallbackImg = document.createElement('img');
      this.fallbackImg.className = 'fp-bh-fallback';
      this.fallbackImg.src = TEXTURE_URL;
      this.fallbackImg.alt = '';
      this.fallbackImg.decoding = 'async';

      this.glCanvas = document.createElement('canvas');
      this.glCanvas.className = 'fp-bh-gl';
      this.glCanvas.width = CANVAS_PX;
      this.glCanvas.height = CANVAS_PX;

      this.ptCanvas = document.createElement('canvas');
      this.ptCanvas.className = 'fp-bh-pt';
      this.ptCanvas.width = CANVAS_PX;
      this.ptCanvas.height = CANVAS_PX;
      this.ptCtx = this.ptCanvas.getContext('2d');

      this.stage.appendChild(this.fallbackImg);
      this.stage.appendChild(this.glCanvas);
      this.stage.appendChild(this.ptCanvas);
      this.el.appendChild(this.stage);

      this.gl = null;
      this.uniforms = null;
      this.ready = false;
      this.isLight = detectLightTheme();

      this.state = {
        time: 0,
        hovered: false,
        hoverSmooth: 0,
        impactEnergy: 0,
        impactAng: -0.45,
        collapse: 0,
        collapseDir: 0,
        vanished: false,
        emitters: [],
        particles: [],
        burstSeq: 0,
        pendingCollapseTimer: null,
      };

      this.lastPack = {
        sessionCode: '',
        gradedTotal: 0,
        destroyed: false,
      };

      this.rafId = 0;
      this.lastTs = 0;
      this.visible = true;

      this.el.addEventListener('mouseenter', () => { this.state.hovered = true; });
      this.el.addEventListener('mouseleave', () => { this.state.hovered = false; });
      this.el.addEventListener('click', () => {
        if (!this.state.vanished && this.state.collapseDir === 0) {
          this.swallow();
        }
      });

      document.addEventListener('visibilitychange', () => {
        if (document.hidden) this._stopLoop();
        else this._ensureLoop();
      });

      if (typeof IntersectionObserver === 'function') {
        this._observer = new IntersectionObserver((entries) => {
          const ent = entries[0];
          this.visible = Boolean(ent && ent.isIntersecting);
          if (this.visible) this._ensureLoop();
          else this._stopLoop();
        }, { threshold: 0.01 });
      }

      this._initWebGL();
    }

    _initWebGL() {
      const gl = this.glCanvas.getContext('webgl', {
        alpha: true,
        premultipliedAlpha: true,
        antialias: true,
        powerPreference: 'low-power',
      });
      if (!gl) return;

      const compile = (type, src) => {
        const sh = gl.createShader(type);
        gl.shaderSource(sh, src);
        gl.compileShader(sh);
        if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) return null;
        return sh;
      };
      const vs = compile(gl.VERTEX_SHADER, VERT_SRC);
      const fs = compile(gl.FRAGMENT_SHADER, FRAG_SRC);
      if (!vs || !fs) return;

      const prog = gl.createProgram();
      gl.attachShader(prog, vs);
      gl.attachShader(prog, fs);
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return;
      gl.useProgram(prog);

      const buf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]), gl.STATIC_DRAW);
      const loc = gl.getAttribLocation(prog, 'aPos');
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

      const tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
      gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);

      this.gl = gl;
      this.tex = tex;
      this.uniforms = {
        uTime: gl.getUniformLocation(prog, 'uTime'),
        uSpeed: gl.getUniformLocation(prog, 'uSpeed'),
        uHover: gl.getUniformLocation(prog, 'uHover'),
        uImpact: gl.getUniformLocation(prog, 'uImpact'),
        uImpactAng: gl.getUniformLocation(prog, 'uImpactAng'),
        uCollapse: gl.getUniformLocation(prog, 'uCollapse'),
        uIsLight: gl.getUniformLocation(prog, 'uIsLight'),
      };

      const upload = () => {
        if (!this.gl || !this.fallbackImg.naturalWidth) return;
        this.gl.bindTexture(this.gl.TEXTURE_2D, this.tex);
        this.gl.texImage2D(this.gl.TEXTURE_2D, 0, this.gl.RGBA, this.gl.RGBA, this.gl.UNSIGNED_BYTE, this.fallbackImg);
        this.ready = true;
        this.el.dataset.mode = isReducedMotion() ? 'fallback' : 'webgl';
        this._drawOnce();
        this._ensureLoop();
      };

      if (this.fallbackImg.complete && this.fallbackImg.naturalWidth) upload();
      else this.fallbackImg.addEventListener('load', upload, { once: true });

      this.glCanvas.addEventListener('webglcontextlost', (ev) => {
        ev.preventDefault();
        this.ready = false;
        this.el.dataset.mode = 'fallback';
        this._stopLoop();
      });
    }

    refreshTheme() {
      this.isLight = detectLightTheme();
      if (this.ready) this._drawOnce();
    }

    mount(slotEl, pack) {
      if (!slotEl) return;
      this.refreshTheme();

      const code = String(pack?.sessionCode || '');
      const destroyed = Boolean(pack?.destroyed);
      const reason = String(pack?.destroyedReason || '');
      const gradesObj = pack?.grades || {};
      const gradedTotal = Object.keys(gradesObj).length || Number(pack?.gradedCount || 0);

      const prev = this.lastPack;
      const isSameSession = Boolean(prev.sessionCode && code === prev.sessionCode);
      const isNewSession = Boolean(code && code !== prev.sessionCode);

      if (this.el.parentElement !== slotEl) {
        slotEl.textContent = '';
        slotEl.appendChild(this.el);
        if (this._observer) {
          this._observer.disconnect();
          this._observer.observe(this.el);
        }
      }

      this.el.dataset.destroyed = String(destroyed);
      this.el.dataset.mode = (this.ready && !isReducedMotion()) ? 'webgl' : 'fallback';

      if (isNewSession) {
        if (this.state.pendingCollapseTimer) {
          clearTimeout(this.state.pendingCollapseTimer);
          this.state.pendingCollapseTimer = null;
        }
        this.state.emitters.length = 0;
        this.state.particles.length = 0;
        this.state.impactEnergy = 0;

        if (destroyed) {
          this.state.collapse = 1.0;
          this.state.collapseDir = 0;
          this.state.vanished = true;
        } else if (prev.sessionCode) {
          this.respawn();
        } else {
          this.state.collapse = 0.0;
          this.state.collapseDir = 0;
          this.state.vanished = false;
        }
      } else if (isSameSession) {
        const newlyGraded = gradedTotal > prev.gradedTotal;
        const newlyDestroyed = !prev.destroyed && destroyed;

        if (newlyDestroyed) {
          if (newlyGraded && reason === 'graded_complete') {
            this.swallow();
            if (this.state.pendingCollapseTimer) clearTimeout(this.state.pendingCollapseTimer);
            this.state.pendingCollapseTimer = setTimeout(() => {
              this.state.pendingCollapseTimer = null;
              this.collapse();
            }, 920);
          } else {
            this.collapse();
          }
        } else if (newlyGraded && !destroyed) {
          this.swallow();
        }
      }

      this.lastPack = { sessionCode: code, gradedTotal, destroyed };
      this._drawOnce();
      this._ensureLoop();
    }

    unmount() {
      if (this.state.pendingCollapseTimer) {
        clearTimeout(this.state.pendingCollapseTimer);
        this.state.pendingCollapseTimer = null;
      }
      this._stopLoop();
      if (this._observer) this._observer.disconnect();
      if (this.el.parentElement) this.el.parentElement.removeChild(this.el);
      this.lastPack = { sessionCode: '', gradedTotal: 0, destroyed: false };
    }

    swallow() {
      if (isReducedMotion() || !this.ready) return;
      if (this.state.vanished || this.state.collapseDir > 0) return;
      const baseRot = (this.state.burstSeq++ * 0.85) - 0.35;
      for (let i = 0; i < STREAM_COUNT; i++) {
        const sectorAngle = baseRot + (i / STREAM_COUNT) * Math.PI * 2 + (Math.random() - 0.5) * 0.38;
        const delay = i * 0.062 + Math.random() * 0.025;
        const isPrimary = (i === 0);
        this.state.emitters.push({
          age: -delay,
          duration: isPrimary ? 0.50 : (0.38 + Math.random() * 0.14),
          baseAng: sectorAngle,
          tilt: (-16.61 * Math.PI / 180) + (i % 2 === 0 ? 0.16 : -0.22) * (isPrimary ? 0.4 : 1.0),
          ellipY: 0.72 + (i % 3) * 0.12,
          spawnAccum: 0,
          rate: isPrimary ? 88 : (56 + (i % 2) * 14),
          spreadAng: isPrimary ? 0.095 : 0.072,
          speedMul: isPrimary ? 1.0 : (0.88 + i * 0.09),
          sizeMul: isPrimary ? 1.18 : (0.86 + (i % 2) * 0.20),
          flavor: i % 3,
        });
      }
      this._ensureLoop();
    }

    collapse() {
      if (this.state.pendingCollapseTimer) {
        clearTimeout(this.state.pendingCollapseTimer);
        this.state.pendingCollapseTimer = null;
      }
      this.el.dataset.destroyed = 'true';
      if (isReducedMotion() || !this.ready) {
        this.state.collapse = 1.0;
        this.state.collapseDir = 0;
        this.state.vanished = true;
        this.state.emitters.length = 0;
        this.state.particles.length = 0;
        this._drawOnce();
        return;
      }
      this.state.collapse = Math.max(0.001, this.state.collapse);
      this.state.collapseDir = 1;
      this.state.vanished = false;
      this._ensureLoop();
    }

    respawn() {
      if (this.state.pendingCollapseTimer) {
        clearTimeout(this.state.pendingCollapseTimer);
        this.state.pendingCollapseTimer = null;
      }
      this.el.dataset.destroyed = 'false';
      this.state.emitters.length = 0;
      this.state.particles.length = 0;
      this.state.impactEnergy = 0;
      this.state.vanished = false;
      if (isReducedMotion() || !this.ready) {
        this.state.collapse = 0.0;
        this.state.collapseDir = 0;
        this._drawOnce();
        return;
      }
      this.state.collapse = Math.max(this.state.collapse, 0.96);
      this.state.collapseDir = -1;
      this._ensureLoop();
    }

    _project(pt) {
      const nearFlat = Math.max(0, Math.min(1, (pt.r - 0.12) / 0.35));
      const ey = 1.0 - (1.0 - pt.ellipY) * nearFlat;
      const lx = Math.cos(pt.ang) * pt.r;
      const ly = Math.sin(pt.ang) * pt.r * ey;
      const ct = Math.cos(pt.tilt);
      const st = Math.sin(pt.tilt);
      return { x: lx * ct - ly * st, y: lx * st + ly * ct };
    }

    _emitParticle(em) {
      const prog = Math.max(0, Math.min(1, em.age / em.duration));
      const envelope = Math.sin(prog * Math.PI);
      const rStart = 0.56 + Math.random() * 0.11;
      const jitter = (Math.random() - 0.5) * 2.0 * em.spreadAng * (0.45 + 0.75 * envelope);
      const pt = {
        r: rStart,
        ang: em.baseAng + jitter,
        omegaBase: -(1.05 + Math.random() * 0.35) * em.speedMul,
        infallBase: (0.44 + Math.random() * 0.18) * em.speedMul,
        tilt: em.tilt,
        ellipY: em.ellipY,
        size: (1.55 + Math.random() * 2.15) * em.sizeMul * (0.65 + 0.50 * envelope),
        flavor: em.flavor,
        trail: [],
        alpha: 0,
        age: 0,
      };
      pt.trail.push(this._project(pt));
      this.state.particles.push(pt);
    }

    _stepParticles(dt) {
      const st = this.state;
      for (let i = st.emitters.length - 1; i >= 0; i--) {
        const em = st.emitters[i];
        em.age += dt;
        if (st.collapseDir > 0 || st.vanished) {
          st.emitters.splice(i, 1);
          continue;
        }
        if (em.age < 0) continue;
        if (em.age >= em.duration) {
          st.emitters.splice(i, 1);
          continue;
        }
        em.spawnAccum += dt * em.rate;
        while (em.spawnAccum >= 1.0) {
          em.spawnAccum -= 1.0;
          if (st.particles.length < 240) this._emitParticle(em);
        }
      }

      const collapsing = st.collapse > 0.01;
      const hoverBoost = 1.0 + st.hoverSmooth * 0.55;
      let hits = 0;
      let lastHitAng = st.impactAng;

      for (let i = st.particles.length - 1; i >= 0; i--) {
        const pt = st.particles[i];
        pt.age += dt;
        const rSafe = Math.max(0.08, pt.r);
        const kepler = Math.pow(0.32 / rSafe, 1.28);
        const infallBoost = Math.pow(0.36 / rSafe, 0.88);

        if (collapsing) {
          pt.ang += pt.omegaBase * (4.2 + 8.0 * st.collapse) * dt;
          pt.r -= (1.8 + 4.0 * st.collapse) * dt;
        } else {
          pt.ang += pt.omegaBase * kepler * hoverBoost * dt;
          pt.r -= pt.infallBase * infallBoost * hoverBoost * dt;
        }

        pt.alpha = Math.min(1.0, pt.age * 9.0);
        pt.trail.push(this._project(pt));
        const maxTrail = pt.r < 0.28 ? 7 : 4;
        if (pt.trail.length > maxTrail) pt.trail.shift();

        const absorbR = collapsing ? 0.05 : 0.112;
        if (pt.r <= absorbR || (collapsing && st.collapse > 0.84)) {
          if (!collapsing) {
            hits++;
            lastHitAng = pt.ang;
          }
          st.particles.splice(i, 1);
        }
      }

      if (hits > 0) {
        st.impactEnergy = Math.min(1.0, st.impactEnergy + hits * 0.06);
        st.impactAng = lastHitAng;
      } else {
        st.impactEnergy = Math.max(0.0, st.impactEnergy - dt * 1.45);
      }
      if (st.impactEnergy > 0.01) st.impactAng -= dt * 3.8;
    }

    _drawParticles() {
      const ctx = this.ptCtx;
      if (!ctx) return;
      const size = CANVAS_PX;
      ctx.clearRect(0, 0, size, size);
      const pts = this.state.particles;
      if (!pts.length) return;

      const isLight = this.isLight;
      const scalePx = 0.70 * size;
      const half = size * 0.5;
      const sizeScale = size / 240;
      const collapse = this.state.collapse;
      const vortexFade = collapse > 0.05 ? Math.max(0, 1.0 - collapse * 1.18) : 1.0;

      ctx.save();
      ctx.beginPath();
      ctx.rect(0, 0, size, size);
      ctx.arc(half, half, 0.104 * scalePx, 0, Math.PI * 2, true);
      ctx.clip();

      for (let i = 0; i < pts.length; i++) {
        const pt = pts[i];
        const tr = pt.trail;
        if (!tr.length) continue;

        const rNorm = Math.max(0, Math.min(1, (pt.r - 0.112) / 0.48));
        const col = matterColor(rNorm, pt.flavor, isLight);
        const outerFade = Math.max(0, Math.min(1, (0.66 - pt.r) / 0.10));
        const baseA = pt.alpha * outerFade * vortexFade;
        if (baseA <= 0.02) continue;

        let cr = col.r, cg = col.g, cb = col.b;
        if (collapse > 0.15) {
          const pShift = Math.min(1, (collapse - 0.15) * 1.6);
          cr = Math.round(cr + (152 - cr) * pShift);
          cg = Math.round(cg + (142 - cg) * pShift);
          cb = Math.round(cb + (255 - cb) * pShift);
        }

        const head = tr[tr.length - 1];
        const hx = half + head.x * scalePx;
        const hy = half + head.y * scalePx;
        const pxSize = Math.max(1.25, pt.size * sizeScale * 1.28);

        if (tr.length >= 2) {
          const tail = tr[0];
          const tx = half + tail.x * scalePx;
          const ty = half + tail.y * scalePx;
          const grad = ctx.createLinearGradient(tx, ty, hx, hy);
          grad.addColorStop(0, `rgba(${cr},${cg},${cb},0)`);
          grad.addColorStop(0.65, `rgba(${cr},${cg},${cb},${(baseA * 0.54).toFixed(3)})`);
          grad.addColorStop(1, `rgba(${cr},${cg},${cb},${(baseA * 0.94).toFixed(3)})`);

          ctx.strokeStyle = grad;
          ctx.lineWidth = pxSize * (0.95 + col.heat * 0.52);
          ctx.lineCap = 'round';
          ctx.lineJoin = 'round';
          ctx.beginPath();
          ctx.moveTo(tx, ty);
          for (let k = 1; k < tr.length; k++) {
            ctx.lineTo(half + tr[k].x * scalePx, half + tr[k].y * scalePx);
          }
          ctx.stroke();
        }

        ctx.fillStyle = `rgba(${cr},${cg},${cb},${(baseA * 0.96).toFixed(3)})`;
        ctx.beginPath();
        ctx.arc(hx, hy, pxSize * 0.66, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    }

    _drawOnce() {
      if (this.ready && this.gl && this.uniforms) {
        const gl = this.gl;
        const u = this.uniforms;
        const st = this.state;
        gl.viewport(0, 0, CANVAS_PX, CANVAS_PX);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT);
        gl.uniform1f(u.uTime, st.time);
        gl.uniform1f(u.uSpeed, ACCRETION_SPEED);
        gl.uniform1f(u.uHover, st.hoverSmooth);
        gl.uniform1f(u.uImpact, st.impactEnergy);
        gl.uniform1f(u.uImpactAng, st.impactAng);
        gl.uniform1f(u.uCollapse, st.collapse);
        gl.uniform1f(u.uIsLight, this.isLight ? 1.0 : 0.0);
        gl.drawArrays(gl.TRIANGLES, 0, 6);
      }
      this._drawParticles();
    }

    _shouldRun() {
      if (!this.ready || isReducedMotion() || document.hidden) return false;
      if (!this.el.isConnected || !this.visible) return false;
      const st = this.state;
      if (st.vanished && st.collapseDir === 0 && !st.particles.length && !st.emitters.length) {
        return false;
      }
      return true;
    }

    _ensureLoop() {
      if (this.rafId || !this._shouldRun()) return;
      this.lastTs = performance.now();
      const tick = (now) => {
        this.rafId = 0;
        if (!this._shouldRun()) {
          this._drawOnce();
          return;
        }
        const dt = Math.min(0.05, Math.max(0.001, (now - this.lastTs) / 1000));
        this.lastTs = now;
        const st = this.state;

        st.time += dt;
        const hTarget = st.hovered ? 1.0 : 0.0;
        st.hoverSmooth += (hTarget - st.hoverSmooth) * Math.min(1, dt * 6.5);
        this._stepParticles(dt);

        if (st.collapseDir > 0) {
          st.collapse += dt / 0.88;
          if (st.collapse >= 1.0) {
            st.collapse = 1.0;
            st.collapseDir = 0;
            st.vanished = true;
            st.particles.length = 0;
            st.emitters.length = 0;
          }
        } else if (st.collapseDir < 0) {
          st.collapse -= dt / 0.56;
          if (st.collapse <= 0.0) {
            st.collapse = 0.0;
            st.collapseDir = 0;
            st.vanished = false;
          }
        }

        this._drawOnce();
        if (this._shouldRun()) {
          this.rafId = requestAnimationFrame(tick);
        }
      };
      this.rafId = requestAnimationFrame(tick);
    }

    _stopLoop() {
      if (this.rafId) {
        cancelAnimationFrame(this.rafId);
        this.rafId = 0;
      }
    }
  }

  let singleton = null;
  function getInstance() {
    if (!singleton) singleton = new GargantuaController();
    return singleton;
  }

  window.BenchBlackHole = {
    mount(slotEl, pack) { getInstance().mount(slotEl, pack); },
    unmount() { if (singleton) singleton.unmount(); },
    swallow() { getInstance().swallow(); },
    collapse() { getInstance().collapse(); },
    respawn() { getInstance().respawn(); },
    refreshTheme() { if (singleton) singleton.refreshTheme(); },
  };
})();
