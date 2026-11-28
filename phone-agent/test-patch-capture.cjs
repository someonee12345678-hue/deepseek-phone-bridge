const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname,
    'app/src/main/java/local/deepseek/agent/MainActivity.java'), 'utf8');
const declaration = source.split('private static final String PATCH_COMPLETENESS_SCRIPT =')[1]
    .split('\n\n')[0];
const script = [...declaration.matchAll(/"(?:\\.|[^"\\])*"/g)]
    .map(match => JSON.parse(match[0])).join('');
const complete = vm.runInNewContext(script + '\ncompletePatch');
const truncated = [
    'diff', 'Copy', 'Download',
    'diff --git a/bridge-smoke-proof.txt b/bridge-smoke-proof.txt',
    'new file mode 100644', 'index 0000000..e69de29',
    '--- /dev/null', '+++ b/bridge-smoke-proof.txt',
    '@@ -0,0 +1 @@',
].join('\n');
assert.equal(complete(truncated), false);
assert.equal(complete(truncated + '\n+lilac-orbit-4827\n'), true);
assert.equal(complete(truncated + '\n+proof\n@@ -3,2 +4,2 @@\n only one\n'), false);
assert.equal(complete('ordinary answer'), false);
assert.equal(complete(truncated + '\n-proof\n'), false);
console.log('Five patch-completeness checks passed.');
