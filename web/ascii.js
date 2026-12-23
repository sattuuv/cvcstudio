/* ClipVault Studio drifting-character backdrop for light pages.
   A few warm colour pools drift under a loose grid of small characters
   whose opacity follows a slow noise field, so clusters gather and
   dissolve instead of blinking. The colour layer is painted on a tiny
   off-screen canvas and scaled up, which gives a soft blur for almost
   no cost. Decoration only: about 30 frames a second, pixel ratio
   capped, paused off screen or in a hidden tab, and a single still
   frame for reduced-motion or data-saving visitors.

   Usage: PeakAscii(canvasElement, {cell: 11, line: 17, strength: 1})
   returns a stop() function. */
(function () {
  "use strict";

  var GLYPHS = "-=+xX+x=";
  var POOLS = [
    [255, 206, 166], [255, 228, 198], [255, 192, 146], [255, 238, 220]
  ];
  var INK = "214,120,52";
  var FRAME_MS = 1000 / 30;

  /* Deterministic shuffled lattice for value noise. */
  var LATTICE = new Uint8Array(512);
  (function seed() {
    var order = [];
    for (var i = 0; i < 256; i++) order[i] = i;
    var s = 987654321;
    for (var j = 255; j > 0; j--) {
      s = (s * 48271) % 2147483647;
      var k = s % (j + 1);
      var tmp = order[j]; order[j] = order[k]; order[k] = tmp;
    }
    for (var n = 0; n < 512; n++) LATTICE[n] = order[n & 255];
  })();

  function smooth(t) { return t * t * (3 - 2 * t); }
  function clamp01(v) { return v < 0 ? 0 : v > 1 ? 1 : v; }
  function fade(a, b, x) { return smooth(clamp01((x - a) / (b - a))); }

  function latticeNoise(x, y) {
    var xi = Math.floor(x), yi = Math.floor(y);
    var u = smooth(x - xi), v = smooth(y - yi);
    function at(a, b) { return LATTICE[(LATTICE[a & 255] + b) & 511] / 255; }
    var top = at(xi, yi) + (at(xi + 1, yi) - at(xi, yi)) * u;
    var bottom = at(xi, yi + 1) + (at(xi + 1, yi + 1) - at(xi, yi + 1)) * u;
    return top + (bottom - top) * v;
  }

  function fieldNoise(x, y) {
    return latticeNoise(x, y) * 0.65 + latticeNoise(x * 2.1 + 17, y * 2.1 + 5) * 0.35;
  }

  function PeakAscii(canvas, opts) {
    if (!canvas || !canvas.getContext) return function () {};
    opts = opts || {};
    var cell = Math.max(6, Number(opts.cell) || 11);
    var line = Math.max(10, Number(opts.line) || 17);
    var strength = opts.strength === undefined ? 1 : Number(opts.strength);
    if (!isFinite(strength)) strength = 1;

    var ctx = canvas.getContext("2d");
    if (!ctx) return function () {};
    var cloud = document.createElement("canvas");
    var cloudCtx = cloud.getContext("2d");

    var motionQuery = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
    var saveData = !!(navigator.connection && navigator.connection.saveData);
    var width = 0, height = 0, raf = 0, lastFrame = 0, started = 0;
    var visible = true, stopped = false, cells = [];

    function still() { return saveData || !!(motionQuery && motionQuery.matches); }

    /* Characters sit in a horizontal band: full strength through the
       middle, fading out toward the top and bottom edges. Each cell
       keeps one glyph for its whole life; only its opacity moves. */
    function buildCells() {
      cells = [];
      for (var y = 4, row = 0; y < height; y += line, row++) {
        var band = fade(0.12, 0.5, y / height) * fade(1.04, 0.84, y / height);
        if (band < 0.03) continue;
        var offset = (row % 2) * cell * 0.5;
        for (var x = offset; x < width; x += cell) {
          var pick = LATTICE[(LATTICE[Math.round(x / cell) & 255] + row) & 511];
          cells.push({
            x: x, y: y, band: band,
            glyph: GLYPHS[pick % GLYPHS.length],
            jitter: (pick % 7) / 7
          });
        }
      }
    }

    function resize() {
      var rect = canvas.getBoundingClientRect();
      var ratio = Math.min(window.devicePixelRatio || 1, 1.5);
      width = Math.max(1, Math.round(rect.width));
      height = Math.max(1, Math.round(rect.height));
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      cloud.width = Math.max(8, Math.round(width / 10));
      cloud.height = Math.max(8, Math.round(height / 10));
      buildCells();
    }

    function draw(now) {
      if (!started) started = now;
      var t = still() ? 8 : (now - started) / 1000;

      /* Warm pools on the tiny canvas, scaled up for a free blur. */
      var cw = cloud.width, ch = cloud.height;
      cloudCtx.clearRect(0, 0, cw, ch);
      POOLS.forEach(function (rgb, i) {
        var cx = (0.15 + i * 0.24 + Math.sin(t * 0.09 + i * 1.9) * 0.07) * cw;
        var cy = (0.68 + Math.cos(t * 0.07 + i * 1.3) * 0.08) * ch;
        var radius = (0.38 + (i % 2) * 0.1) * Math.max(cw, ch * 1.6);
        var grad = cloudCtx.createRadialGradient(cx, cy, 0, cx, cy, radius);
        var base = "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + ",";
        grad.addColorStop(0, base + "0.62)");
        grad.addColorStop(0.55, base + "0.25)");
        grad.addColorStop(1, base + "0)");
        cloudCtx.fillStyle = grad;
        cloudCtx.fillRect(0, 0, cw, ch);
      });

      ctx.clearRect(0, 0, width, height);
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(cloud, 0, 0, width, height);

      /* White fade across the top so page text stays readable. */
      var top = ctx.createLinearGradient(0, 0, 0, height * 0.5);
      top.addColorStop(0, "#ffffff");
      top.addColorStop(0.6, "rgba(255,255,255,0.75)");
      top.addColorStop(1, "rgba(255,255,255,0)");
      ctx.fillStyle = top;
      ctx.fillRect(0, 0, width, height * 0.5);

      ctx.font = "400 " + (line - 5) + "px ui-monospace, 'Cascadia Mono', Consolas, monospace";
      ctx.textBaseline = "top";
      var driftX = t * 0.045, driftY = t * 0.028;
      for (var i = 0; i < cells.length; i++) {
        var c = cells[i];
        var n = fieldNoise(c.x * 0.012 + driftX, c.y * 0.03 - driftY) + c.jitter * 0.06;
        var alpha = fade(0.5, 0.78, n) * c.band * strength * 0.5;
        if (alpha < 0.02) continue;
        ctx.fillStyle = "rgba(" + INK + "," + alpha.toFixed(3) + ")";
        ctx.fillText(c.glyph, c.x, c.y);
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

    var resizeObserver = null;
    if (window.ResizeObserver) {
      resizeObserver = new ResizeObserver(function () { resize(); kick(); });
      resizeObserver.observe(canvas);
    } else {
      window.addEventListener("resize", resize);
    }
    var intersection = null;
    if (window.IntersectionObserver) {
      try {
        intersection = new IntersectionObserver(function (entries) {
          visible = entries[0].isIntersecting;
          if (visible) kick();
        });
        intersection.observe(canvas);
      } catch (e) { intersection = null; }
    }
    document.addEventListener("visibilitychange", onVisibility);
    if (motionQuery && motionQuery.addEventListener) motionQuery.addEventListener("change", onMotionChange);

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
    };
  }

  window.PeakAscii = PeakAscii;
})();
