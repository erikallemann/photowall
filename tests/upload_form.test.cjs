const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = readFileSync(join(__dirname, '../static/upload_form.js'), 'utf8');
const maxBytes = 10 * 1024 * 1024;

function uploadForm(responses) {
  const elements = new Map();
  const requests = [];
  let active = 0;
  function element() {
    return {
      children: [],
      addEventListener(event, callback) { this[event] = callback; },
      replaceChildren() { this.children = []; },
      append(child) { this.children.push(child); },
      reset() { elements.get('file').value = ''; },
    };
  }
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
    FormData,
    text: (message, values = {}) => message.replace(/\{(\w+)\}/g, (_, name) => values[name]),
    async fetch(url, { body, headers }) {
      assert.equal(++active, 1, 'uploads must be sequential');
      requests.push({
        url, pin: headers['X-Upload-Pin'], caption: body.get('caption'),
        photos: body.getAll('file').map(file => file.name),
      });
      await new Promise(resolve => setImmediate(resolve));
      active--;
      const status = responses.shift();
      assert.notEqual(status, undefined, 'unexpected request');
      if (status === null) throw new Error('Connection closed');
      return { status };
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
    status: () => getElementById('status').textContent,
    label: () => getElementById('uploadSubmit').textContent,
    disabled: () => getElementById('uploadSubmit').disabled,
    issues: () => getElementById('uploadIssues').children.map(issue => issue.textContent),
    selectionIssues: () => getElementById('selectionIssues').children.map(issue => issue.textContent),
  };
}

test('selected photos upload one at a time with the same caption and PIN', async () => {
  const form = uploadForm([201, 201, 201]);
  form.select('first.jpg', 'second.png', 'third.webp');
  await form.send('guest');
  assert.deepEqual(form.requests, ['first.jpg', 'second.png', 'third.webp'].map(name => ({
    url: '/upload', pin: 'guest', caption: 'Event photo', photos: [name],
  })));
  assert.equal(form.status(), 'Uploaded 3 photos.');
  assert.deepEqual(form.issues(), []);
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

test('rejected and unconfirmed photos are identified while the batch continues', async () => {
  const form = uploadForm([413, null, 201]);
  form.select('oversize.jpg', 'interrupted.jpg', 'third.jpg');
  await form.send('');
  assert.equal(form.requests.length, 3);
  assert.equal(form.status(), 'Uploaded 1 of 3 photos.');
  assert.equal(form.label(), 'Upload photos');
  assert.match(form.issues()[0], /oversize.jpg.*limit/);
  assert.match(form.issues()[1], /interrupted.jpg.*Check the photo wall/);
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
