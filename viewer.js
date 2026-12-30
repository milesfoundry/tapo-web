import { mountTimeline, kindColor } from './timeline.js';
import { createPlayer, createLivePlayer } from './player.js';

const $ = (selector) => document.querySelector(selector);
const ZONE = 'Europe/London';
const DEBOUNCE = 280;
const SPEEDS = [0.5, 1, 2, 4, 8];

const video = $('#video');
const frame = $('#player-frame');
const playerRegion = $('#player-region');
const spinner = $('#spinner');
const spinnerText = $('#spinner-text');
const stateEl = $('#state');
const stateIcon = $('#state-icon');
const stateTitle = $('#state-title');
const stateDetail = $('#state-detail');
const stateRetry = $('#state-retry');
const gapBanner = $('#gap-banner');
const gapTitle = $('#gap-title');
const gapJump = $('#gap-jump');
const notice = $('#notice');
const noticeText = $('#notice-text');
const noticeRetry = $('#notice-retry');
const slowNotice = $('#slow-notice');
const controls = $('#controls');
const muteBtn = $('#mute');
const volumeInput = $('#volume');
const backBtn = $('#back10');
const playBtn = $('#play');
const forwardBtn = $('#forward10');
const speedBtn = $('#speed-btn');
const speedMenu = $('#speed-menu');
const speedWrap = speedMenu.parentElement;
const fullscreenBtn = $('#fullscreen');
const dateWrap = $('#date-wrap');
const dateBtn = $('#date-btn');
const dateLabel = $('#date-label');
const calendar = $('#calendar');
const calPrev = $('#cal-prev');
const calNext = $('#cal-next');
const calMonth = $('#cal-month');
const calGrid = $('#cal-grid');
const prevDayBtn = $('#prev-day');
const nextDayBtn = $('#next-day');
const prevEventBtn = $('#prev-event');
const nextEventBtn = $('#next-event');
const prevEventMobile = $('#prev-event-mobile');
const nextEventMobile = $('#next-event-mobile');
const filterBtn = $('#filter-btn');
const filterLabel = $('#filter-label');
const filterDot = $('#filter-dot');
const filterMenu = $('#filter-menu');
const downloadLink = $('#download');
const liveBtn = $('#live-btn');
const liveBtnDot = $('#live-btn-dot');
const liveControls = $('#live-controls');
const liveStatusEl = $('#live-status');
const liveQualityBtn = $('#live-quality');
const liveMuteBtn = $('#live-mute');
const liveFullscreenBtn = $('#live-fullscreen');
const eventsList = $('#events-list');
const eventsEmpty = $('#events-empty');
const eventsPane = $('#events-pane');
const timelinePane = $('#timeline-pane');
const timelineEl = $('#timeline');
const statusEl = $('#status');
const appEl = $('#app');

const icons = {
  play: playBtn.querySelector('.icon-play'),
  pause: playBtn.querySelector('.icon-pause'),
  volOn: muteBtn.querySelector('.icon-vol-on'),
  volOff: muteBtn.querySelector('.icon-vol-off'),
  expand: fullscreenBtn.querySelector('.icon-expand'),
  compress: fullscreenBtn.querySelector('.icon-compress'),
};
function setIconHidden(icon, hide) {
  if (!icon) return;
  if (hide) icon.setAttribute('hidden', '');
  else icon.removeAttribute('hidden');
}

const STATE_ICONS = {
  busy: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
  offline: '<svg viewBox="0 0 24 24"><path d="M2 2l20 20"/><path d="M8.5 16.5a5 5 0 0 1 7 0"/><path d="M5 12.9a10 10 0 0 1 5.2-2.8"/><path d="M19 12.9a10 10 0 0 0-4.3-2.6"/><path d="M12 20h.01"/></svg>',
  auth: '<svg viewBox="0 0 24 24"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>',
  api: '<svg viewBox="0 0 24 24"><path d="M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>',
  unreachable: '<svg viewBox="0 0 24 24"><path d="M2 2l20 20"/><path d="M8.5 16.5a5 5 0 0 1 7 0"/><path d="M5 12.9a10 10 0 0 1 5.2-2.8"/><path d="M19 12.9a10 10 0 0 0-4.3-2.6"/><path d="M12 20h.01"/></svg>',
  empty: '<svg viewBox="0 0 24 24"><path d="M3 3l18 18"/><rect x="2" y="6" width="15" height="12" rx="2"/><path d="M17 10l5-3v10l-5-3"/></svg>',
  missing: '<svg viewBox="0 0 24 24"><path d="M3 3l18 18"/><rect x="2" y="6" width="15" height="12" rx="2"/><path d="M17 10l5-3v10l-5-3"/></svg>',
  unavailable: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 8v4"/><path d="M12 16h.01"/></svg>',
};

const ERROR_COPY = {
  busy: { icon: 'busy', title: 'Camera is busy', detail: 'Another stream is using the camera. Try again shortly.' },
  offline: { icon: 'offline', title: 'Camera is offline', detail: 'The camera is not responding.' },
  auth: { icon: 'auth', title: 'Camera login failed', detail: 'The camera rejected the saved login.' },
  api: { icon: 'api', title: 'Camera refused the request', detail: 'The camera could not provide this recording.' },
  superseded: { icon: 'api', title: 'Request replaced', detail: 'A newer seek replaced this one.' },
  missing: { icon: 'missing', title: 'No footage here', detail: 'Nothing was recorded at this time.' },
  unreachable: { icon: 'unreachable', title: 'Viewer unavailable', detail: 'The viewer service did not respond. Try again shortly.' },
  unavailable: { icon: 'unavailable', title: 'Clip unavailable', detail: 'The recording could not be loaded.' },
  empty: { icon: 'empty', title: 'Nothing recorded', detail: 'No footage was found on this day.' },
};

function iconSvg(path) {
  return `<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${path}</svg>`;
}

const KIND_ICONS = {
  person: iconSvg('<circle cx="12" cy="8" r="3.2"/><path d="M5.5 20a6.5 6.5 0 0 1 13 0"/>'),
  person_ai: iconSvg('<circle cx="12" cy="8" r="3.2"/><path d="M5.5 20a6.5 6.5 0 0 1 13 0"/>'),
  motion: iconSvg('<path d="M3 12h3l2.5-6 4 12 2.5-6H21"/>'),
  line_crossing: iconSvg('<path d="M4 20L20 4"/><path d="M14 4h6v6"/><path d="M4 14v6h6"/>'),
  vehicle: iconSvg('<path d="M5 16h14"/><path d="M6 16l1.5-5h9L18 16"/><circle cx="8" cy="17" r="1.5"/><circle cx="16" cy="17" r="1.5"/>'),
  pet: iconSvg('<circle cx="7" cy="9" r="1.6"/><circle cx="12" cy="7" r="1.6"/><circle cx="17" cy="9" r="1.6"/><path d="M7 16.5c0-3 2.2-5 5-5s5 2 5 5-2 3.5-5 3.5-5-.5-5-3.5z"/>'),
  face: iconSvg('<circle cx="12" cy="12" r="8"/><path d="M9 10h.01"/><path d="M15 10h.01"/><path d="M8.5 14.5a4.5 4.5 0 0 0 7 0"/>'),
  marker: iconSvg('<path d="M12 21s6-5.2 6-10a6 6 0 1 0-12 0c0 4.8 6 10 6 10z"/><circle cx="12" cy="11" r="2"/>'),
  unknown: iconSvg('<circle cx="12" cy="12" r="8"/><path d="M12 16h.01"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 .8-1 1.7"/>'),
};

const MARKER_ICONS = {
  bell: iconSvg('<path d="M18 16H6l1.5-2.5V10a4.5 4.5 0 0 1 9 0v3.5z"/><path d="M10 19a2 2 0 0 0 4 0"/>'),
  door: iconSvg('<path d="M6 21V4h12v17"/><path d="M3 21h18"/><circle cx="15" cy="12" r="1"/>'),
  sensor: iconSvg('<circle cx="12" cy="12" r="2.5"/><path d="M7.5 7.5a6.4 6.4 0 0 0 0 9"/><path d="M16.5 16.5a6.4 6.4 0 0 0 0-9"/>'),
  marker: iconSvg('<path d="M12 21s6-5.2 6-10a6 6 0 1 0-12 0c0 4.8 6 10 6 10z"/><circle cx="12" cy="11" r="2"/>'),
};

function kindLabel(kind) {
  return String(kind || 'unknown')
    .replaceAll('_', ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}
function kindSvg(kind) {
  return KIND_ICONS[kind] || KIND_ICONS.unknown;
}
function markerSvg(icon) {
  return MARKER_ICONS[icon] || MARKER_ICONS.marker;
}
function markerLabel(event) {
  return event.label ? event.label : 'Marker';
}
function parseEvent(raw) {
  const marker = Boolean(raw.marker) || raw.kind === 'marker';
  const start = Number(raw.start);
  const end = Number(raw.end);
  return {
    start,
    end: Number.isFinite(end) ? end : start,
    kind: marker ? 'marker' : String(raw.kind || 'unknown'),
    marker,
    unavailable: !marker && Boolean(raw.unavailable),
    label: marker && typeof raw.label === 'string' ? raw.label : '',
    icon: marker && typeof raw.icon === 'string' ? raw.icon : 'marker',
  };
}
function validEvent(event) {
  return Number.isFinite(event.start) && Number.isFinite(event.end)
    && (event.marker ? event.end >= event.start : event.end > event.start);
}
function eventsSignature(events) {
  return JSON.stringify(events.map((event) => [
    event.start, event.end, event.kind, event.marker ? 1 : 0, event.unavailable ? 1 : 0,
    event.label, event.icon,
  ]));
}

const dateTimeFmt = new Intl.DateTimeFormat('en-GB', {
  timeZone: ZONE, hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});
const dateFmt = new Intl.DateTimeFormat('en-GB', {
  timeZone: ZONE, weekday: 'long', day: 'numeric', month: 'long', year: 'numeric',
});
const shortDateFmt = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'UTC', weekday: 'short', day: 'numeric', month: 'short',
});
const monthFmt = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'UTC', month: 'long', year: 'numeric',
});

