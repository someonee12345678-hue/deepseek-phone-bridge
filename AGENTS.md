# Rules for every AI builder working on Folder Agent (deepseek-phone-bridge)

Owner: Micah. These rules come from him (10 Dec 2026) and apply to every change.

1. **No legal content to DeepSeek, ever, real or made-up.** It breaks DeepSeek's terms. Jobs for DeepSeek are refused when the title, prompt, target or file paths look legal (see `job_protocol.LEGAL_TERMS` and `ChatPolicy.LEGAL_TERMS`, which must stay in step), or when the target is `uclrcde` or `Opencode-`. A refused job is never re-routed automatically.
2. **DeepSeek is locked until 16 Dec 2026 21:13 Vancouver** (`DEEPSEEK_RESUME_AT`). Don't shorten it.
3. **Honest pacing only.** Handoffs to signed-in chats are allowed, but not too often or too fast. Keep the gap between sends, one job at a time per chat, and stop at the first site warning (limit message, "too many requests", CAPTCHA, unusual activity, suspension). Resuming is the Owner's choice.
4. **Nothing that disguises automation:** no random human-like delays, simulated typing, user-agent or identity changes, proxies, CAPTCHA solving, or retrying after a site warning.
5. Every Java change bumps `versionCode` in `phone-agent/app/build.gradle`.
