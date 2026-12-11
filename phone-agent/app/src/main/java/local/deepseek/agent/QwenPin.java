package local.deepseek.agent;

import java.util.Locale;

/**
 * The one Qwen model Folder Agent may use on Qwen's web chat, and the page guard that keeps it.
 *
 * Owner's words (Micah, 11 Dec 2026): "Qwen keeps changing to cheaper model make sure it stays on
 * qwen4 we been fixing this over and over". Earlier versions (0.5.9 to 0.7.2) tried to keep the
 * model by clicking Qwen's model menu, and Qwen kept opening chats on its default model
 * (Qwen3.7-Plus). The guard below works where the model actually takes effect: the chat request
 * the page sends. Changing REQUIRED, or taking the guard out, needs the Owner's own yes
 * (AGENTS.md rule 6), and QwenPinTest fails if REQUIRED changes.
 */
final class QwenPin {
    /** The only model that may answer Qwen jobs. Exactly this one: no newer, no cheaper. */
    static final String REQUIRED = "Qwen4-Max";

    private QwenPin() {}

    /** Same normalising rule as MainActivity.qwenKey: lower case, letters, digits and dots only. */
    static String key(String name) {
        return name == null ? "" : name.toLowerCase(Locale.ROOT).replaceAll("[^a-z0-9.]", "");
    }

    /** True only for the required model itself (by name or by an id that spells the same name). */
    static boolean isPinned(String model) {
        return !key(model).isEmpty() && key(model).equals(key(REQUIRED));
    }

    /**
     * The model Folder Agent keeps Qwen on. A saved hand pick, an old pick from an earlier version or
     * anything Qwen shows can never lower or replace it.
     */
    static String effectivePick(String storedPick) {
        return REQUIRED;
    }

    /** Page script that installs the guard once per page (safe to run again). */
    static String guardScript() {
        return GUARD_JS.replace(PIN_PLACEHOLDER, REQUIRED);
    }

    /**
     * Page script that hands the guard the id Qwen's own model list gives for REQUIRED (empty when
     * unknown; the guard then learns it from Qwen's /api/models answer) and clears the last job's state.
     */
    static String pinScript(String requiredId) {
        return "(() => {const S=window.__faQwenPin;if(!S)return 'missing';"
                + "const id=" + quote(requiredId == null ? "" : requiredId) + ";if(id)S.pin.id=id;"
                + "S.blocked=null;S.lastSent=null;S.limited=null;return 'set';})()";
    }

    /** Page script that returns the guard's state as JSON text (or 'missing'). */
    static final String STATE_SCRIPT = "(() => {const S=window.__faQwenPin;if(!S)return 'missing';"
            + "return JSON.stringify({installed:S.installed,pin:S.pin,blocked:S.blocked,limited:S.limited,"
            + "lastSent:S.lastSent,chatModel:S.chatModel,models:S.models.length,log:S.log});})()";

    static String quote(String text) {
        StringBuilder out = new StringBuilder("\"");
        for (char c : text.toCharArray()) {
            if (c == '"' || c == '\\') out.append('\\').append(c);
            else if (c < 0x20 || c == 0x2028 || c == 0x2029) out.append(String.format(Locale.ROOT, "\\u%04x", (int) c));
            else out.append(c);
        }
        return out.append('"').toString();
    }

    static final String PIN_PLACEHOLDER = "__FOLDER_AGENT_QWEN_PIN__";

