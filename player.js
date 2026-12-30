/**
 * Single-stream HLS player for the Tapo viewer.
 * Keeps hls.js retry/buffer settings, reuses a loaded playlist for nearby seeks,
 * and stays out of the way of the fragile single-download camera.
 */
const WINDOW = 3600;

export function createPlayer(video, callbacks = {}) {
  const cb = callbacks;
  let hls = null;
  let hlsStopped = false;
  let gen = 0;
  let loadedStart = null;
  let ready = false;
  let loading = false;
  let fragLoads = 0;
  let stopRequested = false;
  let lastFragAt = 0;
  let rate = 1;
  let muted = false;
  let volume = 1;
  let rafTime = 0;
  let destroyed = false;
  let lastEpoch = null;

  function setLoading(value) {
    const next = Boolean(value);
    if (next === loading) return;
    loading = next;
    cb.onLoading?.(loading);
  }

  function destroyHls() {
    if (hls) {
      try { hls.destroy(); } catch { /* already gone */ }
      hls = null;
    }
    hlsStopped = false;
    stopRequested = false;
    fragLoads = 0;
  }

  function stopTimeLoop() {
    if (rafTime) {
      cancelAnimationFrame(rafTime);
      rafTime = 0;
    }
  }

  function startTimeLoop() {
    if (rafTime || destroyed) return;
    const step = () => {
      rafTime = 0;
      if (destroyed) return;
      if (video.paused || video.ended) return;
      const epoch = position();
      if (epoch != null) {
        lastEpoch = epoch;
        cb.onTime?.(epoch);
      }
      rafTime = requestAnimationFrame(step);
    };
    rafTime = requestAnimationFrame(step);
  }

  function position() {
    if (hls) {
      try {
        const date = hls.playingDate;
        if (date && !Number.isNaN(date.getTime())) return date.getTime() / 1000;
      } catch { /* not ready */ }
      return lastEpoch;
    }
    if (typeof video.getStartDate === 'function') {
      try {
        const date = video.getStartDate();
        if (date && !Number.isNaN(date.getTime())) return date.getTime() / 1000 + video.currentTime;
      } catch { /* unsupported */ }
    }
    return lastEpoch;
  }

  function stopHlsIfPaused() {
    if (!(video.paused && hls && !hlsStopped)) return;
    if (fragLoads > 0) {
      // Let the in-flight fragment finish instead of aborting and retrying it.
      stopRequested = true;
      return;
    }
    stopRequested = false;
    hlsStopped = true;
    try { hls.stopLoad(); } catch { /* ignore */ }
  }

  function resumeHls() {
    if (hls && hlsStopped) {
      hlsStopped = false;
      stopRequested = false;
      try { hls.startLoad(); } catch { /* ignore */ }
    }
  }

  function clearMedia() {
    stopTimeLoop();
    video.pause();
    destroyHls();
    try {
      video.removeAttribute('src');
      video.load();
    } catch { /* ignore */ }
    ready = false;
    loadedStart = null;
    lastEpoch = null;
    lastFragAt = 0;
    setLoading(false);
  }

  function onFrameReady() {
    if (destroyed) return;
    if (video.readyState >= 2) {
      ready = true;
      setLoading(false);
      if (lastEpoch == null || !video.paused) {
        const epoch = position();
        if (epoch != null) lastEpoch = epoch;
      }
      cb.onFrame?.();
      stopHlsIfPaused();
    }
  }

  function playMedia(myGen) {
    if (myGen !== undefined && myGen !== gen) return;
    resumeHls();
    video.playbackRate = rate;
    const attempt = video.play();
    if (attempt && typeof attempt.catch === 'function') {
      attempt.catch((err) => {
        if (myGen !== undefined && myGen !== gen) return;
        if (err && err.name === 'NotAllowedError' && !video.muted) {
          muted = true;
          video.muted = true;
          cb.onMuteChange?.(true);
          const again = video.play();
          if (again && typeof again.catch === 'function') {
            again.catch((err2) => {
              if (myGen !== undefined && myGen !== gen) return;
              if (err2 && err2.name !== 'AbortError') cb.onPlayError?.(err2);
            });
          }
        } else if (err && err.name !== 'AbortError' && err.name !== 'NotAllowedError') {
          cb.onPlayError?.(err);
        }
      });
    }
  }

  function load(target, play = false) {
    if (destroyed) return;
    gen++;
    const myGen = gen;
    clearMedia();
    loadedStart = Number(target);
    lastEpoch = loadedStart;
    setLoading(true);
    video.playbackRate = rate;
    video.muted = muted;
    video.volume = volume;
    fragLoads = 0;
    stopRequested = false;
    lastFragAt = performance.now();

    const onFatal = () => {
      if (myGen !== gen || destroyed) return;
      setLoading(false);
      cb.onError?.();
    };

    if (window.Hls && typeof window.Hls.isSupported === 'function' && window.Hls.isSupported()) {
      const retry = { maxNumRetry: 4, retryDelayMs: 1000, maxRetryDelayMs: 8000 };
      hls = new window.Hls({
        maxBufferLength: 30,
        maxMaxBufferLength: 60,
        backBufferLength: 30,
        maxBufferSize: 30e6,
        // Real segments can differ from EXTINF by a few seconds: treat short
        // holes as gaps to nudge over instead of stalling playback.
        maxBufferHole: 3.5,
        nudgeOffset: 0.5,
        nudgeMaxRetry: 8,
        nudgeOnVideoHole: true,
        fragLoadPolicy: {
          default: {
            maxTimeToFirstByteMs: 40000,
            maxLoadTimeMs: 60000,
            timeoutRetry: retry,
            errorRetry: retry,
          },
        },
      });
      hls.on(window.Hls.Events.ERROR, (_, data) => {
        if (myGen !== gen) return;
        if (data && data.fatal) onFatal();
      });
      const begin = () => {
        if (myGen !== gen) return;
        fragLoads++;
        lastFragAt = performance.now();
      };
      const done = () => {
        if (myGen !== gen) return;
        fragLoads = Math.max(0, fragLoads - 1);
        lastFragAt = performance.now();
        if (fragLoads === 0 && stopRequested) {
          stopRequested = false;
          if (video.paused && hls && !hlsStopped) {
            hlsStopped = true;
            try { hls.stopLoad(); } catch { /* ignore */ }
          }
        }
      };
      hls.on(window.Hls.Events.FRAG_LOADING, begin);
      hls.on(window.Hls.Events.FRAG_LOADED, done);
      hls.on(window.Hls.Events.FRAG_LOAD_ERROR, done);
      hls.on(window.Hls.Events.FRAG_LOAD_ABORTED, done);
      hls.loadSource(`/vod/${Math.floor(loadedStart)}.m3u8`);
      hls.attachMedia(video);
    } else {
      video.src = `/vod/${Math.floor(loadedStart)}.m3u8`;
      video.load();
    }
    if (play) playMedia(myGen);
  }

  function hlsEpoch() {
    if (!hls) return null;
    try {
      const date = hls.playingDate;
      if (date && !Number.isNaN(date.getTime())) return date.getTime() / 1000;
    } catch { /* not ready */ }
    return null;
  }

  function canReuse(target, isContinuous) {
    if (!ready || loadedStart == null) return false;
    if (!(target >= loadedStart && target < loadedStart + WINDOW)) return false;
    if (typeof isContinuous === 'function') {
      if (!isContinuous(loadedStart, target)) return false;
    }
    const cur = hlsEpoch() ?? (video.readyState >= 1 ? position() : lastEpoch);
    if (cur == null) return false;
    if (typeof isContinuous === 'function' && !isContinuous(cur, target)) return false;
    return true;
  }

  function reuse(target, play, isContinuous) {
    if (!canReuse(target, isContinuous)) return false;
    let cur = null;
    if (hls) {
      try {
        const date = hls.playingDate;
        if (date && !Number.isNaN(date.getTime())) cur = date.getTime() / 1000;
      } catch { /* fallback */ }
    } else if (typeof video.getStartDate === 'function') {
      try {
        const date = video.getStartDate();
        if (date && !Number.isNaN(date.getTime())) cur = date.getTime() / 1000 + video.currentTime;
      } catch { /* fallback */ }
    }
    if (cur == null) cur = lastEpoch;
    if (cur == null) return false;
    const nextTime = video.currentTime + (target - cur);
    if (!Number.isFinite(nextTime) || nextTime < 0) return false;
    if (Number.isFinite(video.duration) && nextTime > video.duration - 0.03) return false;
    setLoading(true);
    video.currentTime = nextTime;
    lastEpoch = target;
    if (hls && hlsStopped) {
      hlsStopped = false;
      stopRequested = false;
      try { hls.startLoad(nextTime); } catch { /* ignore */ }
    }
    if (play) playMedia(gen);
    return true;
  }

  function unload() {
    gen++;
    clearMedia();
    cb.onUnloaded?.();
  }

  function pause() {
    video.pause();
    stopTimeLoop();
    stopHlsIfPaused();
  }

  function play() {
    playMedia(gen);
  }

  function busy() {
    if (loadedStart == null) return false;
    if (loading || video.seeking) return true;
    if (video.readyState < 2) return true;
    if (fragLoads > 0) return true;
    if (!video.paused && video.readyState < 3) return true;
    if (lastFragAt && performance.now() - lastFragAt < 700 && !video.ended) return true;
    return false;
  }

  const onLoaded = () => onFrameReady();
  const onPlaying = () => {
    ready = true;
    setLoading(false);
    const epoch = position();
    if (epoch != null) lastEpoch = epoch;
    cb.onPlaying?.();
    startTimeLoop();
  };
  const onWaiting = () => {
    if (!video.paused) setLoading(true);
  };
  const onSeeking = () => setLoading(true);
  const onTimeUpdate = () => {
    if (video.paused) return;
    const epoch = position();
    if (epoch != null) {
      lastEpoch = epoch;
      cb.onTime?.(epoch);
    }
  };
  const onEnded = () => {
    stopTimeLoop();
    const epoch = position();
    cb.onEnded?.(epoch != null ? epoch : lastEpoch);
  };
  const onNativeError = () => {
    if (hls) return;
    if (!video.hasAttribute('src')) return;
    if (destroyed) return;
    setLoading(false);
    cb.onError?.();
  };
  const onPaused = () => {
    stopTimeLoop();
    stopHlsIfPaused();
  };

  video.addEventListener('loadeddata', onLoaded);
  video.addEventListener('canplay', onLoaded);
  video.addEventListener('seeked', onLoaded);
  video.addEventListener('playing', onPlaying);
  video.addEventListener('waiting', onWaiting);
  video.addEventListener('seeking', onSeeking);
  video.addEventListener('timeupdate', onTimeUpdate);
  video.addEventListener('ended', onEnded);
  video.addEventListener('error', onNativeError);
  video.addEventListener('pause', onPaused);

  return {
    load,
    unload,
    reuse,
    canReuse,
    pause,
    play,
    busy,
    position,
    isReady: () => ready,
    hasMedia: () => loadedStart != null,
    loadedStart: () => loadedStart,
    setRate(value) {
      rate = Number(value) || 1;
      video.playbackRate = rate;
    },
    getRate: () => rate,
    setMuted(value) {
      muted = Boolean(value);
      video.muted = muted;
    },
    isMuted: () => muted,
    setVolume(value) {
      volume = Math.min(1, Math.max(0, Number(value)));
      video.volume = volume;
    },
    getVolume: () => volume,
    destroy() {
      destroyed = true;
      gen++;
      clearMedia();
      video.removeEventListener('loadeddata', onLoaded);
      video.removeEventListener('canplay', onLoaded);
      video.removeEventListener('seeked', onLoaded);
      video.removeEventListener('playing', onPlaying);
      video.removeEventListener('waiting', onWaiting);
      video.removeEventListener('seeking', onSeeking);
      video.removeEventListener('timeupdate', onTimeUpdate);
      video.removeEventListener('ended', onEnded);
      video.removeEventListener('error', onNativeError);
      video.removeEventListener('pause', onPaused);
    },
  };
}

