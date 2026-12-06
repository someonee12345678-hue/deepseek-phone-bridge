# DeepSeek Folder Agent for Android

This is an Android app project, not the old Termux/ADB script. It embeds Android's built-in WebView in its own app window, keeps its own DeepSeek sign-in/session data separate from Chrome and Firefox, reads the page DOM from inside that WebView, and uses Android's folder picker for one shared prompt-and-reply folder. I chose WebView over bundling GeckoView to keep the app smaller and the build simpler; Android updates its WebView component separately from Chrome's browsing data. It does not use ADB, OCR, Accessibility, or a paid API.

## Reliability behavior

- Prompts are processed one at a time.
- A prompt is considered complete only after a reply is detected and an output file is written.
- Output is written to a temporary file first, then renamed where the selected storage provider supports it.
- The output name includes a short prompt fingerprint. If the app closes after writing the output but before recording completion, it finds that output on the next scan and does not submit the same prompt again.
- If the app loses track of a request, it sends it again by itself in a new chat (0.5.0), so an old answer can't be mixed in. The original prompt remains in the input folder.
- The bar at the top shows red / amber / green from the worker's `bridge-status.json` heartbeat and this app's own request states (0.5.0).
- Keep this app open in the foreground while watching. The screen stays awake only while watching. Android may pause or stop apps running in the background.
- DeepSeek's page structure can change. If the app cannot identify the composer or a finished assistant reply, it holds the input instead of claiming success. The page selectors in `MainActivity.java` are best-effort and have not been verified against a live DeepSeek session.
- The app uses a separate WebView data store; it does not reuse a DeepSeek login from Chrome or the DeepSeek app. Sign in inside this app. If DeepSeek refuses embedded WebViews or requires a browser-only feature, this route will need a different browser integration.
- Version 0.4.3 fixes output creation by converting Android's selected folder-tree URI to the root document URI required by `DocumentsContract.createDocument`.
- Version 0.4.4 retries a native Enter key once when DeepSeek's send button click leaves the prompt in the composer.
- Version 0.4.5 quotes the numeric tabindex selector so the send-script selector parses in WebView.
- Version 0.4.6 blocks identical input/output folders and ignores `.response.txt` replies to prevent recursive prompt loops.
- Version 0.4.7 simplifies setup to one shared folder for prompts and replies. It continues to ignore `.response.txt` files during scanning and held-request retry.

## Folder setup

Termux's private `~/code_requests` folder is not directly visible to another Android app. Use one shared folder instead:

```sh
termux-setup-storage
mkdir -p ~/storage/shared/code_requests
```

Save `.txt` prompts in `~/storage/shared/code_requests`. In the app, choose that same `code_requests` folder once. Replies are saved beside prompts with names ending in `.response.txt`; the app skips those files so it does not feed its own replies back as new prompts. The folder is at the root of shared internal storage, not inside `Download`. The file picker grants this app access only to the selected folder.

## Build on your phone

After extracting this ZIP in Termux, change into the `deepseek-phone-agent` folder and run:

```sh
bash build-on-termux.sh
```

The script installs Termux Java/Gradle and native Android build tools only when missing, downloads Google's official command-line SDK tools and Android 35 platform when needed, asks you to review/accept the SDK license, creates a Gradle 8.11.1 wrapper, builds a debug-signed APK, copies it into Termux's shared Downloads folder, and opens Android's installer. The first setup may take several minutes and use over 1 GB of storage. Later builds skip the Termux package upgrade/install step when those tools are already present. It does not use ADB. If a package or SDK command fails, stop and send the exact error; do not install random SDK scripts.

This workspace itself has no Android SDK or Gradle, so I could not compile this APK here. Earlier app versions were built and exercised on a phone; version 0.4.7 still needs a phone build and a fresh one-folder check. The DeepSeek page's DOM selectors are heuristics and may need adjustment if DeepSeek changes its interface; the app deliberately holds a request rather than marking it complete when it cannot confirm a reply.
