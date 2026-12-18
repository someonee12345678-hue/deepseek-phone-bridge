package local.deepseek.agent;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.SystemClock;
import android.provider.DocumentsContract;
import android.view.View;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputConnection;
import android.view.inputmethod.InputConnectionWrapper;
import android.view.inputmethod.TextAttribute;
import android.webkit.WebChromeClient;
import android.webkit.CookieManager;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;
import org.json.JSONTokener;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.function.BooleanSupplier;
import java.util.regex.Pattern;

public class MainActivity extends Activity {
    private static final int PICK_FOLDER = 1;
    private static final long PAGE_RETRY_BASE_MS = 15_000L;
    private static final long PAGE_RETRY_MAX_MS = 120_000L;
    private static final long PAGE_INPUT_GRACE_MS = 180_000L;
    private static final long SIGN_IN_IDLE_MS = 600_000L;
    private static final Pattern SIGN_IN_URL_KEYWORDS = Pattern.compile(
            "sign[-_]?in|sign[-_]?up|log[-_]?in|register|verif(?:y|ication)|password|reset|account|captcha|oauth",
            Pattern.CASE_INSENSITIVE);
    private boolean destroyed;
    private static final String PREFS = "agent_state";
    private static final String PROVIDER_DEEPSEEK = "DeepSeek";
    private static final long SEND_BUTTON_POLL_MS = 250;
    // Qwen Studio (chat.qwen.ai) markup, from a published automation run (9 Dec 2026): the composer is
    // textarea.message-input-textarea and the send button .message-input-right-button-send, which only
    // appears once the page has registered text. Without these the generic guess clicked the wrong button
    // and Qwen probes #84-#88 were held with "it was not sent".
    private static final String COMPOSER_JS =
        "const visible=e=>!!(e&&e.getClientRects().length);" +
        "const pref=[...document.querySelectorAll('textarea.message-input-textarea')].filter(visible);" +
        "const els=pref.length?pref:[...document.querySelectorAll('textarea,[contenteditable=true]')].filter(visible);" +
        "const e=els[els.length-1]; if(!e) return 'NO_COMPOSER';";
    private static final long QWEN_SURVEY_EVERY_MS = 6 * 60 * 60 * 1000L;
    /** "EMPTY" when no message of either side is on screen (a new chat), else "USED:<count>". */
    private static final String EMPTY_CHAT_SCRIPT = "(() => {const v=e=>!!(e&&e.getClientRects().length);" +
        "const sel='[data-message-role],[data-message-author-role],[data-role=user],[data-role=assistant],[data-testid=user-message]," +
        "[data-testid=chat-message],[class*=user-message],[class*=chat-message],.chat-user,.chat-assistant,.ds-markdown,.qwen-markdown';" +
        "const n=[...document.querySelectorAll(sel)].filter(v).filter(e=>(e.innerText||'').trim()).length;" +
        "return n===0?'EMPTY':'USED:'+n;})()";
    /** Click Qwen's own new-chat control, found by its label, title, test id or class. */
    private static final String QWEN_NEW_CHAT_SCRIPT = "(() => {const v=e=>!!(e&&e.getClientRects().length);" +
        "const c=[...document.querySelectorAll('button,[role=button],a,[class*=new-chat],[class*=newChat],[class*=new_chat]')].filter(v).filter(e=>{" +
        "const t=((e.getAttribute('aria-label')||'')+' '+(e.title||'')+' '+(e.getAttribute('data-testid')||'')+' '+String(e.getAttribute('class')||'')" +
        "+' '+(e.children.length<=2?(e.innerText||''):'')).toLowerCase();" +
        "return /new[\\s_-]?chat|new[\\s_-]?conversation|\u65b0\u5efa\u5bf9\u8bdd|\u65b0\u5bf9\u8bdd|\u65b0\u804a\u5929/.test(t);});" +
        "if(!c.length) return 'NOT_FOUND';const t=c[0];t.click();" +
        "return 'CLICKED:'+(t.tagName||'').toLowerCase()+'.'+String(t.getAttribute('class')||'').trim().split(/\\s+/).slice(0,2).join('.');})()";
    private static final String KNOWN_SEND_SELECTOR = ".message-input-right-button-send,#send-message-button";
    // Qwen only (0.6.4): Qwen's new-chat page has more than one prompt box, each with its own send control
    // (.message-input-right-button-send, .chat-prompt-send-button, button.send-button). Taking the last send
    // control on the page clicked one that didn't belong to the box we filled, so 9 Dec 18:16 jobs #98-#100
    // all held with "still has the prompt in its box". Now the send control is looked for next to the filled box
    // first: up through the box's parents, the nearest one wins.
    private static final String SEND_NEAR_JS =
        "const sendSel='" + KNOWN_SEND_SELECTOR + ",.chat-prompt-send-button,button.send-button,[class*=send-button],[aria-label*=Send],[aria-label*=send]';" +
        "const nearSend=(()=>{let a=e;for(let i=0;i<10&&a&&a.parentElement;i++){a=a.parentElement;" +
        "const c=[...a.querySelectorAll(sendSel)].filter(visible);if(c.length)return c[c.length-1];" +
        "const ic=[...a.querySelectorAll('.icon-send,[class*=icon-send]')].filter(visible);" +
        "if(ic.length){const x=ic[ic.length-1];return x.closest('button,[role=button],[class*=send]')||x;}}return null;})();";
    // Before every Qwen job the app checks which model the new chat opened with (Micah, 9 Dec 13:43:
    // "Qwen4 keeps changing to lower model on its own"). It takes the newest text model the account lists
    // in /api/models (highest Qwen version, Max first, so Qwen4-Max when offered), switches to it in
    // Qwen's model menu if the chat shows another one, and holds the job rather than let a weaker model
    // answer. If no model name can be read at all, it sends anyway instead of blocking every job.
    // The model list is /api/models plus every model name Qwen's own menu showed when the app last
    // looked (0.6.1, Micah 9 Dec 15:23: "Qwen is not automatically switching to qwen4 on its own").
    // /api/models listed only Qwen3.7-Plus and Qwen3.8-Max, so a Qwen4 entry that only the menu shows
    // was never a target. The placeholder below is replaced with the surveyed names.
    private static final String MENU_NAMES_PLACEHOLDER = "__PB_MENU_NAMES__";
    // The model Micah picked by hand (or the app last confirmed), kept on the phone (0.6.3). The app
    // never moves Qwen off a model at least as new as its target, and when it has to switch back it
    // returns to this one (Micah, 9 Dec 16:14: "when I manually select qwen4 it doesn't ... stay").
    private static final String PINNED_PLACEHOLDER = "__PB_PINNED__";
    private static final String QWEN_CONTROLS_JS =
        "const outside=e=>!e.closest('textarea,input,[contenteditable],[data-message-role]," +
        "[data-message-author-role],[data-role=user],[data-role=assistant],[data-testid*=message],[class*=user-message],[class*=assistant-message]," +
        "[class*=message-content],[class*=chat-message],[class*=markdown],[class*=chat-history],.chat-user,.chat-assistant," +
        "[class*=account],[class*=profile],[class*=avatar],[class*=user-menu],[data-testid*=account],[data-testid*=profile]');" +
        "const controls='div.mms-trigger,button,[role=button],[role=combobox],select,[aria-haspopup]," +
        "[class*=model-select],[class*=mode-select],[class*=model-switch],[class*=model-name],[class*=model-label],[class*=model-picker],[class*=model-trigger]';" +
        "const modes='.mode-select-open,[class*=mode-select]';" +
        "const menuItems='[role=option],[role^=menuitem],[class*=mode-option],[class*=mode-item]';" +
        "const shown=s=>[...document.querySelectorAll(s)].filter(e=>vis(e)&&getComputedStyle(e).visibility==='visible'&&outside(e));" +
        "const modelLabel=t=>/^qwen[ -]?\\d+(?:\\.\\d+)?(?:[ .-](?:max|plus|turbo|flash|lite|mini|coder|small|tiny|thinking|instruct|preview|a\\d+b|\\d+b))*$/i.test(t)&&t.length<=40;" +
        "const modeLabel=t=>/^(?:auto(?:matic)?|agent(?: mode)?|instant(?: reply)?|fast(?: response| reply)?|quick(?: response| reply)?|standard|normal|default|balanced|professional|pro|advanced|expert|basic|simple|creative|precise|efficient|low|medium|high|highest|lowest|thinking|(?:deep|extended|quick|fast|adaptive) thinking|no thinking|non-thinking|think|chat|search|deep research|web search)(?: mode)?$/i.test(t);" +
        "const lines=e=>(e.innerText||'').split('\\n').concat(e.getAttribute('aria-label')||'',e.title||'').map(t=>t.trim());" +
        "const model=()=>shown('div.mms-trigger').map(e=>lines(e).find(modelLabel)).find(Boolean)||shown(controls)" +
        ".filter(e=>!e.closest(menuItems+', [role=listbox],[role=menu]'))" +
        ".map(e=>lines(e).find(modelLabel)).find(Boolean)||'';" +
        "const modeControl=()=>shown('.mode-select-open')[0]||shown(modes).find(e=>" +
        "!e.closest(menuItems+', [role=menu],[role=listbox]')&&!e.matches('[class*=menu],[class*=dropdown]'));" +
        "const modeAttrs=e=>Object.fromEntries([...e.attributes].filter(a=>" +
        "/^(aria-label|title|aria-pressed|aria-checked|aria-selected|data-[a-z0-9_-]+)$/.test(a.name))" +
        ".sort((a,b)=>a.name.localeCompare(b.name)).slice(0,10).map(a=>[a.name,a.value.trim().slice(0,60)]));" +
        "const modeIcons=e=>[...e.querySelectorAll('svg,i,span')].filter(vis).slice(0,8);" +
        "const modeNodes=e=>[...new Set([e,...modeIcons(e),...e.querySelectorAll(modes)])].filter(vis).slice(0,12);" +
        "const modeName=e=>lines(e).find(modeLabel)||modeIcons(e).flatMap(n=>lines(n)).find(modeLabel)||'';" +
        "const slug=t=>t.toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'');" +
        "const modeIdentity=(e,control=false)=>{const nodes=modeNodes(e), label=modeName(e);" +
        "const attrs=nodes.flatMap(n=>Object.entries(modeAttrs(n)));" +
        "const tokens=nodes.flatMap(n=>[...n.classList]).concat(attrs" +
        ".filter(([k,v])=>!/^aria-(pressed|checked|selected)$/.test(k)&&/^[a-z0-9 _-]{1,60}$/i.test(v)).map(([,v])=>v));" +
        "const named=label||tokens.map(t=>t.replace(/([a-z])([A-Z])/g,'$1 $2')" +
        ".replace(/[-_]+/g,' ').replace(/\\b(mode|select|option|icon|active|selected)\\b/gi,' ').replace(/\\s+/g,' ').trim())" +
        ".find(modeLabel);" +
        "if(named)return 'icon:'+slug(named.replace(/ mode$/i,''));" +
        "const bits=[...new Set(tokens.map(slug).filter(t=>t&&!/^(?:(?:mode|select|open|closed|option|dropdown|menu|icon|item|active|selected|checked|trigger|wrapper|true|false)(?:-|$))+$/.test(t)))].sort();" +
        "const states=attrs.filter(([k,v])=>/^aria-(pressed|checked|selected)$/.test(k)&&/^(true|false)$/.test(v));" +
        "const state=[...new Set(states.map(([k,v])=>k+'='+v))].sort().join('.');" +
        "return bits.length?'icon:'+bits.join('.').slice(0,140)+(control&&state?'|'+state:'')" +
        ":state?'state:'+state:'';};" +
        "const mode=()=>{const e=modeControl();if(!e)return {key:'',label:''};" +
        "const raw=modeIdentity(e,true), cached=(window.__pbModeOptions||[]).find(o=>o.controlKey===raw)" +
        "||(window.__pbModeOptions||[]).find(o=>o.key===raw);" +
        "return {key:cached?.key||raw,label:modeName(e)||cached?.label||''};};";

    private static final String QWEN_MODEL_MENU_JS =
        "const vis=e=>!!(e&&e.getClientRects().length);" +
        QWEN_CONTROLS_JS +
        "const key=t=>t.toLowerCase().replace(/[^a-z0-9.]/g,'');" +
        "const clean=t=>(t||'').replace(/\\s+/g,' ').trim();" +
        "const candidates='button,a,option,[role=button],[role=option],[role^=menuitem],li,span,div,p';" +
        "const semanticRow='button,a,option,[role=button],[role=option],[role^=menuitem],li';" +
        "const isRow=e=>e.matches(semanticRow)||[...e.classList].some(c=>/(^|[-_])(item|option|row)$/i.test(c));" +
        "const surfaces='[role=menu],[role=listbox],[class*=mms-menu],[class*=mms-dropdown]," +
        "[class*=mms-popup],[class*=model-menu],[class*=model-dropdown],[class*=popover],[class*=popup]';" +
        "const session=window.__pbModelMenu;" +
        "const fresh=e=>session&&!session.before.has(e)&&!e.contains(session.control)&&!session.control.contains(e);" +
        "const row=e=>{const r=e.closest(semanticRow);if(r&&fresh(r)&&outside(r))return r;" +
        "for(let n=e;n&&fresh(n)&&!n.matches(surfaces);n=n.parentElement){" +
        "if(isRow(n))return n;" +
        "if(n!==e&&clean(n.innerText)!==clean(e.innerText))break;" +
        "if(has(n,disabled)||isLocked(n))return n;}return e;};" +
        "const menuModel=t=>/^qwen[ -]*\\d[\\w .-]*$/i.test(t)&&t.length<=40;" +
        "const moreLabel=t=>/^(more models|all models|show more|view more|\u66f4\u591a\u6a21\u578b)$/i.test(t);" +
        "const menuNodes=()=>shown(candidates).filter(fresh);" +
        "const modelRows=nodes=>{const rows=new Map();for(const e of nodes){" +
        "const label=clean(e.innerText);if(!menuModel(label)&&!moreLabel(label))continue;" +
        "if([...e.children].some(c=>vis(c)&&key(clean(c.innerText))===key(label)))continue;" +
        "const r=row(e);if(!rows.has(r))rows.set(r,label);}return rows;};" +
        "const disabled=':disabled,[disabled],[aria-disabled=true],[data-disabled=true],[class*=disabled i]';" +
        "const locked='[data-locked=true],[class*=lock i],[class*=limit i],[class*=pro i]," +
        "[aria-label*=lock i],[data-icon*=lock i],use[href*=lock i]';" +
        "const inView=e=>{const r=e.getBoundingClientRect();if(r.bottom<=0||r.right<=0||r.top>=innerHeight||r.left>=innerWidth)return false;" +
        "for(let n=e.parentElement;n&&fresh(n);n=n.parentElement){" +
        "const c=getComputedStyle(n),b=n.getBoundingClientRect();" +
        "if(c.overflowY!=='visible'&&(r.top>=b.bottom||r.bottom<=b.top))return false;" +
        "if(c.overflowX!=='visible'&&(r.left>=b.right||r.right<=b.left))return false;}return true;};" +
        "const has=(e,sel)=>e.matches(sel)||!!e.querySelector(sel);" +
        "const isLocked=e=>has(e,locked)||[...e.querySelectorAll('svg title')].some(t=>/lock/i.test(t.textContent));" +
        "const aria=(e,a)=>{const v=e.getAttribute(a)??e.querySelector('['+a+']')?.getAttribute(a);" +
        "return v==='true'||v==='false'?v:null;};" +
        "const fire=(t,style)=>{if(style===1){t.click();return;}" +
        "const r=t.getBoundingClientRect();const kind=style===2?'touch':'mouse';" +
        "const o={bubbles:true,cancelable:true,composed:true,clientX:r.left+r.width/2,clientY:r.top+r.height/2,view:window,button:0,isPrimary:true,pointerId:1,pointerType:kind};" +
        "t.dispatchEvent(new PointerEvent('pointerdown',Object.assign({buttons:1},o)));t.dispatchEvent(new MouseEvent('mousedown',Object.assign({buttons:1},o)));" +
        "t.dispatchEvent(new PointerEvent('pointerup',o));t.dispatchEvent(new MouseEvent('mouseup',o));t.dispatchEvent(new MouseEvent('click',o));};";

    private static final String MENU_CLOSE_SCRIPT = "(() => {" + QWEN_MODEL_MENU_JS +
        "delete window.__pbModelMenu;if(!session)return;" +
        "if(modelRows(menuNodes()).size&&vis(session.control))session.control.click();" +
        "else document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',code:'Escape',keyCode:27,bubbles:true}));})()";

    private static final String QWEN_CURRENT_SCRIPT = "(() => {const vis=e=>!!(e&&e.getClientRects().length);" +
        QWEN_CONTROLS_JS + "return model();})()";

    private static final String QWEN_NOTICE_JS =
        "const notices=[...document.querySelectorAll('[role=alert],[class*=toast],[class*=notice],[class*=notification]')]" +
        ".filter(vis).map(e=>(e.innerText||'').replace(/\\s+/g,' ').trim()).filter(Boolean);" +
        // Store only fixed notice descriptions, since a site notice can include private text.
        "const limit=notices.map(t=>t.match(/\\b(limits?|quota|reached|upgrade|try again later)\\b/i)).find(Boolean);" +
        "const notice=limit?'limit-related notice ('+limit[0].toLowerCase()+')':notices.length?'visible notice':'none';";

    private static final String QWEN_IDLE_SKIP_JS =
        "const menu=[...document.querySelectorAll('[role=menu],[role=listbox],[role=option],[role=menuitem]," +
        "[aria-expanded=true],[class*=dropdown],[class*=popover],[class*=popup],[class*=model-menu],[class*=mms-menu],[class*=mms-dropdown]')]" +
        ".some(e=>vis(e)&&((e.innerText||'').split('\\n').some(t=>/^qwen[ -]*\\d/i.test(t.trim()))" +
        "||/more models/i.test(e.innerText||'')));" +
        "const draft=[...document.querySelectorAll('textarea,[contenteditable=true]')]" +
        ".some(e=>vis(e)&&(e.value||e.innerText||'').trim());";

    private static String qwenObservationScript() {
        return "(() => {const vis=e=>!!(e&&e.getClientRects().length);" +
                QWEN_CONTROLS_JS + QWEN_IDLE_SKIP_JS + QWEN_NOTICE_JS +
                "const safe=t=>modelLabel(t)||modeLabel(t)||/^(?:model|mode|models|more models|new chat|send|stop|attach|tools|settings|copy|retry)$/i.test(t);" +
                "const seen=new Set(),header=[];for(const e of [...new Set([...shown(modes),...shown(controls)])]){" +
                "if(e.closest(menuItems+', [role=menu],[role=listbox]'))continue;" +
                "const label=lines(e).find(safe)||'';" +
                "const cls=[...e.classList].filter(c=>/^(?=.{1,40}$)(?:[a-z]*[-_])*(?:model|mode|select|selector|trigger|button|btn|control|header|toolbar|toggle|input|wrapper|open|closed|active)(?:[-_][a-z]{1,12}){0,3}$/i.test(c))" +
                ".slice(0,3).join(' ').slice(0,80);" +
                "if(!label&&!cls)continue;const item={label,tag:e.tagName.toLowerCase(),class:cls};" +
                "if(e.matches(modes)){item.attributes=modeAttrs(e);item.icon_classes=modeIcons(e)" +
                ".map(n=>(n.getAttribute('class')||'').slice(0,80)).filter(Boolean);}" +
                "const key=JSON.stringify(item);if(seen.has(key))continue;seen.add(key);header.push(item);" +
                "if(header.length===15)break;}" +
                "const modeMenu=shown('[class*=mode-menu],[class*=mode-dropdown],[class*=mode-option],[class*=mode-item]')" +
                ".some(e=>e!==modeControl()&&!!modeIdentity(e))" +
                "||!!(modeControl()&&modeControl().closest('[aria-expanded=true]'));" +
                "const m=mode();return JSON.stringify({current:model(),mode:m.label,mode_key:m.key,header,notice,limited:!!limit," +
                "skip:menu||modeMenu?'menu open':draft?'draft text':" +
                "shown('button,[role=button]').some(e=>lines(e).some(t=>/^stop(?: generating| response)?$/i.test(t)))" +
                "?'busy':''});})()";
    }

