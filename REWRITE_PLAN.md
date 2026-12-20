# ClipVault Studio — Nightly Rewrite Plan

Authorized by Satyendra 2026-12-19. One piece per night (1–6 AM IST), rewritten from scratch in original code with research-backed enhancements. Frontend first (ClipVault navy #0A0F2E / red #C8102E), then backend smallest to largest. LICENSE and NOTICE.md attribution stay untouched while original material remains. Each night: branch `rewrite/<date>-<module>` + PR to main, never merged without Satyendra's approval.

## Frontend — web/

1. [x] web/landing.html — rewritten 2026-12-20 (branch rewrite/2026-12-20-landing)
2. [x] web/auth.html — rewritten 2026-12-20 (branch rewrite/2026-12-20-auth)
3. [x] web/legal.html — rewritten 2026-12-21 (branch rewrite/2026-12-21-legal)
4. [x] web/reset.html — rewritten 2026-12-21 (branch rewrite/2026-12-21-reset)
5. [x] web/admin.html — rewritten 2026-12-21 (branch rewrite/2026-12-21-admin)
6. [~] web/index.html (in sections) — section 1 shell/sidebar/home done 2026-12-21

## Backend — studio/ (smallest to largest)

1. [ ] studio/__init__.py (0 bytes)
2. [ ] studio/envcompat.py (656 bytes)
3. [ ] studio/ctx.py (1,730 bytes)
4. [ ] studio/notices.py (2,572 bytes)
5. [ ] studio/clipvault.py (2,954 bytes)
6. [ ] studio/safe.py (3,278 bytes)
7. [ ] studio/review.py (3,356 bytes)
8. [ ] studio/launch.py (3,393 bytes)
9. [ ] studio/quality.py (3,480 bytes)
10. [ ] studio/shortcut.py (3,480 bytes)
11. [ ] studio/autostyle.py (3,802 bytes)
12. [ ] studio/tools.py (3,851 bytes)
13. [ ] studio/alerts.py (4,319 bytes)
14. [ ] studio/usage.py (4,460 bytes)
15. [ ] studio/games.py (4,478 bytes)
16. [ ] studio/rising.py (5,069 bytes)
17. [ ] studio/hashtags.py (5,737 bytes)
18. [ ] studio/feedback.py (5,852 bytes)
19. [ ] studio/recorder.py (5,958 bytes)
20. [ ] studio/load.py (5,983 bytes)
21. [ ] studio/capture.py (6,215 bytes)
22. [ ] studio/db.py (6,309 bytes)
23. [ ] studio/storage.py (6,646 bytes)
24. [ ] studio/asr_worker.py (6,796 bytes)
25. [ ] studio/mailer.py (7,448 bytes)
26. [ ] studio/fetch_model.py (8,846 bytes)
27. [ ] studio/adskip.py (9,258 bytes)
28. [ ] studio/campaigns.py (9,332 bytes)
29. [ ] studio/account.py (9,853 bytes)
30. [ ] studio/admin.py (11,486 bytes)
31. [ ] studio/roman.py (14,771 bytes)
32. [ ] studio/updates.py (15,028 bytes)
33. [ ] studio/split.py (15,579 bytes)
34. [ ] studio/profiles.py (16,265 bytes)
35. [ ] studio/transcribe.py (17,277 bytes)
36. [ ] studio/config.py (17,410 bytes)
37. [ ] studio/auth.py (19,640 bytes)
38. [ ] studio/discover.py (21,926 bytes)
39. [ ] studio/posting.py (28,296 bytes)
40. [ ] studio/media.py (30,505 bytes)
41. [ ] studio/templates.py (30,891 bytes)
42. [ ] studio/clipstudio.py (32,104 bytes)
43. [ ] studio/creators.py (32,229 bytes)
44. [ ] studio/facecam.py (39,359 bytes)
45. [ ] studio/ai.py (41,059 bytes)
46. [ ] studio/render.py (61,538 bytes)
47. [ ] studio/accounts.py (64,694 bytes)
48. [ ] studio/brain.py (81,117 bytes)
49. [ ] studio/live.py (93,562 bytes)
50. [ ] studio/jobs.py (112,714 bytes)
51. [ ] studio/server.py (123,079 bytes)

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
