# web/index.html — section map

Mapped 2026-12-21 before the section-1 rewrite (app shell + sidebar + Home).
Line numbers below are the **pre-rewrite** file: 9,603 lines, ~905 KB, one
static HTML shell + one `<style>` block + one big inline `<script>`.
Almost everything visible is JS-rendered into mount points; there is no
framework, no build step, and no module system. Global state is `S`
(plus `D` for the open clip dialog). Events are mostly one delegated
`data-act` click dispatcher near the end of the file.

Brand already in `:root` (lines 12–21): navy `#0A0F2E`
(`--brand-ink` / `--frame`), red `#C8102E` (`--brand`), light content
area on a navy frame.

## File skeleton

| Lines | What |
|---|---|
| 1–10 | `<head>`: title, favicon `/brand/favicon.svg`, Google Fonts (Geist/Inter/Archivo Black/Anton/Poppins) |
| 11–2747 | Single `<style>` block (see CSS map below) |
| 2749–2773 | Static body shell — the only real markup in the file (see Shell contracts) |
| 2774 | `<script src="/assets/gradient-ascii.js">` (Home hero background, `window.GradientASCII`) |
| 2775–9601 | Single inline `<script>`: helpers → tour → state → shell → every view → render/polling → actions → boot IIFE |
| 9602–9603 | `</body></html>` |

## Static shell (2749–2773) — ids other code depends on

```
#app.app
  aside.side
    .side-head  img.logo / img.mark, button#collapseBtn[data-act=collapse]
    nav#nav                     ← drawShell() fills this
    #foot.side-foot             ← drawShell() fills this (Styles/Settings/AI card/account+bell)
  .scrim[data-act=menu]
  main#main
    header.topbar
      button#menuBtn[data-act=menu]
      span#tpic                 ← creator avatar on creator pages
      .titles > h1#title + p#subtitle
      nav#utabs                 ← tab pills (discover / campaigns / creator), sliding .ind
      #actions.row              ← appsBar() + per-view buttons
    #vbanner                    ← one status banner at a time (ffmpeg/disk/AI/update/verify)
    #heroSlot                   ← Home hero only (composer lives here, outside #view)
    #view.content               ← every view renders here
dialog#clipdlg, dialog#formdlg, dialog#schdlg
input#file[type=file][hidden]   ← upload picker, change handler wired at boot
#toasts, #bellpop.pop, #acctpop.pop.menu
```

Shell contracts that must not break:

- `#app.mini` = collapsed sidebar (76px, labels/counts/`h4` hidden),
  persisted in `localStorage["mini"]`; `#app.open` = mobile drawer +
  scrim (≤900px); `#app.studio` = sidebar/topbar/hero/banner hidden,
  Studio fills the screen (CSS ~2416).
- `drawShell()` (3305) re-renders `#nav`, `#foot`, `#vbanner`, `#tpic`,
  `#utabs`, `#title`, `#subtitle`, `#actions` on **every** `render()`
  and on a 15s status interval. Anything stateful placed inside those
  nodes is wiped; shell markup must be a pure function of `S`.
- Guided tour (2899 `startTour`) points at literal selectors:
  `#addform`, `#nav [data-v="discover"]`, `#nav [data-v="campaigns"]`,
  `#nav [data-act="newcreator"]`, `#nav [data-v="library"]`,
  `#foot .ai-card`, `#foot .me`. Those elements must stay in `#nav` /
  `#foot` with those attributes/classes.
- Boot (9576+) sets `#collapseBtn`/`#menuBtn` icons, restores `.mini`,
  wires `#main` scroll → `.topbar.stuck`, loads `/api/status`, routes
  from the URL, starts `loop()` polling + intervals.
- `moveInd()` (3293) animates `#utabs .ind` under `.tabbtn.on`;
  `drawShell` calls it after filling `#utabs`.

## Routing / view switching

