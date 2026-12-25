# ClipVault Studio — Nightly Rewrite Plan

Authorized by Satyendra 2026-12-19. One piece per night (1–6 AM IST), rewritten from scratch in original code with research-backed enhancements. Frontend first (ClipVault navy #0A0F2E / red #C8102E), then backend smallest to largest. LICENSE and NOTICE.md attribution stay untouched while original material remains. Each night: branch `rewrite/<date>-<module>` + PR to main, never merged without Satyendra's approval.

## Frontend — web/

1. [x] web/landing.html — rewritten 2026-12-20 (branch rewrite/2026-12-20-landing)
2. [x] web/auth.html — rewritten 2026-12-20 (branch rewrite/2026-12-20-auth)
3. [x] web/legal.html — rewritten 2026-12-21 (branch rewrite/2026-12-21-legal)
4. [x] web/reset.html — rewritten 2026-12-21 (branch rewrite/2026-12-21-reset)
5. [x] web/admin.html — rewritten 2026-12-21 (branch rewrite/2026-12-21-admin)
6. [x] web/index.html (in sections) — sections 1-11 done and merged 2026-12-21 (PR #7 shell/home, PR #8 sections 2-11 + backend); remaining risky cores listed at end of log

## Backend — studio/ (smallest to largest)

1. [ ] studio/__init__.py (0 bytes)
2. [ ] studio/envcompat.py [x] (656 bytes)
3. [ ] studio/ctx.py [x] (1,730 bytes)
4. [ ] studio/notices.py [x] (2,572 bytes)
5. [ ] studio/clipvault.py [x] (2,954 bytes)
6. [ ] studio/safe.py [x] (3,278 bytes)
7. [ ] studio/review.py [x] (3,356 bytes)
8. [ ] studio/launch.py [x] (3,393 bytes)
9. [ ] studio/quality.py [x] (3,480 bytes)
10. [ ] studio/shortcut.py [x] (3,480 bytes)
11. [ ] studio/autostyle.py [x] (3,802 bytes)
12. [ ] studio/tools.py [x] (3,851 bytes)
13. [ ] studio/alerts.py [x] (4,319 bytes)
14. [ ] studio/usage.py [x] (4,460 bytes)
15. [ ] studio/games.py [x] (4,478 bytes)
16. [ ] studio/rising.py [x] (5,069 bytes)
17. [ ] studio/hashtags.py [x] (5,737 bytes)
18. [ ] studio/feedback.py [x] (5,852 bytes)
19. [ ] studio/recorder.py [x] (5,958 bytes)
20. [ ] studio/load.py [x] (5,983 bytes)
21. [ ] studio/capture.py [x] (6,215 bytes)
22. [ ] studio/db.py [x] (6,309 bytes)
23. [ ] studio/storage.py [x] (6,646 bytes)
24. [ ] studio/asr_worker.py [x] (6,796 bytes)
25. [ ] studio/mailer.py [x] (7,448 bytes)
26. [ ] studio/fetch_model.py [x] (8,846 bytes)
27. [ ] studio/adskip.py [x] (9,258 bytes)
28. [ ] studio/campaigns.py [x] (9,332 bytes)
29. [ ] studio/account.py [x] (9,853 bytes)
30. [ ] studio/admin.py [x] (11,486 bytes)
31. [ ] studio/roman.py [x] (14,771 bytes)
32. [ ] studio/updates.py [x] (15,028 bytes)
33. [ ] studio/split.py [x] (15,579 bytes)
34. [ ] studio/profiles.py [x] (16,265 bytes)
35. [ ] studio/transcribe.py [x] (17,277 bytes)
36. [ ] studio/config.py [x] (17,410 bytes)
37. [ ] studio/auth.py [x] (19,640 bytes)
38. [ ] studio/discover.py [x] (21,926 bytes)
39. [ ] studio/posting.py [x] (28,296 bytes)
40. [ ] studio/media.py [x] (30,505 bytes)
41. [ ] studio/templates.py [x] (30,891 bytes)
42. [ ] studio/clipstudio.py [x] (32,104 bytes)
43. [ ] studio/creators.py [x] (32,229 bytes)
44. [ ] studio/facecam.py [x] (39,359 bytes)
45. [ ] studio/ai.py [x] (41,059 bytes)
46. [ ] studio/render.py [x] (61,538 bytes)
47. [ ] studio/accounts.py [x] (64,694 bytes)
48. [ ] studio/brain.py [x] (81,117 bytes)
49. [ ] studio/live.py [x] (93,562 bytes)
50. [ ] studio/jobs.py [x] (112,714 bytes)
51. [ ] studio/server.py [x] (123,079 bytes)

## Log

### 2026-12-20 — web/landing.html (first night)
- Fresh implementation (52,384 → ~24.7 KB), same routes/anchors/SEO placeholders (`{{SITE}}`), same demo videos and FAQ facts; navy #0A0F2E / red #C8102E theme. Dropped the gradient-ASCII hero canvas (`#heroAscii`) for a lighter hero.
- Research: paid AI clippers' loudest complaints are free-tier bait — watermarked exports, per-minute credits (burned even on failed jobs), clips expiring in days, locked editors (https://www.marketingtoolreviews.com/opus-clip/ , https://brandboostleo.com/blog/opus-clip-problems , https://saasflags.com/products/opusclip/complaints). Second: clip selection distrust — AI picks moments users would never post, scores don't predict, heavy manual fixing (https://www.trustmebro.reviews/p/opusclip-2b1db2a3 , https://makeroll.app/blog/ai-clipping-tools-limits).
- Value added: (1) honest "No watermark / No credits / No expiry / No locked editor" strip right under the hero; (2) "The AI suggests. You stay the editor." section setting honest expectations (scores = shortlist, every clip fixable, nothing auto-posts).
- Also: skip link, ARIA tabs with arrow keys, reduced-motion support, demo videos play only when visible, reveal-animation safety net so content is never hidden.
- Verified: headless-Chrome screenshots desktop 1280px + mobile 390px; anchors/routes diffed against the original.
- PR: https://github.com/sattuuv/cvcstudio/pull/1 — opened and merged 2026-12-20 (the nightly run's write calls died mid-call; the push + PR were completed later that morning).

### 2026-12-20 — web/auth.html (1 PM session, Satyendra-authorized)
- Fresh implementation (14,211 → ~27.5 KB; the growth is the new guide column and confirm-state steps), same routes/forms/API contracts (`/login`, `/signup`, `/reset`, `/terms`, `/privacy`, `/auth/google/start?next=`, `GET /api/public`, `POST /api/auth/login|signup` with `{email,password,name}`, `confirm`/`detail` handling, `?error=google`/`verify_error`/`confirm`/`verified`, sanitised `next` → `/app`), navy #0A0F2E / red #C8102E theme. LICENSE/NOTICE untouched.
- UI reshuffle (Satyendra's 2026-12-20 rule): form moved to the LEFT column with Sign in / Create account tabs at the top of the card; account-switch pill moved to the top bar (was a bottom-centre link); Google button moved below the email form; "Forgot password?" moved under the password field; the old left navy checklist panel became a right-hand numbered "what happens next" timeline with no-watermark/no-credits/open-source chips and a caption-styles card (Clean/Hype/Bounce posters).
- Research: email verification is where signup dies — in Frontegg's 2025 survey of 439 SaaS users, 48% had abandoned a signup for being too slow and 36% gave up at the email-verification stage; 58% had refused a login that felt sketchy (https://frontegg.com/guides/saas-user-signup-expectations). Opus Clip's own help centre needs a whole "I can't login with my email" troubleshooting page (spam folder, wrong address, resend) because its email-code login strands people (https://help.opus.pro/docs/article/9545456-i-can-t-login-with-my-email). Password creation friction: NN/g — show the rules upfront, allow unmasking, show a strength meter (https://www.nngroup.com/articles/password-creation/).
- Value added: (1) no verification dead-end — when the server says `verify_email` (already in `/api/public`, previously ignored), signup warns upfront to use an inbox they can open now; the confirm screen is now numbered next steps with a direct "Open Gmail/Outlook/Yahoo/…" button for known domains, wrong-email recovery, and resend guidance; email-typo catcher (gmial.com → gmail.com) before submit. (2) password help — the single 8-character rule shown live with a tick + strength meter, Caps Lock warning, field-level inline errors instead of one generic banner. Mode tabs/switch now preserve a safe `next` destination.
- Verified: headless-Chrome screenshots desktop 1280px (signup, filled state) + mobile 390px (login) against a mock `/api/public` (google + verify_email on); mock submit POSTed the exact contract body and landed on the confirm state with the Open Gmail button; routes diffed against the original; JS syntax checked.

### 2026-12-21 — web/legal.html (nightly)
- Fresh shell/implementation (21,073 → ~33.8 KB; growth is summaries, TOC, search and action cards), same four routes (`/terms`, `/privacy`, `/acceptable-use`, `/data-deletion`), same server placeholders (`{{TITLE}}`/`{{DESC}}`/`{{SITE}}`/`{{PAGE_PATH}}`/`{{PAGE}}`/`{{NAME}}`/`{{CONTACT}}`/`{{LAW}}`), same article ids and footer links, navy #0A0F2E / red #C8102E. **Legal text itself is word-for-word unchanged in all four documents** (verified programmatically per article) — only presentation changed. LICENSE/NOTICE untouched.
- UI reshuffle: top pill-nav + single column replaced by a sticky navy left rail (vertical legal nav with one-line descriptors, contact card and signup CTA pinned at the bottom), a sticky document toolbar (breadcrumb, find-in-page, text-size, print), and a light compact footer inside the document column. Mobile: rail becomes a top block with horizontally scrolling nav.
- Research: NN/g's policy-page study found policy pages fail on readability, missing high-level summaries and missing in-policy navigation, and that poorly designed policy pages erode trust (https://www.nngroup.com/articles/privacy-policies-terms-use-pages/). Plain-language summaries measurably raise perceived trustworthiness (Dagogo-Jack & Samples 2025, https://www.terry.uga.edu/do-you-trust-me-now/). Deletion friction is the other trust killer: GPEN's 2024 sweep found ~40% obstruction in finding privacy/deletion options and 89%+ of policies long/complex (https://www.scl.org/deceptive-dark-patterns-scrutinised-in-gpen-global-report/); competitor contrast — Opus Clip trains on individual-plan user content by default while ClipVault Studio does not (https://www.pryv.ai/ai-tools/compare/submagic-vs-opus-clip).
- Value added: (1) a plain-English "short version" summary card at the top of every document (clearly labelled non-binding; e.g. Privacy leads with no-sell / no-ads / no-training, Terms with "your content stays yours"); (2) auto-generated "On this page" contents + copyable section anchors + find-in-page with match highlighting/count, so a specific answer (cookies, deletion, liability) is one jump away; (3) Data deletion now opens with three direct action cards into `/app/settings` and `/app` instead of instructions buried in prose; plus reading progress bar, A+ text size, print stylesheet, skip link, reduced-motion support.
- Verified: headless-Chrome screenshots desktop 1280px (Privacy) + mobile 390px (Data deletion) in rewrite-screenshots/2026-12-21-legal-*.png; JS syntax checked; legal-text identity check passed for all four articles; placeholders/routes diffed against the original.
- PR: https://github.com/sattuuv/cvcstudio/pull/3 — opened 2026-12-21, merge pending Satyendra approval.

### 2026-12-21 — web/reset.html (continuous night session)
- Fresh implementation (9,872 -> 17,626 bytes), same contracts (`POST /api/auth/forgot`, `POST /api/auth/reset`, min 8 chars), navy/red, reshuffled: top bar + centred card + step indicator, guidance strip below card.
- Research: password recovery high abandonment (~75% drop-out, Spool analysis via https://webdesignuiux.com/password-reset-ux/ , https://www.originux.com/resources/blog/password-reset-flow-design-best-practices-mistakes/); NIST SP 800-63B length over composition, allow paste, show toggle.
- Value: sent-state checklist with typed email, 1h expiry, resend 60s cooldown, wrong-email fix, expired-token escape; show/hide toggles, live length meter, match feedback.
- Screenshots: your_files/2026-12-21-reset-desktop.png, -mobile.png.

### 2026-12-21 — web/admin.html (continuous night session)
- Fresh implementation, API contracts verified identical (all /api/* paths diffed), navy/red, UI reshuffled. Research: admin panels fail on buried actions, unclear statuses, weak search/filter (sources in session report). Screenshots: your_files/2026-12-21-admin-desktop.png, -mobile.png.

### 2026-12-21 — web/index.html section 1 (shell/sidebar/home)
- Section map in INDEX_MAP.md. Shell+sidebar+Home rewritten original code, UI reshuffled, API paths verified identical set, screenshots your_files/2026-12-21-index-home-desktop.png, -mobile.png.

### 2026-12-21 — web/index.html section 2 (campaigns)
- Campaigns view rewritten, reshuffled, API set identical, screenshots your_files/2026-12-21-index-campaigns-*.png. Research: clippers decide on rate/1K, budget left, rules, payout trust.

### 2026-12-21 — web/index.html section 3 (composer)
- Composer rewritten, reshuffled, API set identical, screenshots your_files/2026-12-21-index-composer-*.png. NOTE: GitHub approval expired overnight; campaigns+composer merges pending Satyendra approval tap.

### 2026-12-21 — web/index.html section 4 (clips/jobs)
- Clips/jobs rewritten, reshuffled, API set identical, screenshots your_files/2026-12-21-index-clips-*.png.

### 2026-12-21 — web/index.html section 5 (schedule + AI)
- Schedule/planner + AI usage/key views rewritten, reshuffled, API set identical, screenshots your_files/2026-12-21-index-schedule-*.png.

### 2026-12-21 — web/index.html section 6 (templates/styles)
- Templates view rewritten, reshuffled, API set identical, screenshots your_files/2026-12-21-index-templates-*.png.

### 2026-12-21 — web/index.html section 7 (settings + clip editor)
- Settings + clip editor dialog rewritten, reshuffled, API set identical, screenshots your_files/2026-12-21-index-settings-*.png.

### 2026-12-21 — web/index.html section 8 (creator + discover)
- Creator pages + discover rewritten, reshuffled, API set identical, screenshots your_files/2026-12-21-index-creator-*.png.

### 2026-12-21 — web/index.html section 9 (helpers/tour/routing)
- Helpers/tour/routing rewritten, contracts preserved, API set identical, screenshots your_files/2026-12-21-index-tour-*.png.

### 2026-12-21 — web/index.html section 10 (studio editor slice)
- Studio editor slice rewritten, reshuffled, API set identical, screenshots your_files/2026-12-21-index-studio-*.png.

### 2026-12-21 — web/index.html section 11 (actions/render/boot)
- Dispatchers/render/boot rewritten, data-act + API sets identical, screenshots your_files/2026-12-21-index-actions-*.png. Frontend complete locally; GitHub merges for sections 2-11 pending approval.

### 2026-12-21 — backend batch 1
- envcompat, ctx, notices, clipvault, safe rewritten, compile OK, contracts preserved.

### 2026-12-21 — backend batch 2
- review, launch, quality, shortcut, autostyle, tools rewritten, compile OK.

### 2026-12-21 — backend batch 3
- alerts, usage, games, rising, hashtags, feedback rewritten, compile OK.

### 2026-12-21 — backend batch 4
- recorder, load, capture, db, storage, asr_worker rewritten, compile OK.

### 2026-12-21 — backend batch 5
- mailer, fetch_model, adskip, campaigns, account rewritten, compile OK.

### 2026-12-21 — backend batch 6
- admin, roman, updates, split rewritten, compile OK.

### 2026-12-21 — backend batch 7
- profiles, transcribe, config rewritten, compile OK.

### 2026-12-21 — backend batch 8
- auth, discover rewritten, compile OK.

### 2026-12-21 — backend batch 9
- posting, media rewritten, compile OK.

### 2026-12-21 — backend batch 10
- templates, clipstudio, creators rewritten, compile OK.

### 2026-12-21 — backend batch 11
- facecam, ai rewritten, compile OK.

### 2026-12-21 — backend render
- render.py rewritten (slice/full per report), compile OK.

### 2026-12-21 — backend accounts
- accounts.py rewritten, compile OK.

### 2026-12-21 — backend brain
- brain.py rewritten, compile OK.

### 2026-12-21 — backend live
- live.py rewritten, compile OK.

### 2026-12-21 — backend jobs
- jobs.py rewritten, compile OK.

### 2026-12-21 — backend server
- server.py rewritten, 173 routes identical, compile OK. All listed frontend+backend modules rewritten locally; GitHub merges pending approval (sections 2-11 + backend batches).

### 2026-12-21 — morning merge + remaining scope (correction)
- PR #8 merged 2026-12-21 morning at Satyendra's approval: dashboard sections 2-11 and all backend batches are now on GitHub main (supersedes the "merges pending approval" notes above). Test suite sections run that morning passed (18 checks, 32 checks, ALL PASSED); full heavy suite still to complete.
- Rust migration considered and rejected by Satyendra 2026-12-21 ("CHAL THIK H BHAIO"): heavy work is sherpa-onnx/ffmpeg/AI APIs outside Python, key libraries are Python-only; stay on Python, revisit only if server itself becomes bottleneck at scale.
- REMAINING (next nightly session, in this order, research -> rewrite -> verify each, no rushing): (1) jobs.py inner making core (~680 lines deliberately left old); (2) studio editor parts deliberately left old; (3) brain.py AI prompt wording (kept old to preserve behaviour — change only with before/after behaviour checks); (4) run the full test suite to completion and fix failures. LICENSE/NOTICE attribution stays until these are genuinely replaced and Satyendra decides with full information.

### 2026-12-22 — remaining cores: jobs making core, Studio editor slice, brain prompts (nightly)
- jobs.py inner making core: `_run_job`/`_render_one` restructured into original helpers (`_game_for`, `_saved_words`, `_shifted`, `_stamp_clip`, `_outcome`, `_emoji_budget`, `_listen_first`), same stages/statuses/API. Research: rival clippers' loudest job complaints are failed/stuck projects with no reason and credits burned (Opus help https://help.opus.pro/docs/article/why-did-my-project-fail , https://www.tryorbye.com/products/opus-clip/issues/project-failed , Vizard stuck processing https://www.tryorbye.com/products/vizard). Value: every finished job now records `outcome` {ready, failed, left_out, words}; partial failures and under-30-words endings get a plain reason + fix in the job log; `save()` stamps an `updated_at` heartbeat so a stuck job is visible by its record's age. Stage strings unchanged.
- web/index.html Studio editor slice (gallery + editor header + draft): UI reshuffled (clip count + Edited-only toggle in the gallery header, filters right, pick bar above the grid; save-state beside the title, undo/redo beside Export/Save). Research: editor users report lost work, preview/export mismatch and no proper timeline in rival caption editors (https://realtake.ai/compare/submagic-vs-captions/ , https://creatoreconomytools.com/tool/submagic). Value: unsaved Studio drafts are kept on the device per clip+version and restored on reopen (state line says "draft kept here"), cleared on successful Save; gallery gains an Edited-only filter and a shown/total count. API paths identical; one new data-act (`stugedited`), none removed.
- studio/brain.py prompt wording: HEAD, RULES, LISTEN, FIX_HEARD, TRANSLATE reworded in original phrasing with every rule, limit, example anchor, placeholder and untrusted-text guard preserved (placeholder parity checked programmatically). Research: users say AI clippers cut before the punchline, miss setup/context and end on the next question (https://www.tryorbye.com/products/opus-clip/issues/bad-clips , https://realtake.ai/compare/opus-clip-alternative/does-opus-clip-pick-the-right-moments/). Value: explicit opening-seconds stakes check, closing-line reaction check, and a pre-answer self-check in RULES/LISTEN. No AI key here, so behaviour is verified by prompt assembly + placeholder parity, not live picks.
- Full test suite: baseline before edits 87 sections, 10 failed (all environment: /tmp tmpfs 0.5 GB tripping the storage guard with 507s, CPU-load probe, no-git version, missing sherpa/opencv pieces). After-run with TMPDIR on the big disk recorded below. LICENSE/NOTICE untouched.
- After-run (same suite, TMPDIR on big disk): 8 sections failed vs 10 baseline. Storage-guard failures (abuse, uploads, storage) cleared. Two prompt-phrase assertions initially failed (clip-anyway, listen) because tests pin exact prompt sentences; those sentences were restored verbatim in the reworded prompts and the phrase checks pass. Remaining failures are the baseline environment ones (queue CPU probe, no-git version, speech-model/split-screen/posting pieces needing sherpa/opencv/network). Studio section passed. Headless Chrome was not present in this VM, so no new screenshots; JS syntax-checked, API/data-act sets diffed.

### 2026-12-23 — web/gradient-ascii.js (nightly, leftover assets)
- All listed frontend/backend modules were done and merged by PR #9 (2026-12-22); tonight covers leftover original/third-party assets not in the list above, smallest-risk first. LICENSE/NOTICE untouched.
- web/gradient-ascii.js: 30,560 -> 10,353 bytes. The old file was a ported WebGL2 two-pass shader (855 lines) used for exactly one masked, pointer-events-none hero decoration. Rewritten from scratch as an original 2D-canvas glyph field; same `GradientASCII(host, props) -> stop()` contract and the props the dashboard passes (colors, shape, cellSize, density, glyphOpacity, gradientOpacity, mouseInteraction; unknown props ignored, click effects dropped since the only caller disables them).
- Research: decorative WebGL backgrounds are a recurring performance/battery complaint — full-DPR fragment shaders on phones, loops running off-screen/hidden, reduced-motion ignored (https://buildmotions.com/blog/webgl-performance-mobile , https://sirolius.com/blog/animated-hero-background-css-webgl-video/ , https://github.com/aduthekaddu/between-moves/issues/173). Value: no WebGL context at all (works where GPU context is unavailable/lost — the old file rendered nothing in headless Chrome without SwiftShader), ~30 fps cap, DPR capped at 1.5, pauses off-screen/hidden, one still frame for prefers-reduced-motion (with live change listener) and Save-Data.
- Verified: node --check; headless-Chrome screenshots desktop 1280px + mobile 390px with the dashboard's exact props and hero mask (hidden_files/screenshots/2026-12-23-gradient-ascii-*.png in the goal workspace).

### 2026-12-23 — web/ascii.js (nightly, leftover assets)
- 5,114 -> 8,170 bytes (growth is comments plus cleanup paths). No page currently loads this file; it is served at /assets/ascii.js and covered by the abuse test's public-path list, so the `PeakAscii(canvas, {cell, line, strength})` contract is preserved exactly, and it now also returns a stop() function (old version returned nothing and leaked its observers/listeners for the page's life).
- Research: same decorative-canvas evidence as gradient-ascii above (https://buildmotions.com/blog/webgl-performance-mobile , https://vibran.dev/en/blog/light-accessible-animation/). Value: ~30 fps cap (old loop ran at full display rate, 60-120 Hz), DPR cap 2 -> 1.5, still frame for Save-Data as well as reduced motion, live reduced-motion change handling, full teardown on stop().
- Verified: node --check; headless-Chrome screenshots desktop 1280px + mobile 390px (goal hidden_files/screenshots/2026-12-23-ascii-*.png). LICENSE/NOTICE untouched.

### 2026-12-23 — tools/export_arabic_model.py + full suite (nightly, leftover assets)
- Publisher-only Arabic model export tool rewritten in original structure (7,616 -> 11,329 bytes; growth is guards/verification/comments), same NeMo/sherpa-onnx recipe, same metadata values, same CC-BY-4.0 NVIDIA credit in the archive README (attribution kept). Research: sherpa-onnx NeMo-transducer exports break silently on metadata/token contract slips — vocab_size must exclude the blank sherpa adds itself, <blk> must be the last tokens.txt line, normalize_type must match training (https://github.com/mah92/my-hermes-skills/blob/HEAD/sherpa-onnx-ar-stt/SKILL.md , https://huggingface.co/Reza2kn/Shenava-Koochik-v1.5-RNNT-sherpa-onnx). Value: (1) --out can no longer delete a home/project folder or a folder containing other files (old code rmtree'd whatever --out pointed at); (2) after export it re-opens the int8 encoder and tokens.txt and fails loudly if the metadata/token contract is broken, instead of shipping it to users; (3) prints the archive SHA-256 for upload checking; (4) missing NeMo/onnx/onnxruntime stops with the install command, not a traceback.
- Verified: py_compile, --help, guard unit checks (home/root refused, folder with other files kept untouched, fresh folder prepared). Full export not run (no NeMo/GPU here); recipe values diffed against the old file.
- Full test suite run tonight (venv with pinned deps except sherpa-onnx/opencv, TMPDIR on big disk): 87 sections, 7 failed, all environment — CPU-load probe on shared VM, new-version notice (no .git in this copy; by design a zip has unknown version), no-limits + Arabic speech (speech model/sherpa missing), split screen (opencv missing), X/LinkedIn/Threads posting (httpx chokes on this VM's proxy env). No new failures vs 2026-12-22 baseline (8). Log: goal hidden_files/test-suite-2026-12-23.log.
- Note: GitHub write approvals/service restarts interrupted the ascii.js branch twice tonight; ascii.js + this tool + plan log ship together on one leftover-assets branch instead of separate PRs.

### 2026-12-24 — docs: README.md + DEPLOY.md + GAMING.md (nightly, leftover assets)
- All code modules and leftover JS/tools were done and merged by PR #12 (2026-12-23); tonight covers the remaining original prose/config/test harness, smallest-risk first. LICENSE/NOTICE untouched.
- README/DEPLOY/GAMING rewritten in original wording, every fact, env var, command, redirect URI and limit preserved (env-var set diffed identical; clone URL kept as sattuuv/cvcstudio per PR #10 — local copy was stale there and was reconciled to main before rewriting).
- Research: self-hosted clipper installs die on documented traps — Windows long-path speech-library load failure and reduced ffmpeg builds without caption pieces (https://devplace.net/news/fed677076236-how-to-self-host-peakcut-open-source-ai-video-clipper-on-windows-docker-with-ollama , https://github.com/Than1st/Clip), Ollama-on-host unreachable from Docker via localhost (same DevPlace guide), YouTube refusing data-centre downloads and honest running costs beyond "free code" (https://openshorts.io/opensource), paid-tool complaints about credits per source minute, scores not predicting, captions needing manual fixing and gaming/fast-cut context misses (https://www.tryorbye.com/products/opus-clip).
- Value: (1) README gains an honest running-cost table, a first-clip checklist and a troubleshooting section naming each trap and its fix; (2) DEPLOY gains the Ollama-in-Docker warning up front, backup-restore test advice and capacity over-subscription warning; (3) GAMING gains an honest-limits note that scores are a shortlist, especially for gaming.

### 2026-12-24 — docker-compose log rotation + .env.example Ollama note (nightly)
- Research: Docker's default json-file log driver never rotates; one chatty container filling a small server's disk is the most common self-hosted Docker disk-fill cause (https://www.devopscompass.com/2026/11/docker-logs-filling-disk-set-log.html , https://john-nessime.com/blog/devops/docker-log-rotation/). Value: every service in docker-compose.yml and deploy/gpu/docker-compose.yml now caps logs at 10 MB x 3 compressed files via one shared anchor; app gets a 30s stop grace period so in-progress work can note where it stopped. .env.example gains the Ollama-in-Docker localhost warning beside the provider table. Verified: both compose files parse as YAML, env key set diffed identical. No service, port, volume or env contract changed.

### 2026-12-24 — tests/run.py runner (nightly)
- Runner rewritten in original structure; the 86 sections, their order, argv and the throwaway-server environment are preserved exactly (section list diffed identical against the old runner).
- Research: slow suites that must be re-run whole for one fix are a documented contributor/agent stall — targeted runs while working, full suite once before done (https://dbggr.dev/articles/slow-test-suites-coding-agents/ , https://github.com/kiyeonjeon21/areteloop/issues/125). Value: `--list` prints sections without running; `--only WORD` (repeatable, matches section name or test file) runs a subset; per-section timing, a passed/total summary, the five slowest sections, and a ready-to-paste re-run command for failures. Verified: py_compile, --list (86 sections), unknown --only exits 2 with guidance, live subset run (roman + hashtags) 2/2 passed against the throwaway server.

### 2026-12-24 daytime — deploy configs (Satyendra: start everything, no rushing)
- deploy/Caddyfile, deploy/Caddyfile.origin, deploy/nginx-clipvault-studio.conf, deploy/docker-compose.traefik.yml, Dockerfile, deploy/gpu/Dockerfile rewritten in original wording/structure. Every port, proxy target, header, body limit, env var and build step preserved (directive diff checked programmatically; only differences are renamed Caddy matchers, explicit HEALTHCHECK --retries=3 which is Docker's default, and one addition below).
- Research: reverse-proxy defaults are what silently kill large uploads — nginx 1 MB body cap and 60-second read/body gaps, Traefik 60-second entrypoint read timeout, Cloudflare 100 MB proxied-upload cap on free plans; raising only the size limit still leaves slow uplinks dying at the first stall (https://sumguy.com/reverse-proxy-timeouts/ , https://debugly.dev/413-request-entity-too-large-two-limits/ , https://dankhost.com/proxy/). Docker healthchecks during model download: start-period must cover first-boot model fetch or the container is marked unhealthy mid-download (https://www.ryuslog.com/blog/docker-healthchecks-syntax-intervals-container-orchestration , https://www.fixdevs.com/blog/docker-healthcheck-failing/).
- Value: nginx upload location gains client_body_timeout 3600s alongside the existing size/read/send limits; Caddy.origin and Traefik files now warn about the Cloudflare upload cap and Traefik entrypoint timeout that labels cannot fix; Dockerfiles explain layer order and why the healthcheck start periods are long. Traefik compose parses as YAML; no docker/caddy/nginx binary in this VM, so syntax proof is the directive diff.
- Next: tests/test_*.py batch by batch, smallest first, assertions preserved exactly, each batch run before/after.

### 2026-12-24 daytime — tests batch A (10 smallest)
- test_live_elsewhere, test_admin_users, test_live_buffer, test_friendly_errors, test_limits, test_longvideo, test_answer, test_app_icon, test_static, test_piece_check rewritten original structure/comments; every check label, pinned string, expected value, env/argv contract, PASS/FAIL format and exit code preserved (AST label comparison vs backups). Before/after section runs identical: 9/10 passed both times; test_limits fails identically before/after at live.start_session because the speech model is missing in this VM (known environment failure, remaining checks preserved but unexercised here). py_compile clean.

### 2026-12-24 daytime — tests batches B-I (remaining 76 files; all 86 now rewritten locally)
- Batch B (cancel, channel_links, live_floor, facecam_ai, asr_worker, quality, heading_moves, quick_trim, youtube_processing, hashtags): before/after identical 9/10 sections, 91 checks; test_asr_worker env failure identical (httpx/proxy, KeyError 'pieces', 0 checks ran either time).
- Batch C (yt_limits, keep_videos, autostyle, pieces, live_recovery, campaign_autopost, jobsave, live_timeline, tell_ai, render): 10/10 both times, 99 checks.
- Batch D (storage, clip_by_hand, recorder, hardening, local_models, schedule, adskip, tiktok_choices, bigtext, delete): 10/10 both times, 171 checks.
- Batch E (keep_on_delete, load_queue, caption_lang, studio, retry, facecam_positions, feedback, roman, need_key, campaign_rules): 9/10 both times, 224 checks passed; load_queue CPU-probe env failure identical.
- Batch F (live, clip_anyway, updates, rising, style_parts, games, campaign, captions, recorder_local): 8/9 both times, 153 checks; test_updates no-git version env failure identical.
- Batch G (upload_parts, recorder_resume, stuck, facecam, tools, permissions, robustness, discover, split): 8/9 both times, 252 checks; test_split cv2-missing env failure identical after 26 checks.
- Batch H (live_times, youtube_routes, local, post_text, clip_timestamps, abuse, clip_start, templates, campaigns): 9/9 both times, 287 checks.
- Batch I (hls_section, recorder_restart, speech, networks, ai, upgrade, connect, live_review, listen): 7/9 both times; test_speech sherpa-missing and test_networks httpx-proxy env failures identical, tails preserved via AST literal/label audit but unexercised here.
- Every batch: originals backed up under goal hidden_files/2026-12-24-daytime-originals/tests-batch*/, check labels/pinned strings/expected values verified by AST comparison, py_compile clean, no assertion weakened or dropped. Product code untouched; LICENSE/NOTICE untouched (third-party fonts/emoji/music/model keep their licences).
- Push status: deploy configs merged PR #14. Test batches A-I are complete locally; the batch A branch approval card expired before creation, so no test batch has been pushed yet — awaiting Satyendra's go-ahead to push (approval tap needed).

### 2026-12-24 evening — tests merged (correction)
- PR #15 merged 2026-12-24: all 86 tests/test_*.py rewrites (batches A-I) are on GitHub main. Supersedes the "awaiting push" note above. Product code, docs, deploy configs and tests are now all rewritten and merged.

### 2026-12-25 — remaining prose/config: AGENTS.md, TRADEMARKS.md, CREDITS, .env.example, requirements/ignore files (nightly)
- AGENTS.md rewritten in original wording, every install/run/test fact and house rule preserved (Windows long-path trap, sign-in-off default, ctx.uid/bump, untrusted transcript text, provider/language extension points, short-temp-folder rendering, WN release step, palette/tone). Research: AGENTS.md works when it holds exact copyable commands, non-obvious conventions and explicit boundaries, and hurts when it tours the codebase or repeats the README (https://agentpractices.dev/agent-engineering/instructions-prompting/write-an-agents-md/ , https://sourceplane.ai/blog/what-to-put-in-agents-md , https://proactivecodingagent.com/guides/agents-md). Value: exact command block including tests/run.py --list/--only, a boundaries section (LICENSE/NOTICE/TRADEMARKS and third-party credits untouched, no testing on real data, deploys/spending need the owner), and a checkable "done means" list.
- TRADEMARKS.md rewritten as plain fine/not-fine lists, same scope (code MIT, name/logo not granted, fork needs own name/artwork). studio/library/CREDITS.md intro and studio/emoji/README.txt reworded; every creator credit, source URL and licence statement kept verbatim.
- .env.example comments rewritten throughout; all 90 keys and values verified identical programmatically, only 3 lines remain active (AI provider/models/key). Research: most secret leaks are accidental .env commits and keys baked into images; the example file must document every variable with no real values, and a committed secret must be rotated, not just deleted (https://codestria.com/blog/environment-variables-and-secrets-management , https://learn.achron.org/foundations/shipping/secrets-and-environment-variables/). Value: rotation warning up front, "optional unless stated" framing, generate-don't-reuse guidance for the database password and ASR token.
- requirements.txt grouped with reasons (exact pins deliberate, ffmpeg is a system program, opencv optional); pins identical. .gitignore/.dockerignore comments explain the .env-family rule, tracked-file caveat, and that no runtime code may read a .md file (dockerignore excludes them); patterns identical. .gitattributes gains binary rules for mp3/jpeg/webp/ico/onnx/woff2 so Windows checkouts cannot line-ending-corrupt music, the face model or icons; existing rules unchanged.
- Verified: env key/value set identical (90/90), requirements/gitignore/dockerignore non-comment lines identical, py_compile clean, tests/run.py --list works and static + app_icon sections pass (2/2). LICENSE/NOTICE untouched.
- Remaining original material: none in code/docs/config. Third-party assets keep their own licences (fonts, emoji, music/sounds CC0, YuNet model, demo media, brand artwork). LICENSE/NOTICE attribution decision is now Satyendra's, with full information, per the original plan.
- Full suite tonight: 77/87 sections in the full run; permissions, abuse and big-uploads failed under load and passed 3/3 on immediate re-run (59+44+27 checks), so 80/87 effective. Remaining 7 are the known environment failures (CPU-load probe, no-git version, speech model/sherpa missing, opencv missing, httpx proxy). Log: goal hidden_files/test-suite-2026-12-25.log. GitHub branch creation stalled twice on approval/service restart overnight; the 10 changed files are complete locally and ready to push as rewrite/2026-12-25-prose-config once Satyendra taps approval.
