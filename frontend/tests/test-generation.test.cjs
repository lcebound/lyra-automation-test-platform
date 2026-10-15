const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

function harness() {
  const summary = { innerHTML: '' };
  const select = { options: [], value: '', append(option) { this.options.push(option); } };
  const timers = [];
  let draftReads = 0;
  const context = vm.createContext({
    document: {
      querySelector: () => summary,
      createElement: () => ({}),
    },
    els: { generationTaskSelect: select, agentTaskDetail: { innerHTML: '' } },
    latestTestDesignCases: [], lastAgentTask: { id: 'previous' },
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;'),
    statusText: (value) => value,
    setTimeout(callback) { timers.push(callback); return timers.length; },
    clearTimeout() {}, stopAgentProgressPolling() {},
    loadAgentDrafts: async () => { draftReads++; },
    renderAgentTask() {}, renderAgentProgress() {},
    getJson: async () => ({ task: { id: 'task-1', status: 'PATCH_REVIEW_REQUIRED' } }),
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'test-generation.js'), 'utf8'), context);
  return { context, summary, timers, select, draftReads: () => draftReads };
}

test('unexecuted plans never display compilation or runtime success', () => {
  const h = harness();
  h.context.renderGenerationTaskSummary({ id: 'task-1', result: { patch_guard: { status: 'pass' }, execution: {
    build: { passed: true, executed: false }, discovery: { status: 'found', executed: false },
    test: { passed: true, status: 'passed', executed: false },
  } } });
  assert.match(h.summary.innerHTML, /静态校验<\/b>通过/);
  for (const label of ['编译', '测试发现', '实际执行']) assert.match(h.summary.innerHTML, new RegExp(`${label}</b>[^<]*未执行`));
});

test('source version changes are visible and source labels are escaped', () => {
  const h = harness();
  h.context.latestTestDesignCases = [{ case: { case_id: '<case>', version: 4 } }];
  h.context.renderGenerationTaskSummary({ id: 'task-1', result: { testspec: { source_case_id: '<case>', design_version: 3 } } });
  assert.match(h.summary.innerHTML, /源用例已有新版本/);
  assert.match(h.summary.innerHTML, /&lt;case>/);
  assert.doesNotMatch(h.summary.innerHTML, /<case>/);
  assert.equal(h.select.value, 'task-1');
});

test('clearing task selection removes the old task and cancels its polling result', async () => {
  const h = harness();
  h.context.watchGenerationTask({ task: { id: 'task-1', status: 'OPERATION_QUEUED' } });
  let reads = 0;
  h.context.getJson = async () => { reads++; throw new Error('should not poll'); };
  await h.context.selectGenerationTask('');
  await h.timers[0]();
  assert.equal(reads, 0);
  assert.equal(h.context.lastAgentTask, null);
  assert.equal(h.summary.innerHTML, '');
});

test('queued tasks poll until review and then refresh persisted drafts', async () => {
  const h = harness();
  const rendered = [];
  h.context.renderAgentTask = (response) => rendered.push(response.task.status);
  h.context.watchGenerationTask({ task: { id: 'task-1', status: 'OPERATION_QUEUED' } });
  await h.timers[0]();
  assert.deepEqual(rendered, ['PATCH_REVIEW_REQUIRED']);
  assert.equal(h.timers.length, 1);
  assert.equal(h.draftReads(), 1);
});

test('quick and full input switch changes the form without losing its content', () => {
  const h = harness();
  let mode = 'quick';
  const label = {};
  const input = { value: 'Fire three times and check every hit', closest: () => ({ querySelector: () => label }) };
  h.context.els.testDesignForm = { querySelector: () => ({ value: mode }) };
  h.context.els.testDesignContentInput = input;
  h.context.applyGenerationInputMode();
  assert.equal(input.rows, 5);
  mode = 'full';
  h.context.applyGenerationInputMode();
  assert.equal(input.rows, 12);
  assert.equal(input.value, 'Fire three times and check every hit');
});
