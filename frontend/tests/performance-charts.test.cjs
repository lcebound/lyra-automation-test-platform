const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '..', 'app.js'), 'utf8');
const chartSource = source.slice(
  source.indexOf('const PERFORMANCE_CHART_COLORS'),
  source.indexOf('function renderDiagnosis'),
) + source.slice(
  source.indexOf('function mountSceneLayerMetricChart'),
  source.indexOf('function renderSceneLayerResults'),
);

function element(tag, namespace) {
  return {
    tag, namespace, attributes: {}, children: [],
    style: { setProperty() {} },
    setAttribute(key, value) { this.attributes[key] = value; },
    appendChild(child) { this.children.push(child); },
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; },
    addEventListener() {},
  };
}

function harness() {
  const context = vm.createContext({
    document: {
      createElement: (tag) => element(tag),
      createElementNS: (namespace, tag) => element(tag, namespace),
    },
    escapeHtml: (value) => String(value ?? ''),
    SCENE_LAYER_VARIANTS: [
      { shortLabel: '全量' }, { shortLabel: '无特效' }, { shortLabel: '基础' },
    ],
  });
  vm.runInContext(chartSource, context);
  return context;
}

test('scene layer results render SVG without depending on a trend chart call', () => {
  const context = harness();
  const container = element('div');
  context.mountSceneLayerMetricChart(container, { key: 'avg_fps', label: 'FPS' }, [30, 45, 60]);
  const svg = container.children[0];
  assert.equal(svg.namespace, 'http://www.w3.org/2000/svg');
  assert.equal(svg.attributes['aria-label'], 'FPS三层对比');
  assert.equal(svg.children.filter((child) => child.tag === 'rect').length, 3);
  assert.deepEqual(svg.children.filter((child) => child.attributes.class === 'scene-chart-value')
    .map((child) => child.textContent), ['30.00', '45.00', '60.00']);
});

test('performance trend charts still render with the shared SVG helper', () => {
  const context = harness();
  const container = element('div');
  context.mountPerformanceTrendChart(container, {
    frames: [1, 2, 3], unit: 'ms',
    series: [{ id: 'frame', label: 'Frame', values: [16, 20, 18] }],
  });
  const svg = container.children[1].children[0];
  assert.equal(svg.namespace, 'http://www.w3.org/2000/svg');
  assert.equal(svg.children.filter((child) => child.tag === 'path').length, 1);
});
