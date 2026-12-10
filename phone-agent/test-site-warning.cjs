const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname,
    'app/src/main/java/local/deepseek/agent/ChatPolicy.java'), 'utf8');
const declaration = source.split('static final String WARNING_CHECK =')[1]
    .split('\n\n')[0];
const script = [...declaration.matchAll(/"(?:\\.|[^"\\])*"/g)]
    .map(match => JSON.parse(match[0])).join('');

function notice(innerText, visible = true, insideMessage = false) {
    return {
        innerText,
        getClientRects: () => visible ? [{}] : [],
        closest: () => insideMessage ? {} : null,
    };
}

function result(...notices) {
    return vm.runInNewContext("(() => {" + script + "return 'CLEAR';})()", {
        document: {querySelectorAll: () => notices},
    });
}

assert.equal(result(notice('Too many requests. Try again later.')), 'SITE_WARNING:Too many requests. Try again later.');
assert.equal(result(notice('Your account has been suspended.')), 'SITE_WARNING:Your account has been suspended.');
assert.equal(result(notice('Verify that you are human')), 'SITE_WARNING:Verify that you are human');
assert.equal(result(notice('Rate limit reached', false)), 'CLEAR');
assert.equal(result(notice('A story about a suspended account', true, true)), 'CLEAR');
assert.equal(result(notice('Copied to clipboard')), 'CLEAR');
console.log('Six site warning checks passed.');
