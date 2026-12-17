# Phone Chat GitHub Bridge

This project connects a private GitHub Issues queue to a phone folder agent. The Android app can open either Claude or DeepSeek in its WebView, send prompts from one shared folder, and save replies back beside them. Termux moves requests and replies between GitHub and the phone. No chatbot API key is used.

## What must be running

- A private bridge repository, such as `someonee12345678-hue/deepseek-phone-bridge`.
- Termux with `gh` authenticated as the allowed issue owner and Python installed.
- The Android Chatbot Folder Agent open, signed in to the selected chatbot, and watching the shared prompts/replies folder. Version 0.4.11 adds a foreground watcher notification and restores the saved watch state when the app is reopened.
- DeepSeek code requests use one managed checkout per approved target. Claude code requests still use `--code-repo`.

The bridge only accepts owner-authored issues in its protocol. It does not execute issue text or chatbot output as shell commands.

## Chatbot choices

In the Android app, tap **Chatbot** and pick DeepSeek, Claude or Qwen to choose a provider. The choice is saved on the phone. Sign in to that chatbot in the WebView, choose the shared folder once, and start watching.

**Code replies are edit blocks (9 Dec 2026).** Code jobs ask the chatbot for `FILE:` + `<<<<<<< SEARCH` / `=======` / `>>>>>>> REPLACE` blocks instead of a unified diff. `patch_apply.py` matches each SEARCH text in the pinned file (exactly, or ignoring trailing spaces) and turns the blocks into a normal Git diff, so all the usual checks still run. Diff replies still work. If a reply can't be applied and nothing was committed, the bridge sends it back to the chatbot with the reason, up to 2 times, and then holds it for a person. It no longer loops in "Recovery held".

**Compact screen (0.5.8, 9 Dec 2026).** Only the top bar, one row (View / Start or Pause / More ▾) and a short status line stay on screen; the chatbot pages get the rest. Chatbot choices, the folder, retrying held requests, the Termux switch, allowed accounts, the access log and automatic reopening are in **More ▾**.

**Two chatbots at once (0.5.6, 9 Dec 2026).** Tap **Second chatbot (same time)** and pick Qwen (or another chatbot). Both pages run side by side, each with its own request; one shared folder. Each prompt goes to the chatbot named in its `PHONE-CHAT-PROVIDER` line; a prompt with no such line goes to the first chatbot. **View: both / DeepSeek / Qwen** only changes sizes, so neither page is paused while you look at the other. The green/amber/red bar at the top shows a 💬 line for each chatbot: ready, working on which request, or page loading. You can add or remove the second chatbot at any time (0.5.7); the first chatbot can be changed whenever it is not in the middle of a request.

