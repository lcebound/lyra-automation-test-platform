const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '..', 'app.js'), 'utf8');
const renderSource = source.slice(source.indexOf('const chaosObservationPages = new Map();'),
  source.indexOf('els.chaosToggleRuns?.addEventListener'));

function harness() {
  const context = vm.createContext({
    els: { chaosRunList: { innerHTML: '' }, chaosRunCount: {} },
    latestChaosRuns: [], chaosRunsExpanded: true, chaosFaultTypes: {},
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;'),
    statusClass: (status) => status,
  });
  const workloadStart = source.indexOf('function defaultFaultWorkload(');
  vm.runInContext(source.slice(workloadStart, source.indexOf('function defaultChaosClientRole(', workloadStart)), context);
  vm.runInContext(renderSource, context);
  return { context, render(run) {
    context.renderChaosRuns([run]);
    return context.els.chaosRunList.innerHTML;
  } };
}

test('v2 report separates requested allocator rate from achieved workload', () => {
  const html = harness().render({ id: 'memory-v2', status: 'passed', result: {
    action_results: [{ action: 'stop_performance_fault', role_id: 'windows_client', receipt: {
      fault_type: 'memory_churn', restored: true,
      requested_fault: { workload: { allocation_mib_per_second: 128 } },
      started_event: { actual_intensity: 8 },
      stopped_event: { workload_evidence: { workload_version: 2, execution_thread: 'worker',
        achieved_allocation_mib_per_second: 12, peak_live_bytes: 1048576,
        allocation_count: 100, free_count: 100, stopped: true, released: true, failed: false } },
    } }],
  } });
  assert.match(html, /分配预算 128 MiB\/s/);
  assert.match(html, /申请 12\.00 MiB\/s/);
  assert.match(html, /逻辑读写 0\.00 MiB\/s/);
  assert.match(html, /工作已停止，资源已释放/);
});

test('cleanup failure shows business result separately and offers resource recovery', () => {
  const html = harness().render({ id: 'run-1', status: 'cleanup_failed', result: {
    experiment_validity: 'valid', business_outcome: 'passed', cleanup_status: 'failed',
    cleanup_errors: ['ADB unreachable'],
  } });
  assert.match(html, /环境清理失败/);
  assert.match(html, /业务 <b>通过/);
  assert.match(html, /环境 <b>失败/);
  assert.match(html, /ADB unreachable/);
  assert.match(html, /data-ack-chaos-cleanup="run-1"/);
  assert.doesNotMatch(html, /is-passed/);
});

test('manual recovery acknowledgement does not offer another release or claim business pass', () => {
  const html = harness().render({ id: 'run-2', status: 'cleanup_acknowledged', result: {
    experiment_validity: 'inconclusive', business_outcome: 'inconclusive', cleanup_status: 'manually_confirmed',
    cleanup_acknowledgement: { note: 'verified game processes stopped', at: '2026-09-07' },
  } });
  assert.match(html, /业务 <b>无法判断/);
  assert.match(html, /verified game processes stopped/);
  assert.doesNotMatch(html, /data-ack-chaos-cleanup/);
});

test('failure evidence is escaped and includes phase, fault and sample timing', () => {
  const html = harness().render({ id: 'run-3', status: 'assertions_failed', result: {
    assertion_results: [{ assertion_id: 'recovery', phase: 'recovery', fault_id: 'loss',
      metric: 'player.ready', expected: true, actual: false, passed: false,
      sample_count: 4, elapsed_seconds: 1, error: '<img src=x onerror=alert(1)>' }],
  } });
  assert.match(html, /recovery · loss/);
  assert.match(html, /4 次采样 \/ 1.00 秒/);
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /&lt;img/);
});

test('sample pagination displays raw values and a continuation control', () => {
  const h = harness();
  vm.runInContext(`chaosObservationPages.set('run-4', {items: [{assertion_id:'ready',
    phase:'during_fault', actual:false, expected:true, passed:false}], next_offset:100});`, h.context);
  const html = h.render({ id: 'run-4', status: 'inconclusive', result: {} });
  assert.match(html, /原始采样证据/);
  assert.match(html, /期望 true \/ 实际 false/);
  assert.match(html, /下一页采样/);
});

test('inconclusive network run explains missing business and duration evidence', () => {
  const html = harness().render({ id: 'run-5', status: 'inconclusive', result: {
    missing_network_business_evidence: ['loss-<unsafe>'],
    short_faults: ['short-loss'],
    short_control_windows: ['control-window'],
  } });
  assert.match(html, /业务链路证据不足/);
  assert.match(html, /实际故障时长不足/);
  assert.match(html, /对照观察窗口时长不足/);
  assert.match(html, /loss-&lt;unsafe&gt;/);
  assert.doesNotMatch(html, /<unsafe>/);
});
