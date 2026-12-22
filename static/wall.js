const params = new URLSearchParams(location.search);
const projector = document.body.classList.contains('projector');
const grid = document.getElementById('grid');
const empty = document.getElementById('empty');
const status = document.getElementById('status');
const viewer = document.getElementById('viewer');
let viewerImage = document.getElementById('vimg');
const viewerStatus = document.getElementById('vstatus');
const recentViewerImages = new Map();
const recentViewerImageLimit = 4;
const fullscreen = document.getElementById('fullscreen');
const dateFormat = new Intl.DateTimeFormat(uiLanguage, {
  month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
});

let items = [];
let cards = new Map();
let lastList;
let timer;
let latestRequest = 0;
let viewing = [];
let currentPhoto = 0;
let pendingViewerImage;
let touchStart;
let sort = params.get('sort') === 'taken' ? 'taken' : 'upload';
let order = params.get('order') === 'asc' ? 'asc' : 'desc';
const preferredLayout = params.get('layout') || localStorage.getItem('pw_layout');
let layout = preferredLayout === 'columns' ? 'columns' : 'rows';
let uniform = (params.get('tiles') || localStorage.getItem('pw_uniform') || '0') === '1';
let dirs = [];

if (!projector) {
  try {
    const fromUrl = (params.get('dirs') || '').split(',').map(dir => dir.trim()).filter(Boolean);
    const stored = JSON.parse(localStorage.getItem('pw_dirs') || '[]');
    dirs = fromUrl.length ? fromUrl : (Array.isArray(stored) ? stored.filter(Boolean) : []);
  } catch {
    dirs = [];
  }
}

function updateUrl() {
  const url = new URL(location.href);
  if (dirs.length) url.searchParams.set('dirs', dirs.join(','));
  else url.searchParams.delete('dirs');
  url.searchParams.delete('dir');
  url.searchParams.set('sort', sort);
  url.searchParams.set('order', order);
  url.searchParams.set('layout', layout);
  url.searchParams.set('tiles', uniform ? '1' : '0');
  history.replaceState(null, '', url);
}

function applyLayout() {
  grid.classList.toggle('columns', layout === 'columns');
  grid.classList.toggle('rows', layout === 'rows');
  document.body.classList.toggle('uniform', uniform);
}

function startPolling() {
  clearInterval(timer);
  timer = setInterval(load, 15000);
}

function setupOptions() {
  const sortInput = document.getElementById('sort');
  const orderInput = document.getElementById('order');
  const layoutInput = document.getElementById('layout');
  const uniformInput = document.getElementById('uniform');
  const toggle = document.getElementById('toggle');

  sortInput.value = sort;
  orderInput.value = order;
  layoutInput.value = layout;
  uniformInput.checked = uniform;
  sortInput.onchange = () => { sort = sortInput.value; updateUrl(); load(); };
  orderInput.onchange = () => { order = orderInput.value; updateUrl(); load(); };
  layoutInput.onchange = () => {
    layout = layoutInput.value;
    localStorage.setItem('pw_layout', layout);
    applyLayout();
    updateUrl();
  };
  uniformInput.onchange = () => {
    uniform = uniformInput.checked;
    localStorage.setItem('pw_uniform', uniform ? '1' : '0');
    applyLayout();
    updateUrl();
  };
  document.getElementById('refresh').onclick = load;
  toggle.onclick = () => {
    const enabled = toggle.getAttribute('aria-pressed') !== 'true';
    toggle.setAttribute('aria-pressed', String(enabled));
    if (enabled) startPolling();
    else clearInterval(timer);
  };
  applyLayout();
  setupFolders();
}