    private static final String QWEN_MODE_OPTIONS_JS =
        "const candidates=menuItems+',[role=listbox] *,[role=menu] *,[class*=mode-menu] *,'+" +
        "'[class*=mode-dropdown] *,[class*=mode-select] *,button,[role=button],li,span,div';" +
        "const selected=e=>[e,...e.querySelectorAll('[aria-selected],[aria-checked],[aria-pressed],[class*=selected],[class*=active],[class*=checked]')].some(n=>vis(n)&&(['aria-selected','aria-checked','aria-pressed']" +
        ".some(a=>n.getAttribute(a)==='true')||[...n.classList].some(c=>/(^|[-_])(active|selected|checked)$/.test(c))));" +
        "const modeOptions=()=>{const session=window.__pbModeSession;if(!session)return [];" +
        "const control=modeControl();" +
        "const fresh=shown(candidates).filter(e=>!session.before.has(e)&&!e.contains(session.control)" +
        "&&!(control&&e.contains(control)));" +
        "const explicit=menuItems+',button,[role=button],li';" +
        "const rows=fresh.filter(e=>e.matches(explicit)||(modeName(e)&&!e.closest(explicit))" +
        "||(e.parentElement&&fresh.includes(e.parentElement)&&e.matches('div,span')" +
        "&&e.childElementCount>0&&e.childElementCount===modeIcons(e).filter(n=>n.parentElement===e).length));" +
        "return rows.filter(e=>!rows.some(r=>r!==e&&r.contains(e)))" +
        ".map(e=>{const label=modeName(e)||lines(e).find(t=>/^[\\p{L}][\\p{L}\\p{N} -]{0,39}$/u.test(t))||'';" +
        "return {e,key:modeIdentity(e)||(label?'label:'+label.toLowerCase():''),label,selected:selected(e)};})" +
        ".filter(o=>o.key).slice(0,12);};" +
        "const closeMode=()=>{const session=window.__pbModeSession;delete window.__pbModeSession;" +
        "if(!session)return;const control=session.control.isConnected?session.control:modeControl();" +
        "if(control&&vis(control))control.click();" +
        "else document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',code:'Escape',bubbles:true}));};";

    private static final String QWEN_MODE_OPEN_SCRIPT =
        "(() => {const vis=e=>!!(e&&e.getClientRects().length);" + QWEN_CONTROLS_JS + QWEN_MODE_OPTIONS_JS +
        "const control=modeControl();if(!control)return false;" +
        "window.__pbModeSession={control,before:new Set(shown(candidates)),key:modeIdentity(control,true)};" +
        "control.click();return true;})()";

    private static final String QWEN_MODE_SURVEY_SCRIPT =
        "(() => {const vis=e=>!!(e&&e.getClientRects().length);" + QWEN_CONTROLS_JS + QWEN_MODE_OPTIONS_JS +
        "const options=modeOptions().map(({key,label,selected})=>({key,label,selected}));" +
        "const picked=options.filter(o=>o.selected);" +
        "const raw=window.__pbModeSession?.key;" +
        "for(const option of options){const old=(window.__pbModeOptions||[]).find(o=>o.key===option.key);" +
        "if(old?.controlKey&&old.controlKey!==raw)option.controlKey=old.controlKey;}" +
        "if(raw&&picked.length===1)picked[0].controlKey=raw;" +
        "if(options.length)window.__pbModeOptions=options;closeMode();return JSON.stringify({options});})()";

    private static String qwenModePickScript(String pick) {
        return "(() => {const vis=e=>!!(e&&e.getClientRects().length);" + QWEN_CONTROLS_JS + QWEN_MODE_OPTIONS_JS +
                "const target=" + JSONObject.quote(pick) + ";" +
                "const cached=(window.__pbModeOptions||[]).find(o=>o.controlKey===target);" +
                "const matches=modeOptions().filter(o=>o.key===(cached?.key||target.split('|')[0]));" +
                "if(matches.length!==1){closeMode();return false;}" +
                "delete window.__pbModeSession;matches[0].e.click();return true;})()";
    }

    private static final long QWEN_IDLE_INTERVAL_MS = 20_000L;
    private static final long QWEN_INPUT_GRACE_MS = 15_000L;
    private static final long QWEN_RESTORE_WINDOW_MS = 10 * 60_000L;
    private static final long QWEN_LIMIT_COOLDOWN_MS = 30 * 60_000L;

    private static String qwenTime(long time) {
        return new java.text.SimpleDateFormat("HH:mm", Locale.getDefault()).format(new java.util.Date(time));
    }

    static String qwenKey(String name) {
        return name == null ? "" : name.toLowerCase(java.util.Locale.ROOT).replaceAll("[^a-z0-9.]", "");
    }

    private static final String QWEN_MODEL_SCRIPT = "(() => {" +
        "const vis=e=>!!(e&&e.getClientRects().length);/* idle guard */" +
        "if(window.__pbModels===undefined){window.__pbModels='pending';" +
        "fetch('/api/models',{credentials:'include'}).then(r=>r.json()).then(j=>{" +
        "const d=Array.isArray(j)?j:((j&&(j.data||j.models))||[]);" +
        "window.__pbModels=d.map(m=>({id:String(m.id||''),name:String(m.name||m.id||'')})).filter(m=>m.name);" +
        "}).catch(()=>{window.__pbModels='error';});}" +
        "if(window.__pbModels==='pending') return JSON.stringify({wait:true});" +
        "const api=Array.isArray(window.__pbModels)?window.__pbModels:[];" +
        "const extra=" + MENU_NAMES_PLACEHOLDER + ".filter(n=>!api.some(m=>m.name.toLowerCase()===String(n).toLowerCase())).map(n=>({id:'',name:String(n)}));" +
        "const list=api.concat(extra);" +
        "const norm=t=>(t||'').replace(/\\s+/g,' ').trim().toLowerCase();" +
        "const rv=n=>{const x=String(n||'').match(/qwen[\\s-]*(\\d+(?:\\.\\d+)?)/i);return x?parseFloat(x[1]):0;};" +
        "const rt=n=>{const s=String(n||'').toLowerCase();return /max/.test(s)?4:/plus/.test(s)?3:/turbo|flash|lite|mini|coder|small|tiny/.test(s)?1:2;};" +
        "const rcmp=(a,b)=>(Math.floor(rv(a))-Math.floor(rv(b)))||(rt(a)-rt(b))||(rv(a)-rv(b));" +
        "const rkey=t=>String(t||'').toLowerCase().replace(/[^a-z0-9.]/g,'');" +
        "const ver=m=>{const x=(m.name+' '+m.id).match(/qwen[\\s-]*(\\d+(?:\\.\\d+)?)/i);return x?parseFloat(x[1]):0;};" +
        "const best=list.filter(m=>!/image|video|\\bvl\\b|omni|audio|tts|asr|realtime/i.test(m.name+' '+m.id))" +
        ".sort((a,b)=>rcmp(b.name+' '+b.id,a.name+' '+a.id)||(a.name.length-b.name.length));" +
        "const verOf=n=>{const x=String(n||'').match(/qwen[\\s-]*(\\d+(?:\\.\\d+)?)/i);return x?parseFloat(x[1]):0;};" +
        "const pinned=" + PINNED_PLACEHOLDER + ";" +
        "let target=best.length?best[0].name:'';" +
        "if(pinned) target=pinned;" +
        "const shown=[...document.querySelectorAll('button,[role=button],[role=combobox],span,div,p')]" +
        ".filter(e=>vis(e)&&e.children.length<=3).map(e=>norm(e.innerText)).filter(t=>t&&t.length<40);" +
        "const observed=" + QWEN_CURRENT_SCRIPT + ";" +
        "const named=observed?list.find(m=>norm(m.name)===norm(observed)):shown.map(t=>list.find(m=>norm(m.name)===t)).find(Boolean);" +
        "let current=named?named.name:observed;" +
        "if(!current){const raw=[...document.querySelectorAll('button,[role=button],[role=combobox],span,div,p')]" +
        ".filter(e=>vis(e)&&e.children.length<=3).map(e=>(e.innerText||'').replace(/\\s+/g,' ').trim())" +
        ".find(t=>/^qwen[\\s-]*\\d[\\w .-]*$/i.test(t)&&t.length<30);current=raw||'';}" +
        QWEN_NOTICE_JS +
        "const toast=notices[0]||'';" +
        "const ok=target?(rkey(current)===rkey(target)||(!pinned&&!!current&&rcmp(current,target)>=0)):shown.some(t=>/^qwen[\\s-]*4/i.test(t));" +
        "const pin='';" +
        "return JSON.stringify({wait:false,target:target||'a Qwen4 model',current,ok,checkable:!!(target&&current)," +
        "targetId:(list.find(m=>rkey(m.name)===rkey(target))||{}).id||'',currentId:named?named.id:''," +
        "canPick:!!(target&&current),pin,observed" +
        ",notice,limited:!!limit,toast:toast.slice(0,150),listed:list.length});})()";
    private static final String DIAGNOSTIC_SCRIPT = "(() => {" +
        "const vis=e=>!!(e&&e.getClientRects().length);" +
        "const c=[...document.querySelectorAll('textarea,[contenteditable=true]')].filter(vis).slice(-1)[0];" +
        "const cls=e=>(e.tagName||'').toLowerCase()+'.'+String((e.getAttribute&&e.getAttribute('class'))||'').trim().split(/\\s+/).slice(0,2).join('.');" +
        "const r=c?c.getBoundingClientRect():null;" +
        "const b=[...document.querySelectorAll('button,[role=button],[class*=send]')]" +
        ".filter(e=>vis(e)&&(!r||e.getBoundingClientRect().top>=r.top-40)).slice(-6).map(cls);" +
        "const t=[...document.querySelectorAll('[role=alert],[role=dialog],[class*=toast],[class*=modal]')]" +
        ".filter(vis).map(e=>(e.innerText||'').replace(/\\s+/g,' ').trim()).filter(Boolean)[0]||'';" +
        "return ('composer='+(c?cls(c):'none')+' chars='+(c?(c.value||c.innerText||'').length:0)" +
        "+' buttons='+b.join(',')+(t?' popup='+t:'')).slice(0,350);})()";
    private static final long SEND_BUTTON_TIMEOUT_MS = 10000;
    private static final long QWEN_MODEL_LIST_TIMEOUT_MS = 8000;
    private static final long SUBMIT_VERIFY_POLL_MS = 500;
    private static final long SUBMIT_VERIFY_TIMEOUT_MS = 10000;
    // Held requests retry by themselves: after 1, 3 and 10 minutes. Then they stay held and the
    // reason is written next to the reply as <name>_<hash8>.failed, so the bridge reports it on GitHub.
    private static final long[] AUTO_RETRY_DELAYS_MS = {60_000L, 180_000L, 600_000L};
    // After the quick retries, keep trying by itself every 30 minutes for about a day (no taps needed);
    // the first time, the failure is also reported to GitHub through a .failed file.
    private static final long SLOW_RETRY_MS = 30 * 60_000L;
    private static final int SLOW_RETRY_LIMIT = 48;
    private static final String PROVIDER_CLAUDE = "Claude";
    // Qwen (Alibaba) web chat, added 9 Dec 2026 at Micah's request for Qwen4 coding work.
    // Google sign-in does not work inside an app's WebView, so the hint asks for email sign-in.
    private static final String PROVIDER_QWEN = "Qwen";
    // Qwen paste mode (Micah, 17 Dec 2026): the app never sends to Qwen. It shows each handoff with one
    // tap to copy it and one tap to open Qwen; Micah pastes it himself and hands the answer back.
    private static final int QWEN_PASTE_MAX_CHARS = 36_000;
    // Stall watchdog (17 Dec 2026): DeepSeek sat on #150 for 50 minutes with no reply and no timeout,
    // which held #151 behind it. A job that runs this long without finishing is stopped or retried.
    private static final long JOB_STALL_MS = 15 * 60_000L;
    private static final String[] PROVIDERS = {PROVIDER_DEEPSEEK, PROVIDER_CLAUDE, PROVIDER_QWEN};
    // Each request starts in a brand-new chat, so the reply read back can only be this request's answer
    // (bridge #46, 4 Dec 2026: an old answer left in the open chat was posted as the reply).
    private static final long FRESH_CHAT_SETTLE_MS = 2500;
    private static final long FRESH_CHAT_TIMEOUT_MS = 30000;
    // Bridge #49 (4 Dec): DeepSeek showed the finished answer, but a control matching "stop" never
    // went away, so the app waited 12 minutes and timed out. If the answer text has not changed for
    // about 30 seconds, treat it as finished even when such a control is still on the page.
    private static final int STEADY_ANSWER_TICKS = 25;
    /** 500 checks of 1.2 seconds: ten minutes with the chat page off screen before asking to open the app. */
    private static final int HIDDEN_NOTICE_TICKS = 500;

    // Two chatbots at once (9 Dec 2026). Micah: "both programs run at same time ... toggle to switch
    // ... the top feedback ... giving feedback for both". Each chatbot is a ChatSlot with its own page,
    // request and status. They share one folder; the watcher hands each prompt to the slot named in
    // its PHONE-CHAT-PROVIDER line. Both pages stay on screen (the toggle only resizes them), so
    // Android keeps both running.
    private final List<ChatSlot> slots = new ArrayList<>();
    private LinearLayout webArea;
    private Button secondButton;
    private Button viewButton;
    private Button qwenPasteButton;
    private boolean inForeground = false; // a chat page in the background stops updating (17 Dec 2026, #151)
    private int viewMode = 0; // 0 = both shown; 1 = first chatbot large; 2 = second chatbot large
    private final Set<String> completed = new HashSet<>();
    private TextView status;
    private String generalStatus = "";
    // Red / amber / green bar at the top: is the Termux worker alive, can it reach GitHub, is anything stuck?
    private TextView health;
    // "Install update" button (6 Dec 2026): shown when the worker has left a newer build in the shared folder.
    private Button updateButton;
    private HealthReader.Update pendingUpdate;
    // Bot access to Termux (6 Dec 2026): Micah's on/off switch and allowed accounts, plus a visible log of
    // every time a bot is granted or refused access, and why.
    private Button shellToggle;
    private Button allowedButton;
    private TextView accessLogView;
    private boolean shellEnabled = true;
    private final java.util.List<String> allowedAccounts = new java.util.ArrayList<>();
    private org.json.JSONArray accessChanges = new org.json.JSONArray();
    private final Handler healthHandler = new Handler();
    private final java.util.concurrent.ExecutorService healthExecutor =
            java.util.concurrent.Executors.newSingleThreadExecutor();
    private static final long HEALTH_REFRESH_MS = 5000;
    private Button runButton;
    private Button providerButton;
    private Uri inputTree;
    private Uri outputTree;
    private boolean running = false;
    private boolean resumeAfterPageLoad = false;

    private static boolean isProvider(String provider) {
        for (String known : PROVIDERS) if (known.equals(provider)) return true;
        return false;
    }

    /** The chatbots the watcher serves, first chatbot first: "DeepSeek" or "DeepSeek,Qwen". */
    static String activeProviders(SharedPreferences prefs) {
        String first = prefs.getString("chatbot_provider", PROVIDER_DEEPSEEK);
        if (!isProvider(first)) first = PROVIDER_DEEPSEEK;
        String second = prefs.getString("chatbot_provider_2", "");
        return !isProvider(second) || second.equals(first) ? first : first + "," + second;
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String shared = prefs.getString("shared_tree", null);
        if (shared != null) {
            inputTree = Uri.parse(shared);
            outputTree = inputTree;
        }
        completed.addAll(prefs.getStringSet("completed", new HashSet<>()));
        resumeAfterPageLoad = prefs.getBoolean("watching", false) && inputTree != null;
        WatchService.attach(this);
        buildUi();
        for (String provider : activeProviders(prefs).split(",")) {
            ChatSlot slot = new ChatSlot(provider);
            slots.add(slot);
            slot.install(-1);
        }
        applyViewMode();
        updateButtons();
        for (String provider : PROVIDERS) publishPacing(provider);
        healthHandler.post(healthTick);
        for (ChatSlot slot : slots) slot.load();
        boolean restoring = resumeAfterPageLoad;
        if (resumeAfterPageLoad) {
            // Start watching at once: requests simply wait until a page is ready (canAcceptJob).
            resumeAfterPageLoad = false;
            startWatching(true);
        }
        if (!restoring) {
            showStatus("Sign in to " + chatbotNames() + " in this app. Choose one shared folder for prompts and replies, then tap Start.");
        }
    }

    private String chatbotNames() {
        StringBuilder names = new StringBuilder();
        for (ChatSlot slot : slots) {
            if (names.length() > 0) names.append(" and ");
            names.append(slot.provider);
        }
        return names.toString();
    }

    private ChatSlot slotFor(String provider) {
        for (ChatSlot slot : slots) if (slot.provider.equals(provider)) return slot;
        return null;
    }

    private boolean anyBusy() {
        for (ChatSlot slot : slots) if (slot.busy) return true;
        return false;
    }