- `ROUTES` (4032): `overview:""` (Home, `/app`), `library:"videos"`,
  `discover:"live"`, `campaigns`, `studio`, `schedule`, `styles`,
  `usage:"ai"`, `settings`, `updates`. Creator pages are pseudo-views
  `c:<creatorId>` → `/app/creators/<id>[/setup|/campaign]`.
- `pathFor` / `fromPath` / `remember` (4033–4068): URL ↔ view+tab,
  `history.pushState`, `popstate` handler. Legacy paths are honoured
  (`/app/settings/templates` → styles, `/app/settings/ai` → usage).
- `go(v, tab, fromHistory)` (4069–4118) is the single view switcher:
  validates creator, Studio leave animation, sets `S.view`/`S.ctab`
  (+ `S.stab`/`S.cpv`/`S.dzv`/`S.styv`), writes `#heroSlot` (Home hero
  with `#add` composer + `#appAscii`) and `#view` mount points per
  view, calls that view's loader/draw, `drawAdd(...)` if `#add`
  exists, starts/stops GradientASCII, `render()`, Home also
  `loadOverview()`.
- `setTab(t)` (4119) — creator page tabs (clips/setup/campaign):
  `#stream` persists across tabs so the live player never restarts.
- `render()` (8857): `drawShell + drawJobs + drawStream + drawSelBar`
  always, then per-view redraws. `tick()` (8866) polls `/api/sync`
  (versioned; unchanged = cheap no-op), refreshes Home overview when
  stale; `loop()` (8905) adapts poll rate (1–4s active, 20s hidden).

### Views and their mount points (written by `go()`)

| View | `#view` content | Main draw/load functions |
|---|---|---|
| `overview` (Home) | `#homeRise #homeLive #homeCamps #ov` + hero in `#heroSlot` | `drawRising`, `drawHomeLive`, `drawHomeCamps`, `drawOverview`, `drawAdd("hero")` |
| `library` (All videos) | `#add #jobs` | `drawAdd("compact")`, `drawJobs` (5242) |
| `discover` (Streamers) | `discoverPage()` or `myStreamers()` | `drawDiscover`, `loadDiscover/Famous/Live` |
| `campaigns` | `#cpv` via `campaignsPage()` | `drawCampView`, `loadCampaigns`, `loadMyCamps`, `drawClipVaultCamps` |
| `c:<id>` (creator) | `#stream #cbody` | `setTab`, `drawCreatorForm`, `drawCampBar`, `drawJobs`, `drawLog` |
| `schedule` | `#sched` | `loadSchedule`, `drawSchedule` (5816) |
| `studio` | `#stu` | `drawStudio` (7463) → `drawStudioReal` (7514) |
| `styles` | `#setbody.sty-page` | `loadTpls().then(tplRoute)`, template editor |
| `usage` (AI) | `#aikey #usage` | `drawAiKey`, `loadUsage`, `drawUsage` |
| `settings` | `#sform` | `drawSettings` (6913) |
| `updates` | `updatesPage()` | What's-new list (`WN`, ~3524) |

## Home (`overview`) composition, pre-rewrite order

1. Topbar: title "Home", subtitle greeting + streamer/recording
   count, `appsBar()` + GitHub Star / Support buttons (if
   `S.status.links` set).
2. `#vbanner` (only if a problem/update/verify state applies).
3. Hero (`#heroSlot`, written in `go()` 4097): GradientASCII bg
   `#appAscii`, `updCard()` pills (3554: live-campaigns pill +
   connect-Instagram/TikTok pill when applicable), H2 "What do you
   want to clip today?", subline, `#add` composer (`drawAdd("hero")`,
   4131 — link paste/upload, options, Make clips; form id `#addform`,
   input `#url`).
4. `#homeRise` — Rising now: streamers' fastest-growing new YouTube
   videos (`loadRising` → `/api/rising`, `drawRising` 3993; empty
   string when no streamer has YouTube).
