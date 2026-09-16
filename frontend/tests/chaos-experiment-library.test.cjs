const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '..', 'app.js'), 'utf8');
const renderSource = source.slice(
  source.indexOf('function renderChaosExperiments'),
  source.indexOf('async function refreshChaosExperiments'),
);

function render(experiments, activeId = '') {
  const context = vm.createContext({
    els: {
      chaosExperimentList: { innerHTML: '' },
      chaosExperimentCount: { textContent: '' },
      chaosSaveExperimentVersionBtn: { disabled: true },
    },
    latestChaosExperiments: [],
    activeChaosExperimentId: activeId,
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;'),
  });
  vm.runInContext(renderSource, context);
  context.renderChaosExperiments(experiments);
  return context;
}

test('experiment cards expose version actions and selected state', () => {
  const context = render([{
    experiment_id: 'experiment-1', name: 'Android 丢包', version: 3,
    owner: 'network-team', tags: ['smoke'], plan_digest: '1234567890abcdef',
  }], 'experiment-1');
  const html = context.els.chaosExperimentList.innerHTML;
  assert.equal(context.els.chaosExperimentCount.textContent, '1');
  assert.equal(context.els.chaosSaveExperimentVersionBtn.disabled, false);
  assert.match(html, /is-active/);
  assert.match(html, /执行 v3/);
  assert.match(html, /data-load-chaos-experiment="experiment-1"/);
  assert.match(html, /data-copy-chaos-experiment="experiment-1"/);
});

test('experiment metadata is escaped before rendering', () => {
  const html = render([{
    experiment_id: 'experiment-2', name: '<img src=x>', version: 1,
    owner: '<script>', tags: ['<unsafe>'], plan_digest: 'digest',
  }]).els.chaosExperimentList.innerHTML;
  assert.doesNotMatch(html, /<img|<script>|<unsafe>/);
  assert.match(html, /&lt;img/);
  assert.match(html, /&lt;unsafe&gt;/);
});