function formatClock(epoch, withSeconds = true) {
  const date = new Date((epoch + (day.correction || 0)) * 1000);
  if (!withSeconds) {
    return new Intl.DateTimeFormat('en-GB', {
      timeZone: ZONE, hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    }).format(date);
  }
  return dateTimeFmt.format(date);
}
function friendlyDate(dateStr) {
  return dateFmt.format(new Date(`${dateStr}T12:00:00Z`));
}
function dateLabelFor(dateStr) {
  const today = todayLondon();
  if (dateStr === today) return 'Today';
  if (dateStr === shiftDate(today, -1)) return 'Yesterday';
  return shortDateFmt.format(new Date(`${dateStr}T12:00:00Z`));
}
function formatDuration(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  if (s < 3600) {
    const m = Math.floor(s / 60);
    const rest = s % 60;
    return rest ? `${m}m ${rest}s` : `${m}m`;
  }
  const h = Math.floor(s / 3600);
  const m = Math.round((s % 3600) / 60);
  return m ? `${h}h ${m}m` : `${h}h`;
}
function validDate(text) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(text || '')) return false;
  const [y, m, d] = text.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
}
function todayLondon() {
  return new Date().toLocaleDateString('sv-SE', { timeZone: ZONE });
}
function shiftDate(text, delta) {
  const [y, m, d] = text.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d + delta)).toISOString().slice(0, 10);
}

// Application state

let day = { start: 0, end: 1, spans: [], events: [], correction: 0, error: null, retry: null, updated: null };
let dayLoaded = false;
let now = 0;
let playing = false;
let scrubbing = false;
let loadingDay = false;
let playerLoading = false;
let blockingState = false;
let retryAction = null;
let gapVisible = false;
let gapTarget = null;
let gapResumePlay = false;
let mediaTarget = null;
let dayGen = 0;
let dayController = null;
let seekTimer = null;
let currentDate = '';
let availableDays = [];
let currentFilter = '';
let calendarMonth = '';
let calendarOpen = false;
let filterMenuOpen = false;
let allEvents = [];
let visibleEvents = [];
let activeTab = 'timeline';
let speed = 1;
let muted = false;
let volume = 1;
let lastUiPlaying = false;
let controlsIdleTimer = 0;
let speedMenuOpen = false;
let suppressVideoClick = false;
let fullscreenFallbackActive = false;
let failureLock = false;
let cardByEvent = new Map();
let pendingUrls = new Set();
let thumbGeneration = 0;
let thumbStartedGen = -1;
let thumbJobs = [];
let thumbRunning = false;
let thumbAbort = null;
let currentThumbJobs = [];
let lastPlaybackFloor = -1;
let waitingActive = false;
let slowTimer = 0;
let slowChecking = false;
let slowWatchGen = 0;
let markerSig = '';
let markerController = null;
const MARKER_POLL_MS = 10000;

// Live view state
let liveMode = false;
let liveQuality = 'sd';
let livePending = false;
let liveSuspended = false;
let liveBlocked = false;
let liveRetrying = false;
let liveHideTimer = 0;
let liveClockTimer = 0;
let liveWatchTimer = 0;
let liveRetryTimer = 0;
let liveAbort = null;
let liveWatch = null;
let liveGen = 0;
const LIVE_HIDDEN_MS = ((Number(new URLSearchParams(location.search).get('livehidden')) || 15) * 1000);

const player = createPlayer(video, {
  onTime(epoch) {
    if (liveMode || scrubbing || !dayLoaded || !playing) return;
    const t = Number(epoch);
    if (!Number.isFinite(t)) return;
    timeline.setTime(t, { reveal: false });
    const floored = clampTime(t);
    if (floored !== now) {
      now = floored;
      updateNowUI();
    }
  },
  onLoading(value) {
    if (liveMode) return;
    playerLoading = Boolean(value);
    updateSpinner();
    if (playerLoading && dayLoaded) beginWaitingWatch();
    else if (!playerLoading) endWaitingWatch();
  },
  onPlaying() {
    if (liveMode || !dayLoaded) return;
    playing = true;
    muted = player.isMuted();
    updateMuteUI();
    updateTransportUI();
    updateSpinner();
    gapResumePlay = false;
    setStatus('');
  },
  onFrame() {
    if (liveMode || !dayLoaded) return;
    updateSpinner();
    if (!video.paused) {
      const epoch = player.position();
      if (epoch != null) timeline.setTime(epoch, { reveal: false });
    }
  },
  onEnded(epoch) {
    if (liveMode || !dayLoaded) return;
    continueAfterPlaylist(epoch);
  },
  onError() {
    if (liveMode) return;
    handlePlaybackFailure();
  },
  onMuteChange(value) {
    if (liveMode) return;
    muted = Boolean(value);
    updateMuteUI();
  },
  onPlayError() {
    if (liveMode || !dayLoaded) return;
    playing = false;
    updateTransportUI();
    updateSpinner();
  },
  onUnloaded() {
    if (liveMode) return;
    playerLoading = false;
    updateSpinner();
  },
});

const live = createLivePlayer(video, {
  onReady() {
    if (!liveMode) return;
    updateLiveMuteUI();
  },
  onMuteChange() {
    if (!liveMode) return;
    updateLiveMuteUI();
  },
  onError() {
    if (!liveMode) return;
    recoverLive();
  },
});

const timeline = mountTimeline(timelineEl, {
  onDragStart() {
    if (liveMode) {
      leaveLive();
      playing = true;
      updateTransportUI();
    }
    if (!dayLoaded) return;
    clearTimeout(seekTimer);
    seekTimer = null;
    scrubbing = true;
    abortThumb();
    player.pause();
  },
  onScrub(t) {
    previewScrub(t);
  },
  onCommit(t) {
    commitTimeline(t);
  },
  onMarker(event) {
    selectMarker(event);
  },
});
timeline.setLoading(true);
timeline.setData({ start: 0, end: 1, spans: [], events: [], correction: 0 });
timeline.setTime(0, { follow: false });

function setStatus(text) {
  statusEl.textContent = text;
}

function clampTime(t) {
  if (!dayLoaded && !(day.end > day.start)) return 0;
  const value = Number.isFinite(Number(t)) ? Number(t) : day.start;
  return Math.min(day.end - 1, Math.max(day.start, Math.floor(value)));
}
function spanAt(t) {
  return day.spans.find(([a, b]) => a <= t && t < b) || null;
}
function isContinuous(a, b) {
  const span = spanAt(a);
  if (!span) return false;
  return b >= span[0] && b < span[1];
}
function nearestFootage(t) {
  let previous = null;
  let next = null;
  for (const [a, b] of day.spans) {
    if (b <= t) previous = [a, b];
    if (a > t && !next) next = [a, b];
  }
  const prevTime = previous ? Math.max(previous[0], previous[1] - 1) : null;
  const nextTime = next ? next[0] : null;
  if (prevTime == null && nextTime == null) return null;
  if (prevTime == null) return nextTime;
  if (nextTime == null) return prevTime;
  return (nextTime - t) <= (t - prevTime) ? nextTime : prevTime;
}
function activeEvent() {
  return visibleEvents.find((event) => event.start <= now && now < event.end) || null;
}
function findPrevEvent(t) {
  let found = null;
  for (const event of visibleEvents) {
    if (event.start < t) found = event;
    else break;
  }
  return found;
}
function findNextEvent(t) {
  for (const event of visibleEvents) {
    if (event.start > t) return event;
  }
  return null;
}

function updateSpinner() {
  const show = !liveMode && (loadingDay || playerLoading) && !blockingState && !gapVisible;
  spinner.hidden = !show;
  spinnerText.textContent = loadingDay ? 'Reading the SD card…' : 'Loading…';
}

function showState(iconKey, title, detail, retry = null, retryLabel = 'Retry') {
  const copy = ERROR_COPY[iconKey] || ERROR_COPY.unavailable;
  stateIcon.innerHTML = STATE_ICONS[copy.icon] || STATE_ICONS.unavailable;
  stateTitle.textContent = title;
  stateDetail.textContent = detail;
  retryAction = retry;
  stateRetry.textContent = retryLabel;
  stateRetry.hidden = typeof retry !== 'function';
  stateEl.hidden = false;
  blockingState = true;
  gapVisible = false;
  gapBanner.hidden = true;
  updateSpinner();
  updateTransportUI();
}

function hideState() {
  stateEl.hidden = true;
  blockingState = false;
  retryAction = null;
  updateSpinner();
}

function showNotice(text, retry) {
  noticeText.textContent = text;
  retryAction = null;
  notice.dataset.hasRetry = retry ? '1' : '';
  noticeRetry.hidden = !retry;
  noticeRetry.onclick = retry || null;
  notice.hidden = false;
}

function hideNotice() {
  notice.hidden = true;
  noticeRetry.onclick = null;
}