/**
 * Low-latency live player. SD uses a fragmented MP4 stream over MediaSource
 * (with a bounded fMP4 parse/append queue, live-edge playhead control and
 * reconnect/fallback), while HD uses low-latency HLS kept three segments back.
 * Falls back to the HLS path when MediaSource or the codec is unsupported.
 */
const MSE_ATTEMPTS = 3;
const MSE_BACKOFF_MS = 300;
const MSE_BACKOFF_MAX_MS = 4000;
const MSE_TARGET_LATENCY = 0.4;
const MSE_MAX_TARGET_LATENCY = 2.0;
const MSE_SEEK_MARGIN = 1.0;      // seek when this far beyond the target
const MSE_CALM_MS = 10000;        // without stalls, shrink the cushion
const MSE_START_TIMEOUT_MS = 10000; // no picture by then: use HLS instead

function parseCodecs(contentType) {
  const match = /codecs\s*=\s*"?([^";]+)"?/i.exec(contentType || '');
  return match ? match[1].trim() : '';
}

function joinBytes(parts) {
  let length = 0;
  for (const part of parts) length += part.length;
  const out = new Uint8Array(length);
  let offset = 0;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}

export function createLivePlayer(video, callbacks = {}) {
  const cb = callbacks;
  let hls = null;
  let gen = 0;
  let destroyed = false;
  let active = false;
  let muted = true;
  let ready = false;
  let mode = 'none';
  let mse = null;
  let mseAttempts = 0;
  let reconnectTimer = 0;

  function clearReconnect() {
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = 0;
    }
  }

  function resetElement() {
    video.playbackRate = 1;
    try {
      video.removeAttribute('src');
      video.load();
    } catch { /* ignore */ }
  }

  function closeSession(session) {
    if (!session) return;
    session.closed = true;
    if (session.controlTimer) {
      clearInterval(session.controlTimer);
      session.controlTimer = 0;
    }
    if (session.stableTimer) {
      clearTimeout(session.stableTimer);
      session.stableTimer = 0;
    }
    clearTimeout(session.startTimer);
    if (session.controller) {
      try { session.controller.abort(); } catch { /* ignore */ }
    }
    if (session.reader) {
      try {
        const cancel = session.reader.cancel();
        if (cancel && typeof cancel.catch === 'function') cancel.catch(() => {});
      } catch { /* ignore */ }
      session.reader = null;
    }
    if (session.sb) {
      session.sb.onupdateend = null;
      session.sb.onerror = null;
      session.sb = null;
    }
    if (session.ms) {
      try { session.ms.close(); } catch { /* ignore */ }
      session.ms = null;
    }
    if (session.url) {
      try { URL.revokeObjectURL(session.url); } catch { /* ignore */ }
      session.url = null;
    }
    if (mse === session) mse = null;
  }

  function teardownMse(reset) {
    const session = mse;
    mse = null;
    if (session) closeSession(session);
    if (reset) resetElement();
  }

  function teardownHls() {
    if (hls) {
      try { hls.destroy(); } catch { /* already gone */ }
      hls = null;
    }
  }

  function detach() {
    clearReconnect();
    teardownMse(false);
    teardownHls();
    resetElement();
  }

  function play() {
    if (!active || destroyed) return;
    if (mode === 'mse' && (!mse || !mse.attached)) return;
    const myGen = gen;
    const attempt = video.play();
    if (attempt && typeof attempt.catch === 'function') {
      attempt.catch((err) => {
        if (destroyed || !active || myGen !== gen) return;
        if (err && err.name === 'NotAllowedError' && !video.muted) {
          setMuted(true);
          cb.onMuteChange?.(true);
          const again = video.play();
          if (again && typeof again.catch === 'function') {
            again.catch((err2) => {
              if (destroyed || !active || myGen !== gen) return;
              if (err2 && err2.name !== 'AbortError' && err2.name !== 'NotAllowedError') {
                cb.onError?.('playback');
              }
            });
          }
        } else if (err && err.name !== 'AbortError' && err.name !== 'NotAllowedError'
          && err.name !== 'NotSupportedError') {
          cb.onError?.('playback');
        }
      });
    }
  }

  function startHls(quality, myGen) {
    if (myGen !== gen || destroyed || !active) return;
    const url = `/live/${quality}/index.m3u8`;
    video.playbackRate = 1;
    if (window.Hls && typeof window.Hls.isSupported === 'function' && window.Hls.isSupported()) {
      const retry = { maxNumRetry: 4, retryDelayMs: 1000, maxRetryDelayMs: 8000, backoff: 'linear' };
      const manifestRetry = { maxNumRetry: 2, retryDelayMs: 1000, maxRetryDelayMs: 4000, backoff: 'linear' };
      const instance = new window.Hls({
        lowLatencyMode: false,
        liveSyncDurationCount: quality === 'hd' ? 3 : 2,
        liveMaxLatencyDurationCount: 6,
        backBufferLength: 30,
        maxBufferLength: 30,
        maxMaxBufferLength: 60,
        manifestLoadPolicy: {
          default: {
            maxTimeToFirstByteMs: 15000,
            maxLoadTimeMs: 20000,
            timeoutRetry: manifestRetry,
            errorRetry: manifestRetry,
          },
        },
        playlistLoadPolicy: {
          default: {
            maxTimeToFirstByteMs: 18000,
            maxLoadTimeMs: 30000,
            timeoutRetry: retry,
            errorRetry: retry,
          },
        },
        fragLoadPolicy: {
          default: {
            maxTimeToFirstByteMs: 40000,
            maxLoadTimeMs: 60000,
            timeoutRetry: retry,
            errorRetry: retry,
          },
        },
      });
      hls = instance;
      instance.on(window.Hls.Events.ERROR, (_, data) => {
        if (myGen !== gen || destroyed || !active || hls !== instance) return;
        if (!data || !data.fatal) return;
        if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR) {
          try { instance.recoverMediaError(); return; } catch { /* fall through */ }
        }
        cb.onError?.(data.details || 'hls');
      });
      instance.on(window.Hls.Events.MANIFEST_PARSED, () => {
        if (myGen !== gen || destroyed || !active || hls !== instance) return;
        ready = true;
        cb.onReady?.();
      });
      instance.loadSource(url);
      instance.attachMedia(video);
    } else {
      video.src = url;
      video.load();
      ready = true;
      cb.onReady?.();
    }
    play();
  }

  function markReady(session, myGen) {
    if (session !== mse || session.closed || myGen !== gen || destroyed || !active) return;
    if (ready) return;
    ready = true;
    cb.onReady?.();
  }

  function fallbackHls(myGen) {
    if (myGen !== gen || destroyed || !active) return;
    if (mode === 'hls' && hls) return;
    mode = 'hls';
    ready = false;
    clearReconnect();
    teardownMse(true);
    startHls('sd', myGen);
  }

  function failMse(session, myGen, reason) {
    if (!session || session.closed || session.failed || session !== mse
      || myGen !== gen || destroyed || !active) return;
    session.failed = true;
    mseAttempts += 1;
    ready = false;
    teardownMse(true);
    if (mseAttempts >= MSE_ATTEMPTS) {
      fallbackHls(myGen);
      return;
    }
    const delay = Math.min(MSE_BACKOFF_MAX_MS,
      MSE_BACKOFF_MS * (2 ** (mseAttempts - 1)));
    clearReconnect();
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = 0;
      if (myGen !== gen || destroyed || !active || mode !== 'mse') return;
      startMse(myGen);
    }, delay);
  }

  function trimBuffer(session, aggressive) {
    const sb = session.sb;
    const ms = session.ms;
    if (!sb || !ms || ms.readyState !== 'open' || sb.updating) return false;
    let buffered;
    try { buffered = sb.buffered; } catch { return false; }
    if (!buffered.length) return false;
    const start = buffered.start(0);
    const end = buffered.end(buffered.length - 1);
    const cur = Number.isFinite(video.currentTime) ? video.currentTime : end;
    // Browser MSE may round a remove end forward to the next keyframe
    // boundary, so keep more than a GOP behind the playhead.
    const keepBehind = 4.0;
    let removeEnd = Math.max(start, cur - keepBehind);
    if (end - start > 10) {
      removeEnd = Math.max(removeEnd, end - 8);
    }
    if (aggressive && end - start > 6) {
      removeEnd = Math.max(removeEnd, end - 5);
    }
    if (removeEnd - start < 0.25) return false;
    try {
      sb.remove(start, removeEnd);
      return true;
    } catch {
      return false;
    }
  }

  function maybeStart(session) {
    if (session.started) return;
    let buffered;
    try { buffered = video.buffered; } catch { return; }
    if (!buffered.length) return;
    const start = buffered.start(buffered.length - 1);
    const end = buffered.end(buffered.length - 1);
    if (session.queue.length !== 0 && end - start <= 1.5) return;
    const target = Math.max(start, end - session.targetLatency);
    try { video.currentTime = target; } catch { try { video.currentTime = start; } catch { /* ignore */ } }
    session.started = true;
    play();
  }

  function pump(session) {
    if (session.closed || session !== mse || !session.sb) return;
    if (session.sb.updating) return;
    if (!session.queue.length) return;
    const data = session.queue.shift();
    session.queueBytes -= data.length;
    try {
      session.sb.appendBuffer(data);
      session.quotaRetries = 0;
    } catch (err) {
      if (err && (err.name === 'QuotaExceededError' || err.code === 22)
        && session.quotaRetries < 2) {
        session.quotaRetries += 1;
        session.queue.unshift(data);
        session.queueBytes += data.length;
        if (trimBuffer(session, true)) return;
      }
      failMse(session, session.gen, 'append');
    }
  }

  function onUpdateEnd(session) {
    if (session.closed || session !== mse) return;
    maybeStart(session);
    trimBuffer(session, false);
    pump(session);
  }

  function enqueue(session, data) {
    if (session.closed) return;
    session.queue.push(data);
    session.queueBytes += data.length;
    if (session.queueBytes > 8 * 1024 * 1024) {
      failMse(session, session.gen, 'queue');
      return;
    }
    pump(session);
  }

  function handleBox(session, type, box) {
    if (!session.initDone) {
      if (type === 'ftyp' || type === 'moov' || type === 'free') {
        session.initParts.push(box);
        if (type === 'moov') {
          session.initDone = true;
          const init = joinBytes(session.initParts);
          session.initParts = [];
          enqueue(session, init);
        }
      }
      return true;
    }
    if (type === 'moof') {
      session.pendingMoof = box;
    } else if (type === 'mdat' && session.pendingMoof) {
      const fragment = joinBytes([session.pendingMoof, box]);
      session.pendingMoof = null;
      enqueue(session, fragment);
      if (!session.stableTimer) {
        session.stableTimer = setTimeout(() => {
          session.stableTimer = 0;
          if (session === mse && !session.closed && active) mseAttempts = 0;
        }, 2000);
      }
    }
    return true;
  }

  function feedBytes(session, chunk) {
    const combined = new Uint8Array(session.pending.length + chunk.length);
    combined.set(session.pending);
    combined.set(chunk, session.pending.length);
    let pos = 0;
    while (pos + 8 <= combined.length) {
      const size32 = ((combined[pos] << 24) | (combined[pos + 1] << 16)
        | (combined[pos + 2] << 8) | combined[pos + 3]) >>> 0;
      const type = String.fromCharCode(combined[pos + 4], combined[pos + 5],
        combined[pos + 6], combined[pos + 7]);
      let size = size32;
      let header = 8;
      if (size32 === 1) {
        if (pos + 16 > combined.length) break;
        const hi = ((combined[pos + 8] << 24) | (combined[pos + 9] << 16)
          | (combined[pos + 10] << 8) | combined[pos + 11]) >>> 0;
        const lo = ((combined[pos + 12] << 24) | (combined[pos + 13] << 16)
          | (combined[pos + 14] << 8) | combined[pos + 15]) >>> 0;
        size = hi * 4294967296 + lo;
        header = 16;
      } else if (size32 === 0) {
        failMse(session, session.gen, 'box');
        return;
      }
      if (!Number.isFinite(size) || size < header) {
        failMse(session, session.gen, 'box');
        return;
      }
      if (pos + size > combined.length) break;
      const box = combined.slice(pos, pos + size);
      pos += size;
      if (!handleBox(session, type, box)) return;
    }
    session.pending = pos < combined.length ? combined.slice(pos) : new Uint8Array(0);
    if (session.pending.length > 16 * 1024 * 1024) {
      failMse(session, session.gen, 'box');
    }
  }

  async function readStream(session, response, myGen) {
    if (!response.body || typeof response.body.getReader !== 'function') {
      failMse(session, myGen, 'body');
      return;
    }
    let reader;
    try {
      reader = response.body.getReader();
    } catch {
      failMse(session, myGen, 'body');
      return;
    }
    session.reader = reader;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (session.closed || session !== mse || myGen !== gen || destroyed || !active) return;
        if (done) {
          failMse(session, myGen, 'ended');
          return;
        }
        if (value && value.length) {
          feedBytes(session, value);
          if (session.closed || session !== mse) return;
        }
      }
    } catch (err) {
      if (session.closed || session !== mse || myGen !== gen || destroyed || !active) return;
      if (err && err.name === 'AbortError') return;
      failMse(session, myGen, 'read');
    } finally {
      if (session.reader === reader) session.reader = null;
    }
  }

  function controlTick(session, myGen) {
    if (session.closed || session !== mse || myGen !== gen || destroyed || !active) return;
    let buffered;
    try { buffered = video.buffered; } catch { return; }
    if (!buffered.length) return;
    const t = Number(video.currentTime) || 0;
    let index = buffered.length - 1;
    for (let i = 0; i < buffered.length; i += 1) {
      if (t >= buffered.start(i) - 0.05 && t <= buffered.end(i) + 0.05) {
        index = i;
        break;
      }
    }
    const start = buffered.start(index);
    const end = buffered.end(index);
    if (!session.started) {
      maybeStart(session);
      return;
    }
    if (end <= start) return;
    if (video.paused && !video.ended) play();
    const delay = end - t;
    if (performance.now() - session.calmSince > MSE_CALM_MS) {
      session.calmSince = performance.now();
      session.targetLatency = Math.max(MSE_TARGET_LATENCY, session.targetLatency - 0.1);
    }
    if (delay > session.targetLatency + MSE_SEEK_MARGIN) {
      const target = Math.max(start, end - session.targetLatency);
      try { video.currentTime = target; } catch { /* ignore */ }
      video.playbackRate = 1;
      return;
    }
    const behind = delay - session.targetLatency;
    if (behind > 0.08) {
      video.playbackRate = Math.min(1.15, 1 + behind * 0.5);
    } else if (behind < -0.25) {
      video.playbackRate = 0.95;
    } else {
      video.playbackRate = 1;
    }
  }

  function startMse(myGen) {
    if (myGen !== gen || destroyed || !active) return;
    teardownMse(true);
    const MS = window.ManagedMediaSource || window.MediaSource;
    if (!MS || typeof MS.isTypeSupported !== 'function'
      || !window.URL || typeof URL.createObjectURL !== 'function') {
      fallbackHls(myGen);
      return;
    }
    const controller = new AbortController();
    const session = {
      gen: myGen,
      controller,
      MS,
      ms: null,
      url: null,
      sb: null,
      reader: null,
      queue: [],
      queueBytes: 0,
      pending: new Uint8Array(0),
      pendingMoof: null,
      initParts: [],
      initDone: false,
      started: false,
      attached: false,
      targetLatency: MSE_TARGET_LATENCY,
      calmSince: 0,
      closed: false,
      failed: false,
      controlTimer: 0,
      stableTimer: 0,
      quotaRetries: 0,
      codecs: '',
    };
    mse = session;
    fetch('/live/sd/stream.mp4', { signal: controller.signal, cache: 'no-store' })
      .then((response) => {
        if (myGen !== gen || destroyed || !active || mse !== session || session.closed) {
          try { response.body?.cancel(); } catch { /* ignore */ }
          return;
        }
        if (!response.ok) {
          failMse(session, myGen, `http ${response.status}`);
          return;
        }
        const codecs = parseCodecs(response.headers.get('content-type') || '');
        if (!codecs) {
          fallbackHls(myGen);
          return;
        }
        const mime = `video/mp4; codecs="${codecs}"`;
        if (!session.MS.isTypeSupported(mime)) {
          fallbackHls(myGen);
          return;
        }
        session.codecs = codecs;
        let ms;
        try {
          ms = new session.MS();
        } catch {
          fallbackHls(myGen);
          return;
        }
        session.ms = ms;
        let url;
        try {
          url = URL.createObjectURL(ms);
        } catch {
          fallbackHls(myGen);
          return;
        }
        session.url = url;
        session.startTimer = setTimeout(() => {
          if (session === mse && !session.closed && !session.started) fallbackHls(myGen);
        }, MSE_START_TIMEOUT_MS);
        ms.addEventListener('sourceopen', () => {
          if (session.closed || mse !== session || myGen !== gen
            || destroyed || !active || session.sb) return;
          try {
            const sb = ms.addSourceBuffer(mime);
            session.sb = sb;
            sb.addEventListener('updateend', () => onUpdateEnd(session));
            sb.addEventListener('error', () => failMse(session, myGen, 'sourcebuffer'));
            session.attached = true;
            markReady(session, myGen);
            session.controlTimer = setInterval(() => controlTick(session, myGen), 100);
            pump(session);
            play();
          } catch {
            fallbackHls(myGen);
          }
        });
        // iPhone Safari never opens a ManagedMediaSource without this.
        if (session.MS === window.ManagedMediaSource) video.disableRemotePlayback = true;
        video.src = url;
        readStream(session, response, myGen);
      })
      .catch((err) => {
        if (session.closed || session !== mse || myGen !== gen || destroyed || !active) return;
        if (err && err.name === 'AbortError') return;
        failMse(session, myGen, 'fetch');
      });
  }

  function load(quality) {
    if (destroyed) return;
    gen += 1;
    const myGen = gen;
    active = false;
    ready = false;
    mseAttempts = 0;
    detach();
    active = true;
    video.muted = muted;
    video.playbackRate = 1;
    const MS = window.ManagedMediaSource || window.MediaSource;
    if (quality === 'sd' && MS && typeof MS.isTypeSupported === 'function') {
      mode = 'mse';
      startMse(myGen);
    } else {
      mode = 'hls';
      startHls(quality, myGen);
    }
  }

  function setMuted(value) {
    muted = Boolean(value);
    video.muted = muted;
  }

  function unload() {
    gen += 1;
    active = false;
    ready = false;
    mode = 'none';
    detach();
  }

  function destroy() {
    destroyed = true;
    gen += 1;
    active = false;
    ready = false;
    mode = 'none';
    detach();
    video.removeEventListener('error', onNativeError);
    video.removeEventListener('waiting', onWaiting);
  }

  function onNativeError() {
    if (destroyed || !active) return;
    if (hls) return;
    if (mode === 'mse') {
      if (mse && !mse.closed) failMse(mse, gen, 'media');
      return;
    }
    cb.onError?.('native');
  }

  function onWaiting() {
    if (destroyed || !active || mode !== 'mse' || !mse || mse.closed) return;
    // Our own catch-up seeks also fire 'waiting'; only a dry buffer counts.
    if (!mse.started || video.seeking) return;
    mse.calmSince = performance.now();
    mse.targetLatency = Math.min(MSE_MAX_TARGET_LATENCY, mse.targetLatency + 0.25);
  }

  video.addEventListener('error', onNativeError);
  video.addEventListener('waiting', onWaiting);

  function syncTarget() {
    if (!active) return null;
    if (hls) {
      try {
        const pos = Number(hls.liveSyncPosition);
        if (Number.isFinite(pos)) return pos;
      } catch { /* not ready */ }
      return null;
    }
    if (mode === 'mse' && mse) {
      try {
        const buffered = video.buffered;
        if (buffered.length) {
          const start = buffered.start(buffered.length - 1);
          const end = buffered.end(buffered.length - 1);
          const target = Math.max(start, end - (mse.targetLatency || MSE_TARGET_LATENCY));
          if (Number.isFinite(target)) return target;
        }
      } catch { /* not ready */ }
      return null;
    }
    try {
      const ranges = video.seekable;
      if (ranges && ranges.length) {
        const edge = ranges.end(ranges.length - 1);
        if (Number.isFinite(edge) && edge > 0) return Math.max(0, edge - 4);
      }
    } catch { /* not ready */ }
    return null;
  }

  function seek(target) {
    if (!active || !Number.isFinite(target)) return;
    try {
      if (mode === 'mse') {
        const buffered = video.buffered;
        if (buffered && buffered.length) {
          const start = buffered.start(buffered.length - 1);
          const end = buffered.end(buffered.length - 1);
          const pos = Math.min(Math.max(target, start), Math.max(start, end - 0.01));
          video.currentTime = pos;
          return;
        }
      }
      video.currentTime = target;
    } catch { /* ignore */ }
  }

  return {
    load,
    play,
    unload,
    setMuted,
    seek,
    syncTarget,
    isMuted: () => muted,
    isActive: () => active,
    isReady: () => ready,
    destroy,
  };
}
