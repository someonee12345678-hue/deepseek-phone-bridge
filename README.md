# DeepSeek Phone GitHub Bridge

Small Termux poller that connects a private GitHub Issues queue to the existing
DeepSeek Folder Agent. It places approved prompt text into the local
`code_requests` folder, watches for the app's `.response.txt` output, and posts
the reply to the matching issue. It never executes text from an issue.

## What it needs

- A dedicated **private** GitHub repository, for example
  `someonee12345678-hue/deepseek-phone-bridge`.
- Termux `gh` authenticated on the phone as the repository owner. This is a
  separate login from the phone's Codex CLI login and from ChatGPT's GitHub
  connector. The token stays in `gh`'s local credential store; it is not in
  this script or a GitHub file.
- DeepSeek Folder Agent open and **Start watching** active.

The bridge checks repository visibility and signed-in account before processing
anything. It accepts only open issues whose title begins `[DeepSeek]`, whose
author is the configured owner, and whose body starts with the protocol below.

## Termux setup

In Termux, install GitHub CLI and Python:

```sh
pkg install gh python
```

Sign in to GitHub from Termux. This is separate from Codex login. The CLI may
offer a browser-based sign-in; complete it on your phone and keep any code
private:

```sh
gh auth login
```

Then clone this private repository:

```sh
gh repo clone someonee12345678-hue/deepseek-phone-bridge ~/deepseek-github-bridge
```

Run the bridge with the private repo name:

```sh
python ~/deepseek-github-bridge/bridge.py \
  --repo someonee12345678-hue/deepseek-phone-bridge \
  --owner someonee12345678-hue
```

Keep the Termux process running and leave DeepSeek Folder Agent open with
watching enabled. The script polls every 20 seconds. By default, it uses one
folder, `~/storage/shared/code_requests`, for prompts and replies. Reply files
end in `.response.txt`, which the app skips when scanning. You can pass
`--output` to use a separate reply folder. `--once` performs one poll and may
place a matching prompt into the watched folder or post a ready reply.

## Submit a prompt from ChatGPT

Create an issue in the private bridge repository:

- Title starts with `[DeepSeek]`, for example `[DeepSeek] fictional story check`.
- Body has exactly this header, a blank line, and the prompt:

```text
DEEPSEEK-PHONE-BRIDGE/1

PROMPT:
Write a short story about a robot named Pip finding a blue umbrella on Mars. Give it a title.
```

The phone poller writes `gh-issue-N.txt` to `code_requests`. The app sends it
to DeepSeek and saves the response beside the prompt in `code_requests`. The poller posts that
response as a comment containing a unique marker, then closes the issue. It
keeps local inputs/outputs and a private state file so interrupted polls do
not overwrite requests or post duplicate replies.

## Automated code requests

For text-only requests, keep the title prefix `[DeepSeek]`. For code changes,
use `[DeepSeek-Code]`; the bridge will ask DeepSeek for one fenced unified
diff, validate it, apply it on a new branch in the configured local checkout,
commit and push that branch, and open a **draft** pull request. It closes the
issue only after the draft PR is created. It does not run chatbot-provided
commands, run tests, or merge the PR.

The target project must already be cloned in Termux, have a GitHub `origin`,
be on its default branch, and have a clean worktree. Start the bridge with
`--code-repo` pointing to that clone:

```sh
python ~/deepseek-github-bridge/bridge.py \
  --repo someonee12345678-hue/deepseek-phone-bridge \
  --owner someonee12345678-hue \
  --code-repo ~/path/to/your/project
```

Use a title beginning with `[DeepSeek-Code]`, such as `[DeepSeek-Code] add hello.py`. Its body is:

```text
DEEPSEEK-PHONE-BRIDGE/1

PROMPT:
Add a small Python program named hello.py that prints Hello from my phone.
```

The bridge adds the diff-only output instruction. It saves the app's reply in
the shared request folder, validates the patch, and opens a draft PR for review.
A clean, current checkout and GitHub CLI write access to the target repository
are required. If patch validation or PR creation fails, the issue stays open
and the error is printed in Termux.

For manual patch review without creating a PR, use `patch_apply.py`. Its
default mode validates only. The `--apply --branch codex/<name>` options apply
the patch on a new branch without committing, pushing, or running code.

## Safety and limitations

- Never use a public repository for prompts or replies. The poller exits if
  GitHub reports that the repo is not private.
- Only owner-authored, protocol-shaped issues are accepted. Issue text is sent
  to DeepSeek as plain text and is never executed by Termux.
- If the app is paused, the prompt waits in `code_requests`; the bridge does
  not start the app or tap its controls.
- If the phone loses network, the poller reports the error and retries on the
  next interval. If it is killed by Android, start it again in Termux.
- This is a foreground Termux poller, not a guaranteed Android background
  service. Android may stop it; keep Termux available and the DeepSeek app
  active while using the bridge.
- The bridge only posts a result after the app has created its response file.
  If no response file appears, inspect the app status and `code_output` before
  retrying to avoid duplicate DeepSeek requests.

## ChatGPT request path

After the private repo is created and available to the connected GitHub
connector, ChatGPT can create a protocol-shaped issue and later read the reply
comment. ChatGPT's connector access does not provide a shell on the phone; the
Termux poller is the transport between GitHub and the local Android app.
