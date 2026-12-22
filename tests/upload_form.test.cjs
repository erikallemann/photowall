const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = readFileSync(join(__dirname, '../static/upload_form.js'), 'utf8');
const maxBytes = 10 * 1024 * 1024;

function uploadForm(responses, uploadCsrf = '') {
  const elements = new Map();
  const requests = [];
  let active = 0;
  function element() {
    return {
      children: [],
      addEventListener(event, callback) { this[event] = callback; },
      replaceChildren() { this.children = []; },
      append(child) { this.children.push(child); },
      reset() {
        for (const id of ['file', 'caption', 'pin']) elements.get(id).value = '';
      },
    };
  }
  getElementById('uploadForm').dataset = { uploadCsrf };
  getElementById('uploadPinField').hidden = Boolean(uploadCsrf);
  function getElementById(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  }
  getElementById('file').dataset = {
    uploadTypes: JSON.stringify({
      '.jpg': ['image/jpeg', 'image/jpg', 'image/pjpeg'],
      '.jpeg': ['image/jpeg', 'image/jpg', 'image/pjpeg'],
      '.png': ['image/png', 'image/x-png'],
      '.gif': ['image/gif'],
      '.webp': ['image/webp'],
    }),
    maxBytes: String(maxBytes),
  };
  vm.runInNewContext(script, {
    document: { getElementById, createElement: element },
    FormData, URL,
    text: (message, values = {}) => message.replace(/\{(\w+)\}/g, (_, name) => values[name]),
    async fetch(url, { body, headers }) {
      assert.equal(++active, 1, 'uploads must be sequential');
      requests.push({
        url, pin: headers['X-Upload-Pin'], csrf: headers['X-Upload-CSRF-Token'], caption: body.get('caption'),
        photos: body.getAll('file').map(file => file.name),
      });
      await new Promise(resolve => setImmediate(resolve));
      active--;
      const response = responses.shift();
      assert.notEqual(response, undefined, 'unexpected request');
      if (response === null) throw new Error('Connection closed');
      return new Response(null, typeof response === 'number' ? { status: response } : response);
    },
  });

  return {
    requests,
    select(...files) {
      getElementById('file').files = files.map(file => typeof file === 'string' ? new File(['photo data'], file) : file);
      getElementById('file').change();
    },
    async send(pin) {
      getElementById('caption').value = 'Event photo';
      getElementById('pin').value = pin;
      await getElementById('uploadForm').submit({ preventDefault() {} });
    },
    previews: () => getElementById('prints').children.length,
    fieldsHidden: () => getElementById('uploadFields').hidden,
    selection: () => getElementById('choose').textContent,
    status: () => getElementById('status').textContent,
    label: () => getElementById('uploadSubmit').textContent,
    disabled: () => getElementById('uploadSubmit').disabled,
    pinHidden: () => getElementById('uploadPinField').hidden,
    issues: () => getElementById('uploadIssues').children.map(issue => issue.textContent),
    selectionIssues: () => getElementById('selectionIssues').children.map(issue => issue.textContent),
  };
}

test('a successful PIN unlocks the rest of the batch and later uploads in the same page', async () => {
  const token = 'upload-session';
  const form = uploadForm([{ status: 201, headers: { 'X-Upload-CSRF-Token': token } }, 201, 201, 201]);
  form.select('first.jpg', 'second.png', 'third.webp');
  await form.send('guest');
  assert.deepEqual(form.requests, ['first.jpg', 'second.png', 'third.webp'].map((name, index) => ({
    url: '/upload', pin: index === 0 ? 'guest' : undefined, csrf: index === 0 ? undefined : token,
    caption: 'Event photo', photos: [name],
  })));
  assert.equal(form.status(), 'Uploaded 3 photos.');
  assert.deepEqual(form.issues(), []);
  assert.equal(form.pinHidden(), true);
  form.select('fourth.jpg');
  await form.send('');
  assert.equal(form.status(), 'Upload successful!');
  assert.equal(form.requests.at(-1).csrf, token);
  assert.equal(form.requests.at(-1).pin, undefined);
});

