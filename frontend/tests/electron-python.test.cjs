// Run with `npm run test:electron` (compiles electron/ first).
const test = require('node:test');
const assert = require('node:assert');
const { resolveDevPython } = require('../dist-electron/python.js');

const venv = '/repo/backend/venv';
const winVenv = 'C:\\repo\\backend\\venv';
const only = (...paths) => (p) => paths.includes(p);

test('CRACKED_OURA_PYTHON wins', () => {
    assert.strictEqual(resolveDevPython({
        venvRoot: venv, platform: 'darwin',
        env: { CRACKED_OURA_PYTHON: '/opt/py/bin/python3' },
        exists: only('/repo/backend/venv/bin/python'),
    }), '/opt/py/bin/python3');
});

test('macOS and Linux use venv/bin/python', () => {
    for (const platform of ['darwin', 'linux']) {
        assert.strictEqual(resolveDevPython({
            venvRoot: venv, platform, env: {},
            exists: only('/repo/backend/venv/bin/python'),
        }), '/repo/backend/venv/bin/python');
    }
});

test('Windows uses venv\\Scripts\\python.exe', () => {
    assert.strictEqual(resolveDevPython({
        venvRoot: winVenv, platform: 'win32', env: {},
        exists: only('C:\\repo\\backend\\venv\\Scripts\\python.exe'),
    }), 'C:\\repo\\backend\\venv\\Scripts\\python.exe');
});

test('no venv falls back to python on PATH', () => {
    const none = () => false;
    assert.strictEqual(resolveDevPython({ venvRoot: venv, platform: 'darwin', env: {}, exists: none }), 'python3');
    assert.strictEqual(resolveDevPython({ venvRoot: winVenv, platform: 'win32', env: {}, exists: none }), 'python');
});

test('a Windows venv is not used on macOS', () => {
    assert.strictEqual(resolveDevPython({
        venvRoot: venv, platform: 'darwin', env: {},
        exists: only('/repo/backend/venv/Scripts/python.exe'),
    }), 'python3');
});