function updateTransportUI() {
  const canSeek = dayLoaded && day.spans.length > 0 && !loadingDay && !blockingState;
  const inFootage = dayLoaded && Boolean(spanAt(now));
  const videoActive = !video.paused && !video.ended;
  playBtn.disabled = !canSeek || !inFootage;
  const available = !playBtn.disabled;
  playBtn.setAttribute('aria-label', videoActive ? 'Pause' : 'Play');
  playBtn.title = videoActive ? 'Pause (space)' : 'Play (space)';
  setIconHidden(icons.play, videoActive);
  setIconHidden(icons.pause, !videoActive);
  backBtn.disabled = !canSeek;
  forwardBtn.disabled = !canSeek;
  const eventBase = liveMode ? clampTime(liveWallNow()) : now;
  const hasPrev = dayLoaded && Boolean(findPrevEvent(eventBase));
  const hasNext = dayLoaded && Boolean(findNextEvent(eventBase));
  prevEventBtn.disabled = !hasPrev;
  nextEventBtn.disabled = !hasNext;
  if (prevEventMobile) prevEventMobile.disabled = !hasPrev;
  if (nextEventMobile) nextEventMobile.disabled = !hasNext;
  if (available && videoActive) {
    if (!lastUiPlaying) {
      lastUiPlaying = true;
      showControls();
    }
  } else if (!videoActive) {
    lastUiPlaying = false;
    clearTimeout(controlsIdleTimer);
    controlsIdleTimer = 0;
    controls.classList.remove('idle');
  }
  updateMuteUI();
}

function updateMuteUI() {
  const off = muted || volume === 0;
  setIconHidden(icons.volOn, off);
  setIconHidden(icons.volOff, !off);
  muteBtn.setAttribute('aria-label', off ? 'Unmute' : 'Mute');
  muteBtn.title = off ? 'Unmute (m)' : 'Mute (m)';
  volumeInput.hidden = muted;
  volumeInput.value = String(volume);
  volumeInput.setAttribute('aria-valuetext', `${Math.round(volume * 100)}%`);
}

function updateActiveCard() {
  const active = activeEvent();
  for (const [event, card] of cardByEvent) {
    if (event === active) card.setAttribute('aria-current', 'true');
    else card.removeAttribute('aria-current');
  }
}

function updateDownload() {
  const span = spanAt(now);
  const event = activeEvent();
  if (!dayLoaded || !span) {
    downloadLink.removeAttribute('href');
    downloadLink.setAttribute('aria-disabled', 'true');
    downloadLink.tabIndex = -1;
    return;
  }
  let from = now;
  let to = Math.min(span[1], now + 60);
  if (event) {
    from = event.start;
    to = Math.min(event.end, event.start + 600);
  }
  if (!(to > from)) {
    from = Math.max(span[0], span[1] - 60);
    to = span[1];
  }
  if (to > from) {
    downloadLink.href = `/download/${Math.floor(from)}/${Math.floor(to)}`;
    downloadLink.setAttribute('aria-disabled', 'false');
    downloadLink.tabIndex = 0;
  } else {
    downloadLink.removeAttribute('href');
    downloadLink.setAttribute('aria-disabled', 'true');
    downloadLink.tabIndex = -1;
  }
}

function updateNowUI() {
  if (!dayLoaded) {
    gapVisible = false;
    gapBanner.hidden = true;
    updateTransportUI();
    updateSpinner();
    return;
  }
  const span = spanAt(now);
  const inFootage = Boolean(span);
  const showGap = !inFootage && dayLoaded && !loadingDay && !blockingState;
  gapVisible = showGap;
  gapBanner.hidden = !showGap;
  if (showGap) {
    gapTarget = nearestFootage(now);
    gapTitle.textContent = `No recording at ${formatClock(now)}`;
    if (gapTarget != null) {
      gapJump.disabled = false;
      gapJump.textContent = `Jump to ${formatClock(gapTarget)}`;
    } else {
      gapJump.disabled = true;
      gapJump.textContent = 'No footage nearby';
    }
  } else {
    gapTarget = null;
  }
  updateDownload();
  updateActiveCard();
  updateTransportUI();
  updateSpinner();
}

function showControls() {
  controls.classList.remove('idle');
  clearTimeout(controlsIdleTimer);
  controlsIdleTimer = 0;
  if (playing && !speedMenuOpen && !controls.contains(document.activeElement)) {
    controlsIdleTimer = window.setTimeout(() => {
      controlsIdleTimer = 0;
      if (playing && !speedMenuOpen && !controls.contains(document.activeElement)) {
        controls.classList.add('idle');
      }
    }, 3000);
  }
}

function setTab(tab) {
  activeTab = tab === 'events' ? 'events' : 'timeline';
  appEl.dataset.tab = activeTab;
  for (const button of document.querySelectorAll('.tab[data-tab]')) {
    button.setAttribute('aria-selected', String(button.dataset.tab === activeTab));
  }
  timelinePane.hidden = activeTab !== 'timeline';
  eventsPane.hidden = activeTab !== 'events';
  requestAnimationFrame(fitFrame);
  if (activeTab === 'events') {
    kickThumbs();
  }
}

function fitFrame() {
  if (!frame || !playerRegion) return;
  const portraitPhone = window.matchMedia('(max-width: 899px) and (orientation: portrait)').matches;
  if (portraitPhone) {
    frame.style.width = '';
    frame.style.height = '';
    return;
  }
  const rect = playerRegion.getBoundingClientRect();
  const style = getComputedStyle(playerRegion);
  const padX = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
  const padY = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
  const availW = Math.max(0, rect.width - padX);
  const availH = Math.max(0, rect.height - padY);
  const ratio = 16 / 9;
  if (availW <= 0 || availH <= 0) return;
  let w = Math.min(availW, availH * ratio);
  let h = w / ratio;
  if (h > availH) { h = availH; w = h * ratio; }
  frame.style.width = `${Math.floor(w)}px`;
  frame.style.height = `${Math.floor(h)}px`;
}

function clearEvents() {
  thumbGeneration++;
  abortThumb();
  currentThumbJobs = [];
  thumbStartedGen = -1;
  thumbJobs = [];
  for (const url of pendingUrls) URL.revokeObjectURL(url);
  pendingUrls.clear();
  cardByEvent = new Map();
  eventsList.replaceChildren();
  eventsEmpty.hidden = true;
}

function renderFilterMenu() {
  const kinds = [...new Set(day.events.map((event) => event.kind).filter(Boolean))].sort();
  const options = [{ value: '', label: 'All types' }, ...kinds.map((kind) => ({ value: kind, label: kindLabel(kind) }))];
  filterMenu.replaceChildren();
  for (const option of options) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'filter-option';
    button.setAttribute('role', 'menuitemradio');
    button.dataset.value = option.value;
    button.setAttribute('aria-checked', String(currentFilter === option.value));
    button.textContent = option.label;
    button.addEventListener('click', (event) => {
      applyFilter(option.value);
      closeFilterMenu();
      if (event.detail > 0) button.blur();
    });
    filterMenu.append(button);
  }
}

function updateFilterUI() {
  const label = currentFilter ? kindLabel(currentFilter) : 'All types';
  filterLabel.textContent = label;
  filterDot.hidden = !currentFilter;
  filterBtn.setAttribute('aria-label', `Event type filter: ${label}`);
  filterBtn.title = `Event type: ${label}`;
  for (const option of filterMenu.querySelectorAll('.filter-option')) {
    option.setAttribute('aria-checked', String(option.dataset.value === currentFilter));
  }
}

function openFilterMenu() {
  if (filterMenuOpen) return;
  filterMenuOpen = true;
  filterMenu.hidden = false;
  filterBtn.setAttribute('aria-expanded', 'true');
  updateFilterUI();
  renderFilterMenu();
  const checked = filterMenu.querySelector('[aria-checked="true"]') || filterMenu.querySelector('.filter-option');
  if (checked) checked.focus();
}

function closeFilterMenu(returnFocus = false) {
  if (!filterMenuOpen) return;
  filterMenuOpen = false;
  filterMenu.hidden = true;
  filterBtn.setAttribute('aria-expanded', 'false');
  if (returnFocus) filterBtn.focus();
}

function populateFilter() {
  const kinds = [...new Set(day.events.map((event) => event.kind).filter(Boolean))].sort();
  if (currentFilter && !kinds.includes(currentFilter)) currentFilter = '';
  renderFilterMenu();
  updateFilterUI();
}

function applyFilter(value) {
  currentFilter = value || '';
  visibleEvents = allEvents.filter((event) => !currentFilter || event.kind === currentFilter);
  updateFilterUI();
  timeline.setEvents(visibleEvents);
  renderEvents();
  updateNowUI();
  kickThumbs();
}

