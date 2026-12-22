const form = document.getElementById('uploadForm');
const fileInput = document.getElementById('file');
const captionInput = document.getElementById('caption');
const pinField = document.getElementById('uploadPinField');
const pinInput = document.getElementById('pin');
const submit = document.getElementById('uploadSubmit');
const statusEl = document.getElementById('status');
const selectionIssues = document.getElementById('selectionIssues');
const issues = document.getElementById('uploadIssues');
const prints = document.getElementById('prints');
const fields = [fileInput, captionInput, pinInput];
const uploadTypes = JSON.parse(fileInput.dataset.uploadTypes);
const maxBytes = Number(fileInput.dataset.maxBytes);

let uploading = false;
let pendingFiles = [];
let previewUrls = [];
let uploadCsrf = form.dataset.uploadCsrf;

function setStatus(message, kind = '') {
  statusEl.textContent = message;
  statusEl.className = kind;
}

function showIssue(list, message, file) {
  const issue = document.createElement('li');
  issue.textContent = file ? file.name + ' – ' + message : message;
  list.append(issue);
  list.hidden = false;
}

function clearIssues(list) {
  list.replaceChildren();
  list.hidden = true;
}

function showSelection(retrying) {
  const count = pendingFiles.length;
  document.getElementById('uploadFields').hidden = !count;
  document.getElementById('choose').textContent = count
    ? text('Change selection ({count})', { count }) : text('Choose photos');
  prints.replaceChildren();
  for (const url of previewUrls) URL.revokeObjectURL(url);
  previewUrls = pendingFiles.slice(0, 3).map(file => URL.createObjectURL(file));
  for (const url of previewUrls) {
    const image = document.createElement('img');
    image.alt = '';
    image.src = url;
    prints.append(image);
  }
  submit.textContent = text(retrying ? 'Retry remaining photos' : 'Upload photos');
}

function setUploading(active) {
  uploading = active;
  for (const field of fields) field.disabled = active;
  submit.disabled = active || !pendingFiles.length;
}

function selectionIssue(file) {
  const dot = file.name.lastIndexOf('.');
  const extension = dot > 0 && /[^.]/.test(file.name.slice(0, dot)) ? file.name.slice(dot).toLowerCase() : '';
  if (extension === '.dng') return text('Export this RAW/DNG photo as JPEG before uploading.');
  const allowedTypes = uploadTypes[extension];
  const mime = file.type.split(';', 1)[0].trim();
  if (!allowedTypes || (mime && mime !== 'application/octet-stream' && !allowedTypes.includes(mime))) {
    return text('Choose a JPG, PNG, GIF or WebP photo.');
  }
  if (file.size > maxBytes) {
    return text('Choose a smaller copy of this photo (up to {limit} MB).', { limit: maxBytes / (1024 * 1024) });
  }
  return '';
}

async function uploadPhoto(file, caption, headers) {
  const data = new FormData();
  data.append('file', file);
  if (caption) data.append('caption', caption);
  try {
    return await fetch('/upload', { method: 'POST', body: data, headers });
  } catch {
    return null;
  }
}

function uploadIssue(status) {
  if (status === 400) return text('Unsupported or damaged photo.');
  if (status === 413) return text('Photo exceeds the upload size, pixel, or frame limit.');
  if (status === 429) return text('Too many uploads. Try again shortly.');
  if (status >= 400 && status < 500 && status !== 408) {
    return text('Upload failed ({status}).', { status });
  }
  return text('Upload could not be confirmed. Check the gallery before trying again.');
}

fileInput.addEventListener('change', () => {
  setStatus('');
  clearIssues(selectionIssues);
  clearIssues(issues);
  pendingFiles = [];
  for (const file of fileInput.files) {
    const message = selectionIssue(file);
    if (message) showIssue(selectionIssues, message, file);
    else pendingFiles.push(file);
  }
  showSelection(false);
  submit.disabled = !pendingFiles.length;
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (uploading) return;
  const files = pendingFiles;
  if (!files.length) {
    setStatus(text('Select photos first.'), 'error');
    return;
  }

  const caption = captionInput.value.trim();
  const pin = pinInput.value.trim();
  const total = files.length;
  let uploaded = 0;
  pendingFiles = [];
  clearIssues(issues);
  setUploading(true);
  try {
    for (const [index, file] of files.entries()) {
      setStatus(total === 1 ? text('Uploading...')
        : text('Uploading {current} of {total}…', { current: index + 1, total }));
      const headers = {};
      if (uploadCsrf) headers['X-Upload-CSRF-Token'] = uploadCsrf;
      else if (pin) headers['X-Upload-Pin'] = pin;
      const response = await uploadPhoto(file, caption, headers);
      const status = response?.status ?? null;
      if (status === 201) {
        uploaded++;
        const token = response.headers.get('X-Upload-CSRF-Token');
        if (token) {
          uploadCsrf = token;
          pinInput.value = '';
          pinField.hidden = true;
        }
      } else if (status === 403) {
        if (uploadCsrf) {
          uploadCsrf = '';
          pinField.hidden = false;
          showIssue(issues, text('Enter the upload PIN again to continue.'));
        } else {
          showIssue(issues, text('Incorrect PIN or uploads disabled.'));
        }
        pendingFiles.push(...files.slice(index));
        break;
      } else {
        showIssue(issues, uploadIssue(status), file);
        if (status === 429) pendingFiles.push(file);
      }
    }

    if (uploaded === total) {
      form.reset();
      setStatus(total === 1 ? text('Upload successful!') : text('Uploaded {count} photos.', { count: uploaded }), 'ok');
    } else {
      if (!pendingFiles.length) fileInput.value = '';
      const message = total === 1 ? 'Uploaded {uploaded} of {total} photo.' : 'Uploaded {uploaded} of {total} photos.';
      setStatus(text(message, { uploaded, total }), 'error');
    }
    showSelection(pendingFiles.length > 0);
  } finally {
    setUploading(false);
  }
});
