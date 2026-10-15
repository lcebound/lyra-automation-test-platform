const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');
const source = fs.readFileSync(path.join(__dirname, '..', 'app.js'), 'utf8');
const begin = source.indexOf('function defaultFaultWorkload(');
const end = source.indexOf('function defaultChaosClientRole(', begin);
const context = vm.createContext({ escapeHtml: (value) => String(value).replaceAll('<', '&lt;') });
vm.runInContext(source.slice(begin, end), context);

test('memory controls preserve separate rates, seed and selected execution thread', () => {
  const container = { querySelectorAll: () => [
    { dataset: { workloadField: 'execution_thread' }, type: 'select-one', value: 'game_thread' },
    { dataset: { workloadField: 'allocation_rate_per_second' }, type: 'number', value: '500' },
    { dataset: { workloadField: 'allocation_mib_per_second' }, type: 'number', value: '32' },
    { dataset: { workloadField: 'touch_pages' }, type: 'checkbox', checked: true },
  ] };
  const workload = context.readFaultWorkloadFields(container, 'memory_churn', 12);
  assert.equal(workload.seed, 12);
  assert.equal(workload.execution_thread, 'game_thread');
  assert.equal(workload.allocation_rate_per_second, 500);
  assert.equal(workload.allocation_mib_per_second, 32);
  assert.equal(workload.touch_pages, true);
  assert.equal(context.readFaultWorkloadFields(container, 'gpu', 12), null);
});

test('empty growth time uses runtime default and bandwidth offers buffers', () => {
  const workload = context.readFaultWorkloadFields({ querySelectorAll: () => [
    { dataset: { workloadField: 'growth_seconds' }, type: 'number', value: '' },
  ] }, 'memory_retention', 1);
  assert.equal(workload.growth_seconds, undefined);
  assert.equal(workload.max_live_mib, 128);
  assert.match(context.renderFaultWorkloadFields('memory_bandwidth', context.defaultFaultWorkload('memory_bandwidth')), /buffer_mib/);
});

test('missing evidence does not turn into zero measurements or confirmed cleanup', () => {
  assert.equal(context.formatFaultWorkloadEvidence({}), '');
  const html = context.formatFaultWorkloadEvidence({ workload_version: 2, execution_thread: '<worker>',
    allocated_bytes: 1048576, achieved_allocation_mib_per_second: 4,
    processed_bytes: 0, stopped: true, released: false, failed: false });
  assert.match(html, /恢复待确认/);
  assert.match(html, /申请 4\.00 MiB\/s/);
  assert.match(html, /逻辑读写 0\.00 MiB\/s/);
  assert.doesNotMatch(html, /<worker>/);
});

test('v3 controls expose phase timings and allocator target versus hard limit', () => {
  const growth = context.defaultFaultWorkload('memory_retention');
  assert.equal(growth.ramp_up_seconds + growth.hold_seconds + growth.ramp_down_seconds, 5);
  assert.match(context.renderFaultWorkloadFields('memory_retention', growth), /ramp_up_seconds/);
  assert.match(context.renderFaultWorkloadFields('memory_retention', growth), /ramp_down_seconds/);
  const churn = context.defaultFaultWorkload('memory_churn');
  assert.equal(churn.target_allocations_per_sec, 1000);
  assert.equal(churn.max_mib_per_sec, 64);
  assert.match(context.renderFaultWorkloadFields('memory_churn', churn), /目标申请次数/);
  assert.match(context.renderFaultWorkloadFields('memory_churn', churn), /申请量上限/);
});

test('unified report never implies confirmed performance from completed execution', () => {
  const report = { fault_id: '<fault>', requested: { type: 'memory_churn',
    workload: { target_allocations_per_sec: 1000, max_mib_per_sec: 200, max_live_mib: 64 } },
    execution: { status: 'limited', limited_reasons: { byte_budget: 12 } },
    performance_observation: { status: 'inconclusive', metrics: [] },
    recovery: { status: 'timed_out', stop_confirmation_seconds: 5 },
    actual: { duration_seconds: 10.03 } };
  const html = context.renderFaultExecutionReport(report);
  assert.match(html, /已执行，未达目标/);
  assert.match(html, /性能影响/);
  assert.match(html, /证据不足/);
  assert.match(html, /停止确认超时/);
  assert.match(html, /10\.030s/);
  assert.doesNotMatch(html, /<fault>/);
  report.recovery.confirmed_after_deadline = true;
  assert.match(context.renderFaultExecutionReport(report), /资源已在超时后释放/);
});
