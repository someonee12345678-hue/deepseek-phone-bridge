// Runs the exact Qwen page guard from QwenPin.java against a fake chat.qwen.ai page.
// Owner, 11 Dec 2026: "make sure it stays on qwen4". Made-up requests only.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname,
    'app/src/main/java/local/deepseek/agent/QwenPin.java'), 'utf8');
const required = source.match(/static final String REQUIRED = "([^"]+)";/)[1];
const block = source.split('static final String GUARD_JS = """\n')[1].split('\n""";')[0];
assert.equal(block.includes('\\'), false, 'the guard must stay free of backslashes');
const guard = block.split('__FOLDER_AGENT_QWEN_PIN__').join(required);
assert.equal(required, 'Qwen4-Max', 'the pin is Qwen4-Max (AGENTS.md rule 6)');

const MODELS = {data: [
  {id: 'qwen3.7-plus', name: 'Qwen3.7-Plus'},
  {id: 'qwen4.1-flash', name: 'Qwen4.1-Flash'},
  {id: 'qwen4-max', name: 'Qwen4-Max'},
]};

function page({status = 200, type = 'text/event-stream', answer = 'data: ok'} = {}) {
  const sent = [];
  class Response {
    constructor(body, st, ty) { this.body = body; this.status = st; this.headers = {get: () => ty}; }
    clone() { return this; }
    text() { return Promise.resolve(this.body); }
  }
  class Request {
    constructor(input, init = {}) {
      this.url = typeof input === 'string' ? input : input.url;
      this.method = init.method || (typeof input === 'object' ? input.method : 'GET');
      this._body = init.body !== undefined ? init.body : (typeof input === 'object' ? input._body : '');
    }
    clone() { return this; }
    text() { return Promise.resolve(this._body); }
  }
  async function fetch(input, init) {
    const url = typeof input === 'string' ? input : input.url;
    const body = init && init.body !== undefined ? init.body : (typeof input === 'object' ? input._body : undefined);
    sent.push({url, body});
    if (url.endsWith('/api/models')) return new Response(JSON.stringify(MODELS), 200, 'application/json');
    return new Response(answer, status, type);
  }
  class XMLHttpRequest {
    constructor() { this.listeners = {}; this.aborted = false; }
    open(method, url) { this.method = method; this.url = url; }
    addEventListener(name, fn) { this.listeners[name] = fn; }
    abort() { this.aborted = true; }
    send(body) {
      sent.push({url: this.url, body, xhr: true});
      this.status = status;
      this.responseText = this.url.endsWith('/api/models') ? JSON.stringify(MODELS) : answer;
      if (this.listeners.load) this.listeners.load();
    }
  }
  const window = {fetch, XMLHttpRequest, Request};
  window.window = window;
  const context = vm.createContext({window, Request, JSON, String, Array, Object, Date, Promise, TypeError});
  assert.equal(vm.runInContext(guard, context), 'installed');
  return {window, sent, context, S: () => window.__faQwenPin};
}

const post = (body) => ({method: 'POST', body: JSON.stringify(body)});
const completions = '/api/v2/chat/completions?chat_id=made-up';
const flush = () => new Promise(resolve => setTimeout(resolve, 0));

