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
  vm.runInContext(renderSource, context);
  return { context, render(run) {
    context.renderChaosRuns([run]);
    return context.els.chaosRunList.innerHTML;
  } };
}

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