function renderEvents() {
  thumbGeneration++;
  abortThumb();
  thumbStartedGen = -1;
  thumbJobs = [];
  for (const url of pendingUrls) URL.revokeObjectURL(url);
  pendingUrls.clear();
  cardByEvent = new Map();
  eventsList.replaceChildren();
  const rows = visibleEvents.slice().sort((a, b) => b.start - a.start);
  eventsEmpty.hidden = rows.length > 0;
  eventsEmpty.textContent = allEvents.length ? 'No events of this type' : 'No events on this day';
  const jobs = [];
  for (const event of rows) {
    const card = document.createElement('button');
    card.type = 'button';
    card.dataset.start = String(event.start);
    if (event.marker) {
      card.className = 'event-card is-marker';
      card.dataset.kind = 'marker';
      card.setAttribute('aria-label', `${markerLabel(event)} marker at ${formatClock(event.start)}`);
      card.innerHTML = `
        <span class="event-thumb marker-thumb">
          <span class="thumb-placeholder marker-glyph">${markerSvg(event.icon)}</span>
        </span>
        <span class="event-meta">
          <span class="event-title">
            <span class="event-dot"></span>
            <span class="event-icon">${markerSvg(event.icon)}</span>
            <span class="event-kind"></span>
          </span>
          <span class="event-sub">
            <span class="event-time">${formatClock(event.start)}</span>
            <span class="event-duration">Marker</span>
          </span>
        </span>`;
      card.querySelector('.event-kind').textContent = markerLabel(event);
      card.addEventListener('click', (e) => {
        if (e.detail > 0) card.blur();
        selectMarker(event);
      });
      eventsList.append(card);
      cardByEvent.set(event, card);
      continue;
    }
    const unavailable = Boolean(event.unavailable);
    card.className = unavailable ? 'event-card is-unavailable' : 'event-card';
    card.dataset.kind = event.kind;
    if (unavailable) card.dataset.unavailable = 'true';
    const label = `${kindLabel(event.kind)} event at ${formatClock(event.start)}, ${formatDuration(event.end - event.start)}${unavailable ? ', unavailable' : ''}`;
    card.setAttribute('aria-label', label);
    card.innerHTML = `
      <span class="event-thumb">
        <span class="thumb-placeholder">${kindSvg(event.kind)}</span>
        ${unavailable ? '' : '<img alt="" decoding="async">'}
      </span>
      <span class="event-meta">
        <span class="event-title">
          <span class="event-dot" style="background:${kindColor(event.kind)}"></span>
          <span class="event-icon">${kindSvg(event.kind)}</span>
          <span class="event-kind"></span>
          ${unavailable ? '<span class="event-unavailable">Unavailable</span>' : ''}
        </span>
        <span class="event-sub">
          <span class="event-time">${formatClock(event.start)}</span>
          <span class="event-duration">${formatDuration(event.end - event.start)}</span>
        </span>
      </span>`;
    card.querySelector('.event-kind').textContent = kindLabel(event.kind);
    const thumb = card.querySelector('img');
    const placeholder = card.querySelector('.thumb-placeholder');
    card.addEventListener('click', (e) => {
      if (e.detail > 0) card.blur();
      selectEvent(event);
    });
    eventsList.append(card);
    cardByEvent.set(event, card);
    if (!unavailable) jobs.push({ event, img: thumb, placeholder, gen: thumbGeneration });
  }
  currentThumbJobs = jobs;
  updateActiveCard();
}

function selectEvent(event) {
  gapResumePlay = false;
  playing = true;
  updateNowUI();
  updateTransportUI();
  const card = cardByEvent.get(event);
  if (card && activeTab === 'events') card.scrollIntoView({ block: 'nearest' });
  scheduleSeek(event.start, { play: true, reveal: true, syncTimeline: true, delay: DEBOUNCE });
}

function selectMarker(event) {
  gapResumePlay = false;
  playing = true;
  updateNowUI();
  updateTransportUI();
  const card = cardByEvent.get(event);
  if (card && activeTab === 'events') card.scrollIntoView({ block: 'nearest' });
  scheduleSeek(event.start - 10, { play: true, reveal: true, syncTimeline: true, delay: DEBOUNCE });
}

function sleep(ms) {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}
function abortThumb() {
  if (thumbAbort) {
    try { thumbAbort.abort(); } catch { /* ignore */ }
    thumbAbort = null;
  }
}

function thumbsAllowed() {
  if (!dayLoaded || loadingDay || blockingState || scrubbing || seekTimer !== null) return false;
  if (player.busy()) return false;
  return true;
}

function kickThumbs() {
  if (thumbStartedGen !== thumbGeneration) {
    thumbStartedGen = thumbGeneration;
    thumbJobs = currentThumbJobs.filter((job) => job.gen === thumbGeneration);
  }
  if (thumbJobs.length === 0) return;
  if (!thumbRunning) pumpThumbs();
}

async function pumpThumbs() {
  if (thumbRunning) return;
  thumbRunning = true;
  try {
    while (thumbJobs.length) {
      const job = thumbJobs.shift();
      if (!job || job.gen !== thumbGeneration) continue;
      while (job.gen === thumbGeneration && !thumbsAllowed()) {
        await sleep(200);
      }
      if (job.gen !== thumbGeneration) continue;
      let done = false;
      for (let attempt = 0; attempt < 4 && !done && job.gen === thumbGeneration; attempt++) {
        while (job.gen === thumbGeneration && !thumbsAllowed()) {
          await sleep(200);
        }
        if (job.gen !== thumbGeneration) break;
        const controller = new AbortController();
        thumbAbort = controller;
        let response = null;
        let aborted = false;
        try {
          response = await fetch(`/thumb/${job.event.start}`, {
            signal: controller.signal,
            headers: { Accept: 'image/jpeg' },
          });
        } catch {
          aborted = controller.signal.aborted;
          response = null;
        } finally {
          if (thumbAbort === controller) thumbAbort = null;
        }
        if (aborted) {
          if (job.gen === thumbGeneration) thumbJobs.unshift(job);
          done = true;
          break;
        }
        if (job.gen !== thumbGeneration) break;
        if (response && response.ok) {
          let blob = null;
          try { blob = await response.blob(); } catch { blob = null; }
          if (job.gen !== thumbGeneration) break;
          if (blob) {
            const url = URL.createObjectURL(blob);
            pendingUrls.add(url);
            job.img.onload = () => {
              URL.revokeObjectURL(url);
              pendingUrls.delete(url);
              job.img.classList.add('loaded');
              job.placeholder?.classList.add('hidden');
            };
            job.img.onerror = () => {
              URL.revokeObjectURL(url);
              pendingUrls.delete(url);
            };
            job.img.src = url;
            done = true;
          }
          break;
        }
        if (response && response.status === 404) break;
        let retrySeconds = 2;
        if (response) {
          const retryAfter = Number(response.headers.get('Retry-After'));
          if (Number.isFinite(retryAfter) && retryAfter > 0) retrySeconds = Math.min(15, retryAfter);
        }
        await sleep(retrySeconds * 1000);
      }
    }
  } finally {
    thumbRunning = false;
    if (thumbJobs.length > 0 && thumbJobs.some((job) => job.gen === thumbGeneration && !job.img?.classList.contains('loaded'))) {
      pumpThumbs();
    }
  }
}

function previewScrub(t) {
  if (!dayLoaded) return;
  scrubbing = true;
  abortThumb();
  if (playing) player.pause();
  now = clampTime(t);
  updateNowUI();
}

function commitTimeline(t) {
  const wasLive = liveMode;
  scrubbing = false;
  if (!dayLoaded) return;
  const target = clampTime(t);
  now = target;
  updateNowUI();
  scheduleSeek(target, { play: wasLive || playing, reveal: false, syncTimeline: false, delay: DEBOUNCE });
}

function scheduleSeek(target, options = {}) {
  if (liveMode) leaveLive();
  if (!dayLoaded) return;
  const play = options.play !== undefined ? Boolean(options.play) : playing;
  const delay = options.delay !== undefined ? options.delay : DEBOUNCE;
  const reveal = Boolean(options.reveal);
  const syncTimeline = options.syncTimeline !== false;
  const targetTime = clampTime(target);
  clearTimeout(seekTimer);
  seekTimer = null;
  abortThumb();
  now = targetTime;
  const wasPlaying = playing;
  playing = play;
  if (syncTimeline) timeline.setTime(now, { reveal, follow: !reveal ? false : true });
  if (video.hasAttribute('src') || player.hasMedia()) {
    player.pause();
  }
  if (!spanAt(now)) {
    // Dropped into a gap: stop immediately, keep the last play intent for the snap button.
    gapResumePlay = wasPlaying || play;
    playing = false;
    player.unload();
    mediaTarget = null;
    hideState();
    updateNowUI();
    updateTransportUI();
    updateSpinner();
    return;
  }
  gapResumePlay = false;
  updateNowUI();
  updateTransportUI();
  const gen = dayGen;
  const run = () => {
    seekTimer = null;
    if (gen !== dayGen || !dayLoaded) return;
    applySeek(targetTime, play);
  };
  if (delay <= 0) run();
  else seekTimer = window.setTimeout(run, delay);
}

function applySeek(target, play) {
  if (!dayLoaded) return;
  const targetTime = clampTime(target);
  now = targetTime;
  if (!spanAt(targetTime)) {
    scheduleSeek(targetTime, { play, delay: 0, syncTimeline: false });
    return;
  }
  hideState();
  updateNowUI();
  updateTransportUI();
  if (player.reuse(targetTime, play, isContinuous)) {
    mediaTarget = targetTime;
    updateSpinner();
    return;
  }
  mediaTarget = targetTime;
  player.load(targetTime, play);
}

function togglePlay() {
  if (liveMode) return;
  if (!dayLoaded || loadingDay || blockingState) return;
  if (!day.spans.length || !spanAt(now)) return;
  if (playing) {
    playing = false;
    player.pause();
    updateTransportUI();
    updateSpinner();
    return;
  }
  playing = true;
  updateTransportUI();
  const sameTarget = mediaTarget === now && player.hasMedia() && player.isReady();
  if (sameTarget && !video.ended) {
    player.play();
  } else {
    scheduleSeek(now, { play: true, reveal: false, syncTimeline: false, delay: 0 });
  }
}

function seekRelative(delta) {
  if (!dayLoaded || loadingDay || blockingState) return;
  const base = liveMode ? liveWallNow() : playing ? (player.position() ?? now) : now;
  const target = clampTime(base + delta);
  if (target === now && !spanAt(target)) return;
  scheduleSeek(target, { play: playing, reveal: true, syncTimeline: true, delay: DEBOUNCE });
}

