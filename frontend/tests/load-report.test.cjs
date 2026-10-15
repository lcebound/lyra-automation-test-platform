const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '..', 'app.js'), 'utf8');
const renderer = source.slice(source.indexOf('function renderLoadTestRuns('),
  source.indexOf('function syncLoadTestTopologyControls('));

function render(run) {
  const context = vm.createContext({
    els: { loadTestRunList: { innerHTML: '' }, loadTestRunCount: {} },
    latestLoadTestRuns: [],
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;'),
  });
  vm.runInContext(renderer, context);
  context.renderLoadTestRuns(Array.isArray(run) ? run : [run]);
  return context.els.loadTestRunList.innerHTML;
}

test('historical failed real runs do not keep promising a future capacity report', () => {
  const html = render({ id: 'old', status: 'failed', execution_source: 'real', summary: {}, error: 'ConnectionTimeout' });
  assert.match(html, /本次没有可用容量结论/);
  assert.doesNotMatch(html, /运行结束后/);
});

test('failed preflight shows actual joining separately from Bridge and escapes diagnostic text', () => {
  const html = render({ id: 'preflight', status: 'failed', execution_source: 'real', summary: {
    preflight: { status: 'failed', probes: [{ bot_id: 'bot-00001', server_address: '127.0.0.1:7777', checks: [
      { name: 'bridge_connection', status: 'passed' },
      { name: 'server_join', status: 'failed', detail: '<img src=x onerror=alert(1)>' },
    ] }] },
  } });
  assert.match(html, /加压前预检：失败/);
  assert.match(html, /平台 Bridge 连接：通过/);
  assert.match(html, /游戏服务器入服：失败/);
  assert.match(html, /&lt;img/);
  assert.doesNotMatch(html, /<img/);
});

test('phase metrics do not present Bridge connections as effective gameplay players', () => {
  const html = render({ id: 'phase', status: 'failed', execution_source: 'real', phases: [{
    name: 'ramp', status: 'failed', target_users: 16, metrics: {
      max_active_users: 0, node_metrics: { bridge_connected_bot_count: { maximum: 16 }, server_joined_bot_count: { maximum: 0 } },
    },
  }] });
  assert.match(html, /16 目标 \/ 0 行为已开始/);
  assert.match(html, /Bridge 峰值 16 \/ 入服峰值 0/);
});

test('successful connection verification never claims a capacity result', () => {
  const html = render({ id: 'connection', status: 'completed', execution_source: 'real', summary: {
    purpose: 'connectivity', passed: true, official: false, connection_verified: true,
    message: '单 Bot 入服与行为验证通过，未执行阶梯加压，不形成容量结论。',
  } });
  assert.match(html, /连接验证通过/);
  assert.match(html, /不形成容量结论/);
  assert.doesNotMatch(html, /安全容量/);
});

test('real load validation passes without presenting an official capacity number', () => {
  const html = render({ id: 'behavior', status: 'completed', execution_source: 'real', summary: {
    purpose: 'behavior_validation', passed: true, official: false, behavior_verified: true,
    message: '已完成真实 Bot 阶梯负载验证。缺少服务端容量指标，不输出正式容量结论。',
  } });
  assert.match(html, /真实负载验证通过/);
  assert.doesNotMatch(html, /容量达标|安全容量/);
});

test('completed execution with insufficient evidence receives an amber result', () => {
  const html = render({ id: 'inconclusive', status: 'completed', execution_source: 'real', summary: { passed: false, official: false } });
  assert.match(html, /load-result-badge is-blocked/);
  assert.match(html, /证据不足/);
  assert.doesNotMatch(html, /load-test-run-card is-passed/);
});

test('older records are collapsed while the newest failure remains visible', () => {
  const html = render([
    { id: 'latest', status: 'failed', execution_source: 'real', config_snapshot: { definition: { name: 'new run' } } },
    { id: 'older', status: 'completed', execution_source: 'simulated', config_snapshot: { definition: { name: 'old run' } } },
  ]);
  assert.equal((html.match(/class="load-history-record"/g) || []).length, 1);
  assert.match(html, /<details class="load-history-record"><summary>/);
});

test('outdated environment responses cannot overwrite a newer ready state', async () => {
  const environmentSource = source.slice(source.indexOf('function syncLoadTestRunButtons('), source.indexOf('function addLoadTestPhase('));
  let resolveOld;
  const old = new Promise((resolve) => { resolveOld = resolve; });
  let requests = 0;
  const context = vm.createContext({
    els: { loadTestEnvironmentChecks: { innerHTML: '' }, loadTestEnvironmentStatus: {},
      loadTestConnectivityBtn: {}, loadTestCapacityBtn: {}, loadTestExecutor: { value: 'unreal_headless' }, loadTestExecute: { checked: true } },
    loadEnvironment: null, loadEnvironmentGeneration: 0, loadSubmissionBusy: false,
    readLoadTestDefinition: () => ({ executor: 'unreal_headless' }),
    getJson: () => ++requests === 1 ? old : Promise.resolve({ connectivity_ready: true, capacity_ready: false, supports_behavior_validation: true, checks: [] }),
    escapeHtml: (value) => String(value ?? ''),
  });
  vm.runInContext(environmentSource, context);
  const previous = context.refreshLoadTestEnvironment();
  await context.refreshLoadTestEnvironment();
  resolveOld({ connectivity_ready: false, capacity_ready: true, checks: [] });
  await previous;
  assert.equal(context.els.loadTestConnectivityBtn.disabled, false);
  assert.equal(context.els.loadTestCapacityBtn.disabled, false);
  assert.equal(context.els.loadTestCapacityBtn.textContent, '创建真实负载测试');
});