test('a PIN failure stops the batch, and retry skips completed photos', async () => {
  const form = uploadForm([201, 403, 201, 201]);
  form.select('first.jpg', 'second.jpg', 'third.jpg');
  await form.send('old');
  assert.deepEqual(form.requests.map(request => request.photos[0]), ['first.jpg', 'second.jpg']);
  assert.equal(form.status(), 'Uploaded 1 of 3 photos.');
  assert.equal(form.label(), 'Retry remaining photos');
  await form.send('new');
  assert.deepEqual(form.requests.map(request => request.photos[0]),
    ['first.jpg', 'second.jpg', 'second.jpg', 'third.jpg']);
  assert.equal(form.requests.at(-1).pin, 'new');
  assert.equal(form.status(), 'Uploaded 2 photos.');
});

test('a stale session reveals the PIN field and keeps the selected photo for retry', async () => {
  const newToken = { status: 201, headers: { 'X-Upload-CSRF-Token': 'current-session' } };
  const form = uploadForm([403, newToken], 'old-session');
  assert.equal(form.pinHidden(), true);
  form.select('first.jpg');
  await form.send('');
  assert.equal(form.requests[0].csrf, 'old-session');
  assert.equal(form.pinHidden(), false);
  assert.match(form.issues()[0], /Enter the upload PIN again/);
  await form.send('new');
  assert.deepEqual(form.requests[1].photos, ['first.jpg']);
  assert.equal(form.requests[1].pin, 'new');
  assert.equal(form.pinHidden(), true);
});

test('rejected and unconfirmed photos are identified while the batch continues', async () => {
  const form = uploadForm([413, null, 201]);
  form.select('oversize.jpg', 'interrupted.jpg', 'third.jpg');
  await form.send('');
  assert.equal(form.requests.length, 3);
  assert.equal(form.status(), 'Uploaded 1 of 3 photos.');
  assert.equal(form.label(), 'Upload photos');
  assert.match(form.issues()[0], /oversize.jpg.*limit/);
  assert.match(form.issues()[1], /interrupted.jpg.*Check the gallery/);
});

test('unsupported and oversized files are flagged on selection and skipped in a mixed batch', async () => {
  const form = uploadForm([201, 201]);
  form.select('IMG_0706.DNG', 'IMG_0707.HEIC',
    new File(['photo data'], 'wrong-type.jpeg', { type: 'image/heic' }),
    new File([new Uint8Array(maxBytes + 1)], 'too-large.jpg', { type: 'image/jpeg' }),
    new File([new Uint8Array(maxBytes)], 'IMG_0708.JPEG', { type: 'image/pjpeg' }),
    new File(['photo data'], 'other.png', { type: 'application/octet-stream' }));
  assert.deepEqual(form.requests, []);
  assert.equal(form.disabled(), false);
  const skipped = form.selectionIssues();
  assert.equal(skipped.length, 4);
  assert.match(skipped[0], /IMG_0706.DNG.*Export this RAW\/DNG photo as JPEG/);
  assert.match(skipped[1], /IMG_0707.HEIC.*Choose a JPG/);
  assert.match(skipped[2], /wrong-type.jpeg.*Choose a JPG/);
  assert.match(skipped[3], /too-large.jpg.*up to 10 MB/);
  await form.send('');
  assert.deepEqual(form.requests.flatMap(request => request.photos), ['IMG_0708.JPEG', 'other.png']);
  assert.equal(form.status(), 'Uploaded 2 photos.');
  assert.deepEqual(form.selectionIssues(), skipped);
});

test('an invalid-only selection keeps upload disabled until a supported photo is selected', async () => {
  const form = uploadForm([201]);
  form.select('IMG_0706.dng');
  assert.equal(form.disabled(), true);
  await form.send('');
  assert.deepEqual(form.requests, []);
  form.select('IMG_0708.jpeg');
  assert.equal(form.disabled(), false);
  assert.deepEqual(form.selectionIssues(), []);
  await form.send('');
  assert.equal(form.status(), 'Upload successful!');
  assert.equal(form.disabled(), true);
});

test('the picker previews up to three valid photos and reflects only outstanding retries', async () => {
  const form = uploadForm([201, 201, 201, 429, 201]);
  form.select('a.jpg', 'b.jpg', 'c.jpg', 'd.jpg', 'bad.dng');
  assert.equal(form.previews(), 3);
  assert.equal(form.selection(), 'Change selection (4)');
  assert.equal(form.fieldsHidden(), false);
  await form.send('');
  assert.equal(form.previews(), 1);
  assert.equal(form.selection(), 'Change selection (1)');
  await form.send('');
  assert.equal(form.fieldsHidden(), true);
  assert.equal(form.previews(), 0);
  assert.equal(form.selection(), 'Choose photos');
});
