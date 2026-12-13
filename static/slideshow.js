const params = new URLSearchParams(location.search);
const wrap = document.getElementById('wrap');
let image = document.getElementById('slide');
const pause = document.getElementById('pause');
const fullscreen = document.getElementById('fullscreen');
const empty = document.getElementById('empty');
const slideStatus = document.getElementById('slide-status');
const recentSlides = new Map();
const recentSlideLimit = 4;
const sort = params.get('sort') === 'taken' ? 'taken' : 'upload';
const order = params.get('order') === 'asc' ? 'asc' : 'desc';
const dir = (params.get('dir') || '').replace(/^\/+/, '').replace(/\\/g, '/').trim();
const dirs = (params.get('dirs') || '').split(',').map(value => value.trim()).filter(Boolean);

const requestedInterval = Number(params.get('interval'));
let interval = Number.isFinite(requestedInterval) && requestedInterval > 0
  ? Math.min(2_147_483, Math.max(1, requestedInterval)) : 6;
const speedFormat = new Intl.NumberFormat(uiLanguage, { maximumFractionDigits: 3 });
let shuffle = params.get('shuffle') === '1';
let paused = false;
let index = 0;
let items = [];
let timer;
let pendingImage;
let failedSource;
let idleTimer;
let loading = false;

function photoSource(photo) { return photo.url + '?v=' + photo.ts; }

function updateDetails(photo) {
  document.getElementById('caption').textContent = photo?.cap || '';
  document.getElementById('time').textContent = photo
    ? new Date(sort === 'taken' ? (photo.tk || photo.ts) : photo.ts).toLocaleString(uiLanguage) : '';
  document.getElementById('count').textContent = (photo ? index + 1 : 0) + ' / ' + items.length;
  if (photo) image.alt = photo.cap || text('Photo {number}', { number: index + 1 });
}

function displaySlide(candidate, photo, source) {
  candidate.id = 'slide';
  image.replaceWith(candidate);
  image = candidate;
  empty.hidden = true;
  slideStatus.textContent = '';
  updateDetails(photo);

  recentSlides.delete(source);
  recentSlides.set(source, candidate);
  if (recentSlides.size > recentSlideLimit) recentSlides.delete(recentSlides.keys().next().value);
}

function render(manual = false) {
  document.getElementById('speed').textContent = text('{seconds}s per photo', { seconds: speedFormat.format(interval) });
  const photo = items[index];
  const source = photo ? photoSource(photo) : null;
  if (pendingImage && pendingImage.getAttribute('src') !== source) {
    const superseded = pendingImage;
    pendingImage = undefined;
    superseded.removeAttribute('src');
  }
  if (!photo) {
    image.hidden = true;
    image.removeAttribute('src');
    empty.hidden = false;
    slideStatus.textContent = '';
    updateDetails();
    return;
  }
  if (image.getAttribute('src') === source) {
    slideStatus.textContent = '';
    updateDetails(photo);
    return;
  }
  if (manual) slideStatus.textContent = text('Loading photo…');
  if (pendingImage || failedSource === source) return;

  cancelAdvance();
  const cached = recentSlides.get(source);
  if (cached) {
    displaySlide(cached, photo, source);
    schedule();
    return;
  }
  const candidate = new Image();
  pendingImage = candidate;
  candidate.src = source;
  candidate.decode().then(() => {
    if (pendingImage !== candidate) return;
    pendingImage = undefined;
    displaySlide(candidate, items[index], source);
    schedule();
  }, () => {
    if (pendingImage !== candidate) return;
    pendingImage = undefined;
    failedSource = source;
    slideStatus.textContent = text('Could not load photo.');
    schedule();
  });
}

function show(position, manual) {
  if (!items.length) return;
  index = (position + items.length) % items.length;
  failedSource = undefined;
  render(manual);
}

function randomOrder(photos) {
  return photos.map(photo => [Math.random(), photo])
    .sort((a, b) => a[0] - b[0]).map(([, photo]) => photo);
}

