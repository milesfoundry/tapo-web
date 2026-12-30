/**
 * Vertical recording timeline: virtualised canvas ruler and coloured event bands.
 * Times are camera epoch seconds; display labels use epoch + correction in Europe/London.
 */
const ZONE = 'Europe/London';
const PAD = 24;
const EDGE = 44;
const WINDOW = 3600;

export const KIND_COLORS = {
  person: 'hsl(0 72% 44%)',
  person_ai: 'hsl(0 72% 44%)',
  motion: 'hsl(20.5 90.2% 48.2%)',
  line_crossing: 'hsl(47.9 95.8% 53.1%)',
  vehicle: 'hsl(205 85% 55%)',
  pet: 'hsl(320 65% 62%)',
  face: 'hsl(265 70% 65%)',
  marker: 'hsl(180 72% 45%)',
};
export const KIND_FALLBACK = 'hsl(0 0% 55%)';
export function kindColor(kind) {
  return KIND_COLORS[kind] || KIND_FALLBACK;
}

const LEVELS = [
  { id: 'overview', kind: 'overview' },
  { id: '30s', pps: 8 / 30, major: 900, medium: 300, minor: 30 },
  { id: '15s', pps: 8 / 15, major: 300, medium: 60, minor: 15 },
  { id: '5s', pps: 8 / 5, major: 60, medium: 0, minor: 5 },
];