5. `#homeLive` — Live campaigns: top-4 ClipVault campaigns by budget
   (`loadHomeLive`/`drawHomeLive` 3714, data via
   `/api/clipvault/campaigns`, cards `cvCard`).
6. `#homeCamps` — Campaigns paying now: top-4 from `S.cp.rows`
   (`drawHomeCamps` 4002, `/api/campaigns`, cards `cpCard`).
   Note: Home therefore shows two campaign blocks back to back.
7. `#ov` — overview (`loadOverview` → `/api/overview`,
   `drawOverview` 5711): 4 stat tiles (recording / clips today /
   posted today / waiting+failed), Activity card (14-day
   `barChart` + KPIs) beside AI card (`aiCard` 3030), Next steps
   (`nextSteps` 5703, only when setup is incomplete), Streamers
   table, Post queue table (pause/resume, cancel/retry;
   `data-act=pause|pcancel|pretry`, hidden when `postSoon()`).

Home data refresh: `tick()` re-fetches `/api/overview` + `loadRising`
when jobs change or >20s stale; 15s interval re-runs `drawShell` +
`drawOverview`; `render()` re-runs `drawHomeLive`.

## Sidebar, pre-rewrite order (`drawShell` 3305)

`#nav`: Home · All videos (working/count badge) · Streamers (count) ·
Campaigns (my-campaigns count) · Studio · Schedule (dot, hidden when
`postSoon()`) · "Your streamers" heading · creator rows (live-first,
Rec/Live tags) · `dzSuggest()` suggestions (only <3 creators) ·
New streamer · Owner/Admin link (admin only).
`#foot`: Styles · Settings · AI card (`#foot .ai-card`, → usage) ·
account row `.me` (`.me-btn[data-act=acctmenu]` + bell
`[data-act=bell]` with unread dot). Styles/Settings/AI/account only
render when `S.status.user` exists; AI card only when `S.status.ai`.

Nav item contract: `button.nav-item[.on][data-act=go][data-v=<view>]`
with `span.label` + optional `span.count` / `span.working` /
`span.sb-tag` / `span.sb-dot`; creator rows use `data-v="c:<id>"`
and an avatar (`cav()`) instead of an icon. The delegated click
handler dispatches `data-act="go"` → `go(data-v, data-t)`.

## JS sections (inline script)

| Lines | Section |
|---|---|
| 2776–2897 | Helpers: `$ $$ esc`, icon set `I` + `ic()`/`navIc()`, `api()`/`send()`, `toast`, `put` (innerHTML only if changed), `ask`/`askOpts` dialogs |
| 2898–3020 | Guided tour (`startTour`) |
| 3021–3028 | State `S`, `D`, `creatorId/creator/jobOf` |
| 3029–3393 | Shell: `aiCard`, `PLAT`, `APPS_BAR`/`appsBar`, live-player helpers, notifications/feedback/update prompts, `greeting`, `moveInd`, **`drawShell`** |
| 3394–3767 | Live now / discover (`dz*`), What's new (`WN`, `updCard`), starting-job placeholders, Home live campaigns (`drawHomeLive`) |
| 3768–4031 | Campaigns (find/mine, ClipVault campaigns `cv*`, `cpCard`), Rising now, Home campaigns |
| 4032–4129 | Routing (`ROUTES`, `pathFor/fromPath/remember/go/setTab`) |
| 4130–4662 | Add bar / composer (`drawAdd`, attachments, link lookup, upload `sendFile/sendBig`, `makeClips`) |
| 4663–5267 | Clips + jobs (`clipHtml`, live recording panel + timelines, selection, `drawJobs`) |
| 5268–5682 | Creator pages (setup form, per-creator campaigns, campaign geometry/preview, activity log) |
| 5683–5743 | **Overview/Home** (`loadOverview`, `barChart`, `nextSteps`, `drawOverview`) |
| 5744–6076 | Schedule / planner |
| 6077–6246 | AI usage + AI key setup |
| 6247–6901 | Templates/styles (picker, editor, streamer-cam box) |
| 6902–7063 | Settings |
| 7064–7295 | Clip editor dialog (`openClip`, posting, TikTok) |
| 7296–8856 | Studio editor (`STU_IC` defined 7297 — used by `drawShell`, safe only because shell first runs at boot), render + polling (`render/tick/loop` 8857–8912) |
| 8913–9575 | Actions: delegated `click`/`change`/`submit`/`input` dispatchers (`data-act` values), drag-drop upload |
| 9576–9601 | Boot IIFE + intervals |

