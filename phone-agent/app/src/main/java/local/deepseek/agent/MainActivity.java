package local.deepseek.agent;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.provider.DocumentsContract;
import android.view.View;
import android.view.WindowManager;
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

public class MainActivity extends Activity {
    private static final int PICK_FOLDER = 1;
    private boolean pageReady;
    // Page watchdog (6 Dec 2026): a network drop left the chatbot page blank and the watcher stuck on
    // "Restoring…" until someone tapped. Now the page reloads by itself and the watcher starts anyway.
    private long pageNotReadySince = 0;
    private long lastPageLoadAt = 0;
    private int pageRetries = 0;
    private String lastPageError = "";
    private static final long PAGE_RETRY_BASE_MS = 15_000L;
    private static final long PAGE_RETRY_MAX_MS = 120_000L;
    private boolean destroyed;
    private static final String PREFS = "agent_state";
    private static final String PROVIDER_DEEPSEEK = "DeepSeek";
    private static final long SEND_BUTTON_POLL_MS = 250;
    private static final long SEND_BUTTON_TIMEOUT_MS = 10000;
    private static final long SUBMIT_VERIFY_POLL_MS = 500;
    private static final long SUBMIT_VERIFY_TIMEOUT_MS = 10000;
    private static final long FALLBACK_VERIFY_TIMEOUT_MS = 6000;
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
    private final Handler handler = new Handler();
    private final Set<String> completed = new HashSet<>();
    private WebView web;
    private TextView status;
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
    private String selectedProvider = PROVIDER_DEEPSEEK;
    private Uri inputTree;
    private Uri outputTree;
    private boolean running = false;
    private boolean busy = false;
    private WatchService.Job active;
    private String baseline = "";
    private String lastCandidate = "";
    private int stableTicks = 0;
    private int responseTicks = 0;
    private int userMessagesBeforeSend = 0;
    private int sendStrategy = 0;
    // Each request starts in a brand-new chat, so the reply read back can only be this request's answer
    // (bridge #46, 4 Dec 2026: an old answer left in the open chat was posted as the reply).
    private WatchService.Job pendingFresh;
    private static final long FRESH_CHAT_SETTLE_MS = 2500;
    private static final long FRESH_CHAT_TIMEOUT_MS = 30000;
    // Bridge #49 (4 Dec): DeepSeek showed the finished answer, but a control matching "stop" never
    // went away, so the app waited 12 minutes and timed out. If the answer text has not changed for
    // about 30 seconds, treat it as finished even when such a control is still on the page.
    private static final int STEADY_ANSWER_TICKS = 25;
    private boolean resumeAfterPageLoad = false;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        selectedProvider = prefs.getString("chatbot_provider", PROVIDER_DEEPSEEK);
        if (!PROVIDER_CLAUDE.equals(selectedProvider) && !PROVIDER_QWEN.equals(selectedProvider)) {
            selectedProvider = PROVIDER_DEEPSEEK;
        }
        String shared = prefs.getString("shared_tree", null);
        if (shared != null) {
            inputTree = Uri.parse(shared);
            outputTree = inputTree;
        }
        completed.addAll(prefs.getStringSet("completed", new HashSet<>()));
        resumeAfterPageLoad = prefs.getBoolean("watching", false) && inputTree != null;
        WatchService.attach(this);
        buildUi();
        healthHandler.post(healthTick);
        web.loadUrl(providerUrl());
        lastPageLoadAt = System.currentTimeMillis();
        if (resumeAfterPageLoad) {
            // Start watching at once: requests simply wait until the page is ready (canAcceptJob).
            resumeAfterPageLoad = false;
            startWatching(true);
        }
        showStatus(resumeAfterPageLoad
                ? "Restoring the saved watcher state…"
                : "Sign in to " + selectedProvider + " in this app. Choose one shared folder for prompts and replies, then tap Start.");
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
        LinearLayout controls = new LinearLayout(this);
        controls.setOrientation(LinearLayout.VERTICAL);
        providerButton = new Button(this); providerButton.setText("Chatbot: " + selectedProvider);
        providerButton.setOnClickListener(v -> chooseProvider());
        Button folder = new Button(this); folder.setText("Choose prompts + replies folder");
        folder.setOnClickListener(v -> pickTree(PICK_FOLDER));
        Button retry = new Button(this); retry.setText("Retry held request(s)");
        retry.setOnClickListener(v -> retryHeld());
        runButton = new Button(this); runButton.setText("Start watching");
        runButton.setOnClickListener(v -> toggleRun());
        status = new TextView(this); status.setPadding(12, 8, 12, 8); status.setTextSize(14);
        health = new TextView(this);
        health.setPadding(24, 16, 24, 16);
        health.setTextSize(15);
        health.setTextColor(0xFFFFFFFF);
        health.setBackgroundColor(0xFF616161);
        health.setText("Checking the bridge…");
        updateButton = new Button(this);
        updateButton.setVisibility(android.view.View.GONE);
        updateButton.setOnClickListener(v -> installUpdate());
        shellToggle = new Button(this);
        shellToggle.setText("Bots can use Termux: checking…");
        shellToggle.setOnClickListener(v -> saveAccess(!shellEnabled, new java.util.ArrayList<>(allowedAccounts),
                "Termux access for bots switched " + (shellEnabled ? "OFF" : "ON") + " in the app"));
        allowedButton = new Button(this);
        allowedButton.setText("Allowed accounts: …");
        allowedButton.setOnClickListener(v -> editAllowedAccounts());
        accessLogView = new TextView(this);
        accessLogView.setPadding(24, 8, 24, 8);
        accessLogView.setTextSize(13);
        accessLogView.setText("Termux access log: none yet.");
        Button reopen = new Button(this);
        reopen.setText("Allow automatic reopening");
        reopen.setOnClickListener(v -> startActivity(new Intent(
                android.provider.Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                Uri.parse("package:" + getPackageName()))));
        controls.addView(health);
        controls.addView(updateButton);
        controls.addView(reopen);
        controls.addView(providerButton); controls.addView(folder); controls.addView(runButton); controls.addView(retry); controls.addView(status);
        controls.addView(shellToggle); controls.addView(allowedButton); controls.addView(accessLogView);
        ScrollView scroller = new ScrollView(this); scroller.addView(controls);
        root.addView(scroller, new LinearLayout.LayoutParams(-1, -2));
        installWebView(root);
        setContentView(root);
    }

    private void installWebView(LinearLayout root) {
        pageReady = false;
        web = new WebView(this);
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
                showStatus(selectedProvider + " page loaded. Sign in here if needed.");
                if (resumeAfterPageLoad) {
                    resumeAfterPageLoad = false;
                    if (!running) startWatching(true);
                }
            }
            @Override public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
                if (view == web) lastPageLoadAt = System.currentTimeMillis();
            }
            @Override public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (view != web || destroyed || request == null || !request.isForMainFrame()) return;
                pageReady = false;
                lastPageError = error == null || error.getDescription() == null ? "" : error.getDescription().toString();
                showStatus(selectedProvider + " page did not load (" + lastPageError + "). Reloading by itself.");
            }
            @Override public boolean onRenderProcessGone(WebView view, android.webkit.RenderProcessGoneDetail detail) {
                if (view != web || destroyed) return true;
                WatchService.recordStop(MainActivity.this, detail.didCrash()
                        ? "WebView renderer crashed" : "Android reclaimed WebView renderer");
                holdActive();
                handler.removeCallbacksAndMessages(null);
                root.removeView(view);
                view.destroy();
                web = null;
                pageReady = false;
                handler.postDelayed(() -> {
                    if (destroyed) return;
                    installWebView(root);
                    web.loadUrl(providerUrl());
                }, 1000);
                showStatus("Reopening chatbot. Any interrupted request is sent again, in a new chat.");
                return true;
            }
        });
        root.addView(web, new LinearLayout.LayoutParams(-1, 0, 1));
    }

    private String newChatUrl() {
        if (PROVIDER_CLAUDE.equals(selectedProvider)) return "https://claude.ai/new";
        if (PROVIDER_QWEN.equals(selectedProvider)) return "https://chat.qwen.ai/";
        return "https://chat.deepseek.com/";
    }

    private String providerUrl() {
        if (PROVIDER_CLAUDE.equals(selectedProvider)) return "https://claude.ai/";
        if (PROVIDER_QWEN.equals(selectedProvider)) return "https://chat.qwen.ai/";
        return "https://chat.deepseek.com/";
    }

    private String signInHint() {
        if (PROVIDER_QWEN.equals(selectedProvider)) {
            return "Opening Qwen. Sign in with email (Google sign-in doesn't work inside apps), "
                    + "pick Qwen4-Max in Qwen's model menu, then tap Start watching.";
        }
        return "Opening " + selectedProvider + ". Sign in, then tap Start watching.";
    }

    private void chooseProvider() {
        if (running || busy) {
            showStatus("Pause watching before switching chatbots.");
            return;
        }
        String[] providers = {PROVIDER_DEEPSEEK, PROVIDER_CLAUDE, PROVIDER_QWEN};
        int selected = PROVIDER_CLAUDE.equals(selectedProvider) ? 1
                : PROVIDER_QWEN.equals(selectedProvider) ? 2 : 0;
        new AlertDialog.Builder(this)
            .setTitle("Choose chatbot")
            .setSingleChoiceItems(providers, selected, (dialog, which) -> {
                selectedProvider = providers[which];
                getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString("chatbot_provider", selectedProvider).apply();
                providerButton.setText("Chatbot: " + selectedProvider);
                if (web != null) { pageReady = false; web.loadUrl(providerUrl()); }
                showStatus(signInHint());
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
        int recovered = recoverInterrupted();
        String again = recovered == 0 ? "" : " " + recovered + " interrupted request(s) will be sent again, each in a new chat.";
        showStatus((restored
                ? "Watcher restored."
                : "Watching for .txt prompts. Keep " + selectedProvider + " signed in. Android will show a watcher notification.")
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
        showStatus("Paused. Any request that was running is sent again, in a new chat, when watching restarts.");
    }

    boolean canAcceptJob() { return running && pageReady && !busy; }
    void acceptJob(WatchService.Job job) {
        if (canAcceptJob()) beginJob(job);
    }

    private final Runnable replyTick = new Runnable() {
        @Override public void run() {
            if (!running || !busy || active == null) return;
            checkReply();
            handler.postDelayed(this, 1200);
        }
    };

    private void beginJob(WatchService.Job job) {
        String currentUrl = web.getUrl();
        if (currentUrl == null || !currentUrl.startsWith(providerUrl())) {
            showStatus("Open " + selectedProvider + " and sign in before starting a request."); return;
        }
        busy = true; active = job; stableTicks = 0; responseTicks = 0; lastCandidate = ""; userMessagesBeforeSend = 0; sendStrategy = 0;
        if (!getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putString("state_" + job.hash, "processing").commit()) {
            busy = false;
            active = null;
            WatchService.recordStop(this, "Processing stopped: could not persist request state");
            showStatus("Could not save request state. Nothing was sent.");
            return;
        }
        handler.removeCallbacks(replyTick);
        showStatus("Opening a new " + selectedProvider + " chat for " + job.name + "…");
        pendingFresh = job;
        pageReady = false;
        web.loadUrl(newChatUrl());
        handler.postDelayed(() -> {
            if (pendingFresh == job && active == job && busy) {
                pendingFresh = null;
                holdForRetry(job, "The new " + selectedProvider + " chat didn't open.");
            }
        }, FRESH_CHAT_TIMEOUT_MS);
    }

    private void startInFreshChat(WatchService.Job job) {
        if (active != job || !busy || web == null) return;
        handler.removeCallbacks(replyTick);
        handler.postDelayed(replyTick, 1200);
        showStatus("Sending: " + job.name);
        web.evaluateJavascript(readAssistantScript(), value -> {
            if (active != job || !busy) return;
            baseline = parseString(value);
            submitJob(job);
        });
    }

    private void submitJob(WatchService.Job job) {
        String script = "(() => {" +
            "const visible=e=>!!(e&&e.getClientRects().length);" +
            "const els=[...document.querySelectorAll('textarea,[contenteditable=true]')].filter(visible);" +
            "const e=els[els.length-1]; if(!e) return 'NO_COMPOSER';" +
            "const p=" + JSONObject.quote(job.prompt) + ";" +
            "if(e.isContentEditable){e.focus();e.textContent=p;}else{const s=Object.getOwnPropertyDescriptor(Object.getPrototypeOf(e),'value')?.set;s?s.call(e,p):e.value=p;}" +
            "e.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertText',data:p}));e.dispatchEvent(new Event('change',{bubbles:true}));" +
            "const userSel='[data-message-role=user],[data-message-author-role=user],[data-role=user],[data-testid=user-message],[class*=user-message],.chat-user';" +
            "const count=[...document.querySelectorAll(userSel)].filter(visible).length;" +
            "return 'FILLED:'+count;})()";
        web.evaluateJavascript(script, value -> {
            if (active != job || !busy) return;
            String result = parseString(value);
            if (result.contains("NO_COMPOSER")) {
                holdForRetry(job, "Couldn't identify " + selectedProvider + "'s prompt box.");
            } else {
                userMessagesBeforeSend = parseUserCount(result);
                waitForSendButton(job, System.currentTimeMillis() + SEND_BUTTON_TIMEOUT_MS);
            }
        });
    }

    private void waitForSendButton(WatchService.Job job, long deadline) {
        if (active != job || !busy) return;
        String script = "(() => {" +
            "const visible=e=>!!(e&&e.getClientRects().length);" +
            "const els=[...document.querySelectorAll('textarea,[contenteditable=true]')].filter(visible);" +
            "const e=els[els.length-1]; if(!e) return 'NO_COMPOSER';" +
            "const composer=e.getBoundingClientRect();" +
            "const skip=x=>{const t=((x.getAttribute('aria-label')||'')+' '+(x.title||'')+' '+(x.innerText||'')+' '+(x.getAttribute('data-testid')||'')).toLowerCase();return /attach|upload|file|paperclip|mic|voice|audio|record|deepthink|deep think|search|think|plus/.test(t)||!!x.querySelector('input[type=file]');};" +
            "const all=[...document.querySelectorAll('button,[role=button],[tabindex=\"0\"]')].filter(x=>visible(x)&&!skip(x));" +
            "const pool=all.filter(x=>x.getBoundingClientRect().top>=composer.top-4); if(!pool.length) return 'NO_SEND_BUTTON';" +
            "pool.sort((a,b)=>{const ra=a.getBoundingClientRect(),rb=b.getBoundingClientRect();return (rb.right-ra.right)||(rb.bottom-ra.bottom);});" +
            "const send=pool[0];" +
            "if(send.disabled||send.getAttribute('aria-disabled')==='true') return 'SEND_DISABLED';" +
            "const desc=(send.getAttribute('aria-label')||send.title||send.innerText||send.getAttribute('data-testid')||'button').replace(/\\s+/g,' ').trim().slice(0,40);" +
            "send.focus();send.click();return 'CLICKED_SEND:'+desc;})()";
        web.evaluateJavascript(script, value -> {
            if (active != job || !busy) return;
            String result = parseString(value);
            if (result.contains("NO_COMPOSER")) {
                holdForRetry(job, "Couldn't identify " + selectedProvider + "'s prompt box.");
            } else if (result.contains("CLICKED_SEND")) {
                String desc = result.contains(":") ? result.substring(result.indexOf(':') + 1) : "send control";
                showStatus("Clicked " + desc + "; checking that " + selectedProvider + " accepted it…");
                verifySubmission(job, System.currentTimeMillis() + SUBMIT_VERIFY_TIMEOUT_MS);
            } else if (System.currentTimeMillis() >= deadline) {
                holdForRetry(job, "Prompt filled, but " + selectedProvider + "'s send button never became enabled; not sent.");
            } else {
                handler.postDelayed(() -> waitForSendButton(job, deadline), SEND_BUTTON_POLL_MS);
            }
        });
    }

    private static int parseUserCount(String result) {
        int colon = result.indexOf(':');
        if (colon < 0) return 0;
        try { return Integer.parseInt(result.substring(colon + 1).trim()); }
        catch (NumberFormatException e) { return 0; }
    }

    private void verifySubmission(WatchService.Job job, long deadline) {
        if (active != job || !busy) return;
        String script = "(() => {const v=e=>!!(e&&e.getClientRects().length);" +
            "const e=[...document.querySelectorAll('textarea,[contenteditable=true]')].filter(v).slice(-1)[0];" +
            "const t=e?(e.isContentEditable?(e.innerText||e.textContent||''):(e.value||'')):'';" +
            "const userSel='[data-message-role=user],[data-message-author-role=user],[data-role=user],[data-testid=user-message],[class*=user-message],.chat-user';" +
            "const count=[...document.querySelectorAll(userSel)].filter(v).length;" +
            "return JSON.stringify({cleared:!t.trim(),count});})()";
        web.evaluateJavascript(script, value -> {
            if (active != job || !busy) return;
            boolean cleared = false;
            int count = userMessagesBeforeSend;
            try {
                JSONObject state = new JSONObject(parseString(value));
                cleared = state.optBoolean("cleared", false);
                count = state.optInt("count", userMessagesBeforeSend);
            } catch (Exception ignored) {}
            if (cleared || count > userMessagesBeforeSend) {
                try {
                    String base = job.name.replaceFirst("(?i)\\.txt$", "");
                    writeAtomically(outputTree, base + "_" + job.hash.substring(0, 8) + ".sent", "sent\n");
                } catch (Exception ignored) {
                    // The poller can also confirm submission when it receives a reply.
                }
                showStatus("Request submitted. Waiting for " + selectedProvider + " to finish…");
            } else if (System.currentTimeMillis() >= deadline) {
                if (sendStrategy < 2) {
                    sendStrategy++;
                    trySubmitFallback(job);
                } else {
                    holdForRetry(job, selectedProvider + " still has the prompt in its box and no new user message appeared; it was not sent.");
                }
            } else {
                handler.postDelayed(() -> verifySubmission(job, deadline), SUBMIT_VERIFY_POLL_MS);
            }
        });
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

    private void checkReply() {
        responseTicks++;
        WatchService.Job job = active;
        if (job == null) return;
        boolean code = isCodeJob(job);
        if (responseTicks > 600) {
            // Every request runs in its own new chat, so sending it again is safe: retry by itself.
            holdForRetry(job, code ? "Incomplete reply: timed out waiting for a complete diff."
                                   : "Timed out waiting for a finished reply.");
            return;
        }
        web.evaluateJavascript(readStateScript(code), value -> {
            if (active != job || !busy) return;
            try {
                String json = parseString(value);
                JSONObject state = new JSONObject(json);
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
                    showStatus("Waiting for " + selectedProvider + "'s reply: "
                            + (fresh ? answer.length() + " characters, unchanged for " + stableTicks + " checks" : "no new answer on the page yet")
                            + (generating ? ", a stop control is showing." : "."));
                }
            } catch (Exception ignored) {}
        });
    }

    private String readAssistantScript() {
        return "(() => {const ss=['[data-message-role=assistant]','[data-message-author-role=assistant]','[data-role=assistant]','[data-testid=chat-message]','.font-claude-response','.ds-markdown','.chat-assistant #response-content-container','.chat-assistant','[class*=markdown]'];" +
            "let a=[];for(const s of ss){a=[...document.querySelectorAll(s)].filter(e=>e.getClientRects().length).map(e=>e.innerText||'').filter(t=>t.trim());if(a.length)break;}" +
            "return JSON.stringify(a.length?a[a.length-1]:'');})()";
    }

    private String readStateScript(boolean code) {
        return "(() => {const ss=['[data-message-role=assistant]','[data-message-author-role=assistant]','[data-role=assistant]','[data-testid=chat-message]','.font-claude-response','.ds-markdown','.chat-assistant #response-content-container','.chat-assistant','[class*=markdown]'];" +
            "let a=[];for(const s of ss){a=[...document.querySelectorAll(s)].filter(e=>e.getClientRects().length).filter(e=>(e.innerText||'').trim());if(a.length)break;}" +
            "const message=a.length?a[a.length-1]:null;const rendered=message?(message.innerText||''):'';let answer=rendered,complete=false;" +
            (code ? PATCH_COMPLETENESS_SCRIPT +
                "const blocks=message?[...message.querySelectorAll('pre')]:[];" +
                "const last=blocks[blocks.length-1];const raw=last?(last.querySelector('code')||last).textContent:'';" +
                "if(raw&&completePatch(raw)){answer=raw;complete=true;}" +
                "else {complete=completePatch(answer);}"
                : "") +
            "const stop=[...document.querySelectorAll('button')].some(b=>b.getClientRects().length&&/stop|停止/i.test((b.getAttribute('aria-label')||'')+' '+(b.title||'')+' '+(b.innerText||'')));" +
            "return JSON.stringify({answer,rendered,completePatch:complete,generating:stop});})()";
    }

    private void finishJob(String answer) {
        WatchService.Job done = active;
        if (done == null) return;
        try {
            String base = done.name.replaceFirst("(?i)\\.txt$", "");
            String outputName = base + "_" + done.hash.substring(0, 8) + ".response.txt";
            writeAtomically(outputTree, outputName, answer);
            completed.add(done.hash);
            getSharedPreferences(PREFS, MODE_PRIVATE).edit().putStringSet("completed", new HashSet<>(completed)).putString("state_" + done.hash, "done").apply();
            busy = false; active = null; baseline = "";
            showStatus("Saved reply for " + done.name + " as " + outputName);
        } catch (Exception e) { holdUncertain("Reply was read, but output write failed: " + e.getMessage()); }
    }

    /**
     * The click did not submit. Try the Enter key, then a real tap at the send button's centre,
     * checking after each one. Only after both fail is the request held for an automatic retry.
     */
    private void trySubmitFallback(WatchService.Job job) {
        if (active != job || !busy) return;
        String script = "(() => {" +
            "const visible=e=>!!(e&&e.getClientRects().length);" +
            "const els=[...document.querySelectorAll('textarea,[contenteditable=true]')].filter(visible);" +
            "const e=els[els.length-1]; if(!e) return 'NO_COMPOSER';" +
            "if(" + sendStrategy + "===1){e.focus();" +
            "for(const t of ['keydown','keypress','keyup'])e.dispatchEvent(new KeyboardEvent(t,{key:'Enter',code:'Enter',keyCode:13,which:13,bubbles:true,cancelable:true}));" +
            "return 'ENTER';}" +
            "const composer=e.getBoundingClientRect();" +
            "const skip=x=>{const t=((x.getAttribute('aria-label')||'')+' '+(x.title||'')+' '+(x.innerText||'')+' '+(x.getAttribute('data-testid')||'')).toLowerCase();return /attach|upload|file|paperclip|mic|voice|audio|record|deepthink|deep think|search|think|plus/.test(t)||!!x.querySelector('input[type=file]');};" +
            "const pool=[...document.querySelectorAll('button,[role=button],[tabindex=\"0\"]')].filter(x=>visible(x)&&!skip(x)&&x.getBoundingClientRect().top>=composer.top-4);" +
            "if(!pool.length) return 'NO_SEND_BUTTON';" +
            "pool.sort((a,b)=>{const ra=a.getBoundingClientRect(),rb=b.getBoundingClientRect();return (rb.right-ra.right)||(rb.bottom-ra.bottom);});" +
            "const r=pool[0].getBoundingClientRect();const x=r.left+r.width/2,y=r.top+r.height/2;" +
            "const t=document.elementFromPoint(x,y)||pool[0];" +
            "const o={bubbles:true,cancelable:true,clientX:x,clientY:y,view:window};" +
            "t.dispatchEvent(new PointerEvent('pointerdown',o));t.dispatchEvent(new MouseEvent('mousedown',o));" +
            "t.dispatchEvent(new PointerEvent('pointerup',o));t.dispatchEvent(new MouseEvent('mouseup',o));" +
            "t.dispatchEvent(new MouseEvent('click',o));return 'POINT_CLICK';})()";
        web.evaluateJavascript(script, value -> {
            if (active != job || !busy) return;
            String result = parseString(value);
            if (result.contains("NO_COMPOSER")) {
                holdForRetry(job, "Couldn't identify " + selectedProvider + "'s prompt box.");
                return;
            }
            showStatus("Send not accepted yet; trying " + (sendStrategy == 1 ? "the Enter key" : "a direct tap") + "…");
            verifySubmission(job, System.currentTimeMillis() + FALLBACK_VERIFY_TIMEOUT_MS);
        });
    }

    /** Hold a request that was not sent, and schedule its next automatic attempt. */
    private void holdForRetry(WatchService.Job job, String reason) {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        int tries = prefs.getInt("retries_" + job.hash, 0);
        busy = false; active = null;
        if (tries < AUTO_RETRY_DELAYS_MS.length) {
            long delay = AUTO_RETRY_DELAYS_MS[tries];
            prefs.edit().putInt("retries_" + job.hash, tries + 1)
                    .putLong("retry_at_" + job.hash, System.currentTimeMillis() + delay)
                    .putString("state_" + job.hash, "retry_wait").apply();
            showStatus(reason + " Trying again by itself in " + (delay / 60000) + " min (attempt "
                    + (tries + 2) + " of " + (AUTO_RETRY_DELAYS_MS.length + 1) + ").");
        } else if (tries < AUTO_RETRY_DELAYS_MS.length + SLOW_RETRY_LIMIT) {
            if (tries == AUTO_RETRY_DELAYS_MS.length) {
                String base = job.name.replaceFirst("(?i)\\.txt$", "");
                try {
                    writeAtomically(outputTree, base + "_" + job.hash.substring(0, 8) + ".failed",
                            "failed after " + (tries + 1) + " attempts: " + reason + "\n");
                } catch (Exception ignored) {
                    // The health bar and status line still show the problem on the phone.
                }
            }
            prefs.edit().putInt("retries_" + job.hash, tries + 1)
                    .putLong("retry_at_" + job.hash, System.currentTimeMillis() + SLOW_RETRY_MS)
                    .putString("state_" + job.hash, "retry_wait").apply();
            showStatus(reason + " Reported to GitHub; still trying by itself every 30 min.");
        } else {
            mark(job.hash, "uncertain");
            showStatus(reason + " Gave up after about a day of automatic retries.");
        }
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
            if (!key.startsWith("state_") || !("processing".equals(value) || "uncertain".equals(value))) continue;
            String hash = key.substring("state_".length());
            if (busy && active != null && hash.equals(active.hash)) continue;
            edit.putString(key, "retry_wait").putLong("retry_at_" + hash, now);
            count++;
        }
        if (count > 0) edit.apply();
        return count;
    }

    private void holdUncertain(String message) {
        if (active != null) { holdForRetry(active, message); return; }
        busy = false; showStatus(message);
    }

    private void mark(String hash, String state) {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString("state_" + hash, state).apply();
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
                if (busy && active != null && hash.equals(active.hash)) continue;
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

    private void showStatus(String text) { if (status != null) status.setText(text); }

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

    private void showHealth(BridgeHealth.Result result) {
        if (health == null || destroyed) return;
        long now = System.currentTimeMillis();
        String pageLine = checkPage(now);
        int level = result.level;
        String text = result.text();
        if (pageLine != null) {
            int pageLevel = now - pageNotReadySince > 5 * 60_000L ? BridgeHealth.RED : BridgeHealth.AMBER;
            if (pageLevel > level) {
                level = pageLevel;
                text = (pageLevel == BridgeHealth.RED ? "🔴 Bridge problem: " : "🟠 Bridge: ") + pageLine
                        + "\n" + String.join("\n", result.lines);
            } else {
                text = text + "\n" + pageLine;
            }
        }
        health.setText(text);
        health.setBackgroundColor(level == BridgeHealth.RED ? 0xFFB71C1C
                : level == BridgeHealth.AMBER ? 0xFFE65100 : 0xFF1B5E20);
    }

    /**
     * Page watchdog, run with each health refresh: if the chatbot page is not ready while no request is
     * running, reload it with growing gaps (15 s, 30 s, 60 s, then every 2 min). Returns a line for the
     * health bar once the page has been missing for a minute, else null.
     */
    private String checkPage(long now) {
        if (busy || pendingFresh != null || (web != null && pageReady)) {
            pageNotReadySince = 0;
            return null;
        }
        if (pageNotReadySince == 0) pageNotReadySince = now;
        long wait = Math.min(PAGE_RETRY_MAX_MS, PAGE_RETRY_BASE_MS << Math.min(pageRetries, 4));
        if (web != null && now - lastPageLoadAt >= wait) {
            pageRetries++;
            lastPageLoadAt = now;
            WatchService.recordStop(this, "Chatbot page not ready; reload " + pageRetries
                    + (lastPageError.isEmpty() ? "" : " after: " + lastPageError));
            web.loadUrl(providerUrl());
        }
        if (now - pageNotReadySince < 60_000L) return null;
        return selectedProvider + " page not loaded for " + BridgeHealth.ago(now - pageNotReadySince)
                + "; reloading by itself (try " + pageRetries + ")"
                + (lastPageError.isEmpty() ? "" : ". Last error: " + lastPageError) + ".";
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
        // Each request runs in its own new chat, so an interrupted one is safe to send again.
        if (active != null && busy) requeueNow(active.hash);
        busy = false;
        active = null;
        handler.removeCallbacks(replyTick);
    }

    @Override protected void onDestroy() {
        if (running || resumeAfterPageLoad) WatchService.recordStop(this, "Activity destroyed; folder service remains independent");
        destroyed = true;
        WatchService.detach(this);
        holdActive();
        handler.removeCallbacksAndMessages(null);
        healthHandler.removeCallbacksAndMessages(null);
        healthExecutor.shutdownNow();
        running = false;
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if (web != null) { web.stopLoading(); web.destroy(); }
        super.onDestroy();
    }
}
