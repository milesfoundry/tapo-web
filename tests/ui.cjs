/* Playwright UI check for tapo-web. Run with the fake camera server on :8796.
 *
 * Playwright must be resolvable (set NODE_PATH if it is installed elsewhere):
 *
 *   node tests/ui.cjs
 *
 * Optional env: BASE_URL, CHROME, SHOTS_DIR.
 */
const fs = require('fs');
const os = require('os');
const path = require('path');
const { chromium } = require('playwright');

const BASE_URL = (process.env.BASE_URL || 'http://127.0.0.1:8796').replace(/\/$/, '');
const DATE = '2026-12-28';
const SHOTS_DIR = process.env.SHOTS_DIR || '';

function findChromium() {
  if (process.env.CHROME) return process.env.CHROME;
  const roots = [
    process.env.PLAYWRIGHT_BROWSERS_PATH,
    path.join(os.homedir(), '.cache', 'ms-playwright'),
  ].filter(Boolean);
  for (const root of roots) {
    if (!fs.existsSync(root)) continue;
    for (const entry of fs.readdirSync(root).sort().reverse()) {
      if (!entry.startsWith('chromium_headless_shell-')) continue;
      const base = path.join(root, entry);
      for (const sub of fs.readdirSync(base)) {
        const candidate = path.join(base, sub, 'chrome-headless-shell');
        if (fs.existsSync(candidate)) return candidate;
      }
    }
  }
  return undefined;
}

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function getState(page) {
  return page.evaluate(() => {
    const video = document.querySelector('video');
    const timeline = document.querySelector('#timeline');
    const gap = document.querySelector('#gap-banner');
    return {
      handle: document.querySelector('#handlebar-time').textContent,
      ariaText: timeline.getAttribute('aria-valuetext'),
      ariaNow: Number(timeline.getAttribute('aria-valuenow')),
      zoom: timeline.dataset.zoom,
      paused: video.paused,
      ready: video.readyState,
      currentTime: video.currentTime,
      gapHidden: gap.hidden,
      gapText: document.querySelector('#gap-title').textContent,
      gapButton: document.querySelector('#gap-jump').textContent,
      playDisabled: document.querySelector('#play').disabled,
      stateHidden: document.querySelector('#state').hidden,
      spinnerHidden: document.querySelector('#spinner').hidden,
      muted: video.muted,
      activeCards: [...document.querySelectorAll('.event-card[aria-current="true"]')].map((card) => card.dataset.start),
      cardCount: document.querySelectorAll('.event-card').length,
      livePressed: document.querySelector('#live-btn').getAttribute('aria-pressed'),
      liveDotHidden: document.querySelector('#live-btn-dot').hidden,
      liveControlsHidden: document.querySelector('#live-controls').hidden,
      controlsHidden: document.querySelector('#controls').hidden,
      liveQuality: document.querySelector('#live-quality').textContent,
      liveMuteLabel: document.querySelector('#live-mute').getAttribute('aria-label'),
      liveStatus: document.querySelector('#live-status').textContent,
      stateTitle: document.querySelector('#state-title').textContent,
      stateDetail: document.querySelector('#state-detail').textContent,
      stateRetryHidden: document.querySelector('#state-retry').hidden,
      overflowX: document.documentElement.scrollWidth - window.innerWidth,
      overflowY: document.documentElement.scrollHeight - window.innerHeight,
    };
  });
}

async function framePixels(page) {
  return page.evaluate(() => {
    const video = document.querySelector('video');
    const canvas = document.createElement('canvas');
    canvas.width = 32;
    canvas.height = 18;
    const context = canvas.getContext('2d');
    context.drawImage(video, 0, 0, 32, 18);
    const data = context.getImageData(0, 0, 32, 18).data;
    let sum = 0;
    for (let i = 0; i < data.length; i += 4) sum += data[i] + data[i + 1] + data[i + 2];
    return sum;
  });
}

async function waitForFrame(page) {
  await page.waitForFunction(() => {
    const video = document.querySelector('video');
    return video.readyState >= 2 && document.querySelector('#spinner').hidden;
  }, null, { timeout: 25000 });
}

async function waitForPlaying(page) {
  await page.waitForFunction(() => {
    const video = document.querySelector('video');
    return !video.paused && video.readyState >= 3;
  }, null, { timeout: 25000 });
}

async function waitForLivePlaying(page, oldSrc = null) {
  await page.waitForFunction((previous) => {
    const video = document.querySelector('video');
    return document.querySelector('#live-btn').getAttribute('aria-pressed') === 'true'
      && !document.querySelector('#live-controls').hidden
      && video.readyState >= 3 && !video.paused
      && (!previous || (video.currentSrc && video.currentSrc !== previous));
  }, oldSrc, { timeout: 30000 });
  const start = await page.evaluate(() => Number(document.querySelector('video').currentTime) || 0);
  await page.waitForFunction((from) => {
    const video = document.querySelector('video');
    return !video.paused && video.readyState >= 2 && video.currentTime > from + 0.05;
  }, start, { timeout: 12000 });
}

async function waitUntil(check, timeout, message) {
  const deadline = Date.now() + timeout;
  for (;;) {
    const value = await check();
    if (value) return value;
    if (Date.now() >= deadline) throw new Error(`Timed out waiting for ${message}`);
    await sleep(100);
  }
}

function parseHms(text) {
  const parts = String(text).split(':').map(Number);
  assert(parts.length === 3 && parts.every(Number.isFinite), `bad clock text: ${text}`);
  return parts[0] * 3600 + parts[1] * 60 + parts[2];
}

function cyclicSecondsDiff(a, b) {
  const diff = Math.abs(a - b) % 86400;
  return Math.min(diff, 86400 - diff);
}

async function clickAt(page, x, y, touch) {
  if (touch) await page.touchscreen.tap(x, y);
  else await page.mouse.click(x, y);
}