## CSS sections (`<style>` 11–2747)

Frame/sidebar/topbar 33–212 · collapsed sidebar (`.app.mini`)
194–212 · buttons 213 · fields 228 · surfaces/cards 249 · **home
hero + composer 285–435** · **home blocks (tiles/activity/steps)
436–585** (settings/AI styles are interleaved in this range) ·
jobs+clips 586 · live 636 · tables/logs 665 · plans 677 · dialogs/
toasts 687 · AI status/usage 764 · Live now 804 · What's new 812 ·
big player 885 · stream cards 933 · Rising 951 · Campaigns 978 ·
campaigns-on-Home 1018 · preview/Start popup 1127 · creator popup
1188 · sidebar suggestions 1239 · motion/hover 1248 · responsive
1282–1299 (+640px block ~1350) · guided tour 1300 · Schedule 1359 ·
Planner 1553 · clip cards 1630 · clip editor 1674 · My campaigns
1873 · trending live 2013 · templates/style picker 2156–2416 ·
Studio 2417–2747.

Responsive breakpoints that matter to shell/Home: 1100px (tiles 2-col,
home-grid stacks), 900px (sidebar becomes drawer, menu button shows,
hero/content padding shrinks), 760/640/560px (utabs wrap, composer
bar wraps, tiles compact, tables stack).

## API surface

91 distinct `/api/...` path fragments in the file (template-literal
variants counted separately). Groups: `status/sync/overview/rising`,
`jobs/.../clips/...` (+live record controls), `creators`, `discover`,
`campaigns` + `clipvault/campaigns` + `my-campaigns`, `posts`,
`schedule`, `accounts`, `templates`, `studio/library`, `ai` (+key/
models/test), `usage`, `settings`, `notifications`, `upload`,
`storage`, `speech`, `auth`, `update`, `alerts`, `app`.
Home itself calls: `/api/status`, `/api/sync`, `/api/overview`,
`/api/rising`, `/api/clipvault/campaigns`, `/api/campaigns`
(+ `/api/my-campaigns`, `/api/templates` at boot for counts/pickers).
Section-1 rewrite must keep the exact same set of `/api/*` paths.

## Entanglement notes (why section 1 is a careful slice)

- `drawShell` is called from ~24 places and re-renders shell nodes
  wholesale; Home blocks re-render on poll ticks. New shell/Home
  markup must stay pure functions of `S` with the same mount ids.
- Composer (`drawAdd`) is shared by Home hero, All videos and creator
  clips tab; its internals are **not** Home-only. Section 1 may
  restyle/reposition the hero around `#add` but must not rename
  `#add`, `#addform`, `#url` or composer classes other views use.
- `aiCard()` is used only inside `drawOverview`; `.card/.card-head/
  .btn/.pill/table` styles are global across views — Home card
  restyles must be scoped (e.g. under `#ov` / new Home classes), not
  by changing the global rules other views rely on.
- Campaign cards (`cvCard`, `cpCard`) and Rising cards (`riseCard`)
  are shared with Campaigns/Discover views; Home may reorder the
  blocks and restyle their Home containers, not fork the cards.
- `STU_IC` (Studio nav icon) is defined at 7297, far below
  `drawShell`; do not call `drawShell` earlier than boot does.
