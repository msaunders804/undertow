---
name: what-we-learned-clips
description: Download the video clips for a "What We Learned" entry. Takes the take/clip chart from /what-we-learned plus the user's YouTube links and timestamps, and cuts every clip into clips/<today's date>/. Use when the user says "what-we-learned-clips", "pull the clips", or pastes YouTube links/timings for the takes.
argument-hint: "[YouTube links + timings per team]"
---

# What We Learned — Clips

Cut each clip from YouTube into `clips/<YYYY-MM-DD>/` (today's date). `clips/` is gitignored, so nothing here gets committed.

## 1. Match the clip list to the user's links

- **Clip list:** use the take/clip chart from this conversation if there is one. Otherwise use the `Clip:` lines
  of the latest entry in `docs/what_we_learned/LOG.md`.
- **The user's input:** a YouTube link and a timing for each clip. Each clip can have its own link, or one link
  can cover several clips (a full game). Timings can come as:
  - `12:30-12:48`
  - `1:02:10 to 1:02:25`
  - a start time plus a length, e.g. "start 5:40, 20s"
  - `?t=` in the URL. Treat that as the start, and use 15 s unless the user gives a length.
- Match each input to a team by the team code or the game/moment the user names. If any clip has no link or timing,
  list the missing ones and ask. Don't guess timestamps: game-clock times from the chart are *not* video times.
- Users sometimes send only some clips. Download those and list what's still missing.

## 2. Write the manifest and download

Write the manifest to the scratchpad as `wwl_clips.json`:

```json
[
  {"name": "BOS_Fillier_goahead", "url": "https://www.youtube.com/watch?v=...", "start": "1:02:10", "end": "1:02:28"},
  {"name": "NY_Fillier_EN",       "url": "https://www.youtube.com/watch?v=...", "start": "1:44:05", "duration": 15}
]
```

Name each file `<TEAM>_<Player>_<moment>`, e.g. `SJ_Connors_firstgoal`, so files sort by team.
Then run from the repo root (Git Bash):

```bash
uv run python scripts/download_clips.py "<scratchpad>/wwl_clips.json"
```

Options:
- `--vertical` also writes 1080x1920 TikTok copies to `clips/<date>/vertical/`, center-cropping landscape footage.
  Use it when the user asks for vertical or TikTok-ready versions.
- `--pad 2` adds 2 s before and after each clip.
- `--date YYYY-MM-DD` overrides the folder name.

The script finds yt-dlp and ffmpeg on PATH or in their winget install folders. It forces h264+aac, because YouTube
serves AV1/Opus by default and the user's editors and phones may not open those. Downloads can take a while,
so run the command with a long timeout.

## 3. Record it in the log

In the matching entry of `docs/what_we_learned/LOG.md`, add a line under each team's `Clip:` line
(or replace it, if one is already there):

```
  - Video: <YouTube link> @ <start>-<end> → `clips/<date>/<file>.mp4`
```

Use the timing actually downloaded, and drop tracking parameters like `&t=7s` from the link.
Extra clips such as an intro go on their own line under the entry's intro paragraph, e.g.
`Intro: <link> @ <start>-<end> → `clips/<date>/INTRO.mp4``.
If the clip you used differs from the planned `Clip:` description, update that description to match.

## 4. Report back

Show the chart again with a status column (file name, or what failed and why). Give the folder path.
If a download fails, check the cause. The script already retries each clip five times, because YouTube
randomly answers with 403 Forbidden (it shows up as "ffmpeg exited with code 3436169992"), so a clip that
still fails is usually age-restricted, private, or has a start time past the video's length. Tell the user
instead of retrying blindly.

Lessons from earlier weeks:
- **Check what a clip shows** when the user says it's wrong. Grab a few frames with ffmpeg and look: a
  timestamp that lands on the replay (or the next faceoff) instead of the live goal is the usual cause.
- **Replacing a clip: give it a new file name.** CapCut caches imported media by file name, so a re-cut file
  saved under the old name still shows the old length there.
