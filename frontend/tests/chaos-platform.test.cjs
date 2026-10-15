const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '..', 'app.js'), 'utf8');
const platformSource = source.slice(source.indexOf('function updateChaosGeneratorFields()'),
  source.indexOf('els.chaosTopology?.addEventListener'));

function setup(topology, deviceId = '', selectedDeviceId = '') {
  const context = vm.createContext({
    els: {
      chaosTopology: { value: topology },
      chaosAndroidDevice: { value: deviceId },
      chaosAndroidDeviceField: {},
      chaosTopologyHint: {},
    },
    selectedDeviceId,
    renderChaosFaultChain() {},
  });
  vm.runInContext(platformSource, context);
  context.updateChaosGeneratorFields();
  return context;
}

test('Windows hides and disables Android input and omits its saved ID from generation', () => {
  const context = setup('windows', 'previous-android-device');
  assert.equal(context.els.chaosAndroidDeviceField.hidden, true);
  assert.equal(context.els.chaosAndroidDevice.disabled, true);
  assert.equal(context.els.chaosAndroidDevice.required, false);
  assert.deepEqual(JSON.parse(JSON.stringify(context.readChaosGeneratorTarget())), { topology: 'windows' });
  assert.match(context.els.chaosTopologyHint.innerHTML, /Windows Client/);
});

for (const topology of ['android', 'dual_client']) {
  test(`${topology} requires a device and adopts the connected real device`, () => {
    const context = setup(topology, '', 'real-adb-serial');
    assert.equal(context.els.chaosAndroidDeviceField.hidden, false);
    assert.equal(context.els.chaosAndroidDevice.disabled, false);
    assert.equal(context.els.chaosAndroidDevice.required, true);
    assert.deepEqual(JSON.parse(JSON.stringify(context.readChaosGeneratorTarget())), {
      topology, android_device_id: 'real-adb-serial',
    });
    context.els.chaosAndroidDevice.value = '  ';
    assert.throws(() => context.readChaosGeneratorTarget(), /Android/);
  });
}

test('switching platforms preserves a manually selected Android device', () => {
  const context = setup('android', ' custom-serial ', 'other-connected-device');
  context.els.chaosTopology.value = 'windows';
  context.updateChaosGeneratorFields();
  assert.equal(context.els.chaosAndroidDeviceField.hidden, true);
  assert.equal('android_device_id' in context.readChaosGeneratorTarget(), false);
  context.els.chaosTopology.value = 'dual_client';
  context.updateChaosGeneratorFields();
  assert.equal(context.els.chaosAndroidDevice.value, ' custom-serial ');
  assert.equal(context.readChaosGeneratorTarget().android_device_id, 'custom-serial');
});
