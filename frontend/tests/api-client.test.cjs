const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

function harness(fetch) {
  const saved = new Map([['lyraTestPlatform.apiToken', 'browser-token']]);
  const prompts = [];
  const context = vm.createContext({ fetch, Headers,
    sessionStorage: { getItem: key => saved.get(key), setItem: (key, value) => saved.set(key, value), removeItem: key => saved.delete(key) },
    window: { prompt: (...args) => { prompts.push(args); return 'replacement-token'; } },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'api-client.js'), 'utf8'), context);
  return { api: context.window.LyraApiClient, prompts };
}

test('SSE uses an authorization header and returns a stream without parsing JSON', async () => {
  const { api } = harness(async (url, options) => {
    assert.equal(url, 'http://platform/api/devices/events');
    assert.equal(options.headers.get('X-Lyra-Token'), 'browser-token');
    assert.equal(options.promptForToken, undefined);
    return new Response(': keepalive\n\n', { headers: { 'content-type': 'text/event-stream' } });
  });
  const response = await api.requestStream('http://platform', '/api/devices/events');
  assert.equal(await response.text(), ': keepalive\n\n');
});

test('background stream authentication does not repeatedly prompt the user', async () => {
  const { api, prompts } = harness(async () => new Response('', { status: 401 }));
  await assert.rejects(api.requestStream('http://platform', '/api/devices/events'), /未授权/);
  assert.equal(prompts.length, 0);
});

test('normal JSON requests still support an interactive token retry', async () => {
  let attempts = 0;
  const { api, prompts } = harness(async (_url, options) => {
    if (++attempts === 1) return new Response('', { status: 401 });
    assert.equal(options.headers.get('X-Lyra-Token'), 'replacement-token');
    return new Response('{"ok":true}');
  });
  assert.deepEqual(await api.requestJson('http://platform', '/api/devices'), { ok: true });
  assert.equal(prompts.length, 1);
});