function continueAfterPlaylist(epoch) {
  if (!dayLoaded) return;
  const wasPlaying = playing;
  const t = Number.isFinite(epoch) ? epoch : now;
  const floor = Math.floor(t);
  const span = spanAt(floor + 1) || spanAt(floor) || day.spans.find(([a, b]) => b > floor + 1);
  let target = null;
  if (span) {
    target = clampTime(Math.max(span[0], floor + 1));
    if (!(target > now) && spanAt(floor + 1)) target = clampTime(floor + 1);
  }
  if (target != null && spanAt(target)) {
    now = target;
    timeline.setTime(now, { reveal: true });
    updateNowUI();
    updateTransportUI();
    const gen = dayGen;
    clearTimeout(seekTimer);
    seekTimer = null;
    if (wasPlaying) playing = true;
    const run = () => {
      seekTimer = null;
      if (gen !== dayGen || !dayLoaded) return;
      applySeek(target, wasPlaying);
    };
    // Playlist boundary continuation should feel immediate, not like a scrubbed seek.
    run();
    return;
  }
  playing = false;
  updateTransportUI();
  updateSpinner();
}

async function handlePlaybackFailure() {
  if (failureLock || !dayLoaded || liveMode) return;
  failureLock = true;
  const gen = dayGen;
  const wasPlaying = playing;
  playing = false;
  mediaTarget = null;
  player.unload();
  updateTransportUI();
  updateSpinner();
  let state = null;
  try {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 4000);
    const response = await fetch('/status', { signal: controller.signal, headers: { Accept: 'application/json' } });
    window.clearTimeout(timeout);
    if (response.ok) {
      const data = await response.json();
      state = data && data.camera ? data.camera.state : null;
    } else {
      state = 'unreachable';
    }
  } catch {
    state = 'unreachable';
  }
  failureLock = false;
  if (gen !== dayGen || !dayLoaded) return;
  const code = state && ERROR_COPY[state] ? state : 'unavailable';
  const copy = ERROR_COPY[code];
  showState(code, copy.title, copy.detail, () => {
    hideState();
    scheduleSeek(now, { play: wasPlaying, reveal: false, syncTimeline: false, delay: 0 });
  });
  setStatus(`${copy.title}. ${copy.detail}`);
}

function handleGapJump() {
  if (gapTarget == null) return;
  const play = gapResumePlay;
  gapResumePlay = false;
  scheduleSeek(gapTarget, { play, reveal: true, syncTimeline: true, delay: DEBOUNCE });
}

function showSlowNotice(kbps) {
  const rate = Number(kbps);
  slowNotice.textContent = Number.isFinite(rate) && rate > 0
    ? `Slow camera link · ${Math.round(rate)} kbps`
    : 'Slow camera link';
  slowNotice.hidden = false;
}

function hideSlowNotice() {
  slowNotice.hidden = true;
}

function stopSlowWatch() {
  waitingActive = false;
  slowWatchGen++;
  clearTimeout(slowTimer);
  slowTimer = 0;
}

function scheduleSlowCheck(gen, watch, delay) {
  clearTimeout(slowTimer);
  slowTimer = window.setTimeout(async () => {
    slowTimer = 0;
    if (gen !== dayGen || watch !== slowWatchGen || !dayLoaded || !waitingActive) return;
    if (slowChecking) {
      scheduleSlowCheck(gen, watch, 5000);
      return;
    }
    slowChecking = true;
    let data = null;
    try {
      const controller = new AbortController();
      const timeout = window.setTimeout(() => controller.abort(), 3000);
      const response = await fetch('/status', { signal: controller.signal, headers: { Accept: 'application/json' } });
      window.clearTimeout(timeout);
      if (response.ok) data = await response.json();
    } catch { /* status is advisory only */ }
    slowChecking = false;
    if (gen !== dayGen || watch !== slowWatchGen || !dayLoaded || !waitingActive) return;
    const camera = data && data.camera ? data.camera : null;
    if (camera && camera.state === 'slow') showSlowNotice(camera.kbps);
    else hideSlowNotice();
    if (waitingActive && gen === dayGen && watch === slowWatchGen) {
      scheduleSlowCheck(gen, watch, 5000);
    }
  }, delay);
}

function beginWaitingWatch() {
  if (!dayLoaded || waitingActive) return;
  waitingActive = true;
  slowWatchGen++;
  const gen = dayGen;
  const watch = slowWatchGen;
  scheduleSlowCheck(gen, watch, 5000);
}

function endWaitingWatch() {
  if (!waitingActive) return;
  stopSlowWatch();
  hideSlowNotice();
}

// -- Live view ---------------------------------------------------------------

function liveWallNow() {
  return Math.floor(Date.now() / 1000) - (Number(day.correction) || 0);
}

function readLiveQuality() {
  try { return localStorage.getItem('tapo-live-quality') === 'hd' ? 'hd' : 'sd'; }
  catch { return 'sd'; }
}

function setLiveStatus(text) {
  liveStatusEl.textContent = text;
  liveStatusEl.hidden = !text;
}

function updateLiveMuteUI() {
  const off = live.isMuted();
  setIconHidden(liveMuteBtn.querySelector('.icon-vol-on'), off);
  setIconHidden(liveMuteBtn.querySelector('.icon-vol-off'), !off);
  liveMuteBtn.setAttribute('aria-label', off ? 'Unmute' : 'Mute');
  liveMuteBtn.title = off ? 'Unmute (m)' : 'Mute (m)';
}

function updateLiveQualityUI() {
  liveQualityBtn.textContent = liveQuality.toUpperCase();
  liveQualityBtn.setAttribute('aria-label', `Stream quality: ${liveQuality.toUpperCase()}`);
}

function setLiveModeUI(on) {
  liveControls.hidden = !on;
  controls.hidden = on;
  liveBtn.setAttribute('aria-pressed', String(on));
  liveBtnDot.hidden = !on;
}

function startLiveClock() {
  stopLiveClock();
  const tick = () => {
    if (!liveMode) return;
    timeline.setTime(liveWallNow(), { follow: true });
    updateTransportUI();
  };
  tick();
  liveClockTimer = window.setInterval(tick, 1000);
}

function stopLiveClock() {
  if (liveClockTimer) { clearInterval(liveClockTimer); liveClockTimer = 0; }
}

function clearLiveHide() {
  clearTimeout(liveHideTimer);
  liveHideTimer = 0;
}

function clearLiveRetry() {
  clearTimeout(liveRetryTimer);
  liveRetryTimer = 0;
}

function abortLiveRecovery() {
  if (!liveAbort) return;
  try { liveAbort.abort(); } catch { /* ignore */ }
  liveAbort = null;
}

function stopLiveWatch() {
  if (liveWatchTimer) { clearInterval(liveWatchTimer); liveWatchTimer = 0; }
  liveWatch = null;
}

function startLiveWatch() {
  stopLiveWatch();
  const nowMs = performance.now();
  liveWatch = { lastTime: -1, lastAdvanceAt: nowMs, startedAt: nowMs, sawPlaying: false };
  liveWatchTimer = window.setInterval(liveWatchTick, 1000);
}

function liveWatchTick() {
  if (!liveMode || liveSuspended || liveBlocked || liveRetrying || !liveWatch) return;
  const nowMs = performance.now();
  const t = Number(video.currentTime) || 0;
  const ready = video.readyState >= 2;
  if (ready && !video.paused && t !== liveWatch.lastTime) {
    liveWatch.lastTime = t;
    liveWatch.lastAdvanceAt = nowMs;
    if (!liveWatch.sawPlaying) {
      liveWatch.sawPlaying = true;
      setLiveStatus('');
    } else if (liveStatusEl.textContent) {
      setLiveStatus('');
    }
  } else if (ready && video.paused) {
    live.play();
  }
  const target = live.syncTarget();
  if (liveWatch.sawPlaying && target != null && Number.isFinite(target)) {
    if (target - t > 12) {
      live.seek(target);
      liveWatch.lastTime = -1;
      liveWatch.lastAdvanceAt = nowMs;
    }
  }
  if (!liveWatch.sawPlaying && nowMs - liveWatch.startedAt > 6000) {
    if (liveStatusEl.textContent !== 'Reconnecting…') setLiveStatus('Reconnecting…');
  }
  const stalledFor = liveWatch.sawPlaying
    ? nowMs - liveWatch.lastAdvanceAt
    : nowMs - liveWatch.startedAt;
  const limit = liveWatch.sawPlaying ? 12000 : 20000;
  if (stalledFor > limit) recoverLive();
}

function startLive(quality) {
  const entering = !liveMode;
  if (entering) {
    liveMode = true;
    livePending = false;
    setLiveModeUI(true);
    live.setMuted(true);
    updateLiveMuteUI();
  }
  if (quality === 'sd' || quality === 'hd') liveQuality = quality;
  try { localStorage.setItem('tapo-live-quality', liveQuality); } catch { /* private mode */ }
  updateLiveQualityUI();
  liveSuspended = false;
  liveBlocked = false;
  liveRetrying = false;
  clearLiveRetry();
  abortLiveRecovery();
  stopSlowWatch();
  endWaitingWatch();
  playerLoading = false;
  setStatus('');
  hideNotice();
  hideSlowNotice();
  hideState();
  gapVisible = false;
  gapBanner.hidden = true;
  setLiveStatus('Connecting…');
  if (entering) {
    player.unload();
    mediaTarget = null;
    playing = false;
    updateTransportUI();
  }
  startLiveClock();
  startLiveWatch();
  liveGen += 1;
  live.load(liveQuality);
}