async function setupFolders() {
  const list = document.getElementById('folderList');
  const search = document.getElementById('folderSearch');
  const selected = document.getElementById('selCount');
  let folders = [];

  function setFolders(next) {
    dirs = [...new Set(next)].sort((a, b) => a.localeCompare(b));
    localStorage.setItem('pw_dirs', JSON.stringify(dirs));
    updateUrl();
    load();
  }

  function renderFolders() {
    selected.textContent = text('Selected: {count}', { count: dirs.length });
    const query = search.value.trim().toLowerCase();
    list.replaceChildren(...folders.filter(dir => dir.toLowerCase().includes(query)).map(dir => {
      const row = document.createElement('label');
      row.className = 'folderrow';
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.checked = dirs.includes(dir);
      checkbox.onchange = () => {
        setFolders(checkbox.checked ? [...dirs, dir] : dirs.filter(value => value !== dir));
        selected.textContent = text('Selected: {count}', { count: dirs.length });
      };
      row.append(checkbox, dir);
      return row;
    }));
  }

  document.getElementById('clearFolders').onclick = () => { setFolders([]); renderFolders(); };
  search.oninput = renderFolders;
  try {
    const response = await fetch('/dirs?limit=2000', { cache: 'no-store' });
    if (response.ok) folders = (await response.json()).dirs || [];
  } catch {
    // The gallery can still load when folder browsing is unavailable.
  }
  renderFolders();
}

function timestampFor(photo) {
  const taken = sort === 'taken' && photo.tk != null;
  return {
    date: new Date(taken ? photo.tk : photo.ts),
    label: taken ? 'Taken {date}' : 'Uploaded {date}',
  };
}

function photoSource(photo) { return photo.url + '?v=' + photo.ts; }

function createCard(photo, { date, label }) {
  const card = document.createElement('article');
  card.className = 'card';
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'photo-button';
  const image = document.createElement('img');
  image.loading = projector ? 'eager' : 'lazy';
  image.decoding = 'async';
  image.alt = '';
  image.src = photoSource(photo) + '&size=tile';
  button.append(image);
  card.append(button);

  if (!projector) {
    const meta = document.createElement('div');
    meta.className = 'meta';
    if (photo.cap) {
      const caption = document.createElement('p');
      caption.textContent = photo.cap;
      meta.append(caption);
    }
    const stamp = document.createElement('time');
    stamp.dateTime = date.toISOString();
    stamp.textContent = text(label, { date: dateFormat.format(date) });
    meta.append(stamp);
    card.append(meta);
  }
  return card;
}

function render() {
  const nextCards = new Map();
  let position = grid.firstElementChild;
  items.forEach((photo, index) => {
    const timestamp = timestampFor(photo);
    const key = JSON.stringify([photo.url, photo.ts, photo.cap, timestamp.date.getTime(), timestamp.label]);
    const card = cards.get(key) || createCard(photo, timestamp);
    const button = card.firstElementChild;
    button.dataset.index = index;
    button.setAttribute('aria-label', photo.cap
      ? text('Open photo: {caption}', { caption: photo.cap })
      : text('Open photo {number}', { number: index + 1 }));
    if (card === position) position = position.nextElementSibling;
    else grid.insertBefore(card, position);
    nextCards.set(key, card);
  });
  for (const [key, card] of cards) {
    if (!nextCards.has(key)) card.remove();
  }
  cards = nextCards;
}

async function load() {
  const request = ++latestRequest;
  const query = new URLSearchParams({
    limit: projector ? '12' : '400',
    sort: projector ? 'upload' : sort,
    order: projector ? 'desc' : order,
  });
  if (dirs.length) query.set('dirs', dirs.join(','));
  try {
    const response = await fetch('/list?' + query, { cache: 'no-store' });
    if (response.status === 403 || response.status === 410) {
      window.location.reload();
      return;
    }
    if (!response.ok) throw new Error('Photo list unavailable');
    const incoming = (await response.json()).items || [];
    if (request !== latestRequest) return;
    const listKey = JSON.stringify([sort, incoming]);
    if (listKey !== lastList) {
      const incomingSources = new Set(incoming.map(photoSource));
      for (const source of recentViewerImages.keys()) {
        if (!incomingSources.has(source)) recentViewerImages.delete(source);
      }
      items = incoming;
      render();
      lastList = listKey;
    }
    const count = items.length;
    const countLabel = projector && count === 12 ? 'Latest {count} photos' : count === 1 ? '{count} photo' : '{count} photos';
    const label = text(countLabel, { count });
    if (status.textContent !== label) status.textContent = label;
    empty.hidden = count > 0;
  } catch {
    if (request === latestRequest) status.textContent = text('Could not load photos.');
  }
}

function cancelViewerLoad() {
  const pending = pendingViewerImage;
  pendingViewerImage = undefined;
  pending?.removeAttribute('src');
}

