const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

function harness() {
  const indicator = { dataset: {} };
  const label = {};
  const backendIndicator = { dataset: {} };
  const backendLabel = {};
  const timers = [];
  const events = {};
  const context = vm.createContext({
    document: {
      hidden: false,
      querySelector: (selector) => ({
        '#agentConnectionState': indicator, '#agentConnectionLabel': label,
        '#backendConnectionState': backendIndicator, '#backendConnectionLabel': backendLabel,
      })[selector],
      addEventListener: (event, callback) => { events[event] = callback; },
    },
    window: { setInterval: (callback, delay) => timers.push({ callback, delay }) },
    getJson: async (url) => ({ status: url === '/api/health' ? 'ok' : 'connected' }),
    AbortSignal,
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'agent-connection.js'), 'utf8'), context);
  return { context, indicator, label, backendIndicator, backendLabel, timers, events };
}

test('only a ready Agent displays connected and unexpected states fail closed', () => {
  const h = harness();
  const labels = { connected: '已连接', disconnected: '未连接', not_ready: '服务未就绪', unauthorized: '连接未授权' };
  for (const [status, label] of Object.entries(labels)) {
    h.context.renderAgentConnection(status);
    assert.equal(h.indicator.dataset.status, status);
    assert.equal(h.label.textContent, label);
  }
  h.context.renderAgentConnection('<unexpected>');
  assert.equal(h.indicator.dataset.status, 'unknown');
});

test('platform failures clear an old connected state and recovery updates it', async () => {
  const h = harness();
  await h.context.refreshAgentConnection();
  h.context.getJson = async () => { throw new Error('platform unavailable'); };
  await h.context.refreshAgentConnection();
  assert.equal(h.label.textContent, '无法查询');
  h.context.getJson = async () => ({ status: 'disconnected' });
  await h.context.refreshAgentConnection();
  assert.equal(h.label.textContent, '未连接');
});

test('slow probes do not overlap and polling resumes after completion', async () => {
  const h = harness();
  let release;
  let requests = 0;
  h.context.getJson = () => { requests++; return new Promise(resolve => { release = resolve; }); };
  const pending = h.context.refreshAgentConnection();
  await h.context.refreshAgentConnection();
  assert.equal(requests, 1);
  release({ status: 'connected' });
  await pending;
  h.context.getJson = async () => { requests++; return { status: 'not_ready' }; };
  await h.context.refreshAgentConnection();
  assert.equal(requests, 2);
  assert.equal(h.label.textContent, '服务未就绪');
});

test('hidden tabs pause probes and returning to the page refreshes status', async () => {
  const h = harness();
  let requests = 0;
  h.context.getJson = async () => { requests++; return { status: 'connected' }; };
  h.context.initializeAgentConnection();
  assert.equal(h.timers[0].delay, 15000);
  h.context.document.hidden = true;
  h.timers[0].callback();
  assert.equal(requests, 0);
  h.context.document.hidden = false;
  h.events.visibilitychange();
  await Promise.resolve();
  assert.equal(requests, 2);
});

test('backend and Agent status remain independent when the Agent is disconnected', async () => {
  const h = harness();
  h.context.getJson = async (url) => ({ status: url === '/api/health' ? 'ok' : 'disconnected' });
  await h.context.refreshServiceConnections();
  assert.equal(h.backendLabel.textContent, '已连接');
  assert.equal(h.label.textContent, '未连接');
  h.context.getJson = async () => { throw new Error('platform unavailable'); };
  await h.context.refreshServiceConnections();
  assert.equal(h.backendLabel.textContent, '未连接');
  assert.equal(h.label.textContent, '无法查询');
});