function enterLive() {
  if (liveMode) return;
  const today = todayLondon();
  if (!dayLoaded || currentDate !== today) {
    livePending = true;
    loadDay(today);
    return;
  }
  livePending = false;
  startLive(liveQuality);
}

function leaveLive() {
  if (!liveMode) return;
  liveMode = false;
  livePending = false;
  liveSuspended = false;
  liveBlocked = false;
  liveRetrying = false;
  clearLiveHide();
  clearLiveRetry();
  abortLiveRecovery();
  liveGen += 1;
  stopLiveClock();
  stopLiveWatch();
  live.unload();
  setLiveModeUI(false);
  setLiveStatus('');
  hideState();
  updateTransportUI();
  updateSpinner();
}

function toggleLive() {
  if (liveMode) {
    const wall = clampTime(liveWallNow());
    const target = spanAt(wall) ? wall : (nearestFootage(wall) ?? now);
    leaveLive();
    if (dayLoaded) scheduleSeek(target, { play: false, reveal: true, syncTimeline: true, delay: 0 });
  } else {
    enterLive();
  }
}

function switchLiveQuality() {
  if (!liveMode) return;
  startLive(liveQuality === 'sd' ? 'hd' : 'sd');
}

function toggleLiveMute() {
  live.setMuted(!live.isMuted());
  updateLiveMuteUI();
}

async function recoverLive() {
  if (!liveMode || liveSuspended || liveRetrying || liveBlocked) return;
  liveRetrying = true;
  const gen = liveGen;
  live.unload();
  stopLiveWatch();
  clearLiveRetry();
  setLiveStatus('Reconnecting…');
  const controller = new AbortController();
  liveAbort = controller;
  const timeout = window.setTimeout(() => controller.abort(), 3000);
  let data = null;
  let reachable = false;
  try {
    const response = await fetch('/status', { signal: controller.signal, headers: { Accept: 'application/json' } });
    if (response.ok) {
      data = await response.json();
      reachable = true;
    }
  } catch { /* unreachable */ }
  window.clearTimeout(timeout);
  if (liveAbort === controller) liveAbort = null;
  if (!liveMode || gen !== liveGen || liveSuspended) {
    if (gen === liveGen) liveRetrying = false;
    return;
  }
  let failure = null;
  if (!reachable) {
    failure = 'unreachable';
  } else {
    const liveState = data && data.live ? data.live[liveQuality] : null;
    const error = liveState && liveState.error;
    if (error && ['offline', 'auth', 'busy', 'api'].includes(error)) failure = error;
  }
  if (failure) {
    liveRetrying = false;
    liveBlocked = true;
    const copy = ERROR_COPY[failure] || ERROR_COPY.unavailable;
    setLiveStatus('');
    showState(failure, copy.title, copy.detail, () => {
      if (!liveMode) return;
      hideState();
      liveBlocked = false;
      liveRetrying = false;
      startLive(liveQuality);
    });
    return;
  }
  liveRetrying = false;
  setLiveStatus('Reconnecting…');
  liveRetryTimer = window.setTimeout(() => {
    liveRetryTimer = 0;
    if (!liveMode || gen !== liveGen || liveSuspended || liveBlocked) return;
    startLive(liveQuality);
  }, 2000);
}

function suspendLiveForHidden() {
  if (!liveMode || liveSuspended) return;
  liveSuspended = true;
  liveBlocked = false;
  liveRetrying = false;
  liveGen += 1;
  clearLiveRetry();
  abortLiveRecovery();
  stopLiveClock();
  stopLiveWatch();
  live.unload();
  setLiveStatus('Stopped — tab hidden');
}

async function loadDays() {
  try {
    const response = await fetch('/days', { headers: { Accept: 'application/json' } });
    if (!response.ok) return;
    const data = await response.json();
    if (!Array.isArray(data.days)) return;
    const parsed = data.days
      .map((item) => String(item))
      .filter((item) => /^\d{8}$/.test(item))
      .map((item) => `${item.slice(0, 4)}-${item.slice(4, 6)}-${item.slice(6, 8)}`)
      .filter(validDate)
      .sort();
    availableDays = parsed;
    if (calendarOpen) renderCalendar();
    updateDayButtons();
  } catch { /* date navigation still works by calendar day */ }
}

function updateDateUI() {
  const label = dateLabelFor(currentDate);
  dateLabel.textContent = label;
  dateBtn.setAttribute('aria-label', `Recording date: ${label}`);
  if (calendarOpen) renderCalendar();
}

