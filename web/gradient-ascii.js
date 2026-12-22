/* ClipVault Studio hero glyph field.
   A soft, drifting field of small characters tinted along a colour ramp,
   drawn on a plain 2D canvas. It is decoration behind hero text, so it is
   deliberately cheap: capped pixel ratio, about 30 frames a second, no
   work while off screen or in a hidden tab, and one still frame for
   people who asked for reduced motion or data saving. No WebGL, so it
   also works on machines where a GPU context is unavailable or lost.

   Usage: GradientASCII(hostElement, props) -> returns a stop() function.
   Props (all optional): colors[], characters, cellSize, density,
   glyphOpacity, gradientOpacity, shape ("horizon" | "rise" | "eclipse" |
   "pinch"), mouseInteraction (bool). Unknown props are ignored. */
(function () {
  "use strict";

  var DEFAULTS = {
    colors: ["#F2A0AE", "#FFFFFF", "#F04567", "#E5323F"],
    characters: " .:=+xX#@",
    cellSize: 16,
    density: 0.8,
    glyphOpacity: 0.26,
    gradientOpacity: 0.32,
    shape: "horizon",
    mouseInteraction: false
  };
  var FRAME_MS = 1000 / 30;
  var MAX_RATIO = 1.5;

  function clamp(v, lo, hi) { return v < lo ? lo : v > hi ? hi : v; }

  function parseColor(text) {
    var m = /^#?([0-9a-f]{6})$/i.exec(String(text || "").trim());
    if (!m) return [255, 255, 255];
    var n = parseInt(m[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  function rampColor(stops, t, alpha) {
    if (stops.length === 1) {
      var only = stops[0];
      return "rgba(" + only[0] + "," + only[1] + "," + only[2] + "," + alpha + ")";
    }
    var scaled = clamp(t, 0, 1) * (stops.length - 1);
    var i = Math.min(stops.length - 2, Math.floor(scaled));
    var f = scaled - i;
    var a = stops[i], b = stops[i + 1];
    var r = Math.round(a[0] + (b[0] - a[0]) * f);
    var g = Math.round(a[1] + (b[1] - a[1]) * f);
    var bl = Math.round(a[2] + (b[2] - a[2]) * f);
    return "rgba(" + r + "," + g + "," + bl + "," + alpha + ")";
  }

  var LATTICE = new Uint8Array(512);
  (function seed() {
    var order = [];
    for (var i = 0; i < 256; i++) order[i] = i;
    var s = 1234567;
    for (var j = 255; j > 0; j--) {
      s = (s * 48271) % 2147483647;
      var k = s % (j + 1);
      var tmp = order[j]; order[j] = order[k]; order[k] = tmp;
    }
    for (var n = 0; n < 512; n++) LATTICE[n] = order[n & 255];
  })();

  function smooth(t) { return t * t * (3 - 2 * t); }

  function latticeNoise(x, y) {
    var xi = Math.floor(x), yi = Math.floor(y);
    var u = smooth(x - xi), v = smooth(y - yi);
    function at(a, b) { return LATTICE[(LATTICE[a & 255] + b) & 511] / 255; }
    var top = at(xi, yi) + (at(xi + 1, yi) - at(xi, yi)) * u;
    var bottom = at(xi, yi + 1) + (at(xi + 1, yi + 1) - at(xi, yi + 1)) * u;
    return top + (bottom - top) * v;
  }

  function fieldNoise(x, y) {
    return latticeNoise(x, y) * 0.65 + latticeNoise(x * 2.3 + 9, y * 2.3 + 4) * 0.35;
  }

  function shapeWeight(shape, u, v) {
    if (shape === "rise") return clamp(1.15 - v * 1.2, 0, 1);
    if (shape === "eclipse") {
      var dx = u - 0.72, dy = (v - 0.5) * 1.6;
      return clamp(1.25 - Math.sqrt(dx * dx + dy * dy) * 1.9, 0, 1);
    }
    if (shape === "pinch") return clamp(1.1 - Math.abs(v - 0.5) * 2.1, 0, 1);
    var horizonLine = 0.92 - u * 0.38;
    return clamp(1.2 - Math.abs(v - horizonLine) * 1.9, 0, 1) * (0.35 + u * 0.65);
  }

  function GradientASCII(host, props) {
    if (!host || !host.appendChild) return function () {};
    var opts = {};
    var key;
    for (key in DEFAULTS) opts[key] = DEFAULTS[key];
    if (props) for (key in props) if (props[key] !== undefined) opts[key] = props[key];

    var stops = (Array.isArray(opts.colors) && opts.colors.length ? opts.colors : DEFAULTS.colors)
      .slice(0, 8).map(parseColor);
    var glyphs = String(opts.characters || DEFAULTS.characters);
    if (glyphs.length < 2) glyphs = DEFAULTS.characters;
    var cell = clamp(Number(opts.cellSize) || DEFAULTS.cellSize, 8, 48);
    var density = clamp(Number(opts.density), 0, 1);
    if (!isFinite(density)) density = DEFAULTS.density;
    var glyphAlpha = clamp(Number(opts.glyphOpacity), 0, 1);
    if (!isFinite(glyphAlpha)) glyphAlpha = DEFAULTS.glyphOpacity;
    var washAlpha = clamp(Number(opts.gradientOpacity), 0, 1);
    if (!isFinite(washAlpha)) washAlpha = DEFAULTS.gradientOpacity;

    var canvas = document.createElement("canvas");
    canvas.setAttribute("aria-hidden", "true");
    canvas.style.cssText = "position:absolute;inset:0;width:100%;height:100%;display:block;pointer-events:none";
    if (getComputedStyle(host).position === "static") host.style.position = "relative";
    host.appendChild(canvas);
    var ctx = canvas.getContext("2d");
    if (!ctx) { host.removeChild(canvas); return function () {}; }

    var motionQuery = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
    var saveData = !!(navigator.connection && navigator.connection.saveData);
    var width = 0, height = 0, raf = 0, lastFrame = 0, started = 0;
    var visible = true, stopped = false;
    var pointer = { x: -1, y: -1 };

    function still() { return saveData || !!(motionQuery && motionQuery.matches); }

    function resize() {
      var rect = host.getBoundingClientRect();
      var ratio = Math.min(window.devicePixelRatio || 1, MAX_RATIO);
      width = Math.max(1, Math.round(rect.width));
      height = Math.max(1, Math.round(rect.height));
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    }

    function draw(now) {
      if (!started) started = now;
      var t = still() ? 6 : (now - started) / 1000;
      ctx.clearRect(0, 0, width, height);

      if (washAlpha > 0) {
        var drift = Math.sin(t * 0.11) * width * 0.05;
        var pools = [
          [width * 0.82 + drift, height * 0.72, Math.max(width, height) * 0.55, 0.85],
          [width * 0.58 - drift, height * 0.25, Math.max(width, height) * 0.42, 0.35]
        ];
        for (var p = 0; p < pools.length; p++) {
          var pool = pools[p];
          var grad = ctx.createRadialGradient(pool[0], pool[1], 0, pool[0], pool[1], pool[2]);
          grad.addColorStop(0, rampColor(stops, pool[3], washAlpha * 0.5));
          grad.addColorStop(1, rampColor(stops, pool[3], 0));
          ctx.fillStyle = grad;
          ctx.fillRect(0, 0, width, height);
        }
      }

      var cellW = cell * 0.62;
      var cols = Math.ceil(width / cellW) + 1;
      var rows = Math.ceil(height / cell) + 1;
      ctx.font = Math.round(cell * 0.82) + "px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";

      for (var row = 0; row < rows; row++) {
        for (var col = 0; col < cols; col++) {
          var x = col * cellW, y = row * cell;
          var u = width ? x / width : 0, v = height ? y / height : 0;
          var n = fieldNoise(col * 0.14 + t * 0.05, row * 0.2 - t * 0.03);
          var weight = shapeWeight(opts.shape, u, v);
          var level = clamp((n - (1 - density) * 0.55) * 1.7, 0, 1) * weight;
          if (opts.mouseInteraction && pointer.x >= 0) {
            var dx = x - pointer.x, dy = y - pointer.y;
            var near = Math.exp(-(dx * dx + dy * dy) / (2 * 90 * 90));
            level = clamp(level + near * 0.55, 0, 1);
          }
          if (level < 0.04) continue;
          var glyph = glyphs[Math.min(glyphs.length - 1, Math.floor(level * glyphs.length))];
          if (glyph === " ") continue;
          ctx.fillStyle = rampColor(stops, clamp(level * 0.9 + u * 0.25, 0, 1), glyphAlpha * (0.35 + level * 0.65));
          ctx.fillText(glyph, x + cellW / 2, y + cell / 2);
        }
      }
    }

    function frame(now) {
      raf = 0;
      if (stopped || still()) return;
      if (now - lastFrame >= FRAME_MS) {
        lastFrame = now;
        draw(now);
      }
      if (visible && !document.hidden) raf = requestAnimationFrame(frame);
    }

    function kick() {
      if (stopped) return;
      if (still()) { draw(performance.now()); return; }
      if (!raf && visible && !document.hidden) raf = requestAnimationFrame(frame);
    }

    function onVisibility() { if (!document.hidden) kick(); }
    function onMotionChange() {
      if (raf) { cancelAnimationFrame(raf); raf = 0; }
      kick();
    }
    function onPointer(event) {
      var rect = host.getBoundingClientRect();
      pointer.x = event.clientX - rect.left;
      pointer.y = event.clientY - rect.top;
      if (still()) draw(performance.now());
    }
    function onPointerLeave() { pointer.x = -1; pointer.y = -1; }

    var resizeObserver = null;
    if (window.ResizeObserver) {
      resizeObserver = new ResizeObserver(function () { resize(); kick(); });
      resizeObserver.observe(host);
    } else {
      window.addEventListener("resize", resize);
    }
    var intersection = null;
    if (window.IntersectionObserver) {
      intersection = new IntersectionObserver(function (entries) {
        visible = entries[0].isIntersecting;
        if (visible) kick();
      });
      intersection.observe(host);
    }
    document.addEventListener("visibilitychange", onVisibility);
    if (motionQuery && motionQuery.addEventListener) motionQuery.addEventListener("change", onMotionChange);
    if (opts.mouseInteraction) {
      host.addEventListener("pointermove", onPointer);
      host.addEventListener("pointerleave", onPointerLeave);
    }

    resize();
    draw(performance.now());
    kick();

    return function stop() {
      if (stopped) return;
      stopped = true;
      if (raf) cancelAnimationFrame(raf);
      raf = 0;
      if (resizeObserver) resizeObserver.disconnect();
      else window.removeEventListener("resize", resize);
      if (intersection) intersection.disconnect();
      document.removeEventListener("visibilitychange", onVisibility);
      if (motionQuery && motionQuery.removeEventListener) motionQuery.removeEventListener("change", onMotionChange);
      if (opts.mouseInteraction) {
        host.removeEventListener("pointermove", onPointer);
        host.removeEventListener("pointerleave", onPointerLeave);
      }
      if (canvas.parentNode === host) host.removeChild(canvas);
    };
  }

  window.GradientASCII = GradientASCII;
})();