async function refreshList() {
  if (loading) return;
  loading = true;
  const query = new URLSearchParams({ limit: '400', sort, order });
  if (dirs.length) query.set('dirs', dirs.join(','));
  else if (dir) query.set('dir', dir);
  try {
    const response = await fetch('/list?' + query, { cache: 'no-store' });
    if (response.status === 403 || response.status === 410) {
      location.reload();
      return;
    }
    if (!response.ok) throw new Error('Photo list unavailable');
    const incoming = (await response.json()).items || [];
    const incomingSources = new Set(incoming.map(photoSource));
    for (const source of recentSlides.keys()) {
      if (!incomingSources.has(source)) recentSlides.delete(source);
    }
    if (!incomingSources.has(image.getAttribute('src'))) {
      image.hidden = true;
      image.removeAttribute('src');
      empty.hidden = false;
      updateDetails();
    }
    const current = items[index]?.url;
    const previousUrls = new Set(items.map(photo => photo.url));
    const added = incoming.filter(photo => !previousUrls.has(photo.url));
    const incomingByUrl = new Map(incoming.map(photo => [photo.url, photo]));
    items = items.map(photo => incomingByUrl.get(photo.url)).filter(Boolean);
    const currentIndex = items.findIndex(photo => photo.url === current);
    items.splice(currentIndex + 1, 0, ...(shuffle ? randomOrder(added) : added));
    index = Math.max(0, currentIndex);
    empty.textContent = text('Waiting for photos…');
    if (items.length < 2) failedSource = undefined;
    render();
    if (items.length < 2) cancelAdvance();
    else if (timer === undefined) schedule();
  } catch {
    if (!items.length) empty.textContent = text('Could not load photos. Trying again soon.');
  } finally {
    loading = false;
  }
}

function cancelAdvance() {
  clearTimeout(timer);
  timer = undefined;
}
function schedule() {
  cancelAdvance();
  if (paused || pendingImage || items.length < 2) return;
  timer = setTimeout(() => {
    timer = undefined;
    show(index + 1);
  }, interval * 1000);
}

function togglePause() {
  paused = !paused;
  pause.textContent = text(paused ? 'Play' : 'Pause');
  schedule();
}
function step(offset) {
  show(index + offset, true);
  schedule();
}
function toggleFullscreen() {
  if (!document.fullscreenEnabled) return;
  const request = document.fullscreenElement ? document.exitFullscreen() : wrap.requestFullscreen();
  request.catch(() => {});
}
function showControls() {
  wrap.classList.remove('idle');
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => wrap.classList.add('idle'), 2500);
}

document.getElementById('previous').onclick = () => step(-1);
document.getElementById('next').onclick = () => step(1);
document.getElementById('hint').hidden = params.get('hint') === '0';
pause.onclick = togglePause;
fullscreen.hidden = !document.fullscreenEnabled;
fullscreen.onclick = toggleFullscreen;
document.addEventListener('fullscreenchange', () => {
  fullscreen.title = text(document.fullscreenElement ? 'Exit full screen' : 'Full screen');
  fullscreen.setAttribute('aria-label', fullscreen.title);
  showControls();
});
['pointermove', 'pointerdown', 'keydown'].forEach(action => document.addEventListener(action, showControls));
window.addEventListener('keydown', event => {
  if (event.altKey || event.ctrlKey || event.metaKey) return;
  const key = event.key.toLowerCase();
  if (key === ' ' && !event.target.closest?.('button, a, summary')) {
    event.preventDefault();
    togglePause();
  } else if (key === 'arrowright' || key === 'arrowleft') {
    event.preventDefault();
    step(key === 'arrowright' ? 1 : -1);
  } else if (key === 'f') toggleFullscreen();
  else if (key === 'r') refreshList();
  else if (key === 's') shuffle = !shuffle;
  else if (['+', '=', 'arrowup', '-', '_', 'arrowdown'].includes(key)) {
    const delta = ['+', '=', 'arrowup'].includes(key) ? 1 : -1;
    interval = Math.max(1, Math.min(60, interval + delta));
    render();
    schedule();
  }
});
render();
refreshList();
setInterval(refreshList, 10000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshList(); });