function monthKeyFor(dateStr) {
  return dateStr.slice(0, 7);
}
function addMonths(monthKey, delta) {
  const [year, month] = monthKey.split('-').map(Number);
  const next = new Date(Date.UTC(year, month - 1 + delta, 1));
  return `${next.getUTCFullYear()}-${String(next.getUTCMonth() + 1).padStart(2, '0')}`;
}
function renderCalendar() {
  if (!calendarMonth) calendarMonth = monthKeyFor(currentDate);
  const [year, month] = calendarMonth.split('-').map(Number);
  const first = new Date(Date.UTC(year, month - 1, 1));
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const offset = (first.getUTCDay() + 6) % 7;
  const today = todayLondon();
  const todayMonth = monthKeyFor(today);
  calMonth.textContent = monthFmt.format(new Date(Date.UTC(year, month - 1, 15)));
  calNext.disabled = calendarMonth >= todayMonth;
  calGrid.replaceChildren();
  for (let i = 0; i < offset; i += 1) {
    const blank = document.createElement('span');
    blank.className = 'cal-blank';
    blank.setAttribute('aria-hidden', 'true');
    calGrid.append(blank);
  }
  for (let day = 1; day <= daysInMonth; day += 1) {
    const dateStr = `${year}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
    const hasFootage = availableDays.includes(dateStr) || dateStr === currentDate;
    const future = dateStr > today;
    const enabled = hasFootage && !future;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'cal-day';
    button.dataset.date = dateStr;
    button.textContent = String(day);
    if (hasFootage) button.classList.add('has-footage');
    if (dateStr === today) button.classList.add('today');
    if (dateStr === currentDate) {
      button.classList.add('selected');
      button.setAttribute('aria-current', 'date');
    }
    button.disabled = !enabled;
    const fullDate = new Intl.DateTimeFormat('en-GB', {
      timeZone: 'UTC', weekday: 'long', day: 'numeric', month: 'long', year: 'numeric',
    }).format(new Date(`${dateStr}T12:00:00Z`));
    button.setAttribute('aria-label', `${fullDate}${hasFootage ? ', has footage' : ', no footage'}${dateStr > today ? ', future' : ''}`);
    if (enabled) {
      button.addEventListener('click', () => {
        closeCalendar(false);
        goToDay(dateStr);
      });
    }
    calGrid.append(button);
  }
}

function openCalendar() {
  if (calendarOpen) return;
  calendarOpen = true;
  calendarMonth = monthKeyFor(currentDate);
  renderCalendar();
  calendar.hidden = false;
  dateBtn.setAttribute('aria-expanded', 'true');
  const selected = calGrid.querySelector('.cal-day.selected:not(:disabled)');
  const firstEnabled = calGrid.querySelector('.cal-day:not(:disabled)');
  if (selected || firstEnabled) (selected || firstEnabled).focus();
}

function closeCalendar(returnFocus = true) {
  if (!calendarOpen) return;
  calendarOpen = false;
  calendar.hidden = true;
  dateBtn.setAttribute('aria-expanded', 'false');
  if (returnFocus) dateBtn.focus();
}

function focusCalendarDate(dateStr) {
  const targetMonth = monthKeyFor(dateStr);
  if (targetMonth !== calendarMonth) {
    calendarMonth = targetMonth;
    renderCalendar();
  }
  const button = calGrid.querySelector(`.cal-day[data-date="${dateStr}"]:not(:disabled)`);
  if (button) button.focus();
  return Boolean(button);
}

function moveCalendarFocus(baseDate, deltaDays) {
  const current = new Date(`${baseDate}T12:00:00Z`);
  for (let step = 1; step <= 62; step += 1) {
    const next = new Date(current.getTime() + deltaDays * step * 86400000);
    const dateStr = next.toISOString().slice(0, 10);
    if (focusCalendarDate(dateStr)) return;
  }
}

function prevAvailableDate(current) {
  const earlier = availableDays.filter((value) => value < current);
  if (earlier.length) return earlier[earlier.length - 1];
  return shiftDate(current, -1);
}
function nextAvailableDate(current) {
  const today = todayLondon();
  const later = availableDays.find((value) => value > current && value <= today);
  if (later) return later;
  const next = shiftDate(current, 1);
  if (next > today) return null;
  return next;
}
function updateDayButtons() {
  if (!currentDate) return;
  const previous = prevAvailableDate(currentDate);
  prevDayBtn.disabled = !previous;
  nextDayBtn.disabled = !nextAvailableDate(currentDate);
}

function syncUrl(dateStr) {
  try {
    const url = new URL(location.href);
    url.searchParams.set('date', dateStr);
    history.replaceState(null, '', url);
  } catch { /* ignore */ }
}

function goToDay(dateStr) {
  if (!validDate(dateStr)) return;
  if (dateStr === currentDate && dayLoaded && !loadingDay) return;
  loadDay(dateStr);
}

async function pollMarkers() {
  if (!dayLoaded || loadingDay || liveMode || document.hidden || !currentDate) return;
  if (markerController) return;
  const date = currentDate;
  const gen = dayGen;
  const controller = new AbortController();
  markerController = controller;
  try {
    const response = await fetch(`/markers/${encodeURIComponent(date)}`, {
      signal: controller.signal,
      headers: { Accept: 'application/json' },
    });
    if (!response.ok) return;
    const data = await response.json();
    if (gen !== dayGen || date !== currentDate || liveMode) return;
    const markers = (Array.isArray(data.markers) ? data.markers : [])
      .map(parseEvent)
      .filter(validEvent)
      .sort((a, b) => a.start - b.start);
    const cameraEvents = day.events.filter((event) => !event.marker);
    const next = [...cameraEvents, ...markers].sort((a, b) => a.start - b.start);
    const sig = eventsSignature(next);
    if (sig === markerSig) return;
    markerSig = sig;
    day.events = next;
    allEvents = next;
    populateFilter();
    visibleEvents = allEvents.filter((event) => !currentFilter || event.kind === currentFilter);
    timeline.setEvents(visibleEvents);
    renderEvents();
    updateNowUI();
    kickThumbs();
  } catch {
    /* marker polling is best effort */
  } finally {
    if (markerController === controller) markerController = null;
  }
}

async function loadDay(dateStr) {
  if (!validDate(dateStr)) return;
  const resumePlay = liveMode;
  if (liveMode) leaveLive();
  const gen = ++dayGen;
  clearTimeout(seekTimer);
  seekTimer = null;
  if (dayController) dayController.abort();
  dayController = new AbortController();
  abortThumb();
  currentDate = dateStr;
  updateDateUI();
  updateDayButtons();
  syncUrl(dateStr);
  stopSlowWatch();
  hideSlowNotice();
  loadingDay = true;
  dayLoaded = false;
  playing = false;
  scrubbing = false;
  mediaTarget = null;
  now = 0;
  gapVisible = false;
  gapResumePlay = false;
  gapTarget = null;
  gapBanner.hidden = true;
  hideState();
  hideNotice();
  clearEvents();
  markerSig = '';
  if (markerController) {
    markerController.abort();
    markerController = null;
  }
  allEvents = [];
  visibleEvents = [];
  player.unload();
  timeline.setLoading(true);
  timeline.setEmptyText('Nothing recorded');
  timeline.setData({ start: 0, end: 1, spans: [], events: [], correction: 0 });
  timeline.setTime(0, { follow: false });
  day = { start: 0, end: 1, spans: [], events: [], correction: 0, error: null, retry: null, updated: null };
  updateSpinner();
  updateTransportUI();
  setStatus('Reading the SD card…');

  try {
    const response = await fetch(`/day/${encodeURIComponent(dateStr)}`, {
      signal: dayController.signal,
      headers: { Accept: 'application/json' },
    });
    if (!response.ok) throw new Error(`day ${response.status}`);
    const data = await response.json();
    if (gen !== dayGen) return;
    const start = Number(data.start);
    const end = Number(data.end);
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) throw new Error('bad day');
    const spans = (Array.isArray(data.spans) ? data.spans : [])
      .map((span) => [Number(span[0]), Number(span[1])])
      .filter((span) => Number.isFinite(span[0]) && Number.isFinite(span[1]) && span[1] > span[0])
      .sort((a, b) => a[0] - b[0]);
    const events = (Array.isArray(data.events) ? data.events : [])
      .map(parseEvent)
      .filter(validEvent)
      .sort((a, b) => a.start - b.start);
    markerSig = eventsSignature(events);
    day = {
      start,
      end,
      spans,
      events,
      correction: Number(data.correction) || 0,
      error: data.error || null,
      retry: data.retry != null ? data.retry : null,
      updated: data.updated != null ? data.updated : null,
    };
    loadingDay = false;
    dayLoaded = true;
    allEvents = events;
    populateFilter();
    visibleEvents = allEvents.filter((event) => !currentFilter || event.kind === currentFilter);
    timeline.setEmptyText('Nothing recorded');
    timeline.setData({
      start: day.start,
      end: day.end,
      spans: day.spans,
      events: visibleEvents,
      correction: day.correction,
    });
    timeline.setLoading(false);
    renderEvents();

    if (livePending) {
      livePending = false;
      startLive(liveQuality);
      return;
    }

    if (day.error && !day.spans.length) {
      const copy = ERROR_COPY[day.error] || ERROR_COPY.unavailable;
      timeline.setEmptyText('Unavailable');
      updateNowUI();
      showState(day.error, copy.title, copy.detail, () => loadDay(dateStr));
      setStatus(`${copy.title}. ${copy.detail}`);
      return;
    }
    if (!day.spans.length) {
      updateNowUI();
      showState('empty', 'Nothing recorded', `No footage was found on ${friendlyDate(dateStr)}.`, () => loadDay(dateStr));
      setStatus('Nothing recorded on this day');
      return;
    }
    if (day.error) {
      const copy = ERROR_COPY[day.error] || ERROR_COPY.unavailable;
      showNotice(`${copy.title} · showing saved history`, () => loadDay(dateStr));
      setStatus(`${copy.title} · showing saved history`);
    } else {
      hideNotice();
      setStatus('');
    }

    let initial;
    const footagedEvents = visibleEvents.filter((event) => spanAt(event.start));
    if (footagedEvents.length) {
      initial = footagedEvents[footagedEvents.length - 1].start;
    } else {
      const lastSpan = day.spans[day.spans.length - 1];
      initial = Math.max(lastSpan[0], lastSpan[1] - 30);
    }
    now = clampTime(initial);
    timeline.setTime(now, { reveal: true });
    updateNowUI();
    if (resumePlay) playing = true;
    updateTransportUI();
    applySeek(now, resumePlay);
    kickThumbs();
  } catch (error) {
    if (gen !== dayGen) return;
    if (error && error.name === 'AbortError') return;
    livePending = false;
    loadingDay = false;
    dayLoaded = false;
    timeline.setLoading(false);
    timeline.setEmptyText('Unavailable');
    hideState();
    updateNowUI();
    const copy = ERROR_COPY.unreachable;
    showState('unreachable', copy.title, copy.detail, () => loadDay(dateStr));
    setStatus(`${copy.title}. ${copy.detail}`);
  }
}

// Player controls and interactions

function closeSpeedMenu() {
  if (!speedMenuOpen) return;
  speedMenuOpen = false;
  speedMenu.hidden = true;
  speedBtn.setAttribute('aria-expanded', 'false');
  if (playing) showControls();
}
function openSpeedMenu() {
  speedMenuOpen = true;
  speedMenu.hidden = false;
  speedBtn.setAttribute('aria-expanded', 'true');
  controls.classList.remove('idle');
  clearTimeout(controlsIdleTimer);
  controlsIdleTimer = 0;
}
function toggleSpeedMenu() {
  if (speedMenuOpen) closeSpeedMenu();
  else openSpeedMenu();
}
function setSpeed(value) {
  const next = Number(value);
  if (!Number.isFinite(next) || next <= 0) return;
  speed = next;
  player.setRate(speed);
  speedBtn.textContent = `${speed}x`;
  for (const option of speedMenu.querySelectorAll('.speed-option')) {
    option.setAttribute('aria-checked', String(Number(option.dataset.rate) === speed));
  }
}
function toggleMute() {
  if (liveMode) {
    toggleLiveMute();
    return;
  }
  const effectiveMuted = player.isMuted() || player.getVolume() === 0;
  if (effectiveMuted) {
    if (player.getVolume() === 0) {
      volume = 0.5;
      player.setVolume(volume);
    }
    player.setMuted(false);
    muted = false;
  } else {
    player.setMuted(true);
    muted = true;
  }
  updateMuteUI();
}
async function toggleFullscreen() {
  try {
    if (document.fullscreenElement) {
      await document.exitFullscreen();
      return;
    }
    if (frame.requestFullscreen) {
      await frame.requestFullscreen();
      return;
    }
    if (typeof video.webkitEnterFullscreen === 'function') {
      video.webkitEnterFullscreen();
    }
  } catch {
    try {
      if (typeof video.webkitEnterFullscreen === 'function') video.webkitEnterFullscreen();
    } catch { /* unavailable */ }
  }
}

function blurOnPointerClick(event) {
  if (event.detail > 0 && event.currentTarget && typeof event.currentTarget.blur === 'function') {
    event.currentTarget.blur();
  }
}

for (const button of document.querySelectorAll('.tab[data-tab]')) {
  button.addEventListener('click', () => setTab(button.dataset.tab));
}
for (const button of [playBtn, backBtn, forwardBtn, fullscreenBtn, muteBtn, speedBtn, prevDayBtn, nextDayBtn, prevEventBtn, nextEventBtn, prevEventMobile, nextEventMobile, stateRetry, noticeRetry, dateBtn, liveBtn, liveQualityBtn, liveMuteBtn, liveFullscreenBtn]) {
  if (button) button.addEventListener('click', blurOnPointerClick);
}
prevDayBtn.addEventListener('click', () => {
  const previous = prevAvailableDate(currentDate);
  if (previous) goToDay(previous);
});
nextDayBtn.addEventListener('click', () => {
  const next = nextAvailableDate(currentDate);
  if (next) goToDay(next);
});
dateBtn.addEventListener('click', () => {
  if (calendarOpen) closeCalendar(false);
  else openCalendar();
});
calPrev.addEventListener('click', () => {
  calendarMonth = addMonths(calendarMonth, -1);
  renderCalendar();
  const first = calGrid.querySelector('.cal-day:not(:disabled)');
  if (first) first.focus();
});
calNext.addEventListener('click', () => {
  calendarMonth = addMonths(calendarMonth, 1);
  renderCalendar();
  const selected = calGrid.querySelector('.cal-day.selected:not(:disabled)') || calGrid.querySelector('.cal-day:not(:disabled)');
  if (selected) selected.focus();
});
calGrid.addEventListener('keydown', (event) => {
  const active = document.activeElement;
  if (!active || !active.classList || !active.classList.contains('cal-day')) return;
  const base = active.dataset.date;
  switch (event.key) {
    case 'ArrowLeft': event.preventDefault(); moveCalendarFocus(base, -1); break;
    case 'ArrowRight': event.preventDefault(); moveCalendarFocus(base, 1); break;
    case 'ArrowUp': event.preventDefault(); moveCalendarFocus(base, -7); break;
    case 'ArrowDown': event.preventDefault(); moveCalendarFocus(base, 7); break;
    case 'Home': event.preventDefault(); moveCalendarFocus(base, -31); break;
    case 'End': event.preventDefault(); moveCalendarFocus(base, 31); break;
    case 'PageUp': if (!calPrev.disabled) { event.preventDefault(); calPrev.click(); } break;
    case 'PageDown': if (!calNext.disabled) { event.preventDefault(); calNext.click(); } break;
    default: break;
  }
});
calendar.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    event.preventDefault();
    event.stopPropagation();
    closeCalendar(true);
  }
});
filterBtn.addEventListener('click', () => {
  if (filterMenuOpen) closeFilterMenu();
  else openFilterMenu();
});
filterMenu.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    event.preventDefault();
    event.stopPropagation();
    closeFilterMenu(true);
  }
});
function stepEvent(direction) {
  const base = liveMode ? clampTime(liveWallNow()) : now;
  const event = direction < 0 ? findPrevEvent(base) : findNextEvent(base);
  if (!event) return;
  if (event.marker) {
    selectMarker(event);
    return;
  }
  scheduleSeek(event.start, { play: liveMode || playing, reveal: true, syncTimeline: true, delay: DEBOUNCE });
}
prevEventBtn.addEventListener('click', () => stepEvent(-1));
nextEventBtn.addEventListener('click', () => stepEvent(1));
prevEventMobile.addEventListener('click', () => stepEvent(-1));
nextEventMobile.addEventListener('click', () => stepEvent(1));
downloadLink.addEventListener('click', (event) => {
  if (downloadLink.getAttribute('aria-disabled') === 'true') event.preventDefault();
});
stateRetry.addEventListener('click', () => {
  const retry = retryAction;
  if (typeof retry === 'function') retry();
});
gapJump.addEventListener('click', () => {
  handleGapJump();
  if (document.activeElement === gapJump) gapJump.blur();
});

playBtn.addEventListener('click', () => {
  togglePlay();
});
backBtn.addEventListener('click', () => seekRelative(-10));
forwardBtn.addEventListener('click', () => seekRelative(10));
muteBtn.addEventListener('click', toggleMute);
volumeInput.addEventListener('input', () => {
  volume = Math.min(1, Math.max(0, Number(volumeInput.value)));
  player.setVolume(volume);
  updateMuteUI();
});
speedBtn.addEventListener('click', toggleSpeedMenu);
for (const option of speedMenu.querySelectorAll('.speed-option')) {
  option.addEventListener('click', (event) => {
    setSpeed(option.dataset.rate);
    closeSpeedMenu();
    if (event.detail > 0) option.blur();
  });
}
fullscreenBtn.addEventListener('click', () => toggleFullscreen());

liveBtn.addEventListener('click', () => {
  toggleLive();
  if (document.activeElement === liveBtn) liveBtn.blur();
});
liveQualityBtn.addEventListener('click', () => {
  switchLiveQuality();
  if (document.activeElement === liveQualityBtn) liveQualityBtn.blur();
});
liveMuteBtn.addEventListener('click', () => {
  toggleLiveMute();
  if (document.activeElement === liveMuteBtn) liveMuteBtn.blur();
});
liveFullscreenBtn.addEventListener('click', () => toggleFullscreen());

document.addEventListener('visibilitychange', () => {
  if (!liveMode) {
    if (!document.hidden) pollMarkers();
    return;
  }
  if (document.hidden) {
    clearLiveHide();
    liveHideTimer = window.setTimeout(() => {
      liveHideTimer = 0;
      if (liveMode && document.hidden) suspendLiveForHidden();
    }, LIVE_HIDDEN_MS);
  } else {
    clearLiveHide();
    if (liveSuspended) {
      liveSuspended = false;
      startLive(liveQuality);
    }
  }
});

document.addEventListener('fullscreenchange', () => {
  const active = Boolean(document.fullscreenElement);
  setIconHidden(icons.expand, active);
  setIconHidden(icons.compress, !active);
  fullscreenBtn.setAttribute('aria-label', active ? 'Exit fullscreen' : 'Fullscreen');
  fullscreenBtn.title = active ? 'Exit fullscreen (f)' : 'Fullscreen (f)';
  setIconHidden(liveFullscreenBtn.querySelector('.icon-expand'), active);
  setIconHidden(liveFullscreenBtn.querySelector('.icon-compress'), !active);
  liveFullscreenBtn.setAttribute('aria-label', active ? 'Exit fullscreen' : 'Fullscreen');
  liveFullscreenBtn.title = active ? 'Exit fullscreen (f)' : 'Fullscreen (f)';
  showControls();
});
document.addEventListener('webkitfullscreenchange', () => {
  showControls();
});

document.addEventListener('pointerdown', (event) => {
  if (speedMenuOpen && !speedWrap.contains(event.target)) closeSpeedMenu();
  if (filterMenuOpen && !filterMenu.contains(event.target) && event.target !== filterBtn && !filterBtn.contains(event.target)) closeFilterMenu();
  if (calendarOpen && !calendar.contains(event.target) && event.target !== dateBtn && !dateBtn.contains(event.target)) closeCalendar(false);
});

frame.addEventListener('pointermove', (event) => {
  if (event.pointerType === 'mouse') showControls();
});
frame.addEventListener('pointerdown', () => {
  showControls();
  if (controls.classList.contains('idle')) {
    suppressVideoClick = true;
    window.setTimeout(() => { suppressVideoClick = false; }, 450);
  } else {
    suppressVideoClick = false;
  }
});
video.addEventListener('click', () => {
  if (suppressVideoClick) {
    suppressVideoClick = false;
    return;
  }
  togglePlay();
});
for (const name of ['play', 'playing', 'pause', 'ended', 'emptied', 'waiting']) {
  video.addEventListener(name, () => updateTransportUI());
}
video.addEventListener('playing', () => {
  if (!liveMode || !liveWatch) return;
  liveWatch.sawPlaying = true;
  liveWatch.lastTime = Number(video.currentTime) || 0;
  liveWatch.lastAdvanceAt = performance.now();
  if (liveStatusEl.textContent) setLiveStatus('');
});
video.addEventListener('waiting', () => beginWaitingWatch());
for (const name of ['playing', 'canplay', 'loadeddata', 'seeked', 'pause', 'ended', 'emptied', 'error']) {
  video.addEventListener(name, () => endWaitingWatch());
}
controls.addEventListener('focusin', () => {
  controls.classList.remove('idle');
  clearTimeout(controlsIdleTimer);
  controlsIdleTimer = 0;
});
controls.addEventListener('focusout', () => {
  window.setTimeout(() => {
    if (playing && !speedMenuOpen && !controls.contains(document.activeElement)) showControls();
  }, 0);
});

function isEditableTarget(target) {
  if (!(target instanceof Element)) return false;
  if (target.closest('input, textarea, select, [contenteditable="true"]')) return true;
  return false;
}

window.addEventListener('keydown', (event) => {
  if (event.defaultPrevented) return;
  if (event.key === 'Escape') {
    if (filterMenuOpen) { closeFilterMenu(true); return; }
    if (calendarOpen) { closeCalendar(true); return; }
    if (speedMenuOpen) { closeSpeedMenu(); return; }
  }
  if (isEditableTarget(event.target)) return;
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.key === ' ' || event.code === 'Space') {
    if (event.target instanceof Element && event.target.closest('button, a, [role="button"]')) return;
    if (event.repeat) return;
    event.preventDefault();
    togglePlay();
    return;
  }
  if (event.key === 'ArrowLeft') {
    event.preventDefault();
    seekRelative(-10);
  } else if (event.key === 'ArrowRight') {
    event.preventDefault();
    seekRelative(10);
  } else if (event.key === 'ArrowUp') {
    event.preventDefault();
    seekRelative(1);
  } else if (event.key === 'ArrowDown') {
    event.preventDefault();
    seekRelative(-1);
  } else if (event.key === 'f' || event.key === 'F') {
    if (event.repeat) return;
    event.preventDefault();
    toggleFullscreen();
  } else if (event.key === 'm' || event.key === 'M') {
    if (event.repeat) return;
    event.preventDefault();
    toggleMute();
  } else if (event.key === 'l' || event.key === 'L') {
    if (event.repeat) return;
    event.preventDefault();
    toggleLive();
  }
});

window.addEventListener('resize', () => {
  fitFrame();
});
if (typeof ResizeObserver !== 'undefined') {
  new ResizeObserver(() => fitFrame()).observe(playerRegion);
}
window.matchMedia('(max-width: 899px) and (orientation: portrait)').addEventListener('change', fitFrame);

// Initialise

const params = new URLSearchParams(location.search);
const requestedDate = params.get('date');
currentDate = validDate(requestedDate) ? requestedDate : todayLondon();
updateDateUI();
updateFilterUI();
setSpeed(1);
liveQuality = readLiveQuality();
updateLiveQualityUI();
updateMuteUI();
updateTransportUI();
fitFrame();
loadDays();
loadDay(currentDate);
window.setInterval(pollMarkers, MARKER_POLL_MS);