const clockFormats = {
  hm: new Intl.DateTimeFormat('en-GB', { timeZone: ZONE, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
  hms: new Intl.DateTimeFormat('en-GB', { timeZone: ZONE, hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }),
};
const partsFormat = new Intl.DateTimeFormat('en-GB', {
  timeZone: ZONE, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit',
});
const offsetCache = new Map();

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

function londonOffset(epoch) {
  const key = Math.floor(epoch / 60);
  if (offsetCache.has(key)) return offsetCache.get(key);
  const parts = partsFormat.formatToParts(new Date(Math.floor(epoch) * 1000));
  const p = {};
  for (const part of parts) if (part.type !== 'literal') p[part.type] = part.value;
  const asUTC = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) / 1000;
  const offset = asUTC - Math.floor(epoch);
  offsetCache.set(key, offset);
  if (offsetCache.size > 512) offsetCache.clear();
  return offset;
}

function roundedRect(ctx, x, y, w, h, rt, rb) {
  const max = Math.max(0, Math.min(Math.abs(w), Math.abs(h)) / 2);
  const tr = Math.min(rt, max);
  const br = Math.min(rb, max);
  ctx.beginPath();
  ctx.moveTo(x + tr, y);
  ctx.lineTo(x + w - tr, y);
  if (tr > 0) ctx.arcTo(x + w, y, x + w, y + tr, tr); else ctx.lineTo(x + w, y);
  ctx.lineTo(x + w, y + h - br);
  if (br > 0) ctx.arcTo(x + w, y + h, x + w - br, y + h, br); else ctx.lineTo(x + w, y + h);
  ctx.lineTo(x + br, y + h);
  if (br > 0) ctx.arcTo(x, y + h, x, y + h - br, br); else ctx.lineTo(x, y + h);
  ctx.lineTo(x, y + tr);
  if (tr > 0) ctx.arcTo(x, y, x + tr, y, tr); else ctx.lineTo(x, y);
  ctx.closePath();
}

export function mountTimeline(root, callbacks = {}) {
  if (!root) throw new TypeError('mountTimeline requires a root element');
  const scrollEl = root.querySelector('.timeline-scroll');
  const spacer = root.querySelector('.timeline-spacer');
  const canvas = root.querySelector('.timeline-canvas');
  const handle = root.querySelector('.timeline-handlebar');
  const handleTime = root.querySelector('.handlebar-time');
  const zoomOutBtn = root.querySelector('#zoom-out');
  const zoomInBtn = root.querySelector('#zoom-in');
  const emptyEl = root.querySelector('.timeline-empty');
  const ctx = canvas.getContext('2d');

  let start = 0;
  let end = 1;
  let duration = 1;
  let maxTime = 0;
  let correction = 0;
  let spans = [];
  let events = [];
  let currentTime = 0;
  let levelIndex = 1;
  let pps = LEVELS[levelIndex].pps;
  let width = 0;
  let height = 0;
  let dpr = 1;
  let loading = true;
  let followEnabled = true;
  let dragging = false;
  let dragState = null;
  let rafDrag = 0;
  let rafDraw = 0;
  let suppressClickUntil = 0;
  let wheelAccum = 0;
  let pinch = null;
  let destroyed = false;
  let resizeObserver = null;

  const fmtHM = (t) => clockFormats.hm.format(new Date((t + correction) * 1000));
  const fmtHMS = (t) => clockFormats.hms.format(new Date((t + correction) * 1000));

  function overviewPps() {
    return Math.max(0.0001, Math.max(1, height - 2 * PAD) / Math.max(1, duration));
  }
  function resolvePps() {
    const level = LEVELS[levelIndex];
    pps = level.kind === 'overview' ? overviewPps() : level.pps;
    root.dataset.zoom = level.id;
    root.dataset.pxPerSec = String(pps);
    return pps;
  }
  function clampTime(t) {
    return clamp(t, start, maxTime);
  }
  function timeToContentY(t) {
    return PAD + (end - clamp(t, start, end)) * pps;
  }
  function contentYToTime(y) {
    return clamp(end - (y - PAD) / pps, start, maxTime);
  }
  function maxScroll() {
    const total = duration * pps + 2 * PAD;
    return Math.max(0, total - height);
  }
  function updateSpacer() {
    const total = Math.max(height, duration * pps + 2 * PAD);
    spacer.style.height = `${total}px`;
  }
  function timeAtFraction(frac) {
    return contentYToTime(scrollEl.scrollTop + clamp(frac, 0, 1) * height);
  }
  function scrollToTimeAtFraction(t, frac) {
    const y = timeToContentY(t);
    const next = clamp(y - clamp(frac, 0, 1) * height, 0, maxScroll());
    scrollEl.scrollTop = next;
    updateHandlebar();
    scheduleDraw();
  }
  function centerOn(t) {
    scrollToTimeAtFraction(t, 0.5);
  }
  function ensureVisible(t) {
    const y = timeToContentY(t) - scrollEl.scrollTop;
    const margin = Math.min(32, Math.max(16, height * 0.08));
    if (y < margin || y > height - margin) centerOn(t);
  }

  function updateHandlebar() {
    if (!handle) return;
    const y = timeToContentY(currentTime) - scrollEl.scrollTop;
    handle.style.top = `${y - 20}px`;
    handle.classList.toggle('offscreen', height > 0 && (y < -24 || y > height + 24));
    if (handleTime) handleTime.textContent = currentTime ? fmtHMS(currentTime) : '--:--:--';
  }
  function updateAria() {
    root.setAttribute('aria-valuemin', String(Math.floor(start)));
    root.setAttribute('aria-valuemax', String(Math.floor(maxTime)));
    root.setAttribute('aria-valuenow', String(Math.floor(currentTime)));
    root.setAttribute('aria-valuetext', fmtHMS(currentTime));
  }
  function updateZoomButtons() {
    if (zoomOutBtn) zoomOutBtn.disabled = levelIndex === 0;
    if (zoomInBtn) zoomInBtn.disabled = levelIndex === LEVELS.length - 1;
    root.dataset.zoom = LEVELS[levelIndex].id;
  }
  function updateEmpty() {
    if (!emptyEl) return;
    emptyEl.hidden = loading || spans.length > 0 || events.some((event) => event.marker);
  }

  function setScrollTop(value) {
    const max = maxScroll();
    scrollEl.scrollTop = clamp(value, 0, max);
    updateHandlebar();
    scheduleDraw();
  }

  function scheduleDraw() {
    if (destroyed || rafDraw) return;
    rafDraw = requestAnimationFrame(() => {
      rafDraw = 0;
      draw();
    });
  }

  function resize() {
    if (destroyed) return;
    const rect = root.getBoundingClientRect();
    const w = Math.max(0, rect.width);
    const h = Math.max(0, rect.height);
    const prevCenter = width > 0 && height > 0 && w > 0 && h > 0 ? timeAtFraction(0.5) : null;
    width = w;
    height = h;
    dpr = clamp(window.devicePixelRatio || 1, 1, 4);
    const bw = Math.max(1, Math.round(width * dpr));
    const bh = Math.max(1, Math.round(height * dpr));
    if (canvas.width !== bw) canvas.width = bw;
    if (canvas.height !== bh) canvas.height = bh;
    resolvePps();
    updateSpacer();
    if (width > 0 && height > 0) {
      if (prevCenter !== null) {
        scrollToTimeAtFraction(prevCenter, 0.5);
      } else {
        scrollEl.scrollTop = clamp(scrollEl.scrollTop, 0, maxScroll());
      }
    }
    updateHandlebar();
    draw();
  }

  function draw() {
    if (destroyed || width <= 0 || height <= 0) return;
    const W = width;
    const H = height;
    const st = scrollEl.scrollTop;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // Gaps are dark and hatched; covered time is a lighter full-width lane.
    ctx.fillStyle = '#0c0c0c';
    ctx.fillRect(0, 0, W, H);
    ctx.strokeStyle = '#222222';
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = -H; x < W; x += 10) {
      ctx.moveTo(x + 0.5, H);
      ctx.lineTo(x + H + 0.5, 0);
    }
    ctx.stroke();
    const domainTop = timeToContentY(end) - st;
    const domainBottom = timeToContentY(start) - st;
    ctx.fillStyle = '#0c0c0c';
    if (domainTop > 0) ctx.fillRect(0, 0, W, Math.min(H, domainTop));
    if (domainBottom < H) ctx.fillRect(0, Math.max(0, domainBottom), W, H - Math.max(0, domainBottom));

    ctx.fillStyle = '#383838';
    for (const span of spans) {
      const a = Math.max(span[0], start);
      const b = Math.min(span[1], end);
      if (b <= a) continue;
      let y0 = timeToContentY(b) - st;
      let y1 = timeToContentY(a) - st;
      if (y1 <= 0 || y0 >= H) continue;
      const top = Math.max(0, y0);
      const bottom = Math.min(H, y1);
      if (bottom > top) {
        ctx.fillRect(0, top, W, bottom - top);
        ctx.fillStyle = '#525252';
        if (y0 >= 0 && y0 < H) ctx.fillRect(0, Math.round(y0), W, 1);
        if (y1 > 0 && y1 <= H) ctx.fillRect(0, Math.round(y1) - 1, W, 1);
        ctx.fillStyle = '#383838';
      }
    }

    // Coloured event blocks centred on the track.
    const blockW = Math.max(12, Math.min(40, W - 16));
    const blockX = Math.round((W - blockW) / 2);
    for (const event of events) {
      if (event.marker) continue;
      if (event.end <= start || event.start >= end) continue;
      const a = Math.max(event.start, start);
      const b = Math.min(event.end, end);
      if (b <= a) continue;
      let y0 = timeToContentY(b) - st;
      let y1 = timeToContentY(a) - st;
      if (y1 <= 0 || y0 >= H) continue;
      let h = y1 - y0;
      if (h < 4) {
        const mid = (y0 + y1) / 2;
        y0 = mid - 2;
        y1 = mid + 2;
        h = 4;
      }
      const clippedTop = y0 < 0;
      const clippedBottom = y1 > H;
      ctx.fillStyle = kindColor(event.kind);
      roundedRect(ctx, blockX, Math.max(0, y0), blockW, Math.min(H, y1) - Math.max(0, y0),
        clippedTop ? 0 : 4, clippedBottom ? 0 : 4);
      ctx.fill();
    }

    // Ruler ticks and 24-hour labels.
    const level = LEVELS[levelIndex];
    let majorStep, mediumStep, minorStep;
    if (level.kind === 'overview') {
      const candidates = [60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200];
      majorStep = 43200;
      for (const step of candidates) {
        if (step * pps >= 36) { majorStep = step; break; }
      }
      mediumStep = (majorStep % 2 === 0 && (majorStep / 2) * pps >= 7) ? majorStep / 2 : 0;
      minorStep = majorStep / 4;
      if (minorStep * pps < 4) minorStep = majorStep;
      if (minorStep % 1 !== 0) minorStep = majorStep;
    } else {
      majorStep = level.major;
      mediumStep = level.medium;
      minorStep = level.minor;
    }

    const topTime = contentYToTime(st);
    const bottomTime = contentYToTime(st + H);
    const tMin = Math.max(start, Math.min(end, bottomTime));
    const tMax = Math.min(end, Math.max(start, topTime));
    const wallMin = (tMin + correction) + londonOffset(tMin + correction);
    const wallMax = (tMax + correction) + londonOffset(tMax + correction);
    const firstWall = Math.ceil(wallMin / minorStep) * minorStep;
    const tickH = Math.max(1, Math.round(2 * dpr) / dpr);
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    ctx.font = '500 10px system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';

    for (let w = firstWall; w <= wallMax + 1e-6; w += minorStep) {
      if (w < wallMin - 1e-6) continue;
      const wInt = Math.round(w);
      const off0 = londonOffset(wInt);
      const off1 = londonOffset(wInt - off0);
      const t = w - off1 - correction;
      if (t < start - 0.001 || t > end + 0.001) continue;
      const y = timeToContentY(t) - st;
      if (y < -2 || y > H + 2) continue;
      const isMajor = wInt % Math.round(majorStep) === 0;
      const isMedium = !isMajor && mediumStep > 0 && wInt % Math.round(mediumStep) === 0;
      const len = isMajor ? 12 : isMedium ? 8 : 5;
      const yPix = Math.round((y - tickH / 2) * dpr) / dpr;
      ctx.fillStyle = isMajor ? '#d0d0d0' : isMedium ? '#adadad' : '#7c7c7c';
      ctx.fillRect(0, yPix, len, tickH);
      if (isMajor) {
        ctx.fillStyle = '#d0d0d0';
        const labelY = clamp(y, 7, H - 7);
        ctx.fillText(fmtHM(t), 15, labelY + 0.5);
      }
    }

    // Event markers are instant points: a distinct cyan diamond with an outline.
    for (const event of events) {
      if (!event.marker) continue;
      if (event.start < start || event.start > end) continue;
      const y = timeToContentY(event.start) - st;
      if (y < -12 || y > H + 12) continue;
      const x = W / 2;
      const size = 7;
      ctx.beginPath();
      ctx.moveTo(x, y - size);
      ctx.lineTo(x + size, y);
      ctx.lineTo(x, y + size);
      ctx.lineTo(x - size, y);
      ctx.closePath();
      ctx.fillStyle = kindColor('marker');
      ctx.fill();
      ctx.lineWidth = 1.5;
      ctx.strokeStyle = '#ffffff';
      ctx.stroke();
      if (level.kind !== 'overview' && W >= 120) {
        const label = String(event.label || 'Marker');
        ctx.font = '600 10px system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        let text = label;
        const maxWidth = Math.max(0, W - (x + size + 5) - 4);
        while (text.length > 1 && maxWidth > 0 && ctx.measureText(text).width > maxWidth) {
          text = text.slice(0, -1);
        }
        if (maxWidth >= 8) {
          ctx.fillStyle = '#e0ffff';
          ctx.fillText(text, x + size + 5, y + 0.5);
        }
      }
    }
    updateHandlebar();
  }

  function zoomStep(direction, anchorTime, anchorFrac) {
    const next = clamp(levelIndex + direction, 0, LEVELS.length - 1);
    if (next === levelIndex) return false;
    followEnabled = false;
    levelIndex = next;
    resolvePps();
    updateSpacer();
    scrollToTimeAtFraction(anchorTime, anchorFrac);
    updateZoomButtons();
    draw();
    return true;
  }

  function startDrag(e) {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    if (width <= 0 || height <= 0) return;
    if (e.cancelable) e.preventDefault();
    e.stopPropagation();
    const rect = root.getBoundingClientRect();
    const localY = e.clientY - rect.top;
    const handleY = timeToContentY(currentTime) - scrollEl.scrollTop;
    dragState = {
      id: e.pointerId,
      grabOffset: localY - handleY,
      pointerY: localY,
    };
    dragging = true;
    suppressClickUntil = performance.now() + 500;
    handle.classList.add('dragging');
    root.classList.add('dragging');
    try { handle.setPointerCapture(e.pointerId); } catch { /* optional */ }
    callbacks.onDragStart?.();
    updateFromDrag(localY);
    if (!rafDrag) rafDrag = requestAnimationFrame(dragLoop);
  }

  function updateFromDrag(localY) {
    if (!dragState) return;
    dragState.pointerY = localY;
    const contentY = scrollEl.scrollTop + localY - dragState.grabOffset;
    let t = contentYToTime(contentY);
    t = clampTime(t);
    if (Math.abs(t - currentTime) < 0.0005) return;
    currentTime = t;
    updateHandlebar();
    updateAria();
    callbacks.onScrub?.(currentTime);
  }

  function dragLoop() {
    rafDrag = 0;
    if (!dragging || !dragState || destroyed) return;
    const rect = root.getBoundingClientRect();
    const y = dragState.pointerY;
    let dir = 0;
    let intensity = 0;
    if (y < EDGE) {
      dir = -1;
      intensity = Math.min(1, (EDGE - y) / EDGE);
    } else if (y > height - EDGE) {
      dir = 1;
      intensity = Math.min(1, (y - (height - EDGE)) / EDGE);
    }
    if (dir !== 0) {
      const max = maxScroll();
      const before = scrollEl.scrollTop;
      const step = 2 + 12 * intensity;
      const next = clamp(before + dir * step, 0, max);
      if (next !== before) {
        scrollEl.scrollTop = next;
        updateFromDrag(y);
        updateHandlebar();
        scheduleDraw();
      }
    }
    rafDrag = requestAnimationFrame(dragLoop);
  }

  function moveDrag(e) {
    if (!dragging || !dragState || e.pointerId !== dragState.id) return;
    if (e.cancelable) e.preventDefault();
    e.stopPropagation();
    const rect = root.getBoundingClientRect();
    updateFromDrag(e.clientY - rect.top);
  }

  function endDrag(e) {
    if (!dragging || !dragState || e.pointerId !== dragState.id) return;
    if (e.cancelable) e.preventDefault();
    e.stopPropagation();
    dragging = false;
    dragState = null;
    if (rafDrag) { cancelAnimationFrame(rafDrag); rafDrag = 0; }
    handle.classList.remove('dragging');
    root.classList.remove('dragging');
    try { handle.releasePointerCapture(e.pointerId); } catch { /* optional */ }
    suppressClickUntil = performance.now() + 500;
    followEnabled = true;
    updateHandlebar();
    updateAria();
    callbacks.onCommit?.(currentTime, 'drag');
  }

  function onScroll() {
    updateHandlebar();
    scheduleDraw();
  }

  function markerAt(localX, localY) {
    let found = null;
    let best = Infinity;
    for (const event of events) {
      if (!event.marker) continue;
      const eventY = timeToContentY(event.start) - scrollEl.scrollTop;
      if (eventY < -12 || eventY > height + 12) continue;
      if (Math.abs(localX - width / 2) > 28 || Math.abs(localY - eventY) > 14) continue;
      const distance = Math.abs(localY - eventY);
      if (distance < best) {
        best = distance;
        found = event;
      }
    }
    return found;
  }

  function onTimelineClick(e) {
    if (performance.now() < suppressClickUntil) return;
    if (e.button !== undefined && e.button !== 0 && e.pointerType === 'mouse') return;
    if (width <= 0 || height <= 0) return;
    const rect = root.getBoundingClientRect();
    const localY = clamp(e.clientY - rect.top, 0, height);
    const localX = e.clientX - rect.left;
    const marker = markerAt(localX, localY);
    if (marker) {
      followEnabled = true;
      currentTime = clampTime(marker.start);
      updateHandlebar();
      updateAria();
      if (callbacks.onMarker) callbacks.onMarker(marker);
      else callbacks.onCommit?.(currentTime, 'click');
      return;
    }
    const contentY = scrollEl.scrollTop + localY;
    const t = clampTime(contentYToTime(contentY));
    followEnabled = true;
    currentTime = t;
    updateHandlebar();
    updateAria();
    callbacks.onCommit?.(currentTime, 'click');
  }

  function onWheel(e) {
    if (destroyed) return;
    if (e.ctrlKey) {
      if (e.cancelable) e.preventDefault();
      const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 100 : 1;
      wheelAccum += e.deltaY * unit;
      if (Math.abs(wheelAccum) < 30) return;
      const direction = wheelAccum < 0 ? 1 : -1;
      wheelAccum = 0;
      if (width <= 0 || height <= 0) return;
      const rect = root.getBoundingClientRect();
      const frac = clamp((e.clientY - rect.top) / height, 0, 1);
      const anchor = timeAtFraction(frac);
      zoomStep(direction, anchor, frac);
      return;
    }
    followEnabled = false;
    if (!scrollEl.contains(e.target)) {
      if (e.cancelable) e.preventDefault();
      const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? height : 1;
      scrollEl.scrollTop = clamp(scrollEl.scrollTop + e.deltaY * unit, 0, maxScroll());
    }
  }

  function onTouchStart(e) {
    if (e.touches.length === 2) {
      if (e.cancelable) e.preventDefault();
      followEnabled = false;
      const t1 = e.touches[0];
      const t2 = e.touches[1];
      const rect = root.getBoundingClientRect();
      const midY = (t1.clientY + t2.clientY) / 2;
      const frac = clamp((midY - rect.top) / Math.max(1, height), 0, 1);
      pinch = {
        dist: Math.max(1, Math.hypot(t1.clientX - t2.clientX, t1.clientY - t2.clientY)),
        frac,
      };
    } else if (e.touches.length === 1 && scrollEl.contains(e.target)) {
      followEnabled = false;
    }
  }
  function onTouchMove(e) {
    if (!pinch || e.touches.length < 2) return;
    if (e.cancelable) e.preventDefault();
    const t1 = e.touches[0];
    const t2 = e.touches[1];
    const dist = Math.max(1, Math.hypot(t1.clientX - t2.clientX, t1.clientY - t2.clientY));
    const ratio = dist / pinch.dist;
    if (ratio > 1.25 || ratio < 0.8) {
      const rect = root.getBoundingClientRect();
      const midY = (t1.clientY + t2.clientY) / 2;
      const frac = clamp((midY - rect.top) / Math.max(1, height), 0, 1);
      const anchor = timeAtFraction(frac);
      const direction = ratio > 1 ? 1 : -1;
      zoomStep(direction, anchor, frac);
      pinch = { dist, frac };
    }
  }
  function onTouchEnd(e) {
    if (e.touches.length < 2) pinch = null;
  }

  function onKeyDown(e) {
    if (destroyed || e.ctrlKey || e.metaKey || e.altKey) return;
    let target = null;
    switch (e.key) {
      case 'ArrowLeft': target = currentTime - 10; break;
      case 'ArrowRight': target = currentTime + 10; break;
      case 'ArrowUp': target = currentTime + 1; break;
      case 'ArrowDown': target = currentTime - 1; break;
      case 'PageUp': target = currentTime + 60; break;
      case 'PageDown': target = currentTime - 60; break;
      case 'Home': target = start; break;
      case 'End': target = maxTime; break;
      default: return;
    }
    if (e.cancelable) e.preventDefault();
    e.stopPropagation();
    followEnabled = true;
    currentTime = clampTime(target);
    updateHandlebar();
    updateAria();
    ensureVisible(currentTime);
    callbacks.onCommit?.(currentTime, 'key');
  }

  function bind() {
    scrollEl.addEventListener('scroll', onScroll, { passive: true });
    scrollEl.addEventListener('click', onTimelineClick);
    handle.addEventListener('pointerdown', startDrag);
    handle.addEventListener('pointermove', moveDrag);
    handle.addEventListener('pointerup', endDrag);
    handle.addEventListener('pointercancel', endDrag);
    handle.addEventListener('click', (e) => e.stopPropagation());
    root.addEventListener('wheel', onWheel, { passive: false });
    root.addEventListener('touchstart', onTouchStart, { passive: false });
    root.addEventListener('touchmove', onTouchMove, { passive: false });
    root.addEventListener('touchend', onTouchEnd, { passive: true });
    root.addEventListener('touchcancel', onTouchEnd, { passive: true });
    root.addEventListener('keydown', onKeyDown);
    zoomOutBtn?.addEventListener('click', (e) => {
      e.stopPropagation();
      const frac = 0.5;
      zoomStep(-1, timeAtFraction(frac), frac);
    });
    zoomInBtn?.addEventListener('click', (e) => {
      e.stopPropagation();
      const frac = 0.5;
      zoomStep(1, timeAtFraction(frac), frac);
    });
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => resize());
      resizeObserver.observe(root);
    }
    window.addEventListener('resize', resize);
  }

  function parseEvents(list) {
    return (Array.isArray(list) ? list : [])
      .map((ev) => {
        const start = Number(ev.start);
        const end = Number(ev.end);
        const marker = Boolean(ev.marker);
        return {
          start,
          end: Number.isFinite(end) ? end : start,
          kind: marker ? 'marker' : (ev.kind || 'unknown'),
          marker,
          label: marker && typeof ev.label === 'string' ? ev.label : '',
          icon: marker && typeof ev.icon === 'string' ? ev.icon : 'marker',
        };
      })
      .filter((ev) => Number.isFinite(ev.start) && Number.isFinite(ev.end)
        && (ev.marker ? ev.end >= ev.start : ev.end > ev.start));
  }

  const api = {
    setData(data) {
      const nextStart = Number(data.start);
      const nextEnd = Number(data.end);
      if (!Number.isFinite(nextStart) || !Number.isFinite(nextEnd) || nextEnd <= nextStart) {
        start = 0; end = 1;
      } else {
        start = nextStart; end = nextEnd;
      }
      duration = Math.max(1, end - start);
      maxTime = Math.max(start, end - 1);
      correction = Number(data.correction) || 0;
      spans = (Array.isArray(data.spans) ? data.spans : [])
        .map((s) => [Math.max(start, Number(s[0])), Math.min(end, Number(s[1]))])
        .filter((s) => Number.isFinite(s[0]) && Number.isFinite(s[1]) && s[1] > s[0]);
      events = parseEvents(data.events);
      currentTime = clampTime(Number.isFinite(currentTime) ? currentTime : start);
      resolvePps();
      updateSpacer();
      updateZoomButtons();
      updateEmpty();
      updateAria();
      updateHandlebar();
      draw();
    },
    setEvents(nextEvents) {
      events = parseEvents(nextEvents);
      updateEmpty();
      draw();
    },
    setLoading(value) {
      loading = Boolean(value);
      root.setAttribute('aria-busy', String(loading));
      updateEmpty();
    },
    setEmptyText(text) {
      if (emptyEl) emptyEl.textContent = text;
    },
    setTime(t, options = {}) {
      const value = Number(t);
      if (Number.isFinite(value)) currentTime = clampTime(value);
      updateHandlebar();
      updateAria();
      if (options.reveal) {
        followEnabled = true;
        centerOn(currentTime);
      } else if (options.follow !== false && followEnabled && !dragging && height > 0) {
        const y = timeToContentY(currentTime) - scrollEl.scrollTop;
        const margin = Math.min(48, height * 0.15);
        if (y < margin || y > height - margin) centerOn(currentTime);
      }
    },
    destroy() {
      destroyed = true;
      if (resizeObserver) resizeObserver.disconnect();
      window.removeEventListener('resize', resize);
      if (rafDrag) cancelAnimationFrame(rafDrag);
      if (rafDraw) cancelAnimationFrame(rafDraw);
    },
  };

  bind();
  resolvePps();
  updateSpacer();
  updateZoomButtons();
  updateAria();
  resize();
  return api;
}
