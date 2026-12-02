(() => {
  const TOTAL_FRAMES = 238;
  const FRAME_DIR = "frames";
  const DAMPING = 11;
  const SETTLE_EPSILON = 1e-5;

  const canvas = document.getElementById("sequence-canvas");
  const ctx = canvas.getContext("2d", { alpha: false });

  const frames = new Array(TOTAL_FRAMES).fill(null);

  let viewWidth = 0;
  let viewHeight = 0;
  let targetProgress = 0;
  let currentProgress = 0;
  let lastRenderedExact = -1;
  let rafId = null;
  let lastTimestamp = 0;

  function frameUrl(index) {
    const num = String(index + 1).padStart(3, "0");
    return `${FRAME_DIR}/ezgif-frame-${num}.jpg`;
  }

  function clamp01(value) {
    return value < 0 ? 0 : value > 1 ? 1 : value;
  }

  function getScrollProgress() {
    const maxScroll = document.documentElement.scrollHeight - window.innerHeight;
    if (maxScroll <= 0) return 0;
    return clamp01(window.scrollY / maxScroll);
  }

  function resizeCanvas() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    viewWidth = window.innerWidth;
    viewHeight = window.innerHeight;

    canvas.width = Math.max(1, Math.round(viewWidth * dpr));
    canvas.height = Math.max(1, Math.round(viewHeight * dpr));

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "high";

    targetProgress = getScrollProgress();
    lastRenderedExact = -1;
    scheduleRender();
  }

  function drawCover(source, alpha) {
    const imgW = source.width || source.naturalWidth;
    const imgH = source.height || source.naturalHeight;
    if (!imgW || !imgH || !viewWidth || !viewHeight) return;

    const scale = Math.max(viewWidth / imgW, viewHeight / imgH);
    const drawW = imgW * scale;
    const drawH = imgH * scale;
    const drawX = (viewWidth - drawW) * 0.5;
    const drawY = (viewHeight - drawH) * 0.5;

    ctx.globalAlpha = alpha;
    ctx.drawImage(source, drawX, drawY, drawW, drawH);
  }

  function findNearestLoaded(index) {
    if (frames[index]) return index;
    for (let offset = 1; offset < TOTAL_FRAMES; offset++) {
      const forward = index + offset;
      if (forward < TOTAL_FRAMES && frames[forward]) return forward;
      const backward = index - offset;
      if (backward >= 0 && frames[backward]) return backward;
    }
    return -1;
  }

  function renderAtProgress(progress) {
    const exactFrame = clamp01(progress) * (TOTAL_FRAMES - 1);
    const indexA = Math.floor(exactFrame);
    const indexB = Math.min(TOTAL_FRAMES - 1, indexA + 1);
    const blend = exactFrame - indexA;

    const loadedA = findNearestLoaded(indexA);
    if (loadedA === -1) return;

    drawCover(frames[loadedA], 1);

    if (blend > 0.005 && indexB !== indexA && frames[indexB] && loadedA === indexA) {
      drawCover(frames[indexB], blend);
    }

    ctx.globalAlpha = 1;
    lastRenderedExact = exactFrame;
  }

  function tick(timestamp) {
    if (!lastTimestamp) lastTimestamp = timestamp;
    const dt = Math.min((timestamp - lastTimestamp) / 1000, 0.05);
    lastTimestamp = timestamp;

    const diff = targetProgress - currentProgress;
    if (Math.abs(diff) <= SETTLE_EPSILON) {
      currentProgress = targetProgress;
    } else {
      const factor = 1 - Math.exp(-DAMPING * dt);
      currentProgress += diff * factor;
    }

    const exact = currentProgress * (TOTAL_FRAMES - 1);
    if (Math.abs(exact - lastRenderedExact) > 0.001 || lastRenderedExact < 0) {
      renderAtProgress(currentProgress);
    }

    if (Math.abs(targetProgress - currentProgress) > SETTLE_EPSILON) {
      rafId = requestAnimationFrame(tick);
    } else {
      rafId = null;
      lastTimestamp = 0;
    }
  }

  function scheduleRender() {
    if (rafId === null) {
      lastTimestamp = 0;
      rafId = requestAnimationFrame(tick);
    }
  }

  function onScroll() {
    targetProgress = getScrollProgress();
    scheduleRender();
  }

  async function loadFrame(index) {
    if (frames[index]) return;
    const url = frameUrl(index);

    try {
      if (typeof createImageBitmap === "function") {
        const res = await fetch(url);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const blob = await res.blob();
        frames[index] = await createImageBitmap(blob);
      } else {
        await loadImageElement(index, url);
      }
    } catch {
      await loadImageElement(index, url);
    }

    const currentIndex = Math.round(currentProgress * (TOTAL_FRAMES - 1));
    if (Math.abs(index - currentIndex) <= 1 || lastRenderedExact < 0) {
      lastRenderedExact = -1;
      scheduleRender();
    }
  }

  function loadImageElement(index, url) {
    return new Promise((resolve) => {
      const img = new Image();
      img.decoding = "async";
      img.onload = async () => {
        if (typeof img.decode === "function") {
          try {
            await img.decode();
          } catch {
            // Fall back to onload result.
          }
        }
        frames[index] = img;
        resolve();
      };
      img.onerror = () => resolve();
      img.src = url;
    });
  }

  function buildLoadOrder() {
    const order = [];
    const seen = new Set();

    const add = (i) => {
      if (i >= 0 && i < TOTAL_FRAMES && !seen.has(i)) {
        seen.add(i);
        order.push(i);
      }
    };

    add(0);
    for (let step = 8; step < TOTAL_FRAMES; step += 8) add(step);
    for (let i = 0; i < TOTAL_FRAMES; i++) add(i);
    return order;
  }

  async function preloadAllFrames() {
    const order = buildLoadOrder();
    await loadFrame(order[0]);

    const concurrency = 8;
    let cursor = 1;

    async function worker() {
      while (cursor < order.length) {
        const idx = order[cursor++];
        await loadFrame(idx);
      }
    }

    const workers = [];
    for (let i = 0; i < concurrency; i++) {
      workers.push(worker());
    }
    await Promise.all(workers);
  }

  window.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("resize", resizeCanvas, { passive: true });

  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(onScroll);
  }

  if (typeof ResizeObserver === "function") {
    new ResizeObserver(onScroll).observe(document.body);
  }

  targetProgress = getScrollProgress();
  currentProgress = targetProgress;
  resizeCanvas();
  preloadAllFrames();
})();