function displayViewerImage(candidate, alt) {
  candidate.id = 'vimg';
  candidate.alt = alt;
  viewerImage.replaceWith(candidate);
  viewerImage = candidate;
}

function showOriginal(candidate, source, alt) {
  displayViewerImage(candidate, alt);
  viewerStatus.textContent = '';
  recentViewerImages.delete(source);
  recentViewerImages.set(source, candidate);
  if (recentViewerImages.size > recentViewerImageLimit) {
    recentViewerImages.delete(recentViewerImages.keys().next().value);
  }
}

function showPhoto(index) {
  if (!viewing.length) return;
  currentPhoto = (index + viewing.length) % viewing.length;
  const photo = viewing[currentPhoto];
  const source = photoSource(photo);
  const alt = photo.cap || text('Photo {number}', { number: currentPhoto + 1 });
  const { date, label } = timestampFor(photo);
  const formattedDate = dateFormat.format(date);
  const stamp = projector ? formattedDate : text(label, { date: formattedDate });
  document.getElementById('vcap').textContent = [photo.cap, stamp].filter(Boolean).join(' · ');
  document.getElementById('vcount').textContent = (currentPhoto + 1) + ' / ' + viewing.length;
  if (pendingViewerImage?.getAttribute('src') === source || viewerImage.getAttribute('src') === source) return;

  cancelViewerLoad();
  const cached = recentViewerImages.get(source);
  if (cached) {
    showOriginal(cached, source, alt);
    return;
  }

  const preview = new Image();
  preview.className = 'viewer-preview';
  preview.fetchPriority = 'high';
  preview.addEventListener('load', () => {
    preview.style.setProperty('--viewer-preview-width', 100 * preview.naturalWidth / preview.naturalHeight + 'dvh');
  }, { once: true });
  preview.src = source + '&size=tile';
  displayViewerImage(preview, alt);
  viewerStatus.textContent = text('Loading photo…');

  const candidate = new Image();
  pendingViewerImage = candidate;
  candidate.src = source;
  candidate.decode().then(() => {
    if (pendingViewerImage !== candidate) return;
    pendingViewerImage = undefined;
    showOriginal(candidate, source, alt);
  }, () => {
    if (pendingViewerImage !== candidate) return;
    pendingViewerImage = undefined;
    viewerStatus.textContent = text('Could not load photo.');
  });
}

grid.addEventListener('click', event => {
  const button = event.target.closest('.photo-button');
  if (!button) return;
  viewing = items;
  showPhoto(Number(button.dataset.index));
  viewer.showModal();
});
document.getElementById('vclose').onclick = () => viewer.close();
document.getElementById('vprev').onclick = () => showPhoto(currentPhoto - 1);
document.getElementById('vnext').onclick = () => showPhoto(currentPhoto + 1);
viewer.addEventListener('click', event => { if (event.target === viewer) viewer.close(); });
viewer.addEventListener('close', () => {
  if (!viewer.open) cancelViewerLoad();
});
viewer.addEventListener('keydown', event => {
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    event.preventDefault();
    showPhoto(currentPhoto + (event.key === 'ArrowLeft' ? -1 : 1));
  }
});
viewer.addEventListener('touchstart', event => {
  touchStart = event.touches.length === 1 ? event.touches[0] : null;
}, { passive: true });
viewer.addEventListener('touchend', event => {
  if (!touchStart) return;
  const touch = event.changedTouches[0];
  const dx = touch.clientX - touchStart.clientX;
  const dy = touch.clientY - touchStart.clientY;
  if (Math.abs(dx) >= 50 && Math.abs(dx) > Math.abs(dy)) showPhoto(currentPhoto + (dx < 0 ? 1 : -1));
  else if (dy > 80) viewer.close();
  touchStart = null;
}, { passive: true });

if (projector) {
  fullscreen.hidden = !document.fullscreenEnabled;
  function toggleFullscreen() {
    const request = document.fullscreenElement ? document.exitFullscreen() : document.body.requestFullscreen();
    request.catch(() => {});
  }
  fullscreen.onclick = toggleFullscreen;
  document.addEventListener('keydown', event => {
    if (event.key.toLowerCase() === 'f' && !viewer.open && document.fullscreenEnabled) toggleFullscreen();
  });
} else {
  setupOptions();
}
load();
startPolling();
