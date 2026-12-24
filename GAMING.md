# Gaming streams

Studio's core loop assumes talk: read a transcript, pick the moments. A game stream is mostly
not talk — it is gameplay, a facecam and a person reacting. Four mechanisms bridge that gap.

## 1. The game is identified, and the copy follows it

`studio/games.py` works out the game from, in order: the `game` field on the creator's Setup,
the live stream's title, then the video title and file name. The creator's own setting wins,
so a regular can be pinned to their game even when a title says nothing. Twenty-three games are
recognised by name, among them GTA VI, GTA V, Fortnite, Minecraft, Valorant, Elden Ring,
Palworld, Helldivers 2, Cyberpunk 2077, Marvel Rivals, The Finals and Rocket League.

Knowing the game changes two things:

- **The AI is briefed** (`GAME_RULES` in `studio/brain.py`): pick plays, deaths, jump scares,
  glitches, discoveries and reactions; hooks are what was said, or a two-or-three-word name for
  what happened ("1 VS 3", "THE SHOT", "CLUTCH") — never a sentence needing the game explained;
  titles name the game when the clip is about it.
- **Posts carry the game's tags** whatever the AI wrote (`_tidy` in `studio/brain.py`):
  `#GTA6 #GTA6Game #ViceCity #RockstarGames #GTA6Launch` for GTA VI, `#GTA5 #GTAOnline #GTA5RP`
  for GTA V. Viewers search the game, not the word "gaming".

The game is a hint for wording, never a filter: a chat stream mislabelled GTA 6 still gets
clips, just with GTA tags. A game outside the hand-written list gets no special tags; adding
one is a line in `studio/games.py`.

## 2. Chat excitement counts people, not messages

One Twitch account can send fifty messages a second, so a wave of one emote used to look like a
crowd erupting. The chat reader (`studio/live.py`, `_chat`) now keeps names alongside counts,
and both excitement checks use distinct people:

- the spike watcher (`_chat_spike`) needs a message jump backed by more different people than
  usual;
- the reaction judge (`judge_signals`) is told how many people were talking per slice, so a
  bot storm does not read as a crowd.

If names cannot be read, behaviour falls back to counting messages.

## 3. The facecam is located; the game fills the frame

The "blur" layout letterboxes 16:9 into a band — fine for a talking head, poor for gameplay,
where the action becomes a thin strip. The **gameplay** layout fills the 1080x1920 frame with
the game (centre-cropped, like "Fill screen") and places the webcam in the top corner, so play
and reaction are visible together.

Finding the webcam (`studio/facecam.py`) exploits the one thing a webcam has that a game almost
never does: a straight border that never moves.

- Frames spread through the video are examined small (320x180).
- For each row and column, change along that line is counted and the median taken across
  frames, so one busy moment cannot invent a border.
- Standout lines are candidate borders; any rectangle they form with the frame edges is a
  candidate — corner, edge, margin all round, square or upright webcams included.
- **The inside must be comparatively still.** Game panels have straight borders too, but the
  game moves behind them; a person in a room shifts only slightly. On a real stream the webcam
  measured 4 where minimap, chat column, HUD panel and scoreboard measured 33–50.
- Borders are re-measured on a full-size frame, to the pixel.

One frame is also shown to the configured AI — reading a picture of a person is something a
model does far better than measurement, and it costs one call per stream, not per clip. Its
answer is used only in ways that cannot do harm: choosing which measured rectangle is the
webcam, or being snapped onto real borders and checked like any candidate. A text-only model, a
refused picture or a nonsense answer leaves the measurement alone; "no webcam" from the model
is believed, and the stream is simply cropped. That small JPEG goes to the same AI service the
transcript already goes to; with no AI configured, no picture leaves the machine.

Only a confident answer is used. No webcam found means "Fill screen" — still the right shape
for a game.

| Check | Result |
|---|---|
| Webcam top-left on a real GTA V stream | 289x162 in a 1280x720 picture, high confidence |
| Game panel bottom-right on a real stream | Refused: it moves with the game behind it |
| Time | About 1–4 seconds, once per video or stream |

## 4. Ad breaks and frozen screens are skipped

`studio/quality.py` finds stretches where nothing moved and drops clips sitting inside one —
the difference between a gameplay clip and a sponsor read on a stream stitched with commercials.

## Honest limits

- **It does not watch the stream.** Words, loudness and chat are the signals; one frame is
  looked at once to find the webcam. It cannot tell a headshot was good, only that the streamer
  reacted.
- **It does not know the story.** "He got the polaroid photo" means nothing unless said aloud.
- **Scores are a shortlist.** Gaming and fast-cut content are exactly where paid clippers draw
  complaints for missing jokes and context. Treat suggestions as candidates and keep the final
  call — especially the hook line — for yourself.

## Launch-night settings

A roster of game streamers on a launch night uses:

```json
{ "style": "hype", "layout": "gameplay", "min_len": 15, "max_len": 60,
  "max_clips": 6, "min_score": 65, "auto_watch": false, "buffer_min": 10,
  "live_per_hour": 4, "ai_every_min": 3, "ai_only_on_spike": true }
```

`min_score` 65 instead of the default 80: launch night is chaotic, and a tighter bar means
fewer clips. One related setting is an environment variable,
**`CLIPVAULT_STUDIO_LIVE_AI_TIMEOUT`** (45 seconds by default): how long one AI answer may take
on a live stream. Short on purpose — the AI runs on its own thread while speech keeps being
written and "clip that" keeps working, so a slow answer costs one check, not the stream.

## Tests

`tests/test_games.py` (17 checks) covers game reading, tags, and game tags being added without
losing the AI's own. In the suite it runs as *"knowing which game a stream is"*.