**Qwen (added in 0.5.5, 9 Dec 2026).** Sign in with email; Google sign-in does not work inside an app's WebView. The app picks the model by itself (0.5.9): before each job it reads the account's model list from Qwen's `/api/models`, takes the newest text model (highest Qwen version, Max first, so Qwen4-Max when offered), checks the model shown in the new chat and switches to it in Qwen's model menu if the chat opened with another one. If it can't switch, the job is held and retried, never answered by a weaker model; the hold reason names the model Qwen showed and any notice it gave. If no model name can be read on the page at all, it sends anyway rather than blocking every job. 0.6.0: 0.5.9 read the model but its single menu click didn't switch it, so the switch now makes three menu tries with different click styles (mouse press and click, plain click, touch press and Enter), then one reopen with the model preselected (it rewrites Qwen's saved model choice in the page's local storage and opens `/?models=<id>`), and only then holds. Each try is noted (what it clicked, which model names the menu showed), and the note goes to GitHub with the hold reason. A held request whose reason changes is reported again, so a new reason never stays on the phone only. 0.6.1: Qwen's `/api/models` listed only Qwen3.7-Plus and Qwen3.8-Max, so a Qwen4 entry shown only in Qwen's own menu was never a target. Every 6 hours, before a job, the app now opens Qwen's model menu (tapping "More models" if there is one), writes down every model name it shows, and closes it; the target is the newest model across both lists (Qwen4 when the menu offers it). The switch also taps "More models" before picking. 0.6.2: a page load puts Qwen back on its default model, so Qwen jobs no longer reload the page. Each one starts with Qwen's own new-chat button (or uses the page as it is when it is already an empty chat), so the model picked stays picked; only when the button is missing or the chat isn't empty afterwards does the app load a new page, and the model check then switches back before anything is sent. 0.6.3: the app never moves Qwen off a model at least as new as its target, so a model picked by hand (Qwen4) stays; that model is remembered on the phone, and when Qwen falls back to a lower model the app switches back to it. 0.6.4: Qwen's new-chat page can show more than one prompt box, each with its own send control (`.message-input-right-button-send`, `.chat-prompt-send-button`, `button.send-button`). The app clicked the last send control on the page, which wasn't always the one for the box it filled, so jobs held with "still has the prompt in its box". For Qwen it now clicks the send control next to the filled box first (the nearest one up through the box's parents), and the tap and Enter fallbacks use the same control. DeepSeek is unchanged. 0.6.5 fixes the model choice (Micah, 9 Dec 18:57: "Qwen keeps switching to cheaper model"). 0.6.3 ranked models by version number only, so a newer but cheaper model (for example a Qwen4.1 Flash in the menu) beat Qwen4-Max, and a cheaper model of the same version (Qwen4-Plus) counted as good enough and was even remembered as the pick. Now models rank by major version, then tier (Max, then Plus, then plain, then Turbo/Flash/Lite/Mini/Coder), then minor version. Before each job, before the new chat, the app reads the model on the page; if the app didn't set it, it was picked by hand and becomes the pick, unless it's lower than the current pick (or, with no pick yet, than the best model Qwen's menu offers), so Qwen's own fallback is never taken for a hand pick. With a pick set, the app switches back to exactly that model, and if it can't read which model Qwen is on it holds the job instead of letting a cheaper one answer. Picks saved by 0.6.3 are cleared once. Use `[Qwen]` for text issues and `[Qwen-Code]` for code issues (same managed checkouts as DeepSeek), or `PROVIDER: Qwen` in a universal job. Code and made-up data only, never case text. Qwen's terms (as quoted in Opencode- research #272) forbid bots and automated access, so a Qwen account driven by this app may be limited or closed; use a Qwen account that nothing else depends on. 0.5.9 also uses Qwen's own composer (`textarea.message-input-textarea`) and send button (`.message-input-right-button-send`, which appears only after the page registers text); if the button doesn't appear within 3 seconds it types the prompt in through the editor and waits again. When a Qwen send fails, the reason reported on GitHub ends with a short page description (element types and classes, and any notice Qwen shows; never the prompt).

**0.7.3 (11 Dec 2026): Qwen stays on Qwen4-Max.** Micah, 11 Dec: "Qwen keeps changing to cheaper model make sure it stays on qwen4". Qwen opens every chat on its own default (Qwen3.7-Plus), and every earlier fix tried to win that back by clicking Qwen's model menu, which kept failing (issue #116 showed "Restore model Qwen4-Max: still different" every 20 seconds on 0.6.9). The pick is now fixed in code as `QwenPin.REQUIRED` = Qwen4-Max, and a guard on the Qwen page checks the request itself: it reads the `model`/`models` fields of Qwen's chat requests and sets any other model to Qwen4-Max's id from the account's own `/api/models` list before the request leaves the phone. If it can't find that id, can't read the request, or the request names no model, the job is held and nothing is sent. A reply is used only when the guard saw the request go out on Qwen4-Max. On HTTP 402/403/429 or a limit answer, the guard stops every Qwen request and the app pauses until the Owner resumes it; it never works around a limit and never drops to a cheaper model. `qwen-diagnostics.json` now has `pin`, `pin_status` and `guard` (no prompt text). The menu restore still runs between jobs, but a job no longer waits on it. `test_qwen_pin.py` (Java and JS guard tests) fails if the pin ever changes from Qwen4-Max, and AGENTS.md rule 6 says not to change it without the Owner's own yes.

**0.7.0.** Folder Agent restores a saved Qwen model from the current model menu, including entries in scroll lists and under **More models**. The `model_menu` snapshot in `qwen-diagnostics.json` shows up to 30 visible menu items with their labels, accessibility states and disabled or locked indicators, plus nearby menu notices and tooltips. The bridge includes the snapshot in its diagnostics comment on issue #116. If Qwen marks the pick unavailable or reports a usage limit, Folder Agent records the reason, pauses restores for 30 minutes and holds jobs for that pick.

**0.6.9.** Folder Agent pauses automatic chatbot reloads for three minutes after a touch or keystroke and gives sign-in pages ten minutes of inactivity before normal retry rules resume.

**0.6.8.** Folder Agent can track Qwen’s icon-only mode using a stable key derived from the control’s attributes and icon classes. At the start of each job it opens and closes the mode menu, recording the available options and their selected state in `qwen-diagnostics.json` under `mode_options`. The diagnostics also include short attribute and icon-class details for the mode controls. A mode change observed within 15 seconds of a touch becomes your saved pick. The app checks the mode between jobs and restores it at job start if Qwen changed it, with up to three attempts in ten minutes.

**0.6.7.** Folder Agent remembers the Qwen model and mode you select and checks both between jobs. If Qwen changes either on its own, the app logs the change and makes up to three restore attempts per setting in ten minutes. It records unreadable labels and restore results in **More ▾ → Qwen model log** and writes `qwen-diagnostics.json` beside `bridge-status.json`. The Termux bridge checks for changes every ten minutes and updates one redacted comment on the open GitHub issue **Folder Agent diagnostics (auto)** so the builder can inspect the selectors and recent events.

**0.6.6.** Qwen checks its model every 20 seconds between jobs when the page is ready and you are not using it. It keeps a model at least as high-ranked as your pick and switches back from a lower one, with up to three recovery attempts in ten minutes. The status bar shows your pick. More ▾ → Qwen model log shows the last ten changes and whether Qwen displayed a notice. If a notice signals a usage limit, the status bar shows when the app will try your pick again after a 30-minute pause.

The selectors for the two chat sites can change over time. If the app cannot identify the composer, send control, or finished answer, it holds the request instead of silently resending it. Claude support must still be confirmed on the target phone after building and installing this version.

**apccs jobs when Codex is out (17 Dec 2026).** Micah turned OpenCode off; the Folder Agent is now Codex's backup. `apccs_relay.py` runs inside the bridge (every 5 minutes, with the phone's own GitHub sign-in, no new key). It takes the oldest apccs job labelled `muse-lane` (what Codex CI puts on a job when Codex is out of usage), checks it can go to DeepSeek, and opens one `[Builder-Code]` job here for it. The apccs job gets `folder-agent-taken`; when the bridge opens the draft pull request, the relay posts its link on the apccs job. A job it can't do gets `folder-agent-held` and keeps `muse-lane`, so Codex takes it after its reset: legal wording (never sent to DeepSeek or any other chatbot), a `.github/` file, a research job, no files named in backticks, more than 32 files, over 36,000 characters, or a bridge job that failed or gave no result in a day. One apccs job at a time; the usual pacing decides when DeepSeek is sent anything. Chatbot text never goes to the public apccs repository, only the pull request link or a fixed reason. Qwen isn't used for these until its terms are read.

## Termux setup

Install the tools and sign in to GitHub:

```sh
pkg install gh python
gh auth login
```

Clone the private bridge repository:

```sh
gh repo clone someonee12345678-hue/deepseek-phone-bridge ~/deepseek-github-bridge
```

Run the text bridge:

```sh
python ~/deepseek-github-bridge/bridge.py \
  --repo someonee12345678-hue/deepseek-phone-bridge \
  --owner someonee12345678-hue
```

For Claude code requests, clone the target project separately, keep it clean on its default branch, and pass that path:

```sh
python ~/deepseek-github-bridge/bridge.py \
  --repo someonee12345678-hue/deepseek-phone-bridge \
  --owner someonee12345678-hue \
  --code-repo ~/path/to/target-project
```

The poller checks every 20 seconds. `--once` performs one poll. Keep the phone app open and watching; Android may stop the Termux process in the background.

## Create a request

Create an issue in the private bridge repository with this body:

```text
DEEPSEEK-PHONE-BRIDGE/1

PROMPT:
Write a short fictional story about a robot finding an umbrella.
```

Use one of these title prefixes:

- `[Claude]` — Claude text reply.
- `[Claude-Code]` — Claude code patch.
- `[DeepSeek]` and `[DeepSeek-Code]` remain supported for older requests and installs.

The bridge removes the trailing “Generated by Claude Code” footer from issue bodies before dispatching prompts.

The bridge writes a provider marker into each prompt. The Android app checks it before sending; if Claude is selected for a DeepSeek issue, or the reverse, it holds the prompt and displays the required provider. The issue author must be the configured owner.

## Code request behavior

For a `[Claude-Code]` issue, the bridge adds an instruction asking the selected chatbot for one fenced unified diff. It validates that diff, applies it on a dedicated local branch in the separate `--code-repo` checkout, commits and pushes the branch, and opens a **draft pull request** in the target repository. It never runs chatbot-provided commands, runs tests, or merges the PR. Review the diff and test the project separately before merging.

If validation, commit, push, or PR creation fails, the issue stays open and the patch is held for review. The target clone must be on its default branch and have no local changes. Configure a Git author name and email in that clone before the first code request.

## Safety and recovery

- Keep the bridge repository private: it carries prompts and replies.
- Issue text is passed as plain text to the selected chat site; it is not executed.
- If the app is paused, prompts wait in the shared folder. The bridge does not open the app or tap controls.
- The app-side foreground service improves survival while it is backgrounded. If Android kills the app process, tap its watcher notification to reopen the WebView; saved watching state resumes after the provider page loads. Force-stop or reboot still requires opening the app again. This is best-effort UI automation, not a guaranteed 24/7 service.
- **Health bar (0.5.0).** The worker writes `bridge-status.json` into the shared folder after every GitHub check (every 20 s; up to 5 min when GitHub fails). The app turns that into a bar at the top of its screen and into its watcher notification:
  - 🔴 red when the worker can't reach GitHub (2 failed checks in a row), has written no heartbeat for 7 minutes, the app is paused, or a request is stuck; a separate alert pops up once each time it turns red;
  - 🟠 amber for a single failed check, a held request waiting for its automatic retry, or a request not started after 2 minutes;
  - 🟢 green otherwise.
- **No taps needed (0.5.0).** An interrupted request (app closed, updated or crashed) is sent again by itself in a new chat. After the 1/3/10-minute retries it is reported to GitHub once, then retried every 30 minutes for about a day. Watching resumes by itself after a phone restart or an app update if it was on before.
- Every line in `~/bridge.log` starts with the local time.
- **Termux access for bots (0.5.3).** These controls sit on the app's screen, with no shell commands needed:
  - **Bots can use Termux: ON/OFF**, a toggle;
  - **Allowed accounts**, which you edit with a tap.
  The app saves both to `bot-access.json` in the shared folder. The phone runner reads that file before every bot command (Opencode- #195).
  - The screen shows the **Termux access log**: every time a bot is granted or refused access, with its stated reason and the result, plus every change you made to the switch or the accounts.
  - A notification pops up each time a bot is granted access.
- **Install update button (0.5.2).** After each APK build, the worker also puts the APK and `folder-agent-update.json` (version and SHA-256) into the shared folder. When that version is newer than the installed app, the Folder Agent shows **Install update <version>**. Tapping it checks the SHA-256, then opens Android's installer, so it's one tap plus Install. The first time, Android asks to allow "Install unknown apps" for Folder Agent.
- The response file ends in `.response.txt`; the phone app skips it when scanning for new prompts.
- ChatGPT or Claude can create/read issue requests through their GitHub integrations, but neither has direct access to the phone's Termux process. Termux is the local transport.

## Building the Android app on Termux

From the cloned bridge repository:

```sh
bash ~/deepseek-github-bridge/phone-agent/build-on-termux.sh
```

The APK keeps the existing Android application ID so it can install as an update. Claude sign-in and response extraction need a phone-side check after install; this repository change alone cannot verify the live Claude web UI.

## DeepSeek code requests (0.4.9)

Use the updated Termux poller and Android app. Title the private queue issue
`[DeepSeek-Code] Short description`. Put routing lines before `PROMPT:`:

```text
DEEPSEEK-PHONE-BRIDGE/1
TARGET: someonee12345678-hue/apccs
FILES: examples/sample.py, examples/new_sample.py

PROMPT:
Describe the specific change here.
```

Allowed targets under `someonee12345678-hue` are `apccs`, `uclrcde`,
`omniguide`, and `corolla-obd`. Missing or invalid targets are refused.
The poller clones each target on first use under `~/.phone-bridge-checkouts`
(override with `--checkouts`) and fast-forwards a clean default branch before
preparing a job. Configure a Git author for commits.

List up to 32 distinct comma-separated paths. The poller reads only regular
tracked UTF-8 text from the pinned Git commit, marks absent paths as NEW,
and refuses context over 48,000 UTF-8 bytes including JSON framing. Listed
content is sent to DeepSeek. Keep credentials and private case data out of
requests and listed files.

The patch goes to `deepseek/<issue-number>` and a PR in the selected target.
The PR links back to the queue issue. It is a draft by default. Add
`READY: yes` before `PROMPT:` to request a review-ready PR. The target's
existing checks and merge rules then apply. Job updates go to the originating
queue issue. Edit routing before pickup; use a new issue if routing needs to
change after pickup.

## Owner-requested APK builds

The private `someonee12345678-hue/phone-bridge-smoke-test` repository is an
isolated test target. Use exactly `FILES: README.md, bridge-smoke-proof.txt`
and omit `READY:`. Its draft may only add the synthetic proof file.

After a successful manual Termux setup build, start the poller from the reviewed bridge checkout with `--enable-apk-build`. Use one poller per state file. The local checkout revision is approved when the worker starts. Queue jobs cannot select a revision, command, path, or another repository.

In the private queue, an owner-authored issue titled exactly `[Build-APK]` with body `PHONE-BRIDGE-BUILD-APK/1` builds that revision. The worker posts the result, Downloads filename, source commit and checksum. Build logs stay on the phone. The installer is opened by the Owner after checking the receipt. APK signature verification does not check compatibility with an existing install.

Interrupted jobs are held. Check the receipt, Downloads, and local log before requesting another build. The app watcher is not needed for APK builds; Termux must stay running. To disable the lane, restart the poller without the flag.

## Universal bot job envelope

Any bot that has write access to this private queue can submit a provider-neutral
job. The sender is not restricted to Claude or DeepSeek. The provider field below
selects the phone-side chat site; the current app supports Claude and DeepSeek.
The bridge checks non-owner issue authors against GitHub's repository permission
endpoint and accepts only write, maintain, or admin access. Permission lookup
failure is refused.

Text request title: `[Builder-Text] Short description`

```text
UNIVERSAL-BUILDER-JOB/1
TASK: text
PROVIDER: DeepSeek

PROMPT:
Use fictional data only.
```

Code request title: `[Builder-Code] Short description`

```text
UNIVERSAL-BUILDER-JOB/1
TASK: code
PROVIDER: Claude
TARGET: someonee12345678-hue/apccs
FILES: examples/sample.py, examples/new_sample.py
READY: no

PROMPT:
Make only the described change using synthetic data.
```

The code title and TASK must agree. Code jobs require one approved TARGET and
one to 32 safe relative FILES paths. READY is optional and accepts only `yes` or
`no`. Text jobs cannot include TARGET, FILES, or READY. Duplicate or unknown
routing headers, unsupported providers, unsafe paths, empty prompts, and common
credential markers are refused. The worker never runs prompt text as a command.

This shared issue contract lets a future GitHub Actions, Linux, or Android worker
consume the same job without depending on Termux-specific paths or commands.
Only the existing phone worker is implemented here; other worker adapters must
be built and tested separately. Ordinary bot-to-repository work can also be
submitted directly as a pull request without using the phone worker.