    private void buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(
                insets.getSystemWindowInsetLeft(),
                insets.getSystemWindowInsetTop(),
                insets.getSystemWindowInsetRight(),
                insets.getSystemWindowInsetBottom()
            );
            return insets;
        });
        // Compact layout (0.5.8, 9 Dec 2026). Micah, 12:47: the chatbot pages were too small to see,
        // "make menu for less used items". The top bar, one row of buttons and a short status line
        // stay; everything else is in the More menu, and the pages get the rest of the screen.
        health = new TextView(this);
        health.setPadding(20, 10, 20, 10);
        health.setTextSize(13);
        health.setTextColor(0xFFFFFFFF);
        health.setBackgroundColor(0xFF616161);
        health.setText("Checking the bridge…");
        updateButton = new Button(this);
        updateButton.setVisibility(android.view.View.GONE);
        updateButton.setOnClickListener(v -> installUpdate());
        viewButton = new Button(this);
        viewButton.setOnClickListener(v -> {
            viewMode = (viewMode + 1) % (slots.size() + 1);
            applyViewMode();
            updateButtons();
        });
        runButton = new Button(this); runButton.setText("Start watching");
        runButton.setOnClickListener(v -> toggleRun());
        Button more = new Button(this); more.setText("More ▾");
        more.setOnClickListener(v -> showMoreMenu());
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.addView(viewButton, new LinearLayout.LayoutParams(0, -2, 1));
        bar.addView(runButton, new LinearLayout.LayoutParams(0, -2, 1));
        bar.addView(more, new LinearLayout.LayoutParams(0, -2, 1));
        status = new TextView(this); status.setPadding(16, 4, 16, 4); status.setTextSize(12);
        status.setMaxLines(3);
        // Not on screen: their texts label the More menu, and showAccess() keeps them current.
        providerButton = new Button(this);
        secondButton = new Button(this);
        shellToggle = new Button(this);
        shellToggle.setText("Bots can use Termux: checking…");
        allowedButton = new Button(this);
        allowedButton.setText("Allowed accounts: …");
        accessLogView = new TextView(this);
        accessLogView.setText("Termux access log: none yet.");
        root.addView(health, new LinearLayout.LayoutParams(-1, -2));
        root.addView(updateButton, new LinearLayout.LayoutParams(-1, -2));
        root.addView(bar, new LinearLayout.LayoutParams(-1, -2));
        qwenPasteButton = new Button(this);
        qwenPasteButton.setText("Qwen handoff waiting: tap to copy, open Qwen or paste the reply");
        qwenPasteButton.setVisibility(View.GONE);
        qwenPasteButton.setOnClickListener(v -> {
            for (ChatSlot slot : slots) if (slot.waitingForPaste()) { slot.showQwenHandoff(slot.active); return; }
            refreshPasteButton();
        });
        root.addView(qwenPasteButton, new LinearLayout.LayoutParams(-1, -2));
        root.addView(status, new LinearLayout.LayoutParams(-1, -2));
        webArea = new LinearLayout(this);
        webArea.setOrientation(LinearLayout.VERTICAL);
        root.addView(webArea, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(root);
    }

    /** The less-used controls, one tap away. */
    private void showMoreMenu() {
        String[] items = {
            providerButton.getText().toString(),
            secondButton.getText().toString(),
            "Choose prompts + replies folder",
            "Retry held request(s)",
            shellToggle.getText().toString(),
            allowedButton.getText().toString(),
            "Show the Termux access log",
            "Allow automatic reopening",
            "Qwen model log",
            "Resume handoffs after a site warning",
            "Chat pacing settings",
        };
        new AlertDialog.Builder(this)
            .setTitle("More")
            .setItems(items, (dialog, which) -> {
                if (which == 0) chooseProvider();
                else if (which == 1) chooseSecond();
                else if (which == 2) pickTree(PICK_FOLDER);
                else if (which == 3) retryHeld();
                else if (which == 4) saveAccess(!shellEnabled, new ArrayList<>(allowedAccounts),
                        "Termux access for bots switched " + (shellEnabled ? "OFF" : "ON") + " in the app");
                else if (which == 5) editAllowedAccounts();
                else if (which == 6) new AlertDialog.Builder(this).setTitle("Termux access log")
                        .setMessage(accessLogView.getText()).setPositiveButton("OK", null).show();
                else if (which == 8) new AlertDialog.Builder(this).setTitle("Qwen model log")
                        .setMessage(getSharedPreferences(PREFS, MODE_PRIVATE).getString("qwen_events", "No Qwen events recorded."))
                        .setPositiveButton("OK", null).show();
                else if (which == 9) resumeAfterSiteWarning();
                else if (which == 10) new AlertDialog.Builder(this).setTitle("Chat pacing settings")
                        .setItems(PROVIDERS, (d, index) -> editPacing(PROVIDERS[index]))
                        .setNegativeButton("Cancel", null).show();
                else startActivity(new Intent(android.provider.Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                        Uri.parse("package:" + getPackageName())));
            })
            .setNegativeButton("Close", null)
            .show();
    }

    /**
     * The view toggle only changes sizes: "both" splits the screen; a single view gives one page the
     * space and leaves the other one pixel high. Both stay attached and on screen, so neither page is
     * paused while the other is in view.
     */
    private void applyViewMode() {
        for (int i = 0; i < slots.size(); i++) {
            ChatSlot slot = slots.get(i);
            WebView page = slot.web;
            if (page == null) continue;
            // A page waiting for a reply keeps its space: shrunk to one pixel it shows no reply (17 Dec 2026).
            boolean working = slot.busy && !slot.waitingForPaste();
            boolean large = viewMode == 0 || viewMode == i + 1 || slots.size() == 1 || working;
            android.view.ViewGroup.LayoutParams now = page.getLayoutParams();
            if (now instanceof LinearLayout.LayoutParams
                    && ((LinearLayout.LayoutParams) now).weight == (large ? 1f : 0f)
                    && now.height == (large ? 0 : 1)) continue;
            page.setLayoutParams(large
                    ? new LinearLayout.LayoutParams(-1, 0, 1)
                    : new LinearLayout.LayoutParams(-1, 1, 0));
        }
    }

    private void updateButtons() {
        if (providerButton == null) return;
        providerButton.setText("Chatbot: " + (slots.isEmpty() ? PROVIDER_DEEPSEEK : slots.get(0).provider));
        secondButton.setText("Second chatbot (same time): " + (slots.size() > 1 ? slots.get(1).provider : "Off"));
        viewButton.setVisibility(slots.size() > 1 ? View.VISIBLE : View.GONE);
        if (slots.size() > 1) {
            viewButton.setText("View: " + (viewMode == 0 ? "both" : slots.get(viewMode - 1).provider));
        }
    }

    private void chooseProvider() {
        ChatSlot first = slots.get(0);
        if (first.busy) {
            // 0.5.6 refused any change while watching, and only said so in the status line (Micah,
            // 9 Dec 12:27: "I can't select it"). Now only a chatbot in the middle of a request waits.
            Toast.makeText(this, first.provider + " is working on a request. Change it when its line on top says ready.",
                    Toast.LENGTH_LONG).show();
            return;
        }
        int selected = 0;
        for (int i = 0; i < PROVIDERS.length; i++) if (PROVIDERS[i].equals(first.provider)) selected = i;
        new AlertDialog.Builder(this)
            .setTitle("Choose chatbot")
            .setSingleChoiceItems(PROVIDERS, selected, (dialog, which) -> {
                String chosen = PROVIDERS[which];
                SharedPreferences.Editor edit = getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                        .putString("chatbot_provider", chosen);
                if (slots.size() > 1 && slots.get(1).provider.equals(chosen)) {
                    // The same chatbot can't run twice: the second one switches off.
                    edit.putString("chatbot_provider_2", "");
                    slots.remove(1).destroy();
                    viewMode = 0;
                    applyViewMode();
                }
                edit.apply();
                first.switchTo(chosen);
                updateButtons();
                dialog.dismiss();
            })
            .setNegativeButton("Cancel", null)
            .show();
    }

    private void chooseSecond() {
        // Adding or removing the second chatbot never disturbs the first one, so it works while
        // watching (9 Dec 2026). Removing a chatbot mid-request sends that request again later.
        List<String> options = new ArrayList<>();
        options.add("Off");
        for (String provider : PROVIDERS) if (!provider.equals(slots.get(0).provider)) options.add(provider);
        String current = slots.size() > 1 ? slots.get(1).provider : "Off";
        String[] items = options.toArray(new String[0]);
        int selected = Math.max(0, options.indexOf(current));
        new AlertDialog.Builder(this)
            .setTitle("Second chatbot (runs at the same time)")
            .setSingleChoiceItems(items, selected, (dialog, which) -> {
                String chosen = which == 0 ? "" : items[which];
                getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString("chatbot_provider_2", chosen).apply();
                while (slots.size() > 1) slots.remove(slots.size() - 1).destroy();
                if (!chosen.isEmpty()) {
                    ChatSlot second = new ChatSlot(chosen);
                    slots.add(second);
                    second.install(-1);
                    second.load();
                    second.status(second.signInHint());
                }
                viewMode = 0;
                applyViewMode();
                updateButtons();
                refreshStatus();
                dialog.dismiss();
            })
            .setNegativeButton("Cancel", null)
            .show();
    }

    private void pickTree(int request) {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION);
        startActivityForResult(intent, request);
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (result != RESULT_OK || data == null || data.getData() == null) return;
        Uri tree = data.getData();
        int flags = data.getFlags() & (Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        try { getContentResolver().takePersistableUriPermission(tree, flags); } catch (Exception ignored) {}
        SharedPreferences.Editor e = getSharedPreferences(PREFS, MODE_PRIVATE).edit();
        if (request == PICK_FOLDER) {
            holdActive();
            inputTree = tree;
            outputTree = tree;
            e.putString("shared_tree", tree.toString());
            e.remove("input_tree");
            e.remove("output_tree");
        }
        e.apply();
        for (String provider : PROVIDERS) publishPacing(provider);
        Toast.makeText(this, "Shared folder selected", Toast.LENGTH_SHORT).show();
    }

    private void toggleRun() {
        if (running || resumeAfterPageLoad) {
            pauseWatching();
            return;
        }
        startWatching(false);
        if (running && android.os.Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)
                    != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{android.Manifest.permission.POST_NOTIFICATIONS}, 2);
        }
    }

    private void startWatching(boolean restored) {
        if (running) return;
        if (inputTree == null || outputTree == null) {
            WatchService.recordStop(this, "Watcher start refused: shared folder missing");
            getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean("watching", false).apply();
            showStatus("Choose one shared folder first. Termux and this app must both have access to it.");
            return;
        }
        try {
            getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean("watching", true).commit();
            startForegroundService(new Intent(this, WatchService.class));
        } catch (RuntimeException e) {
            getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean("watching", false).apply();
            WatchService.recordStop(this, "Foreground watcher start failed: " + e.getClass().getSimpleName());
            showStatus("Could not start the persistent watcher: " + e.getMessage());
            return;
        }
        running = true;
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean("watching", true).apply();
        runButton.setText("Pause watching");
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        int recovered = recoverInterrupted() + recoverNoReply();
        String again = recovered == 0 ? "" : " " + recovered + " interrupted request(s) will be sent again, each in a new chat.";
        showStatus((restored
                ? "Watcher restored."
                : "Watching for .txt prompts. Keep " + chatbotNames() + " signed in. Android will show a watcher notification.")
                + again);
    }

    private void pauseWatching() {
        holdActive();
        running = false;
        resumeAfterPageLoad = false;
        WatchService.recordStop(this, "User paused watching");
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean("watching", false).apply();
        stopService(new Intent(this, WatchService.class));
        runButton.setText("Start watching");
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        showStatus("Paused. Requests interrupted before sending will resume when watching restarts.");
    }

    /** The watcher asks per chatbot: is that chatbot's page ready and free? */
    boolean canAcceptJob(String provider) {
        ChatSlot slot = slotFor(provider);
        return running && slot != null && slot.canAccept();
    }

    boolean canAcceptAnyJob() {
        if (!running) return false;
        for (ChatSlot slot : slots) if (slot.canAccept()) return true;
        return false;
    }

    void acceptJob(WatchService.Job job) {
        ChatSlot slot = slotFor(job.provider);
        if (running && slot != null && slot.canAccept()) slot.beginJob(job);
    }

    private static int parseUserCount(String result) {
        int colon = result.indexOf(':');
        if (colon < 0) return 0;
        try { return Integer.parseInt(result.substring(colon + 1).trim()); }
        catch (NumberFormatException e) { return 0; }
    }
    /** One chatbot page and the request it is working on. */
    private final class ChatSlot {
        String provider;
        WebView web;
        boolean pageReady;
        volatile long lastPageInput = -SIGN_IN_IDLE_MS;
        long signInSeenAt = -1L;
        long lastQwenInput = -QWEN_INPUT_GRACE_MS;
        int qwenPageGeneration;
        boolean qwenRestoring;
        boolean qwenModelChecked;
        String qwenReopenTarget = "";
        String qwenObserved = "";
        String qwenPinStatus = "not checked yet";
        JSONObject qwenGuardState = new JSONObject();
        String qwenModeObserved = "";
        JSONObject qwenPageState = new JSONObject();
        JSONObject qwenModelMenu = new JSONObject();
        JSONArray qwenModeOptions = new JSONArray();
        String qwenSkip = "";
        String qwenRestoreKind = "";
        String qwenRestorePick = "";
        Uri qwenDiagnosticsTree;
        String qwenDiagnosticsContent = "";
        // Page watchdog (6 Dec 2026): a network drop left the chatbot page blank and the watcher stuck on
        // "Restoring…" until someone tapped. Now the page reloads by itself and the watcher starts anyway.
        long pageNotReadySince = 0;
        long lastPageLoadAt = 0;
        int pageRetries = 0;
        String lastPageError = "";
        boolean busy = false;
        WatchService.Job active;
        WatchService.Job pendingFresh;
        String baseline = "";
        String lastCandidate = "";
        int stableTicks = 0;
        int responseTicks = 0;
        int hiddenTicks = 0;
        long jobStartedAt = 0;
        int userMessagesBeforeSend = 0;
        boolean sendAttempted;
        AlertDialog pasteDialog;
        int modelTries = 0;
        boolean surveyed = false;
        boolean modelReloaded = false;
        final StringBuilder modelReport = new StringBuilder();
        String lastStatus = "";
        final Handler handler = new Handler();

        ChatSlot(String provider) { this.provider = provider; }

        private final Runnable replyTick = new Runnable() {
            @Override public void run() {
                if (!running || !busy || active == null) return;
                checkReply();
                handler.postDelayed(this, 1200);
            }
        };

        void status(String text) {
            lastStatus = text == null ? "" : text;
            generalStatus = "";
            refreshStatus();
        }

        /** One line for the top bar: what this chatbot is doing now. */
        String summary() {
            if (sitePaused()) return "";
            if (waitingForPaste()) return "handoff ready for you to paste in Qwen";
            if (PROVIDER_DEEPSEEK.equals(provider) && System.currentTimeMillis() < ChatPolicy.DEEPSEEK_RESUME_AT)
                return "suspended until 24 Dec 2026, 15:14 Vancouver time";
            if (busy && active != null) return "working on " + active.name;
            if (web == null || !pageReady) return "page loading";
            return running ? "ready, waiting for a prompt" : "ready (watching paused)";
        }

        SharedPreferences preferences() {
            return getSharedPreferences(PREFS, MODE_PRIVATE);
        }

        boolean sitePaused() {
            return preferences().getBoolean("site_paused_" + provider, false);
        }

        long pacingWait() {
            long now = System.currentTimeMillis();
            return pacingWindow(provider, pacingState(provider), now).nextAt - now;
        }

        void requeueForPacing() {
            holdActive();
            status(provider + " request queued for pacing.");
        }

        boolean canAccept() {
            return pageReady && !busy && !qwenRestoring && web != null && !sitePaused() && pacingWait() == 0;
        }

        String newChatUrl() {
            if (PROVIDER_CLAUDE.equals(provider)) return "https://claude.ai/new";
            if (PROVIDER_QWEN.equals(provider)) return "https://chat.qwen.ai/";
            return "https://chat.deepseek.com/";
        }

        String providerUrl() {
            if (PROVIDER_CLAUDE.equals(provider)) return "https://claude.ai/";
            if (PROVIDER_QWEN.equals(provider)) return "https://chat.qwen.ai/";
            return "https://chat.deepseek.com/";
        }

        String signInHint() {
            if (PROVIDER_QWEN.equals(provider)) {
                return "Opening Qwen. Sign in with email (Google sign-in doesn't work inside apps), "
                        + "then tap Start watching. Before each job the app switches Qwen to its best Qwen4 model by itself.";
            }
            return "Opening " + provider + ". Sign in, then tap Start watching.";
        }

        void load() {
            if (web == null) return;
            pageReady = false;
            lastPageLoadAt = System.currentTimeMillis();
            web.loadUrl(providerUrl());
        }

        void switchTo(String chosen) {
            provider = chosen;
            qwenRestoring = false;
            qwenPageGeneration++;
            qwenReopenTarget = "";
            qwenObserved = "";
            qwenModeObserved = "";
            qwenModeOptions = new JSONArray();
            qwenPageState = new JSONObject();
            lastQwenInput = -QWEN_INPUT_GRACE_MS;
            lastPageInput = -SIGN_IN_IDLE_MS;
            signInSeenAt = -1L;
            handler.removeCallbacks(qwenInputTick);
            handler.removeCallbacks(qwenIdleTick);
            if (PROVIDER_QWEN.equals(provider)) handler.postDelayed(qwenIdleTick, QWEN_IDLE_INTERVAL_MS);
            load();
            status(signInHint());
        }

        void install(int index) {
            pageReady = false;
            web = new WebView(MainActivity.this) {
                @Override public InputConnection onCreateInputConnection(EditorInfo info) {
                    InputConnection connection = super.onCreateInputConnection(info);
                    if (connection == null) return null;
                    // Soft keyboards can edit text without dispatching key events to the WebView.
                    return new InputConnectionWrapper(connection, false) {
                        @Override public boolean commitText(CharSequence text, int newCursorPosition) {
                            lastPageInput = SystemClock.elapsedRealtime();
                            return super.commitText(text, newCursorPosition);
                        }

                        @android.annotation.TargetApi(33)
                        @Override public boolean commitText(CharSequence text, int newCursorPosition,
                                                            TextAttribute attribute) {
                            lastPageInput = SystemClock.elapsedRealtime();
                            return super.commitText(text, newCursorPosition, attribute);
                        }

                        @Override public boolean setComposingText(CharSequence text, int newCursorPosition) {
                            lastPageInput = SystemClock.elapsedRealtime();
                            return super.setComposingText(text, newCursorPosition);
                        }

                        @android.annotation.TargetApi(33)
                        @Override public boolean setComposingText(CharSequence text, int newCursorPosition,
                                                                  TextAttribute attribute) {
                            lastPageInput = SystemClock.elapsedRealtime();
                            return super.setComposingText(text, newCursorPosition, attribute);
                        }

                        @Override public boolean deleteSurroundingText(int beforeLength, int afterLength) {
                            lastPageInput = SystemClock.elapsedRealtime();
                            return super.deleteSurroundingText(beforeLength, afterLength);
                        }

                        @Override public boolean deleteSurroundingTextInCodePoints(int beforeLength, int afterLength) {
                            lastPageInput = SystemClock.elapsedRealtime();
                            return super.deleteSurroundingTextInCodePoints(beforeLength, afterLength);
                        }
                    };
                }
            };
            web.setOnTouchListener((view, event) -> {
                lastPageInput = SystemClock.elapsedRealtime();
                if (PROVIDER_QWEN.equals(provider)) qwenInput();
                return false;
            });
            web.setOnKeyListener((view, key, event) -> {
                lastPageInput = SystemClock.elapsedRealtime();
                if (PROVIDER_QWEN.equals(provider)) qwenInput();
                return false;
            });
            if (PROVIDER_QWEN.equals(provider)) handler.postDelayed(qwenIdleTick, QWEN_IDLE_INTERVAL_MS);
            web.getSettings().setJavaScriptEnabled(true);
            web.getSettings().setDomStorageEnabled(true);
            CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);
            web.setWebChromeClient(new WebChromeClient());
            web.setWebViewClient(new WebViewClient() {
                @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                    String scheme = request.getUrl().getScheme();
                    return scheme == null || !scheme.equalsIgnoreCase("https");
                }
                @Override public void onPageFinished(WebView view, String url) {
                    if (view != web || destroyed) return;
                    pageReady = url.startsWith(providerUrl());
                    if (pageReady) { pageRetries = 0; pageNotReadySince = 0; lastPageError = ""; }
                    if (pendingFresh != null && pageReady) {
                        WatchService.Job fresh = pendingFresh;
                        pendingFresh = null;
                        handler.postDelayed(() -> startInFreshChat(fresh), FRESH_CHAT_SETTLE_MS);
                        return;
                    }
                    if (pageReady && PROVIDER_QWEN.equals(provider)) {
                        web.evaluateJavascript(QwenPin.guardScript(), null);
                        checkIdleQwen();
                    }
                    if (!busy) status(provider + " page loaded. Sign in here if needed.");
                    if (resumeAfterPageLoad) {
                        resumeAfterPageLoad = false;
                        if (!running) startWatching(true);
                    }
                }
                @Override public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
                    if (view == web) {
                        lastPageLoadAt = System.currentTimeMillis();
                        if (PROVIDER_QWEN.equals(provider)) {
                            pageReady = false;
                            qwenRestoring = false;
                            qwenPageGeneration++;
                        }
                    }
                }
                @Override public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                    if (view != web || destroyed || request == null || !request.isForMainFrame()) return;
                    pageReady = false;
                    lastPageError = error == null || error.getDescription() == null ? "" : error.getDescription().toString();
                    status(provider + " page did not load (" + lastPageError + "). Reloading by itself.");
                }
                @Override public boolean onRenderProcessGone(WebView view, android.webkit.RenderProcessGoneDetail detail) {
                    if (view != web || destroyed) return true;
                    WatchService.recordStop(MainActivity.this, provider + ": " + (detail.didCrash()
                            ? "WebView renderer crashed" : "Android reclaimed WebView renderer"));
                    holdActive();
                    handler.removeCallbacksAndMessages(null);
                    int position = webArea.indexOfChild(view);
                    webArea.removeView(view);
                    view.destroy();
                    web = null;
                    qwenRestoring = false;
                    pageReady = false;
                    handler.postDelayed(() -> {
                        if (destroyed || !slots.contains(ChatSlot.this)) return;
                        install(position);
                        applyViewMode();
                        load();
                    }, 1000);
                    status("Reopening " + provider + ". Requests interrupted before sending will resume.");
                    return true;
                }
            });
            LinearLayout.LayoutParams size = new LinearLayout.LayoutParams(-1, 0, 1);
            if (index >= 0 && index <= webArea.getChildCount()) webArea.addView(web, index, size);
            else webArea.addView(web, size);
        }

        void destroy() {
            holdActive();
            handler.removeCallbacksAndMessages(null);
            if (web != null) {
                webArea.removeView(web);
                web.stopLoading();
                web.destroy();
                web = null;
            }
            pageReady = false;
        }

        void beginJob(WatchService.Job job) {
            String currentUrl = web.getUrl();
            if (currentUrl == null || !currentUrl.startsWith(providerUrl())) {
                status("Open " + provider + " and sign in before starting a request."); return;
            }
            if (PROVIDER_QWEN.equals(provider)) {
                qwenPageGeneration++;
                qwenModelChecked = false;
            }
            busy = true; active = job; jobStartedAt = System.currentTimeMillis(); stableTicks = 0; responseTicks = 0; hiddenTicks = 0; lastCandidate = ""; userMessagesBeforeSend = 0; sendAttempted = false;
            modelTries = 0; modelReloaded = false; modelReport.setLength(0); surveyed = false;
            if (!getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                    .putString("state_" + job.hash, "processing").commit()) {
                busy = false;
                active = null;
                WatchService.recordStop(MainActivity.this, "Processing stopped: could not persist request state");
                status("Could not save request state. Nothing was sent.");
                return;
            }
            if (PROVIDER_QWEN.equals(provider)) {
                showQwenHandoff(job);
                return;
            }
            if (PROVIDER_DEEPSEEK.equals(provider)) {
                // The automatic legal check stays (AGENTS.md rule 1). The per-message review tap is gone
                // (17 Dec 2026, Micah: jobs from the server's triggers need no confirm, they are part of his
                // workflow), so a DeepSeek job goes straight on once it passes this check and the pacing.
                if (ChatPolicy.containsLegalTerms(job.name + "\n" + job.prompt)) {
                    stopJob(job, "DeepSeek cannot receive legal content, including fictional legal matters.");
                    return;
                }
            }
            openReviewedJob(job);
        }

        boolean waitingForPaste() {
            return PROVIDER_QWEN.equals(provider) && busy && active != null;
        }

        /**
         * Qwen paste mode (Micah, 17 Dec 2026): "When I copy-paste your response into Qwen, I am the one
         * interacting with Qwen." The app writes nothing into Qwen's page and reads no answer from it.
         * Copy puts the handoff on the clipboard, Open Qwen copies it too and shows Qwen in a new chat,
         * and Paste reply saves what Micah copied from Qwen as the reply.
         */
        void showQwenHandoff(WatchService.Job job) {
            if (job == null || active != job || !busy) return;
            if (job.prompt.length() > QWEN_PASTE_MAX_CHARS) {
                stopJob(job, "Too long for Qwen: " + job.prompt.length() + " characters, and the cap is "
                        + QWEN_PASTE_MAX_CHARS + ". Nothing was copied.");
                refreshPasteButton();
                return;
            }
            if (pasteDialog != null) pasteDialog.dismiss();
            String preview = job.prompt.length() > 1500 ? job.prompt.substring(0, 1500) + "\n…" : job.prompt;
            AlertDialog dialog = new AlertDialog.Builder(MainActivity.this)
                    .setTitle("Qwen handoff ready")
                    .setMessage("Open Qwen copies it and opens a new Qwen chat. Paste it there and send it. "
                            + "When Qwen answers, tap Copy under the answer, come back and tap Paste reply.\n\n"
                            + job.name + " · " + job.prompt.length() + " characters\n\n" + preview)
                    .setPositiveButton("Open Qwen", null)
                    .setNeutralButton("Copy", null)
                    .setNegativeButton("Paste reply", null)
                    .setOnCancelListener(d -> { if (pasteDialog == d) pasteDialog = null; })
                    .create();
            dialog.setOnShowListener(d -> {
                // Copy leaves the dialog open; the other two close it themselves.
                dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> openQwenForPaste(job));
                dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(v -> copyHandoff(job));
                dialog.getButton(AlertDialog.BUTTON_NEGATIVE).setOnClickListener(v -> pasteReply(job));
            });
            pasteDialog = dialog;
            dialog.show();
            WatchService.notifyHandoffReady(MainActivity.this, job.name);
            status("Qwen handoff ready for you to paste: " + job.name);
            refreshPasteButton();
        }

        boolean copyHandoff(WatchService.Job job) {
            ClipboardManager clipboard = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
            if (clipboard == null) {
                Toast.makeText(MainActivity.this, "This phone gave no clipboard. Try Copy again.", Toast.LENGTH_LONG).show();
                return false;
            }
            clipboard.setPrimaryClip(ClipData.newPlainText("Qwen handoff", job.prompt));
            Toast.makeText(MainActivity.this, "Copied " + job.prompt.length() + " characters.", Toast.LENGTH_SHORT).show();
            return true;
        }

        void openQwenForPaste(WatchService.Job job) {
            if (active != job || !busy) return;
            if (!copyHandoff(job)) return;
            if (pasteDialog != null) { pasteDialog.dismiss(); pasteDialog = null; }
            int index = slots.indexOf(this);
            if (slots.size() > 1 && index >= 0) {
                // Split view, not Qwen alone: a page shrunk to one pixel may stop working (17 Dec 2026).
                viewMode = 0;
                applyViewMode();
                updateButtons();
            }
            if (web == null) return;
            web.requestFocus();
            // The same as tapping Qwen's own New chat: a reload would put Qwen back on its default model.
            web.evaluateJavascript(EMPTY_CHAT_SCRIPT, before -> {
                if (active != job || web == null || "EMPTY".equals(parseString(before))) return;
                web.evaluateJavascript(QWEN_NEW_CHAT_SCRIPT, clicked -> {});
            });
            Toast.makeText(MainActivity.this, "Long-press Qwen's message box and tap Paste.", Toast.LENGTH_LONG).show();
            status("Qwen is open. Paste the handoff there; when Qwen answers, copy it and tap the Qwen handoff button.");
        }

        void pasteReply(WatchService.Job job) {
            if (active != job || !busy) return;
            ClipboardManager clipboard = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
            String text = "";
            ClipData clip = clipboard == null ? null : clipboard.getPrimaryClip();
            if (clip != null && clip.getItemCount() > 0) {
                CharSequence copied = clip.getItemAt(0).coerceToText(MainActivity.this);
                if (copied != null) text = copied.toString().trim();
            }
            if (text.isEmpty()) {
                Toast.makeText(MainActivity.this, "Nothing copied yet. In Qwen, tap Copy under its answer, then Paste reply.",
                        Toast.LENGTH_LONG).show();
                return;
            }
            if (text.equals(job.prompt.trim())) {
                Toast.makeText(MainActivity.this, "That is still the handoff. In Qwen, tap Copy under its answer first.",
                        Toast.LENGTH_LONG).show();
                return;
            }
            if (asksForCode(job) && !looksLikeCodeAnswer(text)) {
                // 18 Dec 2026: jobs 538-540 got "UCLRCDE tests" and a chat message as their replies because
                // the clipboard held something else. A code job keeps waiting until Qwen's code answer is pasted.
                showWrongPaste(text);
                return;
            }
            if (pasteDialog != null) { pasteDialog.dismiss(); pasteDialog = null; }
            finishJob(text);
            refreshPasteButton();
        }

        void showWrongPaste(String text) {
            String start = text.length() > 160 ? text.substring(0, 160) + "..." : text;
            new AlertDialog.Builder(MainActivity.this)
                    .setTitle("That copied text is not Qwen's code answer")
                    .setMessage("You copied " + text.length() + " characters that start:\n\n" + start
                            + "\n\nThis job needs Qwen's whole answer with its FILE: lines and code blocks. "
                            + "In Qwen, tap Copy under the answer itself, then tap Paste reply again. The job is still waiting.")
                    .setPositiveButton("OK", null)
                    .show();
            status("Paste refused: the copied text is not a code answer. Copy Qwen's whole answer and tap Paste reply again.");
        }

        void openReviewedJob(WatchService.Job job) {
            if (active != job || !busy || web == null) return;
            web.evaluateJavascript("(() => {" + ChatPolicy.WARNING_CHECK + "return 'CLEAR';})()", value -> {
                if (active != job || !busy || siteWarning(job, parseString(value))) return;
                if ("CLEAR".equals(parseString(value))) openJobChat(job);
                else holdForRetry(job, "Could not check the chat page for site warnings.");
            });
        }

        void openJobChat(WatchService.Job job) {
            handler.removeCallbacks(replyTick);
            if (PROVIDER_QWEN.equals(provider)) {
                SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
                String reason = prefs.getString("qwen_unavailable_reason", "");
                String pick = qwenModelPick(prefs);
                if (!reason.isEmpty() && (pick.isEmpty()
                        || qwenKey(pick).equals(prefs.getString("qwen_unavailable_pick", "")))
                        && System.currentTimeMillis() < prefs.getLong("qwen_limit_until", 0)) {
                    pauseForSiteWarning(job, reason);
                    return;
                }
            }
            status("Opening a new " + provider + " chat for " + job.name + "…");
            if (PROVIDER_QWEN.equals(provider) && pageReady) {
                // Keep the page, and with it the model picked in it: a page load puts Qwen back on its
                // default model (Micah, 9 Dec 15:31: "ensure that it stays on there and doesn't switch").
                readHandPick(job, () -> openQwenChatInPage(job));
                return;
            }
            reloadForFreshChat(job);
        }

        void reloadForFreshChat(WatchService.Job job) {
            pendingFresh = job;
            pageReady = false;
            web.loadUrl(newChatUrl());
            handler.postDelayed(() -> {
                if (pendingFresh == job && active == job && busy) {
                    pendingFresh = null;
                    holdForRetry(job, "The new " + provider + " chat didn't open.");
                }
            }, FRESH_CHAT_TIMEOUT_MS);
        }

        /**
         * Qwen only: start the new chat inside the page (Qwen's own new-chat button), so the model stays
         * as picked. If the page is already an empty chat, use it. If the button is missing or the chat
         * isn't empty afterwards, fall back to loading a new page; the model check then switches back.
         */
        void openQwenChatInPage(WatchService.Job job) {
            web.evaluateJavascript(EMPTY_CHAT_SCRIPT, before -> {
                if (active != job || !busy || web == null) return;
                if ("EMPTY".equals(parseString(before))) {
                    startInFreshChat(job);
                    return;
                }
                web.evaluateJavascript(QWEN_NEW_CHAT_SCRIPT, clicked -> {
                    if (active != job || !busy || web == null) return;
                    if (!parseString(clicked).startsWith("CLICKED")) {
                        reloadForFreshChat(job);
                        return;
                    }
                    handler.postDelayed(() -> {
                        if (active != job || !busy || web == null) return;
                        web.evaluateJavascript(EMPTY_CHAT_SCRIPT, after -> {
                            if (active != job || !busy || web == null) return;
                            if ("EMPTY".equals(parseString(after))) startInFreshChat(job);
                            else reloadForFreshChat(job);
                        });
                    }, FRESH_CHAT_SETTLE_MS);
                });
            });
        }

        void startInFreshChat(WatchService.Job job) {
            if (active != job || !busy || web == null) return;
            status("Sending: " + job.name);
            web.evaluateJavascript(readAssistantScript(), value -> {
                if (active != job || !busy) return;
                baseline = parseString(value);
                if (PROVIDER_QWEN.equals(provider)) {
                    ensureQwenModel(job, System.currentTimeMillis() + QWEN_MODEL_LIST_TIMEOUT_MS);
                } else {
                    submitJob(job);
                }
            });
        }

        void submitJob(WatchService.Job job) {
            if (active != job || !busy || web == null) return;
            if (sitePaused() || pacingWait() > 0) {
                requeueForPacing();
                return;
            }
            String script = "(() => {" + ChatPolicy.WARNING_CHECK +
                COMPOSER_JS +
                "const p=" + JSONObject.quote(job.prompt) + ";" +
                "if(e.isContentEditable){e.focus();document.execCommand('selectAll',false,null);if(!document.execCommand('insertText',false,p))e.textContent=p;}else{const s=Object.getOwnPropertyDescriptor(Object.getPrototypeOf(e),'value')?.set;s?s.call(e,p):e.value=p;}" +
                "e.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertFromPaste',data:p}));e.dispatchEvent(new Event('change',{bubbles:true}));" +
                "const userSel='[data-message-role=user],[data-message-author-role=user],[data-role=user],[data-testid=user-message],[class*=user-message],.chat-user';" +
                "const count=[...document.querySelectorAll(userSel)].filter(visible).length;" +
                "return 'FILLED:'+count;})()";
            web.evaluateJavascript(script, value -> {
                if (active != job || !busy) return;
                String result = parseString(value);
                if (siteWarning(job, result)) return;
                if (!result.startsWith("FILLED:")) {
                    holdForRetry(job, "Couldn't identify " + provider + "'s prompt box.");
                } else {
                    userMessagesBeforeSend = parseUserCount(result);
                    waitForSendButton(job, System.currentTimeMillis() + SEND_BUTTON_TIMEOUT_MS);
                }
            });
        }

        void waitForSendButton(WatchService.Job job, long deadline) {
            if (active != job || !busy) return;
            if (sitePaused() || pacingWait() > 0) {
                requeueForPacing();
                return;
            }
            String script = "(() => {" + ChatPolicy.WARNING_CHECK +
                COMPOSER_JS +
                (PROVIDER_DEEPSEEK.equals(provider)
                    ? "const draft=e.isContentEditable?e.innerText:e.value;" +
                      "if(draft.trim()!==" + JSONObject.quote(job.prompt.trim().replace("\r\n", "\n").replace('\r', '\n')) +
                      ".trim())return 'DRAFT_CHANGED';"
                    : "") +
                (PROVIDER_QWEN.equals(provider) ? SEND_NEAR_JS : "const nearSend=null;") +
                "const known=nearSend?[nearSend]:[...document.querySelectorAll('" + KNOWN_SEND_SELECTOR + "')].filter(visible);" +
                "if(known.length){const k=known[known.length-1];const b=k.matches('button')?k:(k.querySelector('button')||k);" +
                "if(b.disabled||b.getAttribute('aria-disabled')==='true'||/disabled/i.test(String(k.getAttribute('class')||'')+' '+String(b.getAttribute('class')||''))) return 'SEND_DISABLED';" +
                "if(b.focus)b.focus();b.click();return 'CLICKED_SEND:'+(nearSend?'the send button by the prompt box':'known send button');}" +
                (PROVIDER_QWEN.equals(provider) ? "return 'NO_KNOWN_SEND';" : "") +
                "const composer=e.getBoundingClientRect();" +
                "const skip=x=>{const t=((x.getAttribute('aria-label')||'')+' '+(x.title||'')+' '+(x.innerText||'')+' '+(x.getAttribute('data-testid')||'')).toLowerCase();return /attach|upload|file|paperclip|mic|voice|audio|record|deepthink|deep think|search|think|plus/.test(t)||!!x.querySelector('input[type=file]');};" +
                "const all=[...document.querySelectorAll('button,[role=button],[tabindex=\"0\"]')].filter(x=>visible(x)&&!skip(x));" +
                "const pool=all.filter(x=>x.getBoundingClientRect().top>=composer.top-4); if(!pool.length) return 'NO_SEND_BUTTON';" +
                "pool.sort((a,b)=>{const ra=a.getBoundingClientRect(),rb=b.getBoundingClientRect();return (rb.right-ra.right)||(rb.bottom-ra.bottom);});" +
                "const send=pool[0];" +
                "if(send.disabled||send.getAttribute('aria-disabled')==='true') return 'SEND_DISABLED';" +
                "const desc=(send.getAttribute('aria-label')||send.title||send.innerText||send.getAttribute('data-testid')||'button').replace(/\\s+/g,' ').trim().slice(0,40);" +
                "send.focus();send.click();return 'CLICKED_SEND:'+desc;})()";
            long attemptedAt = System.currentTimeMillis();
            JSONObject pacing = pacingState(provider);
            org.json.JSONArray history = pacing.optJSONArray("sends");
            while (history.length() > 0 && history.optDouble(0) <= attemptedAt / 1000.0 - 172800)
                history.remove(0);
            try {
                history.put(attemptedAt / 1000.0);
            } catch (org.json.JSONException e) {
                throw new IllegalStateException(e);
            }
            if (!storePacing(provider, pacing).putString("state_" + job.hash, "send_attempted").commit()) {
                stopJob(job, "Could not save handoff state.");
                return;
            }
            sendAttempted = true;
            web.evaluateJavascript(script, value -> {
                if (active != job || !busy) {
                    publishPacing(provider);
                    return;
                }
                String result = parseString(value);
                boolean noClick = "SEND_DISABLED".equals(result) || "NO_KNOWN_SEND".equals(result)
                        || "NO_SEND_BUTTON".equals(result) || "NO_COMPOSER".equals(result);
                if (noClick || result.startsWith("SITE_WARNING:") || "DRAFT_CHANGED".equals(result)) {
                    // Read current state so a settings change during evaluation is preserved.
                    JSONObject current = pacingState(provider);
                    org.json.JSONArray sends = current.optJSONArray("sends");
                    sends.remove(sends.length() - 1);
                    if (!storePacing(provider, current).commit()) {
                        if (!siteWarning(job, result)) stopJob(job, "Could not save handoff state.");
                        return;
                    }
                    if (siteWarning(job, result)) return;
                }
                publishPacing(provider);
                if (result.startsWith("CLICKED_SEND:")) {
                    status("Checking that " + provider + " accepted the request…");
                    verifySubmission(job, System.currentTimeMillis() + SUBMIT_VERIFY_TIMEOUT_MS);
                } else if (noClick) {
                    sendAttempted = false;
                    mark(job.hash, "processing");
                    if (System.currentTimeMillis() >= deadline) {
                        holdWithDiagnostics(job, "The " + provider + " send control did not become available.");
                    } else {
                        handler.postDelayed(() -> waitForSendButton(job, deadline), SEND_BUTTON_POLL_MS);
                    }
                } else {
                    stopJob(job, "DRAFT_CHANGED".equals(result) ? "The reviewed DeepSeek draft changed."
                            : "Submission could not be verified.");
                }
            });
        }

        void verifySubmission(WatchService.Job job, long deadline) {
            if (active != job || !busy) return;
            if (!PROVIDER_QWEN.equals(provider) || web == null) {
                checkSubmission(job, deadline, true);
                return;
            }
            web.evaluateJavascript(QwenPin.STATE_SCRIPT, value -> {
                if (active != job || !busy) return;
                JSONObject guard = qwenState(value);
                qwenGuardState = guard;
                SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
                JSONObject limited = guard.optJSONObject("limited");
                JSONObject blocked = guard.optJSONObject("blocked");
                JSONObject last = guard.optJSONObject("lastSent");
                if (limited != null) {
                    qwenPinStatus = "stopped: Qwen reported " + limited.optString("reason");
                    writeQwenDiagnostics(prefs);
                    pauseForSiteWarning(job, "Qwen: " + limited.optString("reason"));
                    return;
                }
                if (blocked != null) {
                    // The guard stopped the request before it left the phone, so it can be retried.
                    sendAttempted = false;
                    qwenPinStatus = "held: " + blocked.optString("reason");
                    qwenEvent(prefs, "Held a Qwen request: " + blocked.optString("reason"));
                    writeQwenDiagnostics(prefs);
                    holdWithDiagnostics(job, "Held before it left the phone: " + blocked.optString("reason")
                            + ". Only " + QwenPin.REQUIRED + " answers Qwen jobs.");
                    return;
                }
                String action = last == null ? "" : last.optString("action");
                boolean confirmed = "ok".equals(action) || "set".equals(action);
                if (confirmed) {
                    qwenPinStatus = QwenPin.REQUIRED + " confirmed on the last request at " + last.optString("t")
                            + ("set".equals(action) ? " (Qwen had " + String.join(",", jsonStrings(last.optJSONArray("sent")))
                            + "; the app set it)" : "");
                    if ("set".equals(action)) qwenEvent(prefs, "Request set from "
                            + String.join(",", jsonStrings(last.optJSONArray("sent"))) + " to " + QwenPin.REQUIRED);
                    writeQwenDiagnostics(prefs);
                }
                checkSubmission(job, deadline, confirmed);
            });
        }

        java.util.List<String> jsonStrings(JSONArray array) {
            java.util.List<String> out = new java.util.ArrayList<>();
            if (array != null) for (int i = 0; i < array.length() && i < 4; i++) out.add(array.optString(i));
            return out;
        }

        void checkSubmission(WatchService.Job job, long deadline, boolean pinConfirmed) {
            if (active != job || !busy) return;
            String script = "(() => {" + ChatPolicy.WARNING_CHECK + "const v=e=>!!(e&&e.getClientRects().length);" +
                "const pe=[...document.querySelectorAll('textarea.message-input-textarea')].filter(v);" +
                "const e=(pe.length?pe:[...document.querySelectorAll('textarea,[contenteditable=true]')].filter(v)).slice(-1)[0];" +
                "const t=e?(e.isContentEditable?(e.innerText||e.textContent||''):(e.value||'')):'';" +
                "const userSel='[data-message-role=user],[data-message-author-role=user],[data-role=user],[data-testid=user-message],[class*=user-message],.chat-user';" +
                "const count=[...document.querySelectorAll(userSel)].filter(v).length;" +
                "return JSON.stringify({cleared:!!e&&!t.trim(),count});})()";
            web.evaluateJavascript(script, value -> {
                if (active != job || !busy) return;
                if (siteWarning(job, parseString(value))) return;
                boolean cleared = false;
                int count = userMessagesBeforeSend;
                try {
                    JSONObject state = new JSONObject(parseString(value));
                    cleared = state.optBoolean("cleared", false);
                    count = state.optInt("count", userMessagesBeforeSend);
                } catch (Exception ignored) {}
                if ((cleared || count > userMessagesBeforeSend) && !pinConfirmed) {
                    if (System.currentTimeMillis() < deadline) {
                        handler.postDelayed(() -> verifySubmission(job, deadline), SUBMIT_VERIFY_POLL_MS);
                        return;
                    }
                    SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
                    qwenPinStatus = "unconfirmed: Qwen sent a request the guard didn't see";
                    qwenEvent(prefs, "Qwen sent a request the " + QwenPin.REQUIRED + " guard didn't see; reply not used");
                    writeQwenDiagnostics(prefs);
                    stopJob(job, "Qwen sent this request without the " + QwenPin.REQUIRED
                            + " guard seeing which model it used, so the reply isn't used.");
                    return;
                }
                if (cleared || count > userMessagesBeforeSend) {
                    try {
                        String base = job.name.replaceFirst("(?i)\\.txt$", "");
                        writeAtomically(outputTree, base + "_" + job.hash.substring(0, 8) + ".sent", "sent\n");
                    } catch (Exception ignored) {
                        // The poller can also confirm submission when it receives a reply.
                    }
                    status("Request submitted. Waiting for " + provider + " to finish…");
                    handler.postDelayed(replyTick, 1200);
                } else if (System.currentTimeMillis() >= deadline) {
                    stopJob(job, "Submission could not be verified.");
                } else {
                    handler.postDelayed(() -> verifySubmission(job, deadline), SUBMIT_VERIFY_POLL_MS);
                }
            });
        }

        /** The page can only show a reply while the app is open and the page is not shrunk to one pixel. */
        boolean pageCanUpdate() {
            return inForeground && web != null && web.getHeight() > 1;
        }

        void checkReply() {
            WatchService.Job job = active;
            if (job == null || web == null) return;
            if (pageCanUpdate()) {
                responseTicks++;
            } else {
                // #151 (17 Dec 2026) timed out twice while its page was off screen. The reply clock and the
                // stall clock wait until the page can update again; the page is still read in case it did.
                jobStartedAt += 1200;
                if (hiddenTicks++ % 50 == 0) {
                    status("Waiting for " + provider + "'s reply. Its page is off screen, so the wait clock is paused until the Folder Agent is open.");
                }
                if (hiddenTicks == HIDDEN_NOTICE_TICKS) {
                    // #159 (17 Dec 2026) waited hours with its page off screen and no one was told.
                    WatchService.notifyReplyWaiting(MainActivity.this, provider, job.name);
                    WatchService.recordStop(MainActivity.this, provider + " job " + job.name
                            + " waiting with its page off screen for 10 min; asked to open the Folder Agent");
                }
            }
            boolean code = isCodeJob(job);
            if (responseTicks > 600) {
                resendOnce(job, code ? "Incomplete reply: timed out waiting for a complete diff."
                                     : "Timed out waiting for a finished reply.");
                return;
            }
            boolean observeQwen = PROVIDER_QWEN.equals(provider) && qwenModelChecked;
            web.evaluateJavascript(readStateScript(code, observeQwen), value -> {
                if (active != job || !busy) return;
                try {
                    String json = parseString(value);
                    if (siteWarning(job, json)) return;
                    JSONObject state = new JSONObject(json);
                    if (observeQwen && state.optBoolean("limited")) {
                        pauseForSiteWarning(job, state.optString("notice"));
                        return;
                    }
                    if (observeQwen) {
                        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
                        observeQwenModel(prefs, state.optString("current"), state);
                        observeQwenMode(prefs, state);
                    }
                    String answer = state.optString("answer", "").trim();
                    boolean generating = state.optBoolean("generating", true);
                    boolean fresh = answer.length() > 0 && !state.optString("rendered", "").trim().equals(baseline.trim());
                    if (fresh) {
                        if (answer.equals(lastCandidate)) stableTicks++; else { lastCandidate = answer; stableTicks = 0; }
                        boolean settled = !generating && stableTicks >= 5;
                        boolean steady = stableTicks >= STEADY_ANSWER_TICKS;
                        if ((settled || steady) && (!code || state.optBoolean("completePatch", false))) {
                            finishJob(answer);
                            return;
                        }
                    }
                    if (responseTicks % 25 == 0) {
                        status("Waiting for " + provider + "'s reply: "
                                + (fresh ? answer.length() + " characters, unchanged for " + stableTicks + " checks" : "no new answer on the page yet")
                                + (generating ? ", a stop control is showing." : "."));
                    }
                } catch (Exception ignored) {}
            });
        }

        void finishJob(String answer) {
            WatchService.Job done = active;
            if (done == null) return;
            try {
                String base = done.name.replaceFirst("(?i)\\.txt$", "");
                String outputName = base + "_" + done.hash.substring(0, 8) + ".response.txt";
                writeAtomically(outputTree, outputName, answer);
                completed.add(done.hash);
                getSharedPreferences(PREFS, MODE_PRIVATE).edit().putStringSet("completed", new HashSet<>(completed)).putString("state_" + done.hash, "done").apply();
                busy = false; active = null; baseline = "";
                handler.removeCallbacks(replyTick);
                status("Saved reply for " + done.name + " as " + outputName);
            } catch (Exception e) { holdUncertain("Reply was read, but output write failed: " + e.getMessage()); }
        }

        final Runnable qwenIdleTick = new Runnable() {
            @Override public void run() {
                if (destroyed || web == null || sitePaused() || !PROVIDER_QWEN.equals(provider)) return;
                handler.postDelayed(this, QWEN_IDLE_INTERVAL_MS);
                refreshStatus();
                checkIdleQwen();
            }
        };

        boolean qwenInputQuiet() {
            if (sitePaused()) return false;
            return SystemClock.elapsedRealtime() - lastQwenInput >= QWEN_INPUT_GRACE_MS;
        }

        JSONObject qwenState(String value) {
            try { return new JSONObject(parseString(value)); }
            catch (Exception e) { return new JSONObject(); }
        }

        String qwenIdleStatus() {
            if (busy || !PROVIDER_QWEN.equals(provider)) return "";
            SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
            if (System.currentTimeMillis() < prefs.getLong("qwen_limit_until", 0)) {
                return qwenLimitStatus(prefs);
            }
            String pick = qwenModelPick(prefs);
            return pick.isEmpty() ? "" : "Qwen: " + pick + " (your pick)";
        }

        String qwenLimitStatus(SharedPreferences prefs) {
            String reason = prefs.getString("qwen_unavailable_reason", "");
            if (!reason.isEmpty() && qwenKey(qwenModelPick(prefs)).equals(prefs.getString("qwen_unavailable_pick", ""))) {
                return reason + "; trying again at " + qwenTime(prefs.getLong("qwen_limit_until", 0));
            }
            return "Qwen moved to " + prefs.getString("qwen_limit_to", "") +
                    " (Qwen says its limit for " + prefs.getString("qwen_limit_from", "") +
                    " is reached); trying " + prefs.getString("qwen_limit_from", "") +
                    " again at " + qwenTime(prefs.getLong("qwen_limit_until", 0));
        }

        void qwenInput() {
            lastQwenInput = SystemClock.elapsedRealtime();
            handler.removeCallbacks(qwenInputTick);
            handler.postDelayed(qwenInputTick, 350);
        }

        final Runnable qwenInputTick = new Runnable() {
            @Override public void run() {
                if (destroyed || !PROVIDER_QWEN.equals(provider) || qwenInputQuiet()) return;
                checkIdleQwen();
                handler.postDelayed(this, 750);
            }
        };

        void qwenEvent(SharedPreferences prefs, String event) {
            recordEvent(prefs, event);
            writeQwenDiagnostics(prefs);
        }

        void writeQwenDiagnostics(SharedPreferences prefs) {
            Uri tree = inputTree;
            if (tree == null) return;
            try {
                JSONObject data = new JSONObject();
                data.put("app_version", getPackageManager().getPackageInfo(getPackageName(), 0).versionName);
                data.put("provider", PROVIDER_QWEN);
                data.put("model_pick", qwenModelPick(prefs));
                data.put("pin", QwenPin.REQUIRED);
                data.put("pin_status", qwenPinStatus);
                data.put("guard", qwenGuardState);
                data.put("mode_pick", qwenModePick(prefs));
                data.put("model_label", qwenPageState.optString("current"));
                data.put("mode_label", qwenPageState.optString("mode"));
                data.put("mode_key", qwenPageState.optString("mode_key"));
                data.put("mode_options", qwenModeOptions);
                data.put("model_menu", qwenModelMenu);
                data.put("model_readable", !qwenPageState.optString("current").isEmpty());
                data.put("mode_readable", !qwenPageState.optString("mode_key").isEmpty());
                data.put("last_idle_skip", qwenSkip);
                String attempt = prefs.getString("qwen_last_restore", "");
                data.put("last_restore", attempt.isEmpty() ? JSONObject.NULL : new JSONObject(attempt));
                JSONArray events = new JSONArray();
                for (String event : prefs.getString("qwen_events", "").split("\n")) {
                    if (!event.isEmpty()) events.put(event);
                }
                data.put("events", events);
                JSONArray header = qwenPageState.optJSONArray("header");
                data.put("header", header == null ? new JSONArray() : header);
                String content = data.toString();
                if (tree.equals(qwenDiagnosticsTree) && content.equals(qwenDiagnosticsContent)) return;
                data.put("time", java.time.Instant.now().toString());
                overwriteFile(tree, "qwen-diagnostics.json", data.toString(2) + "\n");
                qwenDiagnosticsTree = tree;
                qwenDiagnosticsContent = content;
            } catch (Exception e) {
                android.util.Log.w("FolderAgent", "Could not write Qwen diagnostics");
            }
        }

        String qwenModelPick(SharedPreferences prefs) {
            // Owner, 11 Dec 2026: Qwen stays on Qwen4. A saved or observed pick can't replace the pin.
            return QwenPin.effectivePick(prefs.getString("qwen_pinned", ""));
        }

        void observeQwenModel(SharedPreferences prefs, String current, JSONObject state) {
            try { qwenPageState.put("current", current); }
            catch (org.json.JSONException e) { throw new IllegalStateException(e); }
            observeQwenChoice(prefs, true, qwenModelPick(prefs), current, state);
        }

        String qwenModePick(SharedPreferences prefs) {
            String pick = prefs.getString("qwen_mode_pick", "");
            if (pick.isEmpty() || pick.contains(":")) return pick;
            // Older versions saved the visible label.
            return "icon:" + pick.toLowerCase(Locale.ROOT).replaceFirst(" mode$", "")
                    .replaceAll("[^a-z0-9]+", "-");
        }

        void observeQwenMode(SharedPreferences prefs, JSONObject state) {
            String key = state.optString("mode_key");
            try {
                qwenPageState.put("mode_key", key);
                qwenPageState.put("mode", state.optString("mode"));
            } catch (org.json.JSONException e) { throw new IllegalStateException(e); }
            String pick = qwenModePick(prefs);
            if (pick.isEmpty() && !key.isEmpty()) {
                prefs.edit().putString("qwen_mode_pick", key).apply();
                pick = key;
            }
            observeQwenChoice(prefs, false, pick, key, state);
        }

        void observeQwenChoice(SharedPreferences prefs, boolean model, String pick, String current, JSONObject state) {
            String kind = model ? "model" : "mode";
            long now = System.currentTimeMillis();
            if (current.isEmpty()) {
                String key = "qwen_unreadable_" + kind;
                if (now - prefs.getLong(key, 0) >= QWEN_RESTORE_WINDOW_MS) {
                    prefs.edit().putLong(key, now).apply();
                    qwenEvent(prefs, "couldn't read the " + kind + (model ? " label" : " key"));
                }
                return;
            }
            String previous = model ? qwenObserved : qwenModeObserved;
            if (model) qwenObserved = current;
            else qwenModeObserved = current;
            if (previous.isEmpty()) previous = pick;
            if (qwenRestoring) return;
            if (model && !qwenReopenTarget.isEmpty()) {
                String target = qwenReopenTarget;
                qwenReopenTarget = "";
                qwenRestoreResult(prefs, "model", target, sameQwenChoice("model", current, target)
                        ? "restored after reopening" : "still different after reopening");
                return;
            }
            if (previous.isEmpty() || sameQwenChoice(kind, previous, current)) return;
            if (!qwenInputQuiet()) {
                prefs.edit().putString(model ? "qwen_pinned" : "qwen_mode_pick", current).apply();
                qwenEvent(prefs, "Owner picked " + kind + " " + (model ? current : state.optString("mode").isEmpty()
                        ? current : state.optString("mode")));
            } else {
                if (state.optBoolean("limited") && now >= prefs.getLong("qwen_limit_until", 0)) {
                    prefs.edit().putLong("qwen_limit_until", now + QWEN_LIMIT_COOLDOWN_MS)
                            .remove("qwen_unavailable_reason").putString("qwen_limit_from", previous).putString("qwen_limit_to", current).apply();
                }
                qwenEvent(prefs, "Qwen changed " + kind + " from " + previous + " to " + current
                        + " (notice: " + state.optString("notice", "none") + ")");
            }
        }

        void checkIdleQwen() {
            SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
            if (!pageReady || busy || qwenRestoring) {
                if (!pageReady) qwenPageState = new JSONObject();
                qwenSkip = !pageReady ? "page not ready" : "busy";
                writeQwenDiagnostics(prefs);
                return;
            }
            WebView page = web;
            int generation = qwenPageGeneration;
            BooleanSupplier samePage = () -> !destroyed && web == page && pageReady && !busy
                    && PROVIDER_QWEN.equals(provider) && qwenPageGeneration == generation;
            page.evaluateJavascript(qwenObservationScript(), value -> {
                if (!samePage.getAsBoolean() || qwenRestoring) return;
                JSONObject state = qwenState(value);
                qwenPageState = state;
                if (state.optBoolean("limited")) {
                    pauseForSiteWarning(null, state.optString("notice"));
                    return;
                }
                String seen = state.optString("current"), mode = state.optString("mode_key");
                String skip = state.optString("skip");
                qwenSkip = !qwenInputQuiet() ? "touched" : skip;
                if (!"menu open".equals(skip)) {
                    observeQwenModel(prefs, seen, state);
                    observeQwenMode(prefs, state);
                }
                String pick = qwenModelPick(prefs), modePick = qwenModePick(prefs);
                if (qwenSkip.isEmpty()) {
                    if (seen.isEmpty() || mode.isEmpty()) qwenSkip = "unreadable";
                    else if (pick.isEmpty() || modePick.isEmpty()) qwenSkip = "no pick";
                }
                writeQwenDiagnostics(prefs);
                if (!qwenInputQuiet() || !skip.isEmpty()
                        || System.currentTimeMillis() < prefs.getLong("qwen_limit_until", 0)) return;
                BooleanSupplier allowed = () -> {
                    if (samePage.getAsBoolean() && qwenInputQuiet()) return true;
                    if (samePage.getAsBoolean()) {
                        qwenRestoring = false;
                        qwenRestoreResult(prefs, qwenRestoreKind, qwenRestorePick, "interrupted by touch");
                    }
                    return false;
                };
                startIdleQwenModelRestore(prefs, seen, pick, allowed);
            });
        }

        boolean sameQwenChoice(String kind, String first, String second) {
            return kind.equals("model") ? qwenKey(first).equals(qwenKey(second)) : first.equalsIgnoreCase(second);
        }

        int reserveQwenRestore(SharedPreferences prefs, String kind) {
            long now = System.currentTimeMillis();
            String key = kind.equals("model") ? "qwen_idle_attempts" : "qwen_mode_attempts";
            JSONArray attempts;
            try { attempts = new JSONArray(prefs.getString(key, "[]")); }
            catch (Exception e) { attempts = new JSONArray(); }
            JSONArray recent = new JSONArray();
            for (int i = 0; i < attempts.length(); i++) {
                long at = attempts.optLong(i);
                if (at > now - QWEN_RESTORE_WINDOW_MS && at <= now) recent.put(at);
            }
            int style = recent.length();
            if (style >= 3) return -1;
            recent.put(now);
            prefs.edit().putString(key, recent.toString()).apply();
            return style;
        }

        void startIdleQwenModelRestore(SharedPreferences prefs, String seen, String pick, BooleanSupplier allowed) {
            int style = beginQwenRestore(prefs, "model", seen, pick);
            if (style < 0) return;
            switchModelOnce(null, seen, pick, style, allowed, () ->
                finishIdleQwenRestore(prefs, pick, style, allowed, System.currentTimeMillis() + QWEN_MODEL_LIST_TIMEOUT_MS));
        }

        int beginQwenRestore(SharedPreferences prefs, String kind, String seen, String pick) {
            if (seen.isEmpty() || pick.isEmpty() || sameQwenChoice(kind, seen, pick)) return -1;
            int style = reserveQwenRestore(prefs, kind);
            if (style < 0) return -1;
            qwenRestoring = true;
            qwenRestoreKind = kind;
            qwenRestorePick = pick;
            qwenRestoreResult(prefs, kind, pick, "attempt " + (style + 1) + " started");
            return style;
        }

        void qwenRestoreResult(SharedPreferences prefs, String kind, String pick, String result) {
            JSONObject attempt = new JSONObject();
            try {
                attempt.put("time", java.time.Instant.now().toString());
                attempt.put("control", kind);
                attempt.put("pick", pick);
                attempt.put("result", result);
            } catch (org.json.JSONException e) { throw new IllegalStateException(e); }
            prefs.edit().putString("qwen_last_restore", attempt.toString()).apply();
            qwenEvent(prefs, "Restore " + kind + " " + pick + ": " + result);
        }

        void restoreQwenMode(SharedPreferences prefs, String pick, BooleanSupplier allowed, Runnable next) {
            web.evaluateJavascript(QWEN_MODE_OPEN_SCRIPT, opened -> {
                if (!allowed.getAsBoolean()) return;
                if (!"true".equals(opened)) {
                    qwenRestoring = false;
                    qwenRestoreResult(prefs, "mode", pick, "control unavailable");
                    next.run();
                    return;
                }
                handler.postDelayed(() -> {
                    if (!allowed.getAsBoolean()) return;
                    web.evaluateJavascript(qwenModePickScript(pick), clicked -> {
                        if (!allowed.getAsBoolean()) return;
                        handler.postDelayed(() -> {
                            if (!allowed.getAsBoolean()) return;
                            web.evaluateJavascript(qwenObservationScript(), value -> {
                                if (!allowed.getAsBoolean()) return;
                                qwenPageState = qwenState(value);
                                String current = qwenPageState.optString("mode_key");
                                qwenRestoring = false;
                                if (current.equalsIgnoreCase(pick)) qwenModeObserved = current;
                                qwenRestoreResult(prefs, "mode", pick, current.equalsIgnoreCase(pick)
                                        ? "restored" : "true".equals(clicked) ? "still different or unreadable" : "option unavailable");
                                next.run();
                            });
                        }, 600);
                    });
                }, 500);
            });
        }

        void finishIdleQwenRestore(SharedPreferences prefs, String pick, int style, BooleanSupplier allowed, long deadline) {
            if (!allowed.getAsBoolean()) return;
            web.evaluateJavascript(qwenModelScript(prefs, pick, true), value -> {
                if (!allowed.getAsBoolean()) return;
                JSONObject state = qwenState(value);
                if (state.optBoolean("wait") && System.currentTimeMillis() < deadline) {
                    handler.postDelayed(() -> finishIdleQwenRestore(prefs, pick, style, allowed, deadline), 500);
                    return;
                }
                String current = state.optString("current");
                if (qwenKey(current).equals(qwenKey(pick))) {
                    qwenObserved = current;
                    try { qwenPageState.put("current", state.optString("observed")); }
                    catch (org.json.JSONException e) { throw new IllegalStateException(e); }
                    qwenRestoreResult(prefs, "model", pick, "restored");
                } else {
                    String targetId = state.optString("targetId");
                    if (!current.isEmpty() && !targetId.isEmpty()
                            && System.currentTimeMillis() >= prefs.getLong("qwen_limit_until", 0)
                            && style == 2) {
                        qwenRestoreResult(prefs, "model", pick, "reopening with saved model");
                        reopenWithModel(null, state.optString("currentId"), targetId, pick, allowed);
                        return;
                    }
                    qwenRestoreResult(prefs, "model", pick, "still different or unreadable");
                }
                qwenRestoring = false;
            });
        }

        String qwenModelScript(SharedPreferences prefs, String pick, boolean idle) {
            String menuNames = prefs.getString("qwen_menu_names", "[]");
            if (!menuNames.trim().startsWith("[")) menuNames = "[]";
            return QWEN_MODEL_SCRIPT.replace("/* idle guard */", idle ? QWEN_IDLE_SKIP_JS + "if(menu||draft)return '';" : "")
                    .replace(MENU_NAMES_PLACEHOLDER, menuNames)
                    .replace(PINNED_PLACEHOLDER, JSONObject.quote(pick));
        }

        void readHandPick(WatchService.Job job, Runnable next) {
            web.evaluateJavascript(qwenObservationScript(), value -> {
                if (active != job || !busy || web == null) return;
                SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
                JSONObject state = qwenState(value);
                qwenPageState = state;
                if (!"menu open".equals(state.optString("skip"))) {
                    observeQwenModel(prefs, state.optString("current"), state);
                    observeQwenMode(prefs, state);
                }
                next.run();
            });
        }

        void surveyQwenMode(WatchService.Job job, Runnable next) {
            SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
            WebView page = web;
            int generation = qwenPageGeneration;
            BooleanSupplier sameJob = () -> !destroyed && web == page && pageReady && busy
                    && active == job && PROVIDER_QWEN.equals(provider) && qwenPageGeneration == generation;
            page.evaluateJavascript(qwenObservationScript(), value -> {
                if (!sameJob.getAsBoolean()) return;
                qwenPageState = qwenState(value);
                if ("menu open".equals(qwenPageState.optString("skip"))) {
                    next.run();
                    return;
                }
                qwenModeOptions = new JSONArray();
                page.evaluateJavascript(QWEN_MODE_OPEN_SCRIPT, opened -> {
                    if (!sameJob.getAsBoolean()) return;
                    if (!"true".equals(opened)) {
                        finishQwenModeSurvey(prefs, sameJob, next);
                        return;
                    }
                    handler.postDelayed(() -> {
                        if (!sameJob.getAsBoolean()) return;
                        page.evaluateJavascript(QWEN_MODE_SURVEY_SCRIPT, surveyedMode -> {
                            if (!sameJob.getAsBoolean()) return;
                            JSONArray options = qwenState(surveyedMode).optJSONArray("options");
                            if (options != null) {
                                qwenModeOptions = options;
                                String pick = qwenModePick(prefs);
                                for (int i = 0; i < options.length(); i++) {
                                    JSONObject option = options.optJSONObject(i);
                                    if (option == null) continue;
                                    String raw = option.optString("controlKey");
                                    if (raw.isEmpty()) continue;
                                    String key = option.optString("key");
                                    if (raw.equals(qwenModeObserved)) qwenModeObserved = key;
                                    if (raw.equals(pick)) prefs.edit().putString("qwen_mode_pick", key).apply();
                                }
                            }
                            finishQwenModeSurvey(prefs, sameJob, next);
                        });
                    }, 500);
                });
            });
        }

        void finishQwenModeSurvey(SharedPreferences prefs, BooleanSupplier sameJob, Runnable next) {
            web.evaluateJavascript(qwenObservationScript(), value -> {
                if (!sameJob.getAsBoolean()) return;
                qwenPageState = qwenState(value);
                observeQwenMode(prefs, qwenPageState);
                writeQwenDiagnostics(prefs);
                BooleanSupplier allowed = () -> {
                    if (sameJob.getAsBoolean()) return true;
                    qwenRestoring = false;
                    return false;
                };
                String pick = qwenModePick(prefs);
                if (qwenInputQuiet() && qwenPageState.optString("skip").isEmpty()
                        && System.currentTimeMillis() >= prefs.getLong("qwen_limit_until", 0)
                        && beginQwenRestore(prefs, "mode", qwenPageState.optString("mode_key"), pick) >= 0) {
                    restoreQwenMode(prefs, pick, allowed, next);
                } else {
                    next.run();
                }
            });
        }

        /**
         * Qwen only: make sure the new chat runs the best model the account lists (Qwen4 when offered)
         * before anything is sent. 0.5.9 could read the model but its one menu click didn't switch it
         * (Micah, 9 Dec 14:52: "Qwen is failing to change the model"; the chat showed Qwen3.7-Plus, the
         * best listed was Qwen3.8-Max). Now: three menu tries with different click styles, then one
         * reopen with the model preselected (Qwen's saved choice in local storage and ?models=), then
         * hold. Every try is noted, and the note goes to GitHub with the hold reason.
         */
        void ensureQwenModel(WatchService.Job job, long deadline) {
            if (active != job || !busy || web == null) return;
            SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
            String pinnedName = qwenModelPick(prefs);
            web.evaluateJavascript(qwenModelScript(prefs, pinnedName, false), value -> {
                if (active != job || !busy || web == null) return;
                JSONObject state = qwenState(value);
                if (state.optBoolean("wait", false) && System.currentTimeMillis() < deadline) {
                    handler.postDelayed(() -> ensureQwenModel(job, deadline), 500);
                    return;
                }
                if (state.optBoolean("limited")) {
                    pauseForSiteWarning(job, state.optString("notice"));
                    return;
                }
                String target = state.optString("target", "a Qwen4 model");
                String current = state.optString("current", "");
                String toast = state.optString("toast", "");
                if (state.optBoolean("ok") && (modelTries > 0 || modelReloaded)) {
                    qwenObserved = state.optString("observed");
                    if (!pinnedName.isEmpty()) qwenRestoreResult(prefs, "model", pinnedName, "restored before sending");
                } else {
                    observeQwenModel(prefs, state.optString("observed"), state);
                }
                if (!state.optBoolean("ok") && !pinnedName.isEmpty()
                        && System.currentTimeMillis() < prefs.getLong("qwen_limit_until", 0)) {
                    pauseForSiteWarning(job, state.optString("notice", prefs.getString("qwen_unavailable_reason", "")));
                    return;
                }
                long surveyedAt = prefs.getLong("qwen_menu_surveyed_at", 0);
                if (!surveyed && !current.isEmpty()
                        && System.currentTimeMillis() - surveyedAt > QWEN_SURVEY_EVERY_MS) {
                    // Look at what Qwen's own menu offers (every 6 hours), then check again.
                    surveyed = true;
                    surveyQwenMenu(job, current, 0);
                    return;
                }
                if (!state.optString("observed").isEmpty() && state.optBoolean("ok", false)) {
                    qwenObserved = state.optString("observed");
                }
                // Qwen opens chats on its own default model, and clicking its menu back (0.5.9 to 0.7.2)
                // kept failing. The page guard sets the chat request itself to the pinned model, holds the
                // job when it can't, and stops at a Qwen limit (QwenPin, AGENTS.md rules 3 and 6).
                String pinId = QwenPin.isPinned(target) ? state.optString("targetId", "") : "";
                if (!state.optBoolean("ok", false)) {
                    qwenRestoreResult(prefs, "model", QwenPin.REQUIRED, "Qwen shows "
                            + (current.isEmpty() ? "an unreadable model" : current)
                            + "; the request is set to " + QwenPin.REQUIRED + " before it leaves");
                }
                sendThroughPinGuard(job, pinId, current);
            });
        }

        /** Install the page guard, hand it the pinned model's id, then send. */
        void sendThroughPinGuard(WatchService.Job job, String pinId, String shown) {
            web.evaluateJavascript(QwenPin.guardScript(), installed -> {
                if (active != job || !busy || web == null) return;
                web.evaluateJavascript(QwenPin.pinScript(pinId), set -> {
                    if (active != job || !busy || web == null) return;
                    if (!"set".equals(parseString(set))) {
                        holdWithDiagnostics(job, "The " + QwenPin.REQUIRED + " guard didn't start on Qwen's page; "
                                + "not sent, so no other model answers.");
                        return;
                    }
                    status("Sending " + job.name + " on " + QwenPin.REQUIRED
                            + (shown.isEmpty() || QwenPin.isPinned(shown) ? "" : " (Qwen showed " + shown + "; the app sets the request)")
                            + "…");
                    surveyQwenMode(job, () -> {
                        qwenModelChecked = true;
                        submitJob(job);
                    });
                });
            });
        }

        void noteModel(String note) {
            if (modelReport.length() > 0) modelReport.append("; ");
            modelReport.append(note);
            if (modelReport.length() > 330) modelReport.setLength(330);
        }

        /**
         * Open Qwen's model menu, write down every model name it shows, close it. Tries the three click
         * styles until the menu shows more than the selector's own name. The names are kept for 6 hours.
         */
        void surveyQwenMenu(WatchService.Job job, String current, int style) {
            if (active != job || !busy || web == null) return;
            status("Looking at the models in Qwen's menu…");
            BooleanSupplier allowed = () -> active == job && busy && web != null;
            web.evaluateJavascript(menuOpenScript(current, style), opened ->
                handler.postDelayed(() -> {
                    if (!allowed.getAsBoolean()) return;
                    inspectModelMenu("", style, allowed, new JSONObject(), 0, menu -> {
                        JSONArray seen = menu.optJSONArray("names");
                        boolean menuOpened = seen != null && seen.length() > 0;
                        if (!menuOpened && style < 2) {
                            surveyQwenMenu(job, current, style + 1);
                            return;
                        }
                        SharedPreferences.Editor edit = getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                                .putLong("qwen_menu_surveyed_at", System.currentTimeMillis());
                        if (menuOpened) edit.putString("qwen_menu_names", seen.toString());
                        edit.apply();
                        noteModel(menuOpened ? "menu lists " + seen : "menu didn't open to look");
                        ensureQwenModel(job, System.currentTimeMillis() + QWEN_MODEL_LIST_TIMEOUT_MS);
                    });
                }, 500));
        }

        /** One menu try: open Qwen's model menu with click style {@code style}, see what it shows, pick. */
        void switchModelOnce(WatchService.Job job, String current, String target, int style) {
            status("Qwen opened with " + current + "; switching to " + target + " (try " + (style + 1) + " of 3)…");
            switchModelOnce(job, current, target, style, () -> active == job && busy && web != null,
                    () -> handler.postDelayed(() -> ensureQwenModel(job,
                            System.currentTimeMillis() + QWEN_MODEL_LIST_TIMEOUT_MS), 1500));
        }

        void switchModelOnce(WatchService.Job job, String current, String target, int style,
                             BooleanSupplier allowed, Runnable afterPick) {
            SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
            web.evaluateJavascript(menuOpenScript(current, style), opened ->
                handler.postDelayed(() -> {
                    if (!allowed.getAsBoolean()) return;
                    inspectModelMenu(target, style, allowed, new JSONObject(), 0, menu -> {
                        JSONObject snapshot = menu.optJSONObject("snapshot");
                        if (snapshot != null) {
                            qwenModelMenu = snapshot;
                            writeQwenDiagnostics(prefs);
                        }
                        String reason = menu.optString("unavailable");
                        if (!reason.isEmpty()) {
                            String result = "pick unavailable: " + target + " " + reason;
                            prefs.edit().putLong("qwen_limit_until", System.currentTimeMillis() + QWEN_LIMIT_COOLDOWN_MS)
                                    .putString("qwen_limit_from", target).putString("qwen_limit_to", current)
                                    .putString("qwen_unavailable_pick", qwenKey(target))
                                    .putString("qwen_unavailable_reason", result).apply();
                            qwenRestoring = false;
                            qwenRestoreResult(prefs, "model", target, result);
                            if (reason.equals("has a usage limit notice")) pauseForSiteWarning(job, reason);
                            else if (job != null) holdForRetry(job, result);
                            return;
                        }
                        if (job != null) noteModel("try" + (style + 1) + ": " + menu.optString("result", "menu unreadable"));
                        afterPick.run();
                    });
                }, 500));
        }

        void inspectModelMenu(String target, int style, BooleanSupplier allowed, JSONObject previous,
                              int polls, java.util.function.Consumer<JSONObject> done) {
            web.evaluateJavascript(menuInspectScript(target, style, polls < 20), value -> {
                if (!allowed.getAsBoolean()) return;
                JSONObject result = qwenState(value);
                if (result.has("snapshot") || result.has("names")) mergeModelMenu(previous, result);
                if (result.optBoolean("wait")) {
                    handler.postDelayed(() -> {
                        if (allowed.getAsBoolean()) inspectModelMenu(target, style, allowed, previous, polls + 1, done);
                    }, 400);
                    return;
                }
                try {
                    if (result.has("result")) previous.put("result", result.optString("result"));
                    if (result.has("unavailable")) previous.put("unavailable", result.optString("unavailable"));
                } catch (org.json.JSONException e) { throw new IllegalStateException(e); }
                handler.postDelayed(() -> {
                    if (!allowed.getAsBoolean()) return;
                    web.evaluateJavascript(MENU_CLOSE_SCRIPT, closed -> {
                        if (allowed.getAsBoolean()) done.accept(previous);
                    });
                }, 500);
            });
        }

        void mergeModelMenu(JSONObject previous, JSONObject result) {
            try {
                JSONArray names = result.optJSONArray("names");
                if (names != null) {
                    java.util.LinkedHashSet<String> union = new java.util.LinkedHashSet<>();
                    JSONArray saved = previous.optJSONArray("names");
                    for (JSONArray list : new JSONArray[] {saved, names}) {
                        if (list == null) continue;
                        for (int i = 0; i < list.length(); i++) union.add(list.optString(i));
                    }
                    previous.put("names", new JSONArray(union));
                }
                JSONObject snapshot = result.optJSONObject("snapshot");
                if (snapshot != null) {
                    JSONObject saved = previous.optJSONObject("snapshot");
                    if (saved != null && snapshot.optJSONArray("items").length() == 0) {
                        snapshot.put("items", saved.optJSONArray("items"));
                    }
                    previous.put("snapshot", snapshot);
                }
            } catch (org.json.JSONException e) { throw new IllegalStateException(e); }
        }

        /** Last try: rewrite Qwen's saved model choice, reopen with ?models=, and check again. */
        void reopenWithModel(WatchService.Job job, String currentId, String targetId, String target) {
            reopenWithModel(job, currentId, targetId, target, () -> active == job && busy && web != null);
        }

        void reopenWithModel(WatchService.Job job, String currentId, String targetId, String target,
                             BooleanSupplier allowed) {
            String script = "(() => {const from=" + JSONObject.quote(currentId) + ",to=" + JSONObject.quote(targetId) + ";" +
                "if(!from) return 'no current id';const changed=[];" +
                "try{for(let i=0;i<localStorage.length;i++){const k=localStorage.key(i);const v=localStorage.getItem(k)||'';" +
                "if(v.length<2000&&v.includes(from)){localStorage.setItem(k,v.split(from).join(to));changed.push(k);}}}" +
                "catch(e){return 'storage error';}" +
                "return changed.length?'rewrote '+changed.join(',').slice(0,80):'no saved choice';})()";
            web.evaluateJavascript(script, stored -> {
                if (!allowed.getAsBoolean()) return;
                if (job == null) {
                    qwenRestoring = false;
                    qwenReopenTarget = target;
                    pageReady = false;
                    web.loadUrl("https://chat.qwen.ai/?models=" + Uri.encode(targetId));
                    return;
                }
                noteModel("storage " + parseString(stored) + ", reopen ?models=" + targetId);
                status("Reopening Qwen with " + target + " preselected…");
                pendingFresh = job;
                pageReady = false;
                web.loadUrl("https://chat.qwen.ai/?models=" + Uri.encode(targetId));
                handler.postDelayed(() -> {
                    if (pendingFresh == job && active == job && busy) {
                        pendingFresh = null;
                        holdForRetry(job, "The new " + provider + " chat didn't open.");
                    }
                }, FRESH_CHAT_TIMEOUT_MS);
            });
        }

        String menuOpenScript(String current, int style) {
            return "(() => {" + QWEN_MODEL_MENU_JS +
                "const label=" + JSONObject.quote(qwenKey(current)) + ";" +
                "const fallback=()=>shown(controls).find(e=>!e.closest(surfaces)&&lines(e).some(t=>key(t)===label));" +
                "const text=()=>shown(candidates).find(e=>!e.closest(surfaces)&&key(clean(e.innerText))===label);" +
                "const control=shown('div.mms-trigger')[0]||fallback()||text()?.closest(controls)||text();" +
                "if(!control)return false;" +
                "window.__pbModelMenu={control,before:new Set(shown(candidates+','+surfaces)),scrolls:new Set(),more:new Set(),settling:0};" +
                "if(control.matches('div.mms-trigger')&&" + style + "===0)control.click();" +
                "else fire(control," + style + ");return true;})()";
        }

        String menuInspectScript(String target, int style, boolean keepLooking) {
            return "(() => {" + QWEN_MODEL_MENU_JS +
                "if(!session)return JSON.stringify({result:'selector unavailable'});" +
                "const target=" + JSONObject.quote(qwenKey(target)) + ",search=" + keepLooking + ";" +
                "const nodes=menuNodes(),rows=modelRows(nodes);" +
                "const roots=[...new Set([...rows.keys()].map(e=>e.closest(surfaces)).filter(e=>e&&fresh(e)))];" +
                "const inside=e=>roots.some(r=>r.contains(e));" +
                "const pick=[...rows].find(([e,label])=>target&&key(label)===target)?.[0];" +
                "const notices='[role=alert],[role=tooltip],[class*=notice],[class*=tooltip],[class*=quota],[class*=limit]';" +
                "const limit=t=>/\\b(quota|rate limit|usage limit|daily limit|limit reached|limit exceeded|limit (?:has been|was) reached|reached (?:your|the) limit|try again later|out of (?:credits|requests))\\b/i.test(t);" +
                "const near=e=>{if(!pick)return false;const a=pick.getBoundingClientRect(),b=e.getBoundingClientRect();" +
                "return b.left<a.right+80&&b.right>a.left-80&&b.top<a.bottom+80&&b.bottom>a.top-80;};" +
                "const copy=e=>[...e.querySelectorAll('*')].every(outside)?clean(e.innerText):'';" +
                "const linked=pick?[pick,...pick.querySelectorAll('[aria-describedby]')].flatMap(e=>(e.getAttribute('aria-describedby')||'').split(/\\s+/))" +
                ".filter(Boolean).map(id=>document.getElementById(id)).filter(e=>vis(e)&&outside(e)):[];" +
                "const local=[...new Set([...shown(notices).filter(e=>fresh(e)&&(inside(e)||pick?.contains(e)" +
                "||(e.matches('[role=tooltip],[class*=tooltip]')&&near(e)))),...linked])];" +
                "const attributes=pick?[pick,...pick.querySelectorAll('[title],[data-tooltip]')]" +
                ".flatMap(e=>[e.title,e.getAttribute('data-tooltip')]):[];" +
                "const inline=pick?copy(pick):'';" +
                "const noticeText=[...new Set([...local.map(copy),...attributes,limit(inline)?inline:''].map(clean).filter(Boolean))];" +
                "const banner=shown('[role=alert],[class*=toast],[class*=notification],[class*=notice]')" +
                ".some(e=>limit(copy(e)));" +
                "const items=[],seen=new Set();" +
                "for(const [e,label] of [...(pick?[[pick,rows.get(pick)]]:[]),...rows," +
                "...nodes.filter(e=>inside(e)&&isRow(e)&&![...rows.keys()].some(r=>r.contains(e)||e.contains(r)))" +
                ".map(e=>[e,copy(e)])]){if(seen.has(e)||!label||!inView(e))continue;seen.add(e);" +
                "items.push({label:label.slice(0,40),tag:e.tagName.toLowerCase(),class:(e.getAttribute('class')||'').slice(0,80)," +
                "'aria-disabled':aria(e,'aria-disabled'),'aria-selected':aria(e,'aria-selected')," +
                "disabled:has(e,disabled),locked:isLocked(e)});if(items.length===30)break;}" +
                "const state={names:[...new Set([...rows.values()].filter(menuModel))]};" +
                "if(items.length||noticeText.length||banner)state.snapshot={pick:" + JSONObject.quote(target) + ",items,notices:noticeText.slice(0,4).map(t=>t.slice(0,160))};" +
                "const finish=extra=>JSON.stringify(Object.assign(state,extra));" +
                "if(target&&(banner||noticeText.some(limit))){" +
                "if(banner&&!state.snapshot.notices.some(limit))state.snapshot.notices.push('Qwen displayed a usage limit notice');" +
                "return finish({unavailable:'has a usage limit notice'});}" +
                "if(session.clicked)return finish({result:'clicked model item'});" +
                "if(pick){" +
                "if(session.hovered!==pick&&search){session.hovered=pick;pick.scrollIntoView({block:'nearest'});" +
                "for(const type of ['pointerover','pointerenter','mouseover','mouseenter'])" +
                "pick.dispatchEvent(type.startsWith('pointer')?new PointerEvent(type,{pointerType:'mouse',bubbles:type.endsWith('over')})" +
                ":new MouseEvent(type,{bubbles:type.endsWith('over')}));return finish({wait:true});}" +
                "if(has(pick,disabled)||isLocked(pick))return finish({unavailable:has(pick,disabled)?'is disabled':'is locked'});" +
                "session.clicked=true;fire(pick," + style + ");return finish({wait:true});}" +
                "const more=[...rows].find(([e,label])=>moreLabel(label)&&!session.more.has(e))?.[0];" +
                "if(search&&more){session.more.add(more);more.scrollIntoView({block:'nearest'});more.click();return finish({wait:true});}" +
                "const scrolls=new Set();for(const e of [...rows.keys(),...roots])" +
                "for(let n=e;n&&fresh(n);n=n.parentElement)" +
                "if(n.clientHeight&&n.scrollHeight>n.clientHeight&&/auto|scroll/.test(getComputedStyle(n).overflowY))scrolls.add(n);" +
                "if(search)for(const n of scrolls){if(!session.scrolls.has(n)){session.scrolls.add(n);" +
                "if(n.scrollTop>0){n.scrollTop=0;return finish({wait:true});}}" +
                "if(n.scrollTop+n.clientHeight<n.scrollHeight-1){n.scrollTop+=Math.max(1,n.clientHeight*0.8);return finish({wait:true});}}" +
                "return finish(search&&(!rows.size||session.more.size&&session.settling++<2)?{wait:true}:{result:'model item not shown'});})()";
        }

        /** Type the prompt in through the editor, so pages that ignore a set value register it. */
        void holdWithDiagnostics(WatchService.Job job, String reason) {
            if (web == null || !PROVIDER_QWEN.equals(provider)) { holdForRetry(job, reason); return; }
            web.evaluateJavascript(DIAGNOSTIC_SCRIPT, value -> {
                if (active != job) return;
                String page = parseString(value);
                holdForRetry(job, reason + (page.isEmpty() ? "" : " Page: " + page));
            });
        }

        /** Hold a request that was not sent, and schedule its next automatic attempt. */
        boolean siteWarning(WatchService.Job job, String result) {
            if (!result.startsWith("SITE_WARNING:")) return false;
            pauseForSiteWarning(job, result.substring("SITE_WARNING:".length()));
            return true;
        }

        void pauseForSiteWarning(WatchService.Job job, String warning) {
            warning = warning.trim().replaceAll("\\s+", " ");
            if (warning.isEmpty()) warning = "Site warning";
            JSONObject state = pacingState(provider);
            if (!sitePaused()) {
                long now = System.currentTimeMillis();
                org.json.JSONArray warnings = state.optJSONArray("warnings");
                try {
                    String today = ChatPolicy.day(now, ChatPolicy.ZONE).toString();
                    JSONObject record = new JSONObject().put("date", today)
                            .put("count", pacingWindow(provider, state, now).count).put("warning", warning);
                    warnings.put(record);
                    if (warnings.length() > 30) {
                        // Preserve the learning inputs if today's warnings fill the history.
                        JSONObject evicted = warnings.optJSONObject(0);
                        warnings.remove(0);
                        if (warningDate(evicted) != null)
                            state.put("earlier_warning", new JSONObject().put("date", evicted.getString("date"))
                                .put("count", evicted.optInt("count")));
                    }
                    state.put("paused", warning);
                } catch (org.json.JSONException e) {
                    throw new IllegalStateException(e);
                }
            }
            SharedPreferences.Editor edit = storePacing(provider, state).putBoolean("site_paused_" + provider, true);
            if (job != null) edit.putString("state_" + job.hash, "blocked");
            if (!edit.commit()) {
                WatchService.recordStop(MainActivity.this, "Could not persist the site warning for " + provider);
            }
            publishPacing(provider);
            String reason = provider + " showed a site warning. Handoffs paused. Check the site before resuming.";
            if (job == null) status(reason);
            else stopJob(job, reason);
        }

        void stopJob(WatchService.Job job, String reason) {
            preferences().edit().putString("state_" + job.hash, "blocked").commit();
            busy = false;
            active = null;
            pendingFresh = null;
            handler.removeCallbacks(replyTick);
            try {
                String base = job.name.replaceFirst("(?i)\\.txt$", "");
                writeAtomically(outputTree, base + "_" + job.hash.substring(0, 8) + ".failed", reason + "\n");
            } catch (Exception ignored) {
                // The status line still shows the reason.
            }
            status(reason);
        }

        /**
         * A request was sent but no finished reply came (17 Dec 2026: #150 and #151 were stopped for good
         * this way and the lane stalled). Each request runs in its own new chat, so send it once more,
         * after the usual pacing gap; a second miss stops it and reports the reason. A site warning never
         * comes here: it pauses the chatbot instead (AGENTS.md rules 3 and 4).
         */
        void resendOnce(WatchService.Job job, String reason) {
            SharedPreferences prefs = preferences();
            if (prefs.getBoolean("resent_" + job.hash, false)) {
                prefs.edit().putBoolean("recovered_080_" + job.hash, true).apply();
                stopJob(job, reason + " It was already sent a second time, so it is stopped.");
                return;
            }
            prefs.edit().putBoolean("resent_" + job.hash, true)
                    .putLong("retry_at_" + job.hash, System.currentTimeMillis())
                    .putString("state_" + job.hash, "retry_wait").commit();
            busy = false;
            active = null;
            pendingFresh = null;
            handler.removeCallbacks(replyTick);
            status(reason + " Sending it once more in a new chat after the pacing gap.");
        }

        void holdForRetry(WatchService.Job job, String reason) {
            if (sendAttempted) {
                stopJob(job, reason);
                return;
            }
            SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
            int tries = prefs.getInt("retries_" + job.hash, 0);
            busy = false; active = null;
            handler.removeCallbacks(replyTick);
            if (tries < AUTO_RETRY_DELAYS_MS.length) {
                long delay = AUTO_RETRY_DELAYS_MS[tries];
                prefs.edit().putInt("retries_" + job.hash, tries + 1)
                        .putLong("retry_at_" + job.hash, System.currentTimeMillis() + delay)
                        .putString("state_" + job.hash, "retry_wait").apply();
                status(reason + " Trying again by itself in " + (delay / 60000) + " min (attempt "
                        + (tries + 2) + " of " + (AUTO_RETRY_DELAYS_MS.length + 1) + ").");
            } else if (tries < AUTO_RETRY_DELAYS_MS.length + SLOW_RETRY_LIMIT) {
                // First report, or the reason changed since (0.6.0): 0.5.9's new hold reasons never
                // reached GitHub for #84-#88 because they had passed the first report already.
                if (tries == AUTO_RETRY_DELAYS_MS.length
                        || !reason.equals(prefs.getString("failed_reason_" + job.hash, ""))) {
                    String base = job.name.replaceFirst("(?i)\\.txt$", "");
                    try {
                        writeAtomically(outputTree, base + "_" + job.hash.substring(0, 8) + ".failed",
                                "failed after " + (tries + 1) + " attempts on " + provider + ": " + reason + "\n");
                        prefs.edit().putString("failed_reason_" + job.hash, reason).apply();
                    } catch (Exception ignored) {
                        // The health bar and status line still show the problem on the phone.
                    }
                }
                prefs.edit().putInt("retries_" + job.hash, tries + 1)
                        .putLong("retry_at_" + job.hash, System.currentTimeMillis() + SLOW_RETRY_MS)
                        .putString("state_" + job.hash, "retry_wait").apply();
                status(reason + " Reported to GitHub; still trying by itself every 30 min.");
            } else {
                mark(job.hash, "uncertain");
                status(reason + " Gave up after about a day of automatic retries.");
            }
        }

        void holdUncertain(String message) {
            if (active != null) { holdForRetry(active, message); return; }
            busy = false; status(message);
        }

        /** Requeue only interruptions before the send attempt. */
        void holdActive() {
            if (pasteDialog != null) {
                pasteDialog.dismiss();
                pasteDialog = null;
            }
            if (active != null && busy && !sendAttempted) requeueNow(active.hash);
            busy = false;
            active = null;
            pendingFresh = null;
            handler.removeCallbacks(replyTick);
        }

        /**
         * Page watchdog, run with each health refresh: if the chatbot page is not ready while no request is
         * running, reload it with growing gaps (15 s, 30 s, 60 s, then every 2 min). Pause during recent
         * input or a sign-in flow. Return a health line during the pause or after a minute of load trouble.
         */
        /**
         * Stop a job that has run JOB_STALL_MS without finishing, so the next one can start. Jobs that
         * wait on Micah (a Qwen paste) are left alone.
         */
        void checkStall(long now) {
            WatchService.Job job = active;
            if (!busy || job == null || jobStartedAt == 0 || now - jobStartedAt < JOB_STALL_MS) return;
            if (waitingForPaste()) return;
            long minutes = (now - jobStartedAt) / 60_000L;
            WatchService.recordStop(MainActivity.this, provider + " job " + job.name + " stalled for " + minutes + " min");
            if (sendAttempted) {
                resendOnce(job, "No finished reply from " + provider + " after " + minutes + " minutes.");
            } else {
                holdForRetry(job, provider + " was stuck for " + minutes + " minutes before sending.");
            }
        }

        String checkPage(long now) {
            if (sitePaused()) return null;
            long elapsed = SystemClock.elapsedRealtime();
            boolean signIn = isSignInUrl(web == null ? null : web.getUrl());
            if (!signIn) signInSeenAt = -1L;
            else if (signInSeenAt < 0) signInSeenAt = elapsed;
            boolean signInProtected = signIn && elapsed - Math.max(signInSeenAt, lastPageInput) < SIGN_IN_IDLE_MS;
            boolean recentInput = elapsed - lastPageInput < PAGE_INPUT_GRACE_MS;
            if (signInProtected || (web != null && !pageReady && recentInput)) {
                pageNotReadySince = 0;
                return provider + ": sign-in page open; not reloading while you use it.";
            }
            if (busy || pendingFresh != null || (web != null && pageReady)) {
                pageNotReadySince = 0;
                return null;
            }
            if (pageNotReadySince == 0) pageNotReadySince = now;
            long wait = Math.min(PAGE_RETRY_MAX_MS, PAGE_RETRY_BASE_MS << Math.min(pageRetries, 4));
            if (web != null && now - lastPageLoadAt >= wait) {
                pageRetries++;
                lastPageLoadAt = now;
                WatchService.recordStop(MainActivity.this, provider + " page not ready; reload " + pageRetries
                        + (lastPageError.isEmpty() ? "" : " after: " + lastPageError));
                web.loadUrl(providerUrl());
            }
            if (now - pageNotReadySince < 60_000L) return null;
            return provider + " page not loaded for " + BridgeHealth.ago(now - pageNotReadySince)
                    + "; reloading by itself (try " + pageRetries + ")"
                    + (lastPageError.isEmpty() ? "" : ". Last error: " + lastPageError) + ".";
        }
    }

    private static boolean isSignInUrl(String url) {
        if (url == null) return false;
        Uri uri = Uri.parse(url);
        String host = uri.getHost();
        String path = uri.getPath();
        return (host != null && SIGN_IN_URL_KEYWORDS.matcher(host).find())
                || (path != null && SIGN_IN_URL_KEYWORDS.matcher(path).find());
    }

    private static final String PATCH_COMPLETENESS_SCRIPT =
        "function completePatch(text) {" +
        "  const lines = text.replace(/\\r\\n/g, '\\n').split('\\n');" +
        "  while (lines.length && /^(?:diff|patch|copy|download)?$/i.test(lines[0].trim())) lines.shift();" +
        "  if (!lines.length || !lines[0].startsWith('diff --git ')) return false;" +
        "  let oldCount = 0, newCount = 0, hunks = 0;" +
        "  for (const line of lines) {" +
        "    if (oldCount || newCount) {" +
        "      switch (line[0]) {" +
        "        case ' ': oldCount--; newCount--; break;" +
        "        case '+': newCount--; break;" +
        "        case '-': oldCount--; break;" +
        "        case '\\\\': if (line === '\\\\ No newline at end of file') break; return false;" +
        "        default: return false;" +
        "      }" +
        "      if (oldCount < 0 || newCount < 0) return false;" +
        "    } else if (line.startsWith('@@')) {" +
        "      const header = /^@@ -\\d+(?:,(\\d+))? \\+\\d+(?:,(\\d+))? @@(?:.*)$/.exec(line);" +
        "      if (!header) return false;" +
        "      oldCount = header[1] === undefined ? 1 : Number(header[1]);" +
        "      newCount = header[2] === undefined ? 1 : Number(header[2]);" +
        "      hunks++;" +
        "    }" +
        "  }" +
        "  return hunks > 0 && oldCount === 0 && newCount === 0;" +
        "}";

    private boolean isCodeJob(WatchService.Job job) {
        return job.prompt.endsWith("Do not include prose, shell commands, or anything outside the diff block.");
    }

    /** True when the handoff asks for code back: a diff, edit blocks or whole files. */
    static boolean asksForCode(WatchService.Job job) {
        String prompt = job.prompt;
        return prompt.endsWith("Do not include prose, shell commands, or anything outside the diff block.")
                || prompt.contains("Reply with whole files.")
                || prompt.contains("Reply with edit blocks only.");
    }

    /** A code answer has a code block, a FILE: line, an edit block or a diff; plain chat text has none. */
    static boolean looksLikeCodeAnswer(String text) {
        return text.contains("```") || text.contains("~~~")
                || java.util.regex.Pattern.compile("(?m)^\\s*FILE:\\s*\\S").matcher(text).find()
                || text.contains("<<<<<<< SEARCH")
                || text.contains("diff --git")
                || java.util.regex.Pattern.compile("(?m)^--- (a/|/dev/null)").matcher(text).find();
    }

    private String readAssistantScript() {
        return "(() => {const ss=['[data-message-role=assistant]','[data-message-author-role=assistant]','[data-role=assistant]','[data-testid=chat-message]','.font-claude-response','.ds-markdown','.chat-assistant #response-content-container','.chat-assistant','[class*=markdown]'];" +
            "let a=[];for(const s of ss){a=[...document.querySelectorAll(s)].filter(e=>e.getClientRects().length).map(e=>e.innerText||'').filter(t=>t.trim());if(a.length)break;}" +
            "return JSON.stringify(a.length?a[a.length-1]:'');})()";
    }

    private String readStateScript(boolean code, boolean observeQwen) {
        return "(() => {" + ChatPolicy.WARNING_CHECK + "const ss=['[data-message-role=assistant]','[data-message-author-role=assistant]','[data-role=assistant]','[data-testid=chat-message]','.font-claude-response','.ds-markdown','.chat-assistant #response-content-container','.chat-assistant','[class*=markdown]'];" +
            "let a=[];for(const s of ss){a=[...document.querySelectorAll(s)].filter(e=>e.getClientRects().length).filter(e=>(e.innerText||'').trim());if(a.length)break;}" +
            "const message=a.length?a[a.length-1]:null;const rendered=message?(message.innerText||''):'';let answer=rendered,complete=false;" +
            (code ? PATCH_COMPLETENESS_SCRIPT +
                "const blocks=message?[...message.querySelectorAll('pre')]:[];" +
                "const last=blocks[blocks.length-1];const raw=last?(last.querySelector('code')||last).textContent:'';" +
                "if(raw&&completePatch(raw)){answer=raw;complete=true;}" +
                "else {complete=completePatch(answer);}"
                : "") +
            "const stop=[...document.querySelectorAll('button')].some(b=>b.getClientRects().length&&/stop|停止/i.test((b.getAttribute('aria-label')||'')+' '+(b.title||'')+' '+(b.innerText||'')));" +
            (observeQwen ? "const vis=e=>!!(e&&e.getClientRects().length);" + QWEN_NOTICE_JS + QWEN_CONTROLS_JS +
                    "const current=model(), currentMode=mode();" : "") +
            "return JSON.stringify({answer,rendered,completePatch:complete,generating:stop" +
            (observeQwen ? ",current,mode:currentMode.label,mode_key:currentMode.key,notice,limited:!!limit" : "") + "});})()";
    }

    /**
     * A request left "processing" was cut off (the app was closed, updated or killed mid-request;
     * bridge #52, 4 Dec). Each request now runs in its own new chat, so sending it again is safe:
     * queue it for an immediate automatic retry instead of holding it for a person. Requests an older
     * version left "uncertain" are queued the same way (5 Dec: Micah wants no taps).
     */
    private int recoverInterrupted() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        SharedPreferences.Editor edit = prefs.edit();
        int count = 0;
        long now = System.currentTimeMillis();
        for (java.util.Map.Entry<String, ?> entry : prefs.getAll().entrySet()) {
            String key = entry.getKey();
            Object value = entry.getValue();
            // "send_attempted" too (17 Dec 2026): a request sent just before the app restarted has no page
            // left to read its reply from, and nothing else ever picks it up again, so it is sent once more.
            if (!key.startsWith("state_") || !("processing".equals(value) || "uncertain".equals(value)
                    || "send_attempted".equals(value))) continue;
            String hash = key.substring("state_".length());
            if (isRunningNow(hash)) continue;
            edit.putString(key, "retry_wait").putLong("retry_at_" + hash, now);
            count++;
        }
        if (count > 0) edit.apply();
        return count;
    }

    static final String[] NO_REPLY_REASONS = {
            "Timed out waiting for a finished reply", "Incomplete reply: timed out", "No finished reply from"};

    static boolean noReplyReason(String text) {
        String t = text == null ? "" : text.trim();
        for (String reason : NO_REPLY_REASONS) if (t.startsWith(reason)) return true;
        return false;
    }

    /**
     * Requests an older version stopped for good because no finished reply came (0.7.8 and before; #150
     * and #151 on 17 Dec 2026) get the same one extra send that ChatSlot.resendOnce gives now. Their
     * .failed note is removed so a later outcome is reported fresh. Any other stop stays stopped.
     */
    private int recoverNoReply() {
        if (outputTree == null) return 0;
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        java.util.Map<String, Uri> files;
        try { files = HealthReader.listFiles(getContentResolver(), outputTree); }
        catch (Exception e) { return 0; }
        SharedPreferences.Editor edit = prefs.edit();
        int count = 0;
        long now = System.currentTimeMillis();
        for (java.util.Map.Entry<String, ?> entry : prefs.getAll().entrySet()) {
            String key = entry.getKey();
            if (!key.startsWith("state_") || !"blocked".equals(entry.getValue())) continue;
            String hash = key.substring("state_".length());
            // 0.8.0: a no-reply stop from an older version may have happened while the page was off screen
            // (#151, twice on 17 Dec 2026), so each such job gets one more send, once.
            if (hash.length() < 8 || prefs.getBoolean("recovered_080_" + hash, false) || isRunningNow(hash)) continue;
            String suffix = "_" + hash.substring(0, 8) + ".failed";
            for (java.util.Map.Entry<String, Uri> file : files.entrySet()) {
                if (!file.getKey().endsWith(suffix)) continue;
                String note;
                try { note = HealthReader.readNamed(getContentResolver(), outputTree.toString(), file.getKey()); }
                catch (Exception e) { break; }
                if (!noReplyReason(note)) break;
                try { DocumentsContract.deleteDocument(getContentResolver(), file.getValue()); } catch (Exception ignored) {}
                edit.putBoolean("resent_" + hash, true).putBoolean("recovered_080_" + hash, true)
                        .putString(key, "retry_wait").putLong("retry_at_" + hash, now);
                count++;
                break;
            }
        }
        if (count > 0) edit.apply();
        return count;
    }

    private boolean isRunningNow(String hash) {
        for (ChatSlot slot : slots) {
            if (slot.busy && slot.active != null && hash.equals(slot.active.hash)) return true;
        }
        return false;
    }

    private void mark(String hash, String state) {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString("state_" + hash, state).apply();
    }

    private JSONObject pacingState(String provider) {
        return pacingState(getSharedPreferences(PREFS, MODE_PRIVATE), provider);
    }

    // The watch service reads the same pacing record, so both use one rule for "can send now".
    static long pacingWaitMillis(SharedPreferences prefs, String provider, long now) {
        return Math.max(0, pacingWindow(provider, pacingState(prefs, provider), now).nextAt - now);
    }

    static void recordEvent(SharedPreferences prefs, String event) {
        String[] old = prefs.getString("qwen_events", "").split("\n");
        StringBuilder log = new StringBuilder(java.time.Instant.now().toString()).append(" ").append(event);
        for (int i = 0; i < Math.min(9, old.length) && !old[i].isEmpty(); i++) {
            log.append('\n').append(old[i]);
        }
        prefs.edit().putString("qwen_events", log.toString()).apply();
    }

    static JSONObject pacingState(SharedPreferences prefs, String provider) {
        String key = "pacing_" + provider;
        boolean invalid = false;
        try {
            String saved = prefs.getString(key, null);
            if (saved != null) {
                JSONObject state = new JSONObject(saved);
                for (String field : new String[]{"sends", "warnings"}) {
                    if (state.optJSONArray(field) == null) state.put(field, new org.json.JSONArray());
                }
                return state;
            }
        } catch (org.json.JSONException | ClassCastException e) {
            recordEvent(prefs, provider + " pacing record unreadable, restoring defaults");
            invalid = true;
        }
        try {
            org.json.JSONArray sends = new org.json.JSONArray();
            long last = prefs.getLong("last_send_" + provider, 0);
            if (last > 0) sends.put(last / 1000.0);
            JSONObject fresh = new JSONObject().put("schema", 1).put("sends", sends)
                    .put("warnings", new org.json.JSONArray())
                    .put("paused", prefs.getBoolean("site_paused_" + provider, false) ? "Site warning" : "");
            if (invalid) prefs.edit().putString(key, fresh.toString()).apply();
            return fresh;
        } catch (org.json.JSONException impossible) {
            return new JSONObject();
        }
    }

    static ChatPolicy.Window pacingWindow(String provider, JSONObject state, long now) {
        List<Long> sends = new ArrayList<>();
        org.json.JSONArray history = state.optJSONArray("sends");
        for (int i = 0; history != null && i < history.length(); i++) sends.add(Math.round(history.optDouble(i) * 1000));
        org.json.JSONArray warnings = state.optJSONArray("warnings");
        JSONObject warning = state.optJSONObject("earlier_warning");
        String today = ChatPolicy.day(now, ChatPolicy.ZONE).toString();
        for (int i = warnings == null ? -1 : warnings.length() - 1; i >= 0; i--) {
            JSONObject record = warnings.optJSONObject(i);
            if (warningDate(record) != null && record.optString("date").compareTo(today) < 0) {
                warning = record;
                break;
            }
        }
        return ChatPolicy.window(provider, sends, pacingSetting(state, 0), pacingSetting(state, 1),
                pacingSetting(state, 2), warningDate(warning),
                warning == null ? 0 : warning.optInt("count"), now, ChatPolicy.ZONE);
    }

    private static java.time.LocalDate warningDate(JSONObject warning) {
        if (warning == null) return null;
        try {
            return java.time.LocalDate.parse(warning.optString("date"));
        } catch (java.time.format.DateTimeParseException invalid) {
            return null;
        }
    }

    static int pacingSetting(JSONObject state, int index) {
        return ChatPolicy.setting(index, state.optString(ChatPolicy.SETTINGS[index]));
    }

    private SharedPreferences.Editor storePacing(String provider, JSONObject state) {
        return getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString("pacing_" + provider, state.toString());
    }

    private void publishPacing(String provider) {
        Uri tree = inputTree;
        if (tree == null || destroyed) return;
        String snapshot = pacingState(provider).toString();
        String name = "chat-pacing-" + provider.toLowerCase(java.util.Locale.ROOT) + ".json";
        healthExecutor.execute(() -> {
            try {
                overwriteFile(tree, name, snapshot + "\n");
            } catch (Exception e) {
                healthHandler.post(() -> {
                    if (destroyed || !tree.equals(inputTree)) return;
                    showStatus("Could not share " + provider + " pacing settings and state.");
                    healthHandler.postDelayed(() -> {
                        if (tree.equals(inputTree) && snapshot.equals(pacingState(provider).toString()))
                            publishPacing(provider);
                    }, HEALTH_REFRESH_MS);
                });
            }
        });
    }

    private void editPacing(String provider) {
        JSONObject state = pacingState(provider);
        LinearLayout fields = new LinearLayout(this);
        fields.setOrientation(LinearLayout.VERTICAL);
        fields.setPadding(32, 0, 32, 0);
        String[] labels = {"Minimum gap in minutes", "Sends per hour", "Sends per day"};
        android.widget.EditText[] inputs = new android.widget.EditText[labels.length];
        for (int i = 0; i < labels.length; i++) {
            TextView label = new TextView(this);
            label.setText(labels[i]);
            fields.addView(label);
            inputs[i] = new android.widget.EditText(this);
            inputs[i].setInputType(android.text.InputType.TYPE_CLASS_NUMBER
                    | android.text.InputType.TYPE_NUMBER_FLAG_SIGNED);
            inputs[i].setText(Integer.toString(pacingSetting(state, i)));
            fields.addView(inputs[i]);
        }
        new AlertDialog.Builder(this).setTitle(provider + " pacing").setView(fields)
                .setPositiveButton("Save", (d, w) -> savePacingSettings(provider, inputs))
                .setNegativeButton("Cancel", null).show();
    }

    private void savePacingSettings(String provider, android.widget.EditText[] inputs) {
        JSONObject state = pacingState(provider);
        org.json.JSONArray changes = state.optJSONArray("changes");
        if (changes == null) changes = new org.json.JSONArray();
        List<String> log = new ArrayList<>();
        try {
            for (int i = 0; i < inputs.length; i++) {
                int value = ChatPolicy.setting(i, inputs[i].getText().toString());
                if (value == pacingSetting(state, i)) continue;
                String name = ChatPolicy.SETTINGS[i];
                state.put(name, value);
                changes.put(new JSONObject().put("time", System.currentTimeMillis() / 1000.0)
                        .put("setting", name).put("value", value));
                log.add(provider + " pacing " + name + " set to " + value);
            }
            if (log.isEmpty()) return;
            state.put("changes", changes);
            if (!storePacing(provider, state).commit()) {
                showStatus("Could not save " + provider + " pacing settings.");
                return;
            }
            for (String event : log) WatchService.recordStop(this, event);
            publishPacing(provider);
            showStatus(String.join("\n", log));
        } catch (org.json.JSONException e) {
            throw new IllegalStateException(e);
        }
    }

    private void resumeAfterSiteWarning() {
        List<ChatSlot> paused = new ArrayList<>();
        for (ChatSlot slot : slots) if (slot.sitePaused()) paused.add(slot);
        if (paused.isEmpty()) {
            showStatus("No providers are paused by site warnings.");
            return;
        }
        String[] names = paused.stream().map(slot -> slot.provider).toArray(String[]::new);
        new AlertDialog.Builder(this)
                .setTitle("Select a provider whose site warning has cleared")
                .setItems(names, (dialog, which) -> {
                    ChatSlot slot = paused.get(which);
                    JSONObject pacing = pacingState(slot.provider);
                    pacing.remove("paused");
                    SharedPreferences.Editor edit = storePacing(slot.provider, pacing)
                            .remove("site_paused_" + slot.provider);
                    if (PROVIDER_QWEN.equals(slot.provider)) edit.remove("qwen_limit_until");
                    if (edit.commit()) {
                        publishPacing(slot.provider);
                        slot.status("Handoffs resumed for " + slot.provider + ". Requests stopped by a warning stay blocked.");
                        slot.handler.removeCallbacks(slot.qwenIdleTick);
                        if (PROVIDER_QWEN.equals(slot.provider))
                            slot.handler.postDelayed(slot.qwenIdleTick, QWEN_IDLE_INTERVAL_MS);
                    } else slot.status("Could not save the handoff setting.");
                })
                .setNegativeButton("Cancel", null).show();
    }

    private void retryHeld() {
        if (inputTree == null) {
            showStatus("Choose the prompts + replies folder first."); return;
        }
        int count = 0;
        try {
            for (Document d : listDocuments(inputTree)) {
                String lowerName = d.name.toLowerCase(Locale.ROOT);
                if (!lowerName.endsWith(".txt") || lowerName.endsWith(".response.txt")) continue;
                String prompt = readText(d.uri);
                if (prompt.trim().isEmpty()) continue;
                String hash = sha256(d.name + "\n" + prompt);
                String state = getSharedPreferences(PREFS, MODE_PRIVATE).getString("state_" + hash, "");
                if (isRunningNow(hash)) continue;
                if ("uncertain".equals(state) || "processing".equals(state) || "retry_wait".equals(state)) {
                    getSharedPreferences(PREFS, MODE_PRIVATE).edit().remove("state_" + hash)
                            .remove("retries_" + hash).remove("retry_at_" + hash).apply();
                    count++;
                }
            }
            showStatus(count == 0 ? "No held requests found." : "Cleared " + count + " held request(s)."
                    + (running ? " They will be sent on the next folder check." : " Tap Start to send them."));
        } catch (Exception e) { showStatus("Could not retry held requests: " + e.getMessage()); }
    }

    private static final class Document { final Uri uri; final String name; Document(Uri u,String n){uri=u;name=n;} }

    private List<Document> listDocuments(Uri tree) throws Exception {
        List<Document> result = new ArrayList<>();
        String rootId = DocumentsContract.getTreeDocumentId(tree);
        Uri children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, rootId);
        String[] cols = {DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME, DocumentsContract.Document.COLUMN_MIME_TYPE};
        try (Cursor c = getContentResolver().query(children, cols, null, null, null)) {
            if (c != null) while (c.moveToNext()) {
                String id = c.getString(0), name = c.getString(1), mime = c.getString(2);
                if (name != null && !DocumentsContract.Document.MIME_TYPE_DIR.equals(mime))
                    result.add(new Document(DocumentsContract.buildDocumentUriUsingTree(tree, id), name));
            }
        }
        return result;
    }

    private String readText(Uri uri) throws Exception {
        StringBuilder b = new StringBuilder();
        try (InputStream in = getContentResolver().openInputStream(uri); BufferedReader r = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8))) {
            char[] buf = new char[4096]; int n; while ((n = r.read(buf)) > 0) b.append(buf, 0, n);
        }
        return b.toString();
    }

    private void writeAtomically(Uri tree, String name, String text) throws Exception {
        // ACTION_OPEN_DOCUMENT_TREE returns a tree URI. DocumentsContract's
        // createDocument requires the tree's root document URI as its parent.
        Uri parent = DocumentsContract.buildDocumentUriUsingTree(
                tree, DocumentsContract.getTreeDocumentId(tree));
        String tmpName = "." + name + ".part";
        Uri tmp = DocumentsContract.createDocument(getContentResolver(), parent, "text/plain", tmpName);
        if (tmp == null) throw new IllegalStateException("Could not create temporary output file");
        try (OutputStream out = getContentResolver().openOutputStream(tmp, "wt")) {
            if (out == null) throw new IllegalStateException("Could not open output file");
            out.write(text.getBytes(StandardCharsets.UTF_8)); out.flush();
        }
        Uri renamed = null;
        try { renamed = DocumentsContract.renameDocument(getContentResolver(), tmp, name); } catch (Exception ignored) {}
        if (renamed == null) {
            Uri finalUri = DocumentsContract.createDocument(getContentResolver(), parent, "text/plain", name);
            if (finalUri == null) throw new IllegalStateException("Could not publish final output");
            try (OutputStream out = getContentResolver().openOutputStream(finalUri, "wt")) {
                if (out == null) throw new IllegalStateException("Could not write final output");
                out.write(text.getBytes(StandardCharsets.UTF_8)); out.flush();
            }
            try { DocumentsContract.deleteDocument(getContentResolver(), tmp); } catch (Exception ignored) {}
        }
    }

    /**
     * Overwrite one small file in the shared folder in place (6 Dec 2026, 0.5.4).
     * writeAtomically renames a temporary file onto the name, but when the name already
     * exists the storage provider makes a renamed copy ("bot-access (1).json") instead,
     * so the second Termux switch change never reached the runner. Writing in place is
     * safe here: a half-written bot-access.json is invalid JSON, which the runner treats
     * as shell OFF. The save is read back, and copies left by the old save are removed.
     */
    private void overwriteFile(Uri tree, String name, String text) throws Exception {
        Uri target = HealthReader.listFiles(getContentResolver(), tree).get(name);
        if (target == null) {
            Uri parent = DocumentsContract.buildDocumentUriUsingTree(
                    tree, DocumentsContract.getTreeDocumentId(tree));
            target = DocumentsContract.createDocument(getContentResolver(), parent, "application/json", name);
            if (target == null) throw new IllegalStateException("Could not create " + name);
            String made = HealthReader.displayName(getContentResolver(), target);
            if (!name.equals(made)) {
                try { DocumentsContract.deleteDocument(getContentResolver(), target); } catch (Exception ignored) {}
                throw new IllegalStateException("Storage named the file " + made + " instead of " + name);
            }
        }
        try (OutputStream out = getContentResolver().openOutputStream(target, "wt")) {
            if (out == null) throw new IllegalStateException("Could not open " + name);
            out.write(text.getBytes(StandardCharsets.UTF_8)); out.flush();
        }
        String back = HealthReader.readNamed(getContentResolver(), tree.toString(), name);
        if (!text.equals(back)) throw new IllegalStateException("The saved " + name + " did not read back the same");
        String stem = name.endsWith(".json") ? name.substring(0, name.length() - 5) : name;
        for (java.util.Map.Entry<String, Uri> e : HealthReader.listFiles(getContentResolver(), tree).entrySet()) {
            String n = e.getKey();
            boolean stray = (n.startsWith(stem + " (") && n.endsWith(").json")) || n.startsWith("." + name + ".part");
            if (stray) {
                try { DocumentsContract.deleteDocument(getContentResolver(), e.getValue()); } catch (Exception ignored) {}
            }
        }
    }

    private static String sha256(String value) throws Exception {
        byte[] bytes = MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8));
        StringBuilder b = new StringBuilder(); for (byte x : bytes) b.append(String.format(Locale.ROOT, "%02x", x)); return b.toString();
    }

    private static String parseString(String value) {
        try { Object parsed = new JSONTokener(value).nextValue(); return parsed instanceof String ? (String) parsed : String.valueOf(parsed); }
        catch (Exception e) { return value == null ? "" : value; }
    }

    private void showStatus(String text) {
        generalStatus = text == null ? "" : text;
        refreshStatus();
    }

    /** The status line shows the latest app message and, with two chatbots, one line for each. */
    private void refreshPasteButton() {
        if (qwenPasteButton == null) return;
        boolean waiting = false;
        for (ChatSlot slot : slots) waiting |= slot.waitingForPaste();
        qwenPasteButton.setVisibility(waiting ? View.VISIBLE : View.GONE);
    }

    private void refreshStatus() {
        refreshPasteButton();
        applyViewMode();
        if (status == null) return;
        StringBuilder text = new StringBuilder(generalStatus);
        for (ChatSlot slot : slots) {
            String idleQwen = slot.qwenIdleStatus();
            if (idleQwen.isEmpty() && slot.lastStatus.isEmpty()) continue;
            if (text.length() > 0) text.append('\n');
            if (!idleQwen.isEmpty()) {
                text.append(idleQwen);
                if (idleQwen.startsWith("Qwen:") && !slot.lastStatus.isEmpty()) {
                    text.append(" · ").append(slot.lastStatus);
                }
            } else {
                text.append(slots.size() > 1 ? slot.provider + ": " + slot.lastStatus : slot.lastStatus);
            }
        }
        status.setText(text.toString());
    }

    private final Runnable healthTick = new Runnable() {
        @Override public void run() {
            if (destroyed) return;
            SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
            String tree = prefs.getString("shared_tree", null);
            try {
                healthExecutor.execute(() -> {
                    BridgeHealth.Result result = HealthReader.read(getContentResolver(), tree, prefs,
                            System.currentTimeMillis());
                    HealthReader.Update update = HealthReader.readUpdate(getContentResolver(), tree);
                    String access = HealthReader.readNamed(getContentResolver(), tree, HealthReader.ACCESS_FILE);
                    String accessLog = HealthReader.readNamed(getContentResolver(), tree, HealthReader.ACCESS_LOG);
                    healthHandler.post(() -> { showHealth(result); showUpdate(update); showAccess(access, accessLog); });
                });
            } catch (java.util.concurrent.RejectedExecutionException ignored) {
                return;
            }
            healthHandler.postDelayed(this, HEALTH_REFRESH_MS);
        }
    };

    /** The top bar: bridge health, any chatbot page that won't load, and what each chatbot is doing. */
    private void showHealth(BridgeHealth.Result result) {
        if (health == null || destroyed) return;
        long now = System.currentTimeMillis();
        int level = result.level;
        List<String> pageLines = new ArrayList<>();
        int pageLevel = BridgeHealth.GREEN;
        int firstPageProblem = -1;
        for (ChatSlot slot : slots) slot.checkStall(now);
        for (ChatSlot slot : slots) {
            String line = slot.checkPage(now);
            if (line == null) continue;
            pageLines.add(line);
            if (slot.pageNotReadySince == 0) continue;
            if (firstPageProblem < 0) firstPageProblem = pageLines.size() - 1;
            int lineLevel = now - slot.pageNotReadySince > 5 * 60_000L ? BridgeHealth.RED : BridgeHealth.AMBER;
            pageLevel = Math.max(pageLevel, lineLevel);
        }
        String text;
        if (!pageLines.isEmpty() && pageLevel > level) {
            level = pageLevel;
            text = (pageLevel == BridgeHealth.RED ? "🔴 Bridge problem: " : "🟠 Bridge: ") + pageLines.remove(firstPageProblem)
                    + "\n" + String.join("\n", result.lines);
            for (String line : pageLines) text = text + "\n" + line;
        } else {
            text = result.text();
            for (String line : pageLines) text = text + "\n" + line;
        }
        for (ChatSlot slot : slots) {
            JSONObject pacing = pacingState(slot.provider);
            text += "\n" + pacingWindow(slot.provider, pacing, now).text(
                    slot.provider, now, ChatPolicy.ZONE, pacing.optString("paused"));
            String summary = slot.summary();
            if (!summary.isEmpty()) text += " · " + summary;
        }
        health.setText(text);
        health.setBackgroundColor(level == BridgeHealth.RED ? 0xFFB71C1C
                : level == BridgeHealth.AMBER ? 0xFFE65100 : 0xFF1B5E20);
    }

    /** Show the switch, the allowed accounts and the newest access events (runner log + changes made here). */
    private void showAccess(String accessJson, String logText) {
        if (shellToggle == null || destroyed) return;
        allowedAccounts.clear();
        shellEnabled = true;
        accessChanges = new org.json.JSONArray();
        if (accessJson == null) {
            allowedAccounts.add(HealthReader.OWNER_LOGIN);
        } else {
            try {
                org.json.JSONObject json = new org.json.JSONObject(accessJson);
                shellEnabled = json.optBoolean("shell_enabled", true);
                org.json.JSONArray allowed = json.optJSONArray("allowed_authors");
                if (allowed == null) allowedAccounts.add(HealthReader.OWNER_LOGIN);
                else for (int i = 0; i < allowed.length(); i++) allowedAccounts.add(allowed.optString(i));
                org.json.JSONArray changes = json.optJSONArray("changes");
                if (changes != null) accessChanges = changes;
            } catch (Exception e) {
                shellEnabled = false;  // same fail-safe as the runner: unreadable means off
            }
        }
        shellToggle.setText(shellEnabled ? "Bots can use Termux: ON (tap to turn off)" : "Bots can use Termux: OFF (tap to turn on)");
        allowedButton.setText("Allowed accounts: " + (allowedAccounts.isEmpty() ? "none" : String.join(", ", allowedAccounts)) + " (tap to edit)");
        java.util.List<long[]> order = new java.util.ArrayList<>();
        java.util.List<String> lines = new java.util.ArrayList<>();
        java.time.ZoneId zone = java.time.ZoneId.systemDefault();
        if (logText != null) {
            for (String raw : logText.split("\n")) {
                if (raw.trim().isEmpty()) continue;
                try {
                    org.json.JSONObject e = new org.json.JSONObject(raw);
                    long t = (long) (e.optDouble("time", 0) * 1000);
                    String event = e.optString("event", "?");
                    String who = e.optString("author", "?");
                    String text;
                    if ("granted".equals(event)) text = "GRANTED to " + who + " (#" + e.optInt("issue") + "): " + e.optString("why", "");
                    else if ("finished".equals(event)) text = "finished #" + e.optInt("issue") + " for " + who + ": exit " + e.optInt("exit", -1) + ", " + Math.round(e.optDouble("duration_s", 0)) + " s";
                    else if ("refused".equals(event)) text = "REFUSED " + who + " (#" + e.optInt("issue") + "): " + e.optString("reason", "");
                    else text = event + " " + who;
                    order.add(new long[]{t, lines.size()});
                    lines.add(BridgeHealth.CLOCK.format(java.time.Instant.ofEpochMilli(t).atZone(zone)) + " " + text);
                } catch (Exception ignored) {
                    // a half-written line; the next refresh shows it
                }
            }
        }
        for (int i = 0; i < accessChanges.length(); i++) {
            org.json.JSONObject c = accessChanges.optJSONObject(i);
            if (c == null) continue;
            long t = (long) (c.optDouble("time", 0) * 1000);
            order.add(new long[]{t, lines.size()});
            lines.add(BridgeHealth.CLOCK.format(java.time.Instant.ofEpochMilli(t).atZone(zone)) + " " + c.optString("change", ""));
        }
        order.sort((a, b) -> Long.compare(b[0], a[0]));
        StringBuilder b = new StringBuilder("Termux access log (newest first):");
        if (order.isEmpty()) b.append("\nnone yet.");
        for (int i = 0; i < Math.min(8, order.size()); i++) b.append("\n").append(lines.get((int) order.get(i)[1]));
        accessLogView.setText(b.toString());
    }

    private void editAllowedAccounts() {
        android.widget.EditText input = new android.widget.EditText(this);
        input.setText(String.join(", ", allowedAccounts));
        new android.app.AlertDialog.Builder(this)
                .setTitle("GitHub accounts allowed to use Termux")
                .setMessage("Separate accounts with commas. Leave empty to allow no one.")
                .setView(input)
                .setPositiveButton("Save", (d, w) -> {
                    java.util.List<String> accounts = new java.util.ArrayList<>();
                    for (String part : input.getText().toString().split("[,\\s]+")) if (!part.trim().isEmpty()) accounts.add(part.trim());
                    saveAccess(shellEnabled, accounts, "Allowed accounts set in the app to: "
                            + (accounts.isEmpty() ? "none" : String.join(", ", accounts)));
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    /** Write bot-access.json (read by the phone runner before every bot command) and log the change. */
    private void saveAccess(boolean enabled, java.util.List<String> accounts, String change) {
        if (inputTree == null) { showStatus("Choose the shared folder first."); return; }
        Uri tree = inputTree;
        org.json.JSONArray previous = accessChanges;
        healthExecutor.execute(() -> {
            try {
                org.json.JSONObject json = new org.json.JSONObject();
                json.put("schema", 1);
                json.put("shell_enabled", enabled);
                json.put("allowed_authors", new org.json.JSONArray(accounts));
                json.put("updated_at", java.time.OffsetDateTime.now().toString());
                json.put("updated_by", "Folder Agent app");
                org.json.JSONArray changes = new org.json.JSONArray();
                int start = Math.max(0, previous.length() - 19);
                for (int i = start; i < previous.length(); i++) changes.put(previous.opt(i));
                changes.put(new org.json.JSONObject().put("time", System.currentTimeMillis() / 1000.0).put("change", change));
                json.put("changes", changes);
                overwriteFile(tree, HealthReader.ACCESS_FILE, json.toString(2) + "\n");
                WatchService.recordStop(this, change);
                healthHandler.post(() -> showStatus(change + "."));
            } catch (Exception e) {
                healthHandler.post(() -> showStatus("Could not save the Termux access setting: " + e.getClass().getSimpleName()));
            }
        });
    }

    private long installedVersionCode() {
        try {
            android.content.pm.PackageInfo info = getPackageManager().getPackageInfo(getPackageName(), 0);
            return android.os.Build.VERSION.SDK_INT >= 28 ? info.getLongVersionCode() : info.versionCode;
        } catch (Exception e) {
            return Long.MAX_VALUE;
        }
    }

    private void showUpdate(HealthReader.Update update) {
        if (updateButton == null || destroyed) return;
        if (update != null && update.versionCode > installedVersionCode()) {
            pendingUpdate = update;
            updateButton.setText("Install update " + update.versionName);
            updateButton.setVisibility(android.view.View.VISIBLE);
        } else {
            pendingUpdate = null;
            updateButton.setVisibility(android.view.View.GONE);
        }
    }

    /** Check the staged APK against its SHA-256, then hand it to Android's installer. */
    private void installUpdate() {
        HealthReader.Update update = pendingUpdate;
        if (update == null) return;
        if (android.os.Build.VERSION.SDK_INT >= 26 && !getPackageManager().canRequestPackageInstalls()) {
            showStatus("Allow \"Install unknown apps\" for Folder Agent, then go back and tap Install update again.");
            startActivity(new Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:" + getPackageName())));
            return;
        }
        showStatus("Checking the update file…");
        healthExecutor.execute(() -> {
            String actual;
            try {
                actual = HealthReader.fileSha256(getContentResolver(), update.apk);
            } catch (Exception e) {
                actual = "";
            }
            boolean ok = !update.sha256.isEmpty() && update.sha256.equalsIgnoreCase(actual);
            healthHandler.post(() -> {
                if (destroyed) return;
                if (!ok) {
                    WatchService.recordStop(this, "Update " + update.versionName + " failed its SHA-256 check; not installed");
                    showStatus("The update file failed its check, so it was not installed. A new build will replace it.");
                    return;
                }
                WatchService.recordStop(this, "Opening installer for update " + update.versionName);
                startActivity(new Intent(Intent.ACTION_VIEW)
                        .setDataAndType(update.apk, "application/vnd.android.package-archive")
                        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK));
            });
        });
    }

    /** Queue an interrupted request to be sent again at once, in a new chat (no tap needed). */
    private void requeueNow(String hash) {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putString("state_" + hash, "retry_wait")
                .putLong("retry_at_" + hash, System.currentTimeMillis()).apply();
    }

    private void holdActive() {
        for (ChatSlot slot : slots) slot.holdActive();
    }

    @Override protected void onResume() {
        super.onResume();
        inForeground = true;
    }

    @Override protected void onPause() {
        inForeground = false;
        super.onPause();
    }

    @Override protected void onDestroy() {
        if (running || resumeAfterPageLoad) WatchService.recordStop(this, "Activity destroyed; folder service remains independent");
        destroyed = true;
        WatchService.detach(this);
        healthHandler.removeCallbacksAndMessages(null);
        healthExecutor.shutdownNow();
        running = false;
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        for (ChatSlot slot : slots) slot.destroy();
        super.onDestroy();
    }
}