async function runViewport(browser, viewport) {
  const { name, width, height, touch, portrait } = viewport;
  const context = await browser.newContext({
    viewport: { width, height },
    hasTouch: touch,
    isMobile: touch,
    deviceScaleFactor: 1,
    extraHTTPHeaders: { 'X-MW-Origin': 'x' },
  });
  const page = await context.newPage();
  page.setDefaultTimeout(25000);
  const pageErrors = [];
  const consoleErrors = [];
  const requests = [];
  const liveRequests = [];
  let offlineExpected = false;
  page.on('pageerror', (error) => pageErrors.push(error.message));
  page.on('console', (message) => {
    if (message.type() !== 'error') return;
    const text = message.text();
    if (offlineExpected && /Failed to load resource.*503/.test(text)) return;
    consoleErrors.push(text);
  });
  page.on('request', (request) => {
    const url = request.url();
    if (url.includes('/live/')) {
      liveRequests.push({ path: new URL(url).pathname, at: Date.now() });
    }
    if (/\/(vod|segment|thumb)(\/|$)/.test(url)) {
      requests.push({ path: new URL(url).pathname, at: Date.now() });
    }
  });

  const saveShot = async (suffix) => {
    if (!SHOTS_DIR) return;
    fs.mkdirSync(SHOTS_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOTS_DIR, `${name}-${suffix}.png`) });
  };
  const tabSelector = (tab) => (portrait ? `#tab-${tab}-mobile` : `#tab-${tab}-desktop`);
  const hoverFrame = async () => {
    const box = await page.locator('#player-frame').boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  };

  try {
    const cleared = await page.request.get(`${BASE_URL}/_test/markers/clear`, {
      headers: { 'X-MW-Origin': 'x' },
    });
    assert(cleared.ok(), `${name}: could not clear test markers`);
    await page.goto(`${BASE_URL}/?date=${DATE}&livehidden=1`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => {
      const video = document.querySelector('video');
      const handle = document.querySelector('#handlebar-time').textContent;
      return handle !== '--:--:--' && document.querySelector('#state').hidden
        && video.readyState >= 2 && document.querySelector('#spinner').hidden;
    }, null, { timeout: 30000 });

    const initial = await getState(page);
    assert(initial.handle.startsWith('06:00:'), `${name}: expected latest event at 06:00, got ${initial.handle}`);
    assert(initial.paused && initial.ready >= 2, `${name}: initial paused frame did not load`);
    assert(initial.overflowX <= 0, `${name}: horizontal overflow ${initial.overflowX}px`);
    assert(initial.overflowY <= 0, `${name}: page overflow ${initial.overflowY}px`);
    if (portrait) {
      const layout = await page.evaluate(() => {
        const top = document.querySelector('.topbar').getBoundingClientRect();
        return {
          topH: top.height,
          brandDisplay: getComputedStyle(document.querySelector('.brand')).display,
          headerEventVisible: document.querySelector('#prev-event').getClientRects().length > 0,
          mobileEventVisible: document.querySelector('#prev-event-mobile').getClientRects().length > 0,
          filterLabelDisplay: getComputedStyle(document.querySelector('#filter-label')).display,
        };
      });
      assert(layout.topH <= 49, `${name}: portrait header is ${layout.topH}px, expected one 48px row`);
      assert(layout.brandDisplay === 'none', `${name}: portrait header still shows the title`);
      assert(!layout.headerEventVisible && layout.mobileEventVisible, `${name}: event buttons were not moved to the tab row`);
      assert(layout.filterLabelDisplay === 'none', `${name}: portrait filter should be icon-only`);
    }
    await saveShot('timeline');

    // Date button opens a dark calendar popover that marks footage days and disables the rest.
    await page.locator('#date-btn').click();
    await page.locator('#calendar').waitFor({ state: 'visible' });
    const calendarState = await page.evaluate(() => {
      const days = [...document.querySelectorAll('#cal-grid .cal-day')];
      const today = new Date().toLocaleDateString('sv-SE', { timeZone: 'Europe/London' });
      const future = days.filter((day) => day.dataset.date > today);
      return {
        month: document.querySelector('#cal-month').textContent,
        days: days.length,
        footage: days.filter((day) => day.classList.contains('has-footage')).length,
        selected: days.filter((day) => day.classList.contains('selected')).length,
        disabled: days.filter((day) => day.disabled).length,
        futureEnabled: future.filter((day) => !day.disabled).length,
        background: getComputedStyle(document.querySelector('#calendar')).backgroundColor,
      };
    });
    assert(/December 2026/.test(calendarState.month), `${name}: calendar month was ${calendarState.month}`);
    assert(calendarState.footage > 0, `${name}: calendar did not mark footage days`);
    assert(calendarState.selected === 1, `${name}: calendar did not mark the selected day`);
    assert(calendarState.disabled > 0, `${name}: calendar did not disable unavailable days`);
    assert(calendarState.futureEnabled === 0, `${name}: future days should be disabled`);
    assert(calendarState.background !== 'rgba(0, 0, 0, 0)', `${name}: calendar has no background`);
    await page.keyboard.press('Escape');
    await page.locator('#calendar').waitFor({ state: 'hidden' });
    assert(await page.evaluate(() => document.activeElement && document.activeElement.id === 'date-btn'), `${name}: Escape did not return focus to the date button`);

    // Zoom buttons keep the anchor time (the handlebar at viewport centre) in place.
    const anchorBefore = await page.evaluate(() => {
      const rect = document.querySelector('#timeline-handlebar').getBoundingClientRect();
      return { text: document.querySelector('#handlebar-time').textContent, y: rect.y + rect.height / 2 };
    });
    await page.locator('#zoom-in').click();
    await sleep(150);
    const zoomIn = await page.evaluate(() => {
      const rect = document.querySelector('#timeline-handlebar').getBoundingClientRect();
      return {
        zoom: document.querySelector('#timeline').dataset.zoom,
        text: document.querySelector('#handlebar-time').textContent,
        y: rect.y + rect.height / 2,
      };
    });
    assert(zoomIn.zoom === '15s', `${name}: zoom-in should reach 15s, got ${zoomIn.zoom}`);
    assert(zoomIn.text === anchorBefore.text, `${name}: zoom anchor time moved ${anchorBefore.text} -> ${zoomIn.text}`);
    assert(Math.abs(zoomIn.y - anchorBefore.y) < 2.5, `${name}: zoom anchor y moved ${anchorBefore.y} -> ${zoomIn.y}`);
    await page.locator('#zoom-out').click();
    await sleep(150);
    const zoomOut = await page.evaluate(() => {
      const rect = document.querySelector('#timeline-handlebar').getBoundingClientRect();
      return {
        zoom: document.querySelector('#timeline').dataset.zoom,
        text: document.querySelector('#handlebar-time').textContent,
        y: rect.y + rect.height / 2,
      };
    });
    assert(zoomOut.zoom === '30s', `${name}: zoom-out should return to 30s`);
    assert(zoomOut.text === anchorBefore.text && Math.abs(zoomOut.y - anchorBefore.y) < 2.5, `${name}: zoom-out moved anchor`);

    // Click/tap seek while paused: loads the paused frame at the new time.
    const timeline = await page.locator('#timeline').boundingBox();
    const handleCenter = await page.evaluate(() => {
      const rect = document.querySelector('#timeline-handlebar').getBoundingClientRect();
      return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
    });
    const seekX = handleCenter.x;
    const seekY = handleCenter.y + 60;
    await clickAt(page, seekX, seekY, touch);
    await page.waitForFunction((old) => document.querySelector('#handlebar-time').textContent !== old, initial.handle, { timeout: 5000 });
    await page.waitForFunction(() => document.querySelector('#spinner').hidden === false, null, { timeout: 5000 });
    await waitForFrame(page);
    const pausedSeek = await getState(page);
    assert(pausedSeek.handle !== initial.handle, `${name}: click-seek did not move time`);
    assert(pausedSeek.paused && pausedSeek.ready >= 2, `${name}: paused seek did not load a frame`);
    assert(await framePixels(page) > 1000, `${name}: paused seek frame is blank`);

    // Handle drag: no media requests while dragging, and a debounce before the request after release.
    const dragBox = await page.locator('#timeline-handlebar').boundingBox();
    const dragX = dragBox.x + dragBox.width / 2;
    const dragY = dragBox.y + dragBox.height / 2;
    const beforeDrag = requests.length;
    const downAt = Date.now();
    await page.mouse.move(dragX, dragY);
    await page.mouse.down();
    for (let step = 1; step <= 5; step += 1) {
      await page.mouse.move(dragX, dragY + step * 8);
      await sleep(25);
    }
    const during = requests.slice(beforeDrag).filter((r) => r.at >= downAt);
    const upAt = Date.now();
    await page.mouse.up();
    await sleep(180);
    const earlyAfter = requests.slice(beforeDrag).filter((r) => r.at > upAt && r.at < upAt + 240);
    assert(during.length === 0, `${name}: media request during drag: ${during.map((r) => r.path).join(', ')}`);
    assert(earlyAfter.length === 0, `${name}: media request within debounce window: ${earlyAfter.map((r) => r.path).join(', ')}`);
    await page.waitForFunction(() => document.querySelector('#spinner').hidden === false, null, { timeout: 5000 });
    await waitForFrame(page);
    const settledAfter = requests.slice(beforeDrag).filter((r) => r.at > upAt);
    assert(settledAfter.every((r) => r.at - upAt >= 240), `${name}: drag seek settled before debounce`);
    assert(settledAfter.length > 0, `${name}: drag seek made no media request after debounce`);
    const afterDrag = await getState(page);
    assert(afterDrag.handle !== pausedSeek.handle, `${name}: drag did not move the handlebar`);
    assert(afterDrag.paused, `${name}: drag should stay paused`);
    assert(await framePixels(page) > 1000, `${name}: dragged frame is blank`);

    // Play, then seek while playing.
    await hoverFrame();
    await page.locator('#play').click();
    await waitForPlaying(page);
    await sleep(900);
    const playing = await getState(page);
    assert(!playing.paused, `${name}: play did not start playback`);
    assert(playing.ariaNow !== afterDrag.ariaNow || playing.currentTime !== afterDrag.currentTime, `${name}: playback time did not advance`);
    const pauseIcon = async () => page.evaluate(() => {
      const button = document.querySelector('#play');
      const pause = button.querySelector('.icon-pause');
      const play = button.querySelector('.icon-play');
      return {
        pauseVisible: !pause.hasAttribute('hidden') && pause.getClientRects().length > 0,
        playVisible: !play.hasAttribute('hidden') && play.getClientRects().length > 0,
        label: button.getAttribute('aria-label'),
        time: document.querySelector('video').currentTime,
      };
    });
    const iconA = await pauseIcon();
    assert(iconA.pauseVisible && !iconA.playVisible && iconA.label === 'Pause', `${name}: play button did not show pause while playing`);
    await sleep(300);
    const iconB = await pauseIcon();
    assert(iconB.time > iconA.time + 0.05, `${name}: video time did not advance while checking the pause icon`);
    assert(iconB.pauseVisible && !iconB.playVisible && iconB.label === 'Pause', `${name}: pause icon did not follow playback`);
    await hoverFrame();
    const playSeekX = handleCenter.x;
    const playSeekY = handleCenter.y - 30;
    await clickAt(page, playSeekX, playSeekY, touch);
    await page.waitForFunction((old) => document.querySelector('#timeline').getAttribute('aria-valuenow') !== String(old), playing.ariaNow, { timeout: 5000 });
    await waitForPlaying(page);
    await sleep(450);
    const playingSeek = await getState(page);
    assert(!playingSeek.paused && playingSeek.ready >= 3, `${name}: seek while playing did not resume`);
    assert(playingSeek.ariaNow !== playing.ariaNow, `${name}: seek while playing did not move time`);
    await hoverFrame();
    await sleep(350);
    await saveShot('playing');

    // Pause with space, then keyboard shortcuts (arrows, mute). Typing in inputs must be ignored.
    await page.keyboard.press('Space');
    await page.waitForFunction(() => document.querySelector('video').paused, null, { timeout: 5000 });
    const paused = await getState(page);
    const pausedIcon = await page.evaluate(() => {
      const button = document.querySelector('#play');
      const pause = button.querySelector('.icon-pause');
      const play = button.querySelector('.icon-play');
      return {
        pauseVisible: !pause.hasAttribute('hidden') && pause.getClientRects().length > 0,
        playVisible: !play.hasAttribute('hidden') && play.getClientRects().length > 0,
        label: button.getAttribute('aria-label'),
      };
    });
    assert(pausedIcon.playVisible && !pausedIcon.pauseVisible && pausedIcon.label === 'Play', `${name}: play button did not show play while paused`);
    await page.keyboard.press('ArrowRight');
    await sleep(80);
    const right = await getState(page);
    assert(right.ariaNow - paused.ariaNow === 10, `${name}: ArrowRight moved ${right.ariaNow - paused.ariaNow}s`);
    await page.keyboard.press('ArrowUp');
    await sleep(80);
    const up = await getState(page);
    assert(up.ariaNow - right.ariaNow === 1, `${name}: ArrowUp moved ${up.ariaNow - right.ariaNow}s`);
    await page.keyboard.press('ArrowDown');
    await sleep(80);
    await page.keyboard.press('ArrowLeft');
    await sleep(80);
    const back = await getState(page);
    assert(back.ariaNow === paused.ariaNow, `${name}: arrow keys did not return to start`);
    await waitForFrame(page);

    await page.locator('#timeline').focus();
    const focusedBefore = Number(await page.evaluate(() => document.querySelector('#timeline').getAttribute('aria-valuenow')));
    await page.keyboard.press('ArrowRight');
    await sleep(80);
    const focusedAfter = Number(await page.evaluate(() => document.querySelector('#timeline').getAttribute('aria-valuenow')));
    assert(focusedAfter - focusedBefore === 10, `${name}: timeline focus arrow was double-handled (${focusedAfter - focusedBefore})`);
    await page.keyboard.press('ArrowLeft');
    await sleep(80);
    await page.evaluate(() => { if (document.activeElement) document.activeElement.blur(); });
    await waitForFrame(page);

    const muteBefore = (await getState(page)).muted;
    await page.locator('#volume').focus();
    await page.keyboard.press('m');
    await sleep(80);
    assert((await getState(page)).muted === muteBefore, `${name}: keyboard shortcut fired while focused in an input`);
    await page.locator('#timeline').focus();
    await page.keyboard.press('m');
    await sleep(80);
    assert((await getState(page)).muted !== muteBefore, `${name}: m shortcut did not toggle mute`);
    await page.keyboard.press('m');
    await sleep(80);
    assert((await getState(page)).muted === muteBefore, `${name}: m shortcut did not restore mute`);

    // Gap: zoom to the whole-day overview, click the 02:30-03:00 gap, then jump to nearest footage.
    await page.locator('#zoom-out').click();
    await sleep(150);
    assert((await getState(page)).zoom === 'overview', `${name}: overview zoom not reachable`);
    const day = await page.evaluate((date) => fetch(`/day/${date}`).then((r) => r.json()), DATE);
    const gap = day.spans[0][1];
    const gapTime = gap + 15 * 60;
    const geom = await page.evaluate(() => {
      const root = document.querySelector('#timeline');
      const rect = root.getBoundingClientRect();
      return { x: rect.x, y: rect.y, width: rect.width, height: rect.height, pps: Number(root.dataset.pxPerSec) };
    });
    const gapY = geom.y + 24 + (day.end - gapTime) * geom.pps;
    const gapX = geom.x + Math.min(geom.width / 2, 80);
    await clickAt(page, gapX, gapY, touch);
    await sleep(250);
    const inGap = await getState(page);
    assert(!inGap.gapHidden, `${name}: gap banner not shown`);
    assert(inGap.gapText.startsWith('No recording at'), `${name}: gap text missing (${inGap.gapText})`);
    assert(inGap.playDisabled, `${name}: play should be disabled in a gap`);
    await page.locator('#gap-jump').click();
    await waitForFrame(page);
    const jumped = await getState(page);
    assert(jumped.gapHidden, `${name}: gap banner did not close after jump`);
    assert(!jumped.playDisabled, `${name}: play still disabled after gap jump`);
    assert(jumped.paused && jumped.ready >= 2, `${name}: gap jump did not show a paused frame`);

    // Events tab: newest first, thumbnails load, click seeks and plays, type filter works.
    await page.locator(tabSelector('events')).click();
    await page.locator('#events-pane').waitFor({ state: 'visible' });
    await page.waitForFunction(() => {
      const cards = document.querySelectorAll('.event-card');
      return cards.length > 0 && [...cards].every((card) => card.classList.contains('is-marker') || card.querySelector('img')?.classList.contains('loaded'));
    }, null, { timeout: 30000 });
    const cards = await page.evaluate(() => [...document.querySelectorAll('.event-card')].map((card) => ({
      start: Number(card.dataset.start),
      label: card.getAttribute('aria-label'),
    })));
    assert(cards.length === 3, `${name}: expected 3 event cards, got ${cards.length}`);
    assert(cards[0].start > cards[1].start && cards[1].start > cards[2].start, `${name}: events are not newest first`);
    if (portrait) {
      const compact = await page.evaluate(() => {
        const pane = document.querySelector('#events-pane').getBoundingClientRect();
        const list = document.querySelector('.events-list');
        const style = getComputedStyle(list);
        const cards = [...document.querySelectorAll('.event-card')].map((card) => card.getBoundingClientRect());
        const gap = parseFloat(style.rowGap) || 0;
        const pitch = cards.length > 1 ? cards[1].y - cards[0].y : cards[0].height + gap;
        const thumb = document.querySelector('.event-thumb').getBoundingClientRect();
        return {
          cardH: cards[0].height,
          thumbW: thumb.width,
          capacity: Math.floor((pane.height - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom) + gap) / pitch),
        };
      });
      assert(compact.cardH <= 84, `${name}: event rows are too tall (${compact.cardH}px)`);
      assert(compact.thumbW >= 120 && compact.thumbW <= 136, `${name}: event thumbnail width is ${compact.thumbW}px`);
      assert(compact.capacity >= 4, `${name}: only ${compact.capacity} compact event rows fit on screen`);
    }
    const filterOptions = await page.evaluate(async () => {
      const button = document.querySelector('#filter-btn');
      button.click();
      await new Promise((resolve) => setTimeout(resolve, 30));
      const values = [...document.querySelectorAll('#filter-menu .filter-option')].map((option) => option.dataset.value);
      button.click();
      return values;
    });
    assert(filterOptions.includes('person'), `${name}: event type filter missing person option`);
    await page.locator('.event-card').last().click();
    await waitForPlaying(page);
    const eventPlaying = await getState(page);
    assert(!eventPlaying.paused, `${name}: event card click did not play`);
    assert(eventPlaying.ariaNow === cards[2].start || Math.abs(eventPlaying.ariaNow - cards[2].start) <= 1, `${name}: event click did not seek to its start`);
    assert((await framePixels(page)) > 1000, `${name}: event playback frame is blank`);
    await page.keyboard.press('Space');
    await page.waitForFunction(() => document.querySelector('video').paused, null, { timeout: 5000 });
    const activeAfterClick = await page.evaluate(() => [...document.querySelectorAll('.event-card[aria-current="true"]')].map((card) => Number(card.dataset.start)));
    assert(activeAfterClick.includes(cards[2].start), `${name}: active event card not highlighted`);
    await page.locator('#filter-btn').click();
    await page.locator('#filter-menu .filter-option[data-value="person"]').click();
    await sleep(200);
    assert((await getState(page)).cardCount === 3, `${name}: person filter should keep person events`);
    const filterActive = await page.evaluate(() => ({
      dotVisible: !document.querySelector('#filter-dot').hidden,
      checked: document.querySelector('#filter-menu .filter-option[data-value="person"]').getAttribute('aria-checked'),
      expanded: document.querySelector('#filter-btn').getAttribute('aria-expanded'),
    }));
    assert(filterActive.dotVisible && filterActive.checked === 'true' && filterActive.expanded === 'false', `${name}: active filter dot/menu state was wrong`);
    await page.waitForFunction(() => {
      const cards = document.querySelectorAll('.event-card');
      return cards.length > 0 && [...cards].every((card) => card.classList.contains('is-marker') || card.querySelector('img')?.classList.contains('loaded'));
    }, null, { timeout: 30000 });
    await sleep(300);
    await saveShot('events');

    if (portrait) {
      await page.setViewportSize({ width: 360, height: 780 });
      await sleep(150);
      const small = await page.evaluate(() => ({
        overflowX: document.documentElement.scrollWidth - window.innerWidth,
        topH: document.querySelector('.topbar').getBoundingClientRect().height,
      }));
      assert(small.overflowX <= 0, `${name}: horizontal overflow at 360px: ${small.overflowX}px`);
      assert(small.topH <= 49, `${name}: 360px header is ${small.topH}px, expected one 48px row`);
      await page.setViewportSize({ width: 390, height: 844 });
      await sleep(150);
    }

    // MQTT event markers: filter-aware, untrusted labels, preview -10s, gap message, timeline click.
    const firstSpan = day.spans[0];
    const markerAt = firstSpan[0] + 2 * 3600 + 10;
    const markerLabelText = 'Front <b>door</b> bell';
    await page.evaluate(async ({ at, label }) => {
      await fetch(`/_test/marker?at=${encodeURIComponent(at)}&label=${encodeURIComponent(label)}&icon=bell`);
    }, { at: markerAt, label: markerLabelText });
    // The person filter is still active: the new marker must not appear until it matches.
    await sleep(10500);
    const filteredMarkers = await page.evaluate(() => document.querySelectorAll('.event-card.is-marker').length);
    assert(filteredMarkers === 0, `${name}: marker ignored the active event filter`);
    await page.locator('#filter-btn').click();
    await page.locator('#filter-menu .filter-option[data-value="marker"]').click();
    await page.waitForFunction((expected) => {
      const cards = document.querySelectorAll('.event-card.is-marker');
      return cards.length === 1 && cards[0].querySelector('.event-kind')?.textContent === expected;
    }, markerLabelText, { timeout: 15000 });
    const markerCard = await page.evaluate((expected) => {
      const card = document.querySelector('.event-card.is-marker');
      const label = card.querySelector('.event-kind');
      const rect = label.getBoundingClientRect();
      return {
        text: label.textContent,
        labelW: rect.width,
        display: getComputedStyle(label).display,
        aria: card.getAttribute('aria-label') || '',
        injected: Boolean(card.querySelector('b, img[x], script')),
        glyph: Boolean(card.querySelector('.marker-glyph svg')),
        hasThumbImg: Boolean(card.querySelector('.event-thumb img')),
        label: expected,
      };
    }, markerLabelText);
    assert(markerCard.text === markerLabelText && !markerCard.injected,
      `${name}: marker label was not treated as untrusted text (${markerCard.text})`);
    assert(markerCard.display !== 'none' && markerCard.labelW > 20,
      `${name}: marker label is not visible (${markerCard.display})`);
    assert(markerCard.aria.includes('Front <b>door</b> bell') && markerCard.aria.includes('marker'),
      `${name}: marker card has no accessible label (${markerCard.aria})`);
    assert(markerCard.glyph && !markerCard.hasThumbImg, `${name}: marker icon/thumbnail rendering is wrong`);

    // Selecting the marker card plays from 10 seconds before the press.
    await page.locator('.event-card.is-marker').first().click();
    await waitForPlaying(page);
    const markerPlaying = await getState(page);
    assert(!markerPlaying.paused, `${name}: marker card click did not play`);
    assert(Math.abs(markerPlaying.ariaNow - (markerAt - 10)) <= 4,
      `${name}: marker card did not seek to 10s before the press (at ${markerPlaying.ariaNow}, expected ${markerAt - 10})`);
    await page.keyboard.press('Space');
    await page.waitForFunction(() => document.querySelector('video').paused, null, { timeout: 5000 });

    // The timeline draws a distinct cyan marker and clicking it also selects the marker.
    await page.locator(tabSelector('timeline')).click();
    await page.locator('#timeline-pane').waitFor({ state: 'visible' });
    await page.locator('#timeline').focus();
    await page.keyboard.press('End');
    await sleep(500);
    await sleep(200);
    const timelineMarker = await page.evaluate(async ({ at, end }) => {
      const root = document.querySelector('#timeline');
      const zoom = root.dataset.zoom;
      const rect = root.getBoundingClientRect();
      const pps = Number(root.dataset.pxPerSec);
      const scroll = document.querySelector('#timeline-scroll');
      const canvas = document.querySelector('#timeline-canvas');
      const contentY = 24 + (end - at) * pps;
      scroll.scrollTop = Math.min(Math.max(0, scroll.scrollHeight - scroll.clientHeight),
        Math.max(0, contentY - rect.height / 2));
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const y = rect.y + contentY - scroll.scrollTop;
      const x = rect.x + rect.width / 2;
      const canvasRect = canvas.getBoundingClientRect();
      const px = Math.round((x - canvasRect.left) * (canvas.width / canvasRect.width));
      const py = Math.round((y - canvasRect.top) * (canvas.height / canvasRect.height));
      const data = canvas.getContext('2d').getImageData(px, py, 1, 1).data;
      return { x, y, zoom, pixel: [...data], width: rect.width, height: rect.height, top: rect.top, bottom: rect.bottom };
    }, { at: markerAt, end: day.end });
    assert(timelineMarker.zoom === 'overview', `${name}: marker timeline check expected overview zoom (${timelineMarker.zoom})`);
    assert(timelineMarker.pixel[1] > 110 && timelineMarker.pixel[2] > 110 && timelineMarker.pixel[0] < 100,
      `${name}: distinct marker not drawn on timeline (pixel ${timelineMarker.pixel.join(',')})`);
    const timelineRequestsBefore = requests.length;
    await clickAt(page, timelineMarker.x, timelineMarker.y, touch);
    await waitForPlaying(page);
    const markerTimelinePlaying = await getState(page);
    assert(requests.length > timelineRequestsBefore, `${name}: timeline marker click did not load recording media`);
    assert(Math.abs(markerTimelinePlaying.ariaNow - (markerAt - 10)) <= 4,
      `${name}: timeline marker click did not seek to 10s before press (at ${markerTimelinePlaying.ariaNow})`);
    await page.keyboard.press('Space');
    await page.waitForFunction(() => document.querySelector('video').paused, null, { timeout: 5000 });

    // A marker with no footage shows the existing gap message.
    const gapMarkerAt = day.spans[0][1] + 15 * 60;
    await page.locator(tabSelector('events')).click();
    await page.locator('#events-pane').waitFor({ state: 'visible' });
    await page.evaluate(async ({ at }) => {
      await fetch(`/_test/marker?at=${encodeURIComponent(at)}&label=Gap%20marker&icon=marker`);
    }, { at: gapMarkerAt });
    await page.waitForFunction(() => document.querySelectorAll('.event-card.is-marker').length === 2,
      null, { timeout: 15000 });
    await page.locator(`.event-card.is-marker[data-start="${gapMarkerAt}"]`).click();
    await page.waitForFunction(() => !document.querySelector('#gap-banner').hidden, null, { timeout: 5000 });
    const gapMarkerState = await getState(page);
    assert(gapMarkerState.gapText.startsWith('No recording at'), `${name}: gap marker text missing (${gapMarkerState.gapText})`);
    assert(gapMarkerState.playDisabled, `${name}: play should be disabled for a marker in a gap`);

    // Reset the filter for the remaining checks.
    await page.locator('#filter-btn').click();
    await page.locator('#filter-menu .filter-option[data-value=""]').click();
    await sleep(150);

    // Live view
    const waitLiveOff = async (label) => {
      await page.waitForFunction(() => {
        const btn = document.querySelector('#live-btn');
        return btn.getAttribute('aria-pressed') === 'false'
          && document.querySelector('#live-controls').hidden
          && !document.querySelector('#controls').hidden;
      }, null, { timeout: 15000 });
      await sleep(150);
      const frozen = liveRequests.length;
      await sleep(1200);
      assert(liveRequests.length === frozen, `${name}: /live requests continued after leaving live via ${label}`);
    };
    const enterLiveQuick = async (label) => {
      const before = liveRequests.length;
      await page.locator('#live-btn').click();
      await page.waitForFunction(() => {
        const btn = document.querySelector('#live-btn');
        return btn.getAttribute('aria-pressed') === 'true' && !document.querySelector('#live-controls').hidden;
      }, null, { timeout: 20000 });
      await waitUntil(() => liveRequests.length > before, 12000, `${name}: ${label} live request`);
    };
    const today = await page.evaluate(() => new Date().toLocaleDateString('sv-SE', { timeZone: 'Europe/London' }));

    await page.locator(tabSelector('timeline')).click();
    await page.locator('#timeline-pane').waitFor({ state: 'visible' });
    const liveButtonOk = await page.evaluate(() => {
      const btn = document.querySelector('#live-btn');
      const rect = btn.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && rect.x >= 0 && rect.y >= 0
        && rect.right <= window.innerWidth && rect.bottom <= window.innerHeight
        && btn.getAttribute('aria-label') === 'Live view' && btn.textContent.includes('Live');
    });
    assert(liveButtonOk, `${name}: Live button is not visible and accessible`);
    const beforeLive = await getState(page);
    assert(beforeLive.liveControlsHidden && !beforeLive.controlsHidden, `${name}: live controls should start hidden`);

    await page.locator('#live-btn').click();
    await waitForLivePlaying(page);
    await page.waitForFunction(() => document.querySelector('#live-status').textContent === '', null, { timeout: 5000 });
    assert(liveRequests.some((r) => r.path === '/live/sd/stream.mp4'),
      `${name}: SD live did not use the low-latency MP4 stream`);
    assert(!liveRequests.some((r) => r.path === '/live/sd/index.m3u8'),
      `${name}: SD live fell back to HLS in a MediaSource browser`);
    // The SD playhead must stay close to the live (buffered) edge.
    const sdLatency = [];
    for (let i = 0; i < 8; i += 1) {
      await sleep(200);
      const sample = await page.evaluate(() => {
        const video = document.querySelector('video');
        const ranges = video.buffered;
        if (!ranges.length) return null;
        const end = ranges.end(ranges.length - 1);
        return {
          latency: end - video.currentTime,
          ready: video.readyState,
          paused: video.paused,
          src: video.currentSrc || '',
        };
      });
      if (sample) sdLatency.push(sample);
    }
    assert(sdLatency.length >= 6, `${name}: SD live had no buffered media to measure`);
    assert(sdLatency.every((s) => s.src.startsWith('blob:') && !s.paused && s.ready >= 2),
      `${name}: SD live MediaSource playback was not running`);
    const maxSdLatency = Math.max(...sdLatency.map((s) => s.latency));
    const minSdLatency = Math.min(...sdLatency.map((s) => s.latency));
    assert(minSdLatency >= -0.25,
      `${name}: SD live playhead ran ${(-minSdLatency).toFixed(2)}s past the buffered edge`);
    assert(maxSdLatency <= 1.25,
      `${name}: SD live playhead stayed ${maxSdLatency.toFixed(2)}s behind the live edge`);
    const liveUi = await page.evaluate(() => {
      const q = (sel) => document.querySelector(sel);
      const rect = (sel) => {
        const r = q(sel).getBoundingClientRect();
        return { x: r.x, y: r.y, width: r.width, height: r.height, right: r.right, bottom: r.bottom };
      };
      const frame = rect('#player-frame');
      const badge = rect('#live-badge');
      const actions = rect('.live-actions');
      const overlaps = (a, b) => !(a.right <= b.x || b.right <= a.x || a.bottom <= b.y || b.bottom <= a.y);
      const video = q('video');
      const mute = q('#live-mute');
      return {
        pressed: q('#live-btn').getAttribute('aria-pressed'),
        dotHidden: q('#live-btn-dot').hidden,
        liveHidden: q('#live-controls').hidden,
        controlsHidden: q('#controls').hidden,
        badgeVisible: !q('#live-badge').hidden && q('#live-badge').textContent.includes('LIVE'),
        dotVisible: q('.live-dot').getClientRects().length > 0,
        dotColor: getComputedStyle(q('.live-dot')).backgroundColor,
        quality: q('#live-quality').textContent,
        qualityLabel: q('#live-quality').getAttribute('aria-label'),
        muteLabel: mute.getAttribute('aria-label'),
        muteOnIcon: mute.querySelector('.icon-vol-on').getClientRects().length > 0,
        muteOffIcon: mute.querySelector('.icon-vol-off').getClientRects().length > 0,
        fullscreenVisible: q('#live-fullscreen').getClientRects().length > 0,
        fullscreenLabel: q('#live-fullscreen').getAttribute('aria-label'),
        muted: video.muted,
        ariaNow: Number(q('#timeline').getAttribute('aria-valuenow')),
        now: Date.now() / 1000,
        handle: q('#handlebar-time').textContent,
        badgeInside: badge.x >= frame.x - 1 && badge.y >= frame.y - 1,
        actionsInside: actions.x >= frame.x - 1 && actions.y >= frame.y - 1
          && actions.right <= frame.right + 1 && actions.bottom <= frame.bottom + 1,
        overlap: overlaps(badge, actions),
        overflowX: document.documentElement.scrollWidth - window.innerWidth,
        overflowY: document.documentElement.scrollHeight - window.innerHeight,
      };
    });
    assert(liveUi.pressed === 'true' && !liveUi.dotHidden, `${name}: Live button did not show pressed state`);
    assert(!liveUi.liveHidden && liveUi.controlsHidden, `${name}: live controls did not replace recording controls`);
    assert(liveUi.badgeVisible && liveUi.dotVisible && liveUi.dotColor !== 'rgba(0, 0, 0, 0)', `${name}: red LIVE badge missing`);
    assert(liveUi.quality === 'SD' && liveUi.qualityLabel === 'Stream quality: SD', `${name}: live quality should default to SD`);
    assert(liveUi.muted && liveUi.muteLabel === 'Unmute' && liveUi.muteOffIcon && !liveUi.muteOnIcon,
      `${name}: live audio should start muted with an Unmute control`);
    assert(liveUi.fullscreenVisible && liveUi.fullscreenLabel === 'Fullscreen', `${name}: live fullscreen button missing or unlabeled`);
    assert(liveUi.badgeInside && liveUi.actionsInside && !liveUi.overlap, `${name}: live overlays overlap or clip the frame`);
    assert(liveUi.overflowX <= 0 && liveUi.overflowY <= 0, `${name}: live view overflow ${liveUi.overflowX}/${liveUi.overflowY}px`);
    assert(Math.abs(liveUi.ariaNow - liveUi.now) <= 5, `${name}: live timeline marker is ${Math.round(liveUi.now - liveUi.ariaNow)}s off now`);
    const londonNow = new Date().toLocaleTimeString('en-GB', { timeZone: 'Europe/London', hourCycle: 'h23' });
    assert(cyclicSecondsDiff(parseHms(liveUi.handle), parseHms(londonNow)) <= 12,
      `${name}: handlebar time ${liveUi.handle} is not live (now ${londonNow})`);
    await page.waitForFunction((from) => {
      const video = document.querySelector('video');
      return !video.paused && video.currentTime > from + 0.2;
    }, await page.evaluate(() => document.querySelector('video').currentTime), { timeout: 10000 });
    await saveShot('live');

    // Mute toggles with both the button and the m shortcut.
    await page.locator('#live-mute').click();
    await sleep(100);
    let muteState = await page.evaluate(() => {
      const v = document.querySelector('video');
      const btn = document.querySelector('#live-mute');
      return {
        muted: v.muted, label: btn.getAttribute('aria-label'),
        on: btn.querySelector('.icon-vol-on').getClientRects().length > 0,
        off: btn.querySelector('.icon-vol-off').getClientRects().length > 0,
      };
    });
    assert(!muteState.muted && muteState.label === 'Mute' && muteState.on && !muteState.off,
      `${name}: live unmute control did not unmute`);
    await page.locator('#live-mute').click();
    await sleep(100);
    muteState = await page.evaluate(() => ({
      muted: document.querySelector('video').muted,
      label: document.querySelector('#live-mute').getAttribute('aria-label'),
    }));
    assert(muteState.muted && muteState.label === 'Unmute', `${name}: live mute control did not re-mute`);
    await page.locator('#live-mute').focus();
    await page.keyboard.press('m');
    await sleep(100);
    assert((await page.evaluate(() => document.querySelector('video').muted)) === false, `${name}: m shortcut did not unmute live`);
    await page.keyboard.press('m');
    await sleep(100);
    assert((await page.evaluate(() => document.querySelector('video').muted)) === true, `${name}: m shortcut did not re-mute live`);
    await page.evaluate(() => { if (document.activeElement) document.activeElement.blur(); });

    // Switch SD -> HD, remembering the choice and stopping SD requests.
    const srcBeforeHd = await page.evaluate(() => document.querySelector('video').currentSrc || '');
    const beforeHdSwitch = liveRequests.length;
    await page.locator('#live-quality').click();
    await waitUntil(() => liveRequests.slice(beforeHdSwitch).some((r) => r.path === '/live/hd/index.m3u8'),
      12000, `${name}: HD playlist request`);
    await page.waitForFunction(() => {
      const btn = document.querySelector('#live-quality');
      return btn.textContent === 'HD' && btn.getAttribute('aria-label') === 'Stream quality: HD'
        && localStorage.getItem('tapo-live-quality') === 'hd';
    }, null, { timeout: 5000 });
    await waitForLivePlaying(page, srcBeforeHd);
    await page.waitForFunction(() => document.querySelector('#live-status').textContent === '', null, { timeout: 5000 });
    const afterHdSwitch = Date.now();
    await sleep(1200);
    assert(!liveRequests.some((r) => r.at >= afterHdSwitch && r.path.startsWith('/live/sd/')),
      `${name}: SD requests continued after switching to HD`);
    assert(liveUi.quality === 'SD', `${name}: default live quality check was invalidated`);

    // Fullscreen button enters and leaves fullscreen where the browser allows it.
    const fullscreenSupported = await page.evaluate(() => Boolean(document.fullscreenEnabled));
    if (fullscreenSupported) {
      await page.locator('#live-fullscreen').click();
      const enteredFs = await page.waitForFunction(() => {
        const btn = document.querySelector('#live-fullscreen');
        return Boolean(document.fullscreenElement) && btn.getAttribute('aria-label') === 'Exit fullscreen';
      }, null, { timeout: 4000 }).then(() => true).catch(() => false);
      if (enteredFs) {
        const fs = await page.evaluate(() => ({
          id: document.fullscreenElement.id,
          label: document.querySelector('#live-fullscreen').getAttribute('aria-label'),
        }));
        assert(fs.id === 'player-frame', `${name}: fullscreen element was ${fs.id}`);
        assert(fs.label === 'Exit fullscreen', `${name}: fullscreen button label did not change (${fs.label})`);
        await page.locator('#live-fullscreen').click();
        await waitUntil(async () => {
          const state = await page.evaluate(() => ({
            fs: Boolean(document.fullscreenElement),
            label: document.querySelector('#live-fullscreen').getAttribute('aria-label'),
          }));
          return !state.fs && state.label === 'Fullscreen';
        }, 5000, `${name}: leaving fullscreen`);
      }
    }

    // Hidden tab stops live after the grace period and resumes when visible.
    await page.evaluate(() => {
      window.__hiddenOverride = true;
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => window.__hiddenOverride });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await page.waitForFunction(() => document.querySelector('#live-status').textContent === 'Stopped — tab hidden',
      null, { timeout: 5000 });
    const hiddenLive = await page.evaluate(() => {
      const video = document.querySelector('video');
      return {
        pressed: document.querySelector('#live-btn').getAttribute('aria-pressed'),
        liveVisible: !document.querySelector('#live-controls').hidden,
        paused: video.paused,
        ready: video.readyState,
      };
    });
    assert(hiddenLive.pressed === 'true' && hiddenLive.liveVisible, `${name}: hidden tab left live mode`);
    assert(hiddenLive.paused && hiddenLive.ready <= 1, `${name}: hidden tab did not unload the live stream`);
    await sleep(250);
    const hiddenRequestCount = liveRequests.length;
    await sleep(1500);
    assert(liveRequests.length === hiddenRequestCount, `${name}: /live requests continued while the tab was hidden`);
    const beforeResume = liveRequests.length;
    await page.evaluate(() => {
      window.__hiddenOverride = false;
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await waitForLivePlaying(page);
    await page.waitForFunction(() => document.querySelector('#live-status').textContent === '', null, { timeout: 5000 });
    assert(liveRequests.length > beforeResume, `${name}: live did not request media again when visible`);
    assert(liveRequests.slice(beforeResume).some((r) => r.path.startsWith('/live/hd/')), `${name}: live did not resume HD`);

    // Offline: show an error with Retry, then recover after the camera returns.
    offlineExpected = true;
    await page.evaluate(() => fetch('/_test/offline').then((r) => r.text()));
    await page.waitForFunction(() => {
      const state = document.querySelector('#state');
      return !state.hidden && document.querySelector('#state-title').textContent === 'Camera is offline'
        && !document.querySelector('#state-retry').hidden;
    }, null, { timeout: 40000 });
    const offlineUi = await page.evaluate(() => {
      const box = (sel) => document.querySelector(sel).getBoundingClientRect();
      const frame = box('#player-frame');
      const retry = box('#state-retry');
      return {
        title: document.querySelector('#state-title').textContent,
        detail: document.querySelector('#state-detail').textContent,
        retry: document.querySelector('#state-retry').textContent,
        pressed: document.querySelector('#live-btn').getAttribute('aria-pressed'),
        liveVisible: !document.querySelector('#live-controls').hidden,
        status: document.querySelector('#live-status').textContent,
        actionsHidden: getComputedStyle(document.querySelector('.live-actions')).visibility === 'hidden',
        retryInside: retry.top >= frame.top - 1 && retry.bottom <= frame.bottom + 1,
      };
    });
    assert(offlineUi.title === 'Camera is offline' && offlineUi.detail === 'The camera is not responding.',
      `${name}: offline copy was wrong (${offlineUi.title} / ${offlineUi.detail})`);
    assert(offlineUi.retry === 'Retry' && offlineUi.pressed === 'true' && offlineUi.liveVisible && offlineUi.status === '',
      `${name}: offline live state was wrong`);
    assert(offlineUi.retryInside, `${name}: offline Retry was clipped by the player frame`);
    assert(offlineUi.actionsHidden, `${name}: live actions stayed visible under the offline state`);
    await saveShot('live-offline');
    await page.evaluate(() => fetch('/_test/online').then((r) => r.text()));
    const beforeRetry = liveRequests.length;
    await page.locator('#state-retry').click();
    await waitForLivePlaying(page);
    await page.waitForFunction(() => document.querySelector('#state').hidden
      && document.querySelector('#live-status').textContent === '', null, { timeout: 30000 });
    offlineExpected = false;
    assert(liveRequests.slice(beforeRetry).some((r) => r.path.startsWith('/live/hd/')), `${name}: Retry did not restart live`);

    // Tapping the timeline leaves live, plays the recording and stops /live requests.
    for (let i = 0; i < 3; i += 1) {
      const zoom = await page.evaluate(() => document.querySelector('#timeline').dataset.zoom);
      if (zoom === '15s') break;
      await page.locator('#zoom-in').click();
      await sleep(100);
    }
    const zoomNow = await page.evaluate(() => document.querySelector('#timeline').dataset.zoom);
    assert(zoomNow === '15s', `${name}: could not zoom timeline for live-exit tap (${zoomNow})`);
    const todayDay = await page.evaluate((d) => fetch(`/day/${d}`).then((r) => r.json()), today);
    assert(todayDay.spans.length > 0, `${name}: today has no fake footage for live-exit checks`);
    const lastSpan = todayDay.spans[todayDay.spans.length - 1];
    const tapTarget = Math.max(lastSpan[0] + 5, lastSpan[1] - 180);
    const tapGeom = await page.evaluate(async ({ target, end }) => {
      const root = document.querySelector('#timeline');
      const scroll = document.querySelector('#timeline-scroll');
      const rect = root.getBoundingClientRect();
      const pps = Number(root.dataset.pxPerSec);
      const contentY = 24 + (end - target) * pps;
      const maxScroll = Math.max(0, scroll.scrollHeight - scroll.clientHeight);
      scroll.scrollTop = Math.min(maxScroll, Math.max(0, contentY - rect.height / 2));
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const y = rect.y + 24 + (end - target) * pps - scroll.scrollTop;
      return { x: rect.x + rect.width / 2, y, top: rect.y, bottom: rect.bottom };
    }, { target: tapTarget, end: todayDay.end });
    assert(tapGeom.y > tapGeom.top + 2 && tapGeom.y < tapGeom.bottom - 2, `${name}: timeline tap point ${tapGeom.y} is outside ${tapGeom.top}-${tapGeom.bottom}`);
    const recordedBeforeTap = requests.length;
    await clickAt(page, tapGeom.x, tapGeom.y, touch);
    await waitLiveOff('timeline tap');
    await waitForPlaying(page);
    const afterTap = await getState(page);
    assert(!afterTap.paused && requests.length > recordedBeforeTap, `${name}: timeline tap did not play the recording`);
    assert(Math.abs(afterTap.ariaNow - tapTarget) <= 90, `${name}: timeline tap landed at ${afterTap.ariaNow}, expected about ${tapTarget}`);
    assert(afterTap.liveQuality === 'HD', `${name}: live controls should remain configured for HD`);

    // Leaving live via an event card.
    await enterLiveQuick('event');
    await page.locator(tabSelector('events')).click();
    await page.locator('#events-pane').waitFor({ state: 'visible' });
    await page.waitForFunction(() => document.querySelectorAll('.event-card').length > 0, null, { timeout: 10000 });
    const eventPick = await page.evaluate((spans) => {
      const starts = [...document.querySelectorAll('.event-card')].map((card) => Number(card.dataset.start));
      const inside = starts.find((start) => spans.some(([a, b]) => a <= start && start < b));
      return { start: inside ?? starts[starts.length - 1], inFootage: inside != null };
    }, todayDay.spans);
    const eventRequestsBefore = requests.length;
    await page.locator(`.event-card[data-start="${eventPick.start}"]`).click();
    await waitLiveOff('event card');
    await waitForPlaying(page);
    if (eventPick.inFootage) {
      const afterEvent = await getState(page);
      assert(requests.length > eventRequestsBefore, `${name}: event click did not load recording media`);
      assert(afterEvent.ariaNow >= eventPick.start - 2 && afterEvent.ariaNow <= eventPick.start + 25,
        `${name}: event click did not play near ${eventPick.start} (at ${afterEvent.ariaNow})`);
    }

    // Leaving live with the previous/next event button.
    await enterLiveQuick('prev-next');
    const stepSelector = await page.evaluate(() => {
      for (const sel of ['#prev-event', '#prev-event-mobile', '#next-event', '#next-event-mobile']) {
        const el = document.querySelector(sel);
        if (!el) continue;
        const rect = el.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0 && !el.disabled) return sel;
      }
      return null;
    });
    assert(stepSelector, `${name}: no enabled previous/next event button while live`);
    const stepRequestsBefore = requests.length;
    await page.locator(stepSelector).click();
    await waitLiveOff('prev/next event');
    await waitForPlaying(page);
    const afterStep = await getState(page);
    assert(requests.length > stepRequestsBefore, `${name}: prev/next did not load recording media`);
    assert(todayDay.events.some((ev) => afterStep.ariaNow >= ev.start - 2 && afterStep.ariaNow <= ev.end + 15),
      `${name}: prev/next did not play an event (at ${afterStep.ariaNow})`);

    // Changing day leaves live and plays that day's recording.
    await enterLiveQuick('day change');
    const dateBeforeChange = await page.evaluate(() => document.querySelector('#date-label').textContent);
    const changeRequestsBefore = requests.length;
    await page.locator('#prev-day').click();
    await waitLiveOff('day change');
    await waitForPlaying(page);
    const changed = await page.evaluate(() => ({
      date: document.querySelector('#date-label').textContent,
      paused: document.querySelector('video').paused,
    }));
    assert(changed.date !== dateBeforeChange, `${name}: changing day did not update the date`);
    assert(!changed.paused && requests.length > changeRequestsBefore, `${name}: changing day did not play the recording`);
    await waitForFrame(page);

    // Keyboard L enters and leaves live.
    const beforeL = liveRequests.length;
    await page.keyboard.press('l');
    await page.waitForFunction(() => document.querySelector('#live-btn').getAttribute('aria-pressed') === 'true'
      && !document.querySelector('#live-controls').hidden, null, { timeout: 20000 });
    await waitUntil(() => liveRequests.length > beforeL, 12000, `${name}: keyboard L live request`);
    await page.keyboard.press('l');
    await waitLiveOff('keyboard L');
    await waitForFrame(page);
    const afterL = await getState(page);
    assert(afterL.livePressed === 'false' && afterL.liveControlsHidden && !afterL.controlsHidden,
      `${name}: keyboard L did not return to recording mode`);

    // The HD preference survives a reload and seeds the next live session.
    assert(await page.evaluate(() => localStorage.getItem('tapo-live-quality')) === 'hd',
      `${name}: live quality preference was not stored as HD`);
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => {
      const handle = document.querySelector('#handlebar-time').textContent;
      const video = document.querySelector('video');
      return handle !== '--:--:--' && document.querySelector('#state').hidden
        && video.readyState >= 2 && document.querySelector('#spinner').hidden;
    }, null, { timeout: 30000 });
    const remembered = await page.evaluate(() => ({
      text: document.querySelector('#live-quality').textContent,
      label: document.querySelector('#live-quality').getAttribute('aria-label'),
      stored: localStorage.getItem('tapo-live-quality'),
    }));
    assert(remembered.text === 'HD' && remembered.label === 'Stream quality: HD' && remembered.stored === 'hd',
      `${name}: reload forgot HD preference`);
    const beforeReloadLive = liveRequests.length;
    await page.locator('#live-btn').click();
    await page.waitForFunction(() => document.querySelector('#live-btn').getAttribute('aria-pressed') === 'true'
      && document.querySelector('#live-quality').textContent === 'HD', null, { timeout: 20000 });
    await waitUntil(() => liveRequests.slice(beforeReloadLive).some((r) => r.path === '/live/hd/index.m3u8'),
      12000, `${name}: remembered HD playlist request`);
    const beforeBackSd = liveRequests.length;
    await page.locator('#live-quality').click();
    await page.waitForFunction(() => {
      const btn = document.querySelector('#live-quality');
      return btn.textContent === 'SD' && btn.getAttribute('aria-label') === 'Stream quality: SD'
        && localStorage.getItem('tapo-live-quality') === 'sd';
    }, null, { timeout: 5000 });
    await waitUntil(() => liveRequests.slice(beforeBackSd).some((r) => r.path === '/live/sd/stream.mp4'),
      12000, `${name}: SD stream request after toggling HD back to SD`);
    await page.locator('#live-btn').click();
    await waitLiveOff('live toggle');

    // SD-card overwrite: an event whose clips were overwritten stays listed, is
    // marked unavailable, loads no thumbnail, and selects as a gap.
    await page.evaluate(async () => {
      const response = await fetch('/_test/overwrite?day=2026-12-27&hour=4');
      if (!response.ok) throw new Error(`overwrite setup ${response.status}`);
    });
    await page.goto(`${BASE_URL}/?date=2026-12-27&livehidden=1`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => {
      const video = document.querySelector('video');
      const handle = document.querySelector('#handlebar-time').textContent;
      return handle !== '--:--:--' && document.querySelector('#state').hidden
        && video.readyState >= 2 && document.querySelector('#spinner').hidden;
    }, null, { timeout: 30000 });
    await page.locator(tabSelector('events')).click();
    await page.locator('#events-pane').waitFor({ state: 'visible' });
    await page.waitForFunction(() => {
      const cards = [...document.querySelectorAll('.event-card')];
      const unavailable = cards.filter((card) => card.classList.contains('is-unavailable'));
      return cards.length === 3 && unavailable.length === 1
        && cards.filter((card) => !card.classList.contains('is-unavailable'))
          .every((card) => card.querySelector('img')?.classList.contains('loaded'));
    }, null, { timeout: 30000 });
    const expiredCard = await page.evaluate(() => {
      const card = document.querySelector('.event-card.is-unavailable');
      const label = card.querySelector('.event-unavailable');
      const rect = label?.getBoundingClientRect();
      return {
        start: Number(card.dataset.start),
        hasImg: Boolean(card.querySelector('img')),
        placeholder: Boolean(card.querySelector('.thumb-placeholder')?.getClientRects().length),
        label: label?.textContent || '',
        labelVisible: Boolean(rect && rect.width > 20 && rect.height > 0
          && getComputedStyle(label).display !== 'none'),
        aria: card.getAttribute('aria-label') || '',
      };
    });
    assert(expiredCard.hasImg === false && expiredCard.placeholder,
      `${name}: unavailable event rendered a thumbnail or no placeholder`);
    assert(expiredCard.label === 'Unavailable' && expiredCard.labelVisible,
      `${name}: unavailable event label missing or hidden (${expiredCard.label})`);
    assert(expiredCard.aria.includes('unavailable'), `${name}: unavailable event aria label missing state`);
    assert(!requests.some((r) => r.path === `/thumb/${expiredCard.start}`),
      `${name}: unavailable event requested a thumbnail`);
    await page.locator('.event-card.is-unavailable').click();
    await page.waitForFunction(() => !document.querySelector('#gap-banner').hidden, null, { timeout: 5000 });
    const expiredGap = await getState(page);
    assert(expiredGap.gapText.startsWith('No recording at'),
      `${name}: unavailable event did not show gap handling (${expiredGap.gapText})`);
    assert(expiredGap.playDisabled, `${name}: play should be disabled for an unavailable event`);
    assert(!requests.some((r) => r.path === `/thumb/${expiredCard.start}`),
      `${name}: selecting unavailable event requested a thumbnail`);

    assert(pageErrors.length === 0, `${name}: page errors: ${pageErrors.join('; ')}`);
    assert(consoleErrors.length === 0, `${name}: console errors: ${consoleErrors.join('; ')}`);
    const finalState = await getState(page);
    assert(finalState.overflowX <= 0, `${name}: horizontal overflow at end: ${finalState.overflowX}px`);
    console.log(`ok ${name} ${width}x${height} (${requests.length} media requests)`);
  } finally {
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({ executablePath: findChromium() });
  try {
    const viewports = [
      { name: 'desktop', width: 1440, height: 900, touch: false, portrait: false },
      { name: 'portrait', width: 390, height: 844, touch: true, portrait: true },
      { name: 'landscape', width: 844, height: 390, touch: true, portrait: false },
    ];
    for (const viewport of viewports) {
      await runViewport(browser, viewport);
    }
    console.log('UI checks passed');
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error('UI check failed:', error.message || error);
  if (error && error.stack) console.error(error.stack.split('\n').slice(1, 4).join('\n'));
  process.exit(1);
});
