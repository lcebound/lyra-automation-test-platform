const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

function harness() {
  const renders = [];
  const timers = [];
  const context = vm.createContext({ document: { hidden: false }, window: { setInterval: callback => timers.push(callback) },
    escapeHtml: value => String(value).replaceAll('<', '&lt;').replaceAll('>', '&gt;'),
    renderDevices: (...args) => renders.push(args), AbortSignal, AbortController, TextDecoder, API_ORIGIN: 'http://platform',
    getJson: async () => [{ id: 'phone', schedulable: true, monitor: { status: 'healthy' } }],
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'device-monitor.js'), 'utf8'), context);
  return { context, renders, timers };
}

test('health refresh preserves task selections and failures clear green status', async () => {
  const { context, renders } = harness();
  await context.refreshDeviceHealth();
  assert.equal(renders[0][1], false);
  context.getJson = async () => { throw new Error('offline'); };
  await context.refreshDeviceHealth();
  assert.equal(renders[1][0][0].monitor.status, 'unknown');
  assert.equal(renders[1][0][0].schedulable, false);
});

test('untrusted reason and node names are escaped', () => {
  const { context } = harness();
  const html = context.deviceHealthHtml({ owner_node_id: '<script>', monitor: { status: 'healthy', reason: '<img>' } });
  assert.ok(!html.includes('<script>'));
  assert.ok(!html.includes('<img>'));
});

test('SSE accepts fragmented UTF-8 snapshots and a disconnect clears green state', async () => {
  const { context, renders } = harness();
  let sender;
  const body = new ReadableStream({ start(controller) { sender = controller; } });
  context.window.LyraApiClient = { requestStream: async () => ({ body, headers: new Headers({ 'Content-Type': 'text/event-stream' }) }) };
  const connection = context.connectDeviceHealthStream();
  const snapshot = [{ id: '手机', schedulable: true, monitor: { status: 'healthy' } }];
  const bytes = new TextEncoder().encode(`event: devices\ndata: ${JSON.stringify(snapshot)}\n\n`);
  const split = bytes.findIndex(byte => byte > 127) + 1;
  sender.enqueue(bytes.slice(0, split));
  sender.enqueue(bytes.slice(split));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(renders[0][0][0].id, '手机');
  assert.equal(renders[0][1], false);
  // A concurrent fallback response may not overwrite an established stream.
  context.getJson = async () => [{ id: 'outdated-poll' }];
  await context.refreshDeviceHealth();
  assert.equal(renders.length, 1);
  sender.close();
  await connection;
  assert.equal(renders.at(-1)[0][0].monitor.status, 'unknown');
  assert.equal(renders.at(-1)[0][0].schedulable, false);
});

test('malformed stream data fails closed', async () => {
  const { context, renders } = harness();
  await context.refreshDeviceHealth();
  const body = new ReadableStream({ start(controller) {
    controller.enqueue(new TextEncoder().encode('event: devices\ndata: {invalid}\n\n'));
    controller.close();
  } });
  context.window.LyraApiClient = { requestStream: async () => ({ body, headers: new Headers({ 'Content-Type': 'text/event-stream' }) }) };
  await context.connectDeviceHealthStream();
  assert.equal(renders.at(-1)[0][0].monitor.status, 'unknown');
});
