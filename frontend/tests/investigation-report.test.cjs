const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '..', 'app.js'), 'utf8');
const renderSource = source.slice(
  source.indexOf('function investigationStatusText'),
  source.indexOf('function diagnosisStatusText'),
);

function harness() {
  const context = vm.createContext({
    latestInvestigations: [],
    activeInvestigationId: '',
    els: {
      investigationTotalCount: {}, investigationActiveCount: {}, investigationCompletedCount: {},
      investigationInconclusiveCount: {}, investigationList: { innerHTML: '' },
      investigationDetail: { innerHTML: '' }, investigationDetailState: {},
    },
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;'),
    statusClass: (status) => status,
  });
  vm.runInContext(renderSource, context);
  return context;
}

test('investigation report separates suggestions from verified fix state and escapes evidence', () => {
  const context = harness();
  context.renderInvestigations([{
    investigation_id: 'inv-1', revision: 3, status: 'completed', resolution: 'diagnosed',
    summary: '定位到渲染侧瓶颈', root_event_id: 'evt-1', report_hash: 'abc', run_refs: [],
    report: {
      conclusion_level: 'bottleneck_supported',
      claims: [{ text: '<script>bad()</script>', evidence_ids: ['artifact-1'], limitations: ['无调用级 trace'] }],
      verification: { reproduced: true, fix_applied: false, fix_verified: false },
      recommended_actions: ['接入 trace 后继续定位'], unresolved_questions: ['具体 pass'],
    },
  }]);
  const html = context.els.investigationDetail.innerHTML;
  assert.match(html, /建议（未执行）/);
  assert.match(html, /未应用修复/);
  assert.match(html, /修复验证/);
  assert.match(html, /artifact-1/);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;/);
});

test('investigation counters keep active, completed and inconclusive separate', () => {
  const context = harness();
  context.renderInvestigations([
    { investigation_id: 'a', revision: 1, status: 'investigating', report: {} },
    { investigation_id: 'b', revision: 2, status: 'completed', resolution: 'diagnosed', report: {} },
    { investigation_id: 'c', revision: 1, status: 'evidence_insufficient', resolution: 'inconclusive', report: {} },
  ]);
  assert.equal(context.els.investigationTotalCount.textContent, 3);
  assert.equal(context.els.investigationActiveCount.textContent, 1);
  assert.equal(context.els.investigationCompletedCount.textContent, 1);
  assert.equal(context.els.investigationInconclusiveCount.textContent, 1);
});
