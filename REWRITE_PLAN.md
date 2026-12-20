# ClipVault Studio — Nightly Rewrite Plan

Authorized by Satyendra 2026-12-19. One piece per night (1–6 AM IST), rewritten from scratch in original code with research-backed enhancements. Frontend first (ClipVault navy #0A0F2E / red #C8102E), then backend smallest to largest. LICENSE and NOTICE.md attribution stay untouched while original material remains. Each night: branch `rewrite/<date>-<module>` + PR to main, never merged without Satyendra's approval.

## Frontend — web/

1. [x] web/landing.html — rewritten 2026-12-20 (branch rewrite/2026-12-20-landing)
2. [ ] web/auth.html
3. [ ] web/legal.html
4. [ ] web/reset.html
5. [ ] web/admin.html
6. [ ] web/index.html (in sections)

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
- PR: NOT opened 2026-12-20 — GitHub write calls (create_branch, push-files) repeatedly died mid-call in the detached nightly run (service restarted; branch verified absent after each attempt, nothing pushed). Rewritten landing.html + this plan are in the local working copy; push branch `rewrite/2026-12-20-landing` + open PR once write approval is available, then add the PR link here. Next module after that: web/auth.html.