    // The guard, as plain JavaScript. It has no backslashes, so the text block is copied as written and
    // test-qwen-pin.cjs runs exactly this text. What it does on chat.qwen.ai:
    // - learns the account's model ids from Qwen's own /api/models answer;
    // - reads the model named in every chat request (new chat and completions) before it leaves;
    // - leaves it alone when it is REQUIRED; when it names another model, sets it to REQUIRED's id from
    //   the account's own list; when no such id is known, the request can't be read, or Qwen has reported
    //   a limit or refusal, it stops the request and records why, so the app holds the job;
    // - marks Qwen as limited after an HTTP 402/403/429 or a JSON answer that names a limit, so nothing
    //   is sent again until the Owner resumes (AGENTS.md rule 3). It never retries anything itself.
    static final String GUARD_JS = """
(() => {
  const w = window;
  if (w.__faQwenPin && w.__faQwenPin.installed) return 'already';
  const S = w.__faQwenPin = {
    installed: 1, pin: {name: '__FOLDER_AGENT_QWEN_PIN__', id: ''}, models: [], log: [],
    blocked: null, limited: null, lastSent: null, chatModel: ''
  };
  const key = s => String(s || '').toLowerCase().split('')
    .filter(c => (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c === '.').join('');
  const now = () => new Date().toISOString();
  const note = e => { e.t = now(); S.log.push(e); if (S.log.length > 10) S.log.shift(); };
  const isPin = m => !!key(m) && (key(m) === key(S.pin.name) || (!!S.pin.id && key(m) === key(S.pin.id)));
  const pinId = () => {
    if (S.pin.id) return S.pin.id;
    const hit = S.models.find(m => key(m.id) === key(S.pin.name) || key(m.name) === key(S.pin.name));
    return hit ? hit.id : '';
  };
  const bare = u => String(u || '').split('?')[0].split('#')[0];
  const isNewChat = p => p.includes('/api/') && p.endsWith('/chats/new');
  const isChat = p => isNewChat(p) || (p.includes('/api/') && p.includes('/chat/completions'));
  const isModels = p => p.includes('/api/') && p.endsWith('/models');
  const limitWords = ['limit', 'quota', 'exceed', 'too many', 'unavailable', 'not available', 'upgrade', 'rate'];
  S.decide = (path, text) => {
    if (S.limited) return {action: 'block', sent: [], reason: 'Qwen reported a limit or refusal (' + S.limited.reason + ')'};
    let data = null;
    try { data = JSON.parse(text); } catch (e) { data = null; }
    if (!data || typeof data !== 'object' || Array.isArray(data)) return {action: 'block', sent: [], reason: 'the request could not be read'};
    const sent = [];
    if (typeof data.model === 'string') sent.push(data.model);
    if (Array.isArray(data.models)) data.models.forEach(m => { if (typeof m === 'string') sent.push(m); });
    if (!sent.length) {
      if (!isNewChat(path) && isPin(S.chatModel)) return {action: 'ok', sent: [S.chatModel], reason: 'chat opened on the pin'};
      return {action: 'block', sent, reason: 'the request names no model'};
    }
    if (sent.every(isPin)) {
      if (!S.pin.id && sent[0]) S.pin.id = sent[0];
      return {action: 'ok', sent};
    }
    const id = pinId();
    if (!id) return {action: 'block', sent, reason: 'the model list Qwen gave this account has no id for ' + S.pin.name};
    if (typeof data.model === 'string') data.model = id;
    if (Array.isArray(data.models)) data.models = data.models.map(m => typeof m === 'string' ? id : m);
    return {action: 'set', sent, model: id, body: JSON.stringify(data)};
  };
  const learnModels = text => {
    let data = null;
    try { data = JSON.parse(text); } catch (e) { return; }
    const found = [];
    const walk = (v, depth) => {
      if (!v || typeof v !== 'object' || depth > 4) return;
      if (Array.isArray(v)) { v.forEach(x => walk(x, depth + 1)); return; }
      if (typeof v.id === 'string' && v.id.length <= 80 && key(v.id).startsWith('qwen')) {
        found.push({id: v.id, name: typeof v.name === 'string' ? v.name.slice(0, 80) : ''});
        return;
      }
      Object.keys(v).forEach(k => walk(v[k], depth + 1));
    };
    walk(data, 0);
    if (found.length) { S.models = found.slice(0, 60); note({kind: 'models', count: S.models.length, pin: pinId()}); }
  };
  const noteLimit = reason => {
    if (!S.limited) { S.limited = {reason: String(reason).slice(0, 160), t: now()}; note({kind: 'limit', reason: S.limited.reason}); }
  };
  const checkStatus = status => { if (status === 402 || status === 403 || status === 429) noteLimit('HTTP ' + status); };
  const checkJson = text => {
    let data = null;
    try { data = JSON.parse(text); } catch (e) { return; }
    if (!data || typeof data !== 'object' || data.success !== false) return;
    const said = [data.code, data.msg, data.message, data.data && data.data.code, data.data && data.data.details]
      .filter(x => typeof x === 'string').join(' ').toLowerCase();
    if (limitWords.some(word => said.includes(word))) noteLimit(said);
  };
  const record = (path, d) => {
    S.lastSent = {path: bare(path), sent: d.sent, action: d.action, model: d.model || d.sent[0] || '', reason: d.reason || '', t: now()};
    note({kind: 'request', path: S.lastSent.path, sent: d.sent, action: d.action, reason: d.reason || ''});
    if (d.action === 'block') S.blocked = S.lastSent;
    else if (isNewChat(path)) S.chatModel = d.model || d.sent[0] || '';
  };
  const origFetch = w.fetch;
  if (typeof origFetch === 'function') {
    w.fetch = async function (input, init) {
      const url = typeof input === 'string' ? input : (input && input.url) || String(input || '');
      const path = bare(url);
      const method = String((init && init.method) || (input && typeof input === 'object' && input.method) || 'GET').toUpperCase();
      if (method === 'GET' && isModels(path)) {
        const res = await origFetch.call(this, input, init);
        try { res.clone().text().then(learnModels, () => {}); } catch (e) {}
        return res;
      }
      if (method !== 'POST' || !isChat(path)) return origFetch.call(this, input, init);
      let text = init && typeof init.body === 'string' ? init.body : null;
      const fromRequest = text === null && !(init && init.body) && input && typeof input === 'object' && typeof input.clone === 'function';
      if (fromRequest) { try { text = await input.clone().text(); } catch (e) { text = null; } }
      const d = S.decide(path, text === null ? '' : text);
      record(path, d);
      if (d.action === 'block') throw new TypeError('Folder Agent held this Qwen request: ' + d.reason);
      let args = [input, init];
      if (d.action === 'set') args = fromRequest ? [new Request(input, {body: d.body}), undefined] : [input, Object.assign({}, init, {body: d.body})];
      const res = await origFetch.call(this, args[0], args[1]);
      checkStatus(res.status);
      const type = (res.headers && res.headers.get && res.headers.get('content-type')) || '';
      if (type.includes('application/json')) { try { res.clone().text().then(checkJson, () => {}); } catch (e) {} }
      return res;
    };
  }
  const X = w.XMLHttpRequest;
  if (X && X.prototype) {
    const open = X.prototype.open, send = X.prototype.send;
    X.prototype.open = function (method, url) {
      this.__faMethod = String(method || 'GET').toUpperCase();
      this.__faPath = bare(url);
      return open.apply(this, arguments);
    };
    X.prototype.send = function (body) {
      const path = this.__faPath || '';
      if (this.__faMethod === 'GET' && isModels(path)) {
        this.addEventListener('load', () => { try { learnModels(this.responseText); } catch (e) {} });
        return send.call(this, body);
      }
      if (this.__faMethod !== 'POST' || !isChat(path)) return send.call(this, body);
      const d = S.decide(path, typeof body === 'string' ? body : '');
      record(path, d);
      if (d.action === 'block') { try { this.abort(); } catch (e) {} return undefined; }
      this.addEventListener('load', () => {
        checkStatus(this.status);
        try { checkJson(this.responseText); } catch (e) {}
      });
      return send.call(this, d.action === 'set' ? d.body : body);
    };
  }
  return 'installed';
})()
""";
}