(async () => {
  let checks = 0;
  const ok = (cond, what) => { assert.ok(cond, what); checks++; };

  // 1. Qwen opens on its default model; the guard sets the request to Qwen4-Max from the account's own list.
  let p = page();
  await p.window.fetch('/api/models');
  await flush();
  await p.window.fetch(completions, post({model: 'qwen3.7-plus', messages: []}));
  ok(JSON.parse(p.sent.at(-1).body).model === 'qwen4-max', 'default model set to the pin');
  ok(p.S().lastSent.action === 'set' && p.S().lastSent.sent[0] === 'qwen3.7-plus', 'records what Qwen tried to use');

  // 2. A newer but cheaper model and a cheaper Qwen4 tier are both moved to the pin.
  for (const cheaper of ['qwen4.1-flash', 'qwen4-plus', 'qwen4-max-preview']) {
    await p.window.fetch(completions, post({model: cheaper}));
    ok(JSON.parse(p.sent.at(-1).body).model === 'qwen4-max', 'moved to the pin from ' + cheaper);
  }

  // 3. A request already on the pin goes out unchanged.
  const same = JSON.stringify({model: 'qwen4-max', messages: []});
  await p.window.fetch(completions, {method: 'POST', body: same});
  ok(p.sent.at(-1).body === same && p.S().lastSent.action === 'ok', 'pin request unchanged');

  // 4. A new chat created on another model is set to the pin, and a later request with no model is allowed.
  await p.window.fetch('/api/v2/chats/new', post({title: 'New Chat', models: ['qwen3.7-plus']}));
  ok(JSON.parse(p.sent.at(-1).body).models[0] === 'qwen4-max', 'new chat set to the pin');
  await p.window.fetch(completions, post({messages: []}));
  ok(p.S().lastSent.action === 'ok', 'model-less request on a chat opened on the pin');

  // 5. Request objects (not just strings) are read and rewritten.
  await p.window.fetch(new p.window.Request(completions, {method: 'POST', body: JSON.stringify({model: 'qwen3.7-plus'})}));
  ok(JSON.parse(p.sent.at(-1).body).model === 'qwen4-max', 'Request object rewritten');

  // 6. Other traffic is untouched.
  const before = p.sent.length;
  await p.window.fetch('/api/v2/chats/?page=1');
  ok(p.sent.length === before + 1 && p.sent.at(-1).body === undefined, 'other requests pass');

  // 7. No id for the pin in the account's list: nothing leaves, the job is held with the reason.
  p = page();
  let held = '';
  try { await p.window.fetch(completions, post({model: 'qwen3.7-plus'})); } catch (e) { held = e.message; }
  ok(held.includes('no id for Qwen4-Max') && p.sent.length === 0 && p.S().blocked, 'held without an id');

  // 8. A request whose model can't be read, or with no model on a chat not opened on the pin, is held.
  p = page();
  await p.window.fetch('/api/models'); await flush();
  held = '';
  try { await p.window.fetch(completions, {method: 'POST', body: 'not json'}); } catch (e) { held = e.message; }
  ok(held.includes('could not be read') && p.sent.length === 1, 'unreadable request held');
  held = '';
  try { await p.window.fetch(completions, post({messages: []})); } catch (e) { held = e.message; }
  ok(held.includes('names no model'), 'model-less request held');

  // 9. A limit from Qwen stops everything, pin included, and nothing is retried (AGENTS.md rule 3).
  p = page({status: 429});
  await p.window.fetch('/api/models'); await flush();
  await p.window.fetch(completions, post({model: 'qwen4-max'}));
  ok(p.S().limited && p.S().limited.reason === 'HTTP 429', '429 recorded as a limit');
  const count = p.sent.length;
  held = '';
  try { await p.window.fetch(completions, post({model: 'qwen4-max'})); } catch (e) { held = e.message; }
  ok(held.includes('limit') && p.sent.length === count, 'nothing sent after a limit');

  p = page({type: 'application/json', answer: JSON.stringify({success: false, data: {code: 'RateLimited', details: 'You have reached the usage limit for Qwen4-Max'}})});
  await p.window.fetch('/api/models'); await flush();
  await p.window.fetch(completions, post({model: 'qwen3.7-plus'}));
  await flush();
  ok(p.S().limited && p.S().limited.reason.includes('usage limit'), 'JSON limit answer recorded');

  // 10. The same guard over XMLHttpRequest.
  p = page();
  let x = new p.window.XMLHttpRequest(); x.open('GET', '/api/models'); x.send();
  x = new p.window.XMLHttpRequest(); x.open('POST', completions); x.send(JSON.stringify({model: 'qwen3.7-plus'}));
  ok(JSON.parse(p.sent.at(-1).body).model === 'qwen4-max', 'XHR request set to the pin');
  p = page();
  x = new p.window.XMLHttpRequest(); x.open('POST', completions); x.send(JSON.stringify({model: 'qwen3.7-plus'}));
  ok(x.aborted && p.sent.length === 0, 'XHR held without an id');

  // 11. Installing twice doesn't wrap twice.
  ok(vm.runInContext(guard, p.context) === 'already', 'second install is a no-op');

  // 12. The log stays short (10 entries) and holds no prompt text.
  p = page();
  await p.window.fetch('/api/models'); await flush();
  for (let i = 0; i < 15; i++) await p.window.fetch(completions, post({model: 'qwen3.7-plus', messages: [{content: 'made-up secret prompt'}]}));
  ok(p.S().log.length === 10 && !JSON.stringify(p.S().log).includes('secret prompt'), 'short log without prompts');

  console.log(checks + ' Qwen pin guard checks passed.');
})().catch(error => { console.error(error); process.exit(1); });
