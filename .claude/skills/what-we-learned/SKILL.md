---
name: what-we-learned
description: Write the next "What We Learned" entry for the Undertow video series. Reads the latest games from the Undertow database, analyzes every game since the last entry, writes one hot take per team (checked against past takes so nothing repeats), and logs them with a clip shot list. Use when the user says "what we learned", "/what-we-learned", or asks for this week's/weekend's takes.
argument-hint: "[title] [--since YYYY-MM-DD] [--until YYYY-MM-DD]"
---

# What We Learned

The output is **text for a video the user edits themselves**. Do not render images.

**Conferences (2026-27).** Everything is grouped East first, then West. The playoffs are the top 4 in each conference,
so a team's race is against its own conference.

| East | West |
|---|---|
| Boston (BOS) | Detroit (DET) |
| Hamilton (HAM) | Minnesota (MIN) |
| Montréal (MTL) | San Jose (SJ) |
| New York (NY) | Seattle (SEA) |
| Ottawa (OTT) | Vancouver (VAN) |
| Toronto (TOR) | Vegas (VGS) |

The digest reads each team's conference from the database (`pro_team.conference`, set from
`src/undertow/data/conferences.json`). If the league realigns, change it there and in this table.

## 1. Get the digest

Run from the repo root. It needs `DATABASE_URL` pointing at the Undertow database (read-only access is enough):

```bash
PYTHONIOENCODING=utf-8 uv run python -m undertow.content.wwl_digest $ARGS
```

**In a Claude cloud session** the database cannot be reached. Read the digest that the `What We Learned digest` GitHub
Action publishes every Saturday morning instead (it ends the day before it runs):

```bash
git fetch origin wwl-digest && git show FETCH_HEAD:digest.md
```

Check its `Generated:` line first. If it is more than 24 hours old, or an entry was added to `LOG.md` on `main` since,
the digest is stale: stop and say so, and ask for the action to be run again from the repo's Actions tab. Never write
takes from a stale digest.

- There is no update step: the Undertow worker keeps the database current on its own. If a game you expect is
  missing, it isn't final in the database yet. Say so rather than guessing its score.
- With no `--since`, the window starts the day after the last entry in `docs/what_we_learned/LOG.md` and ends today
  (Eastern). Pass `--since`/`--until` when the user names a specific stretch, such as "opening weekend" or "week 3".
- If the digest says "No finished games", tell the user and stop. Don't write takes from stale data.
- For each game, the digest gives the score (with OT/SO), venue and crowd, the official YouTube highlight
  (`Highlights:` line, the same video the Game in Review embeds, or "not posted yet"), shots by period, PP, faceoffs, hits,
  goalies (with career baseline), every goal with its time and tags, the shootout, the three stars, and the
  **storylines the Game in Review wrote for that game**. Storylines are good raw material, but check any number
  you use against the lines above them. Scorers who switched teams or have no prior PWHL regular-season games
  are flagged.
- A line starting "Data check failed" means the site hid part of that game's review. Don't quote those numbers.
- Each game is tagged as an East game, a West game or cross-conference.
- Teams come in two sections, `Teams — East` and `Teams — West`, each starting with that conference's standings
  to date. For each team it gives the ready-made `Games:` line, the window line with PP and PK, season to date,
  last season's baseline, the site's latest playoff chances, and **every previous take for that team**.

## 2. Write one hot take per team that played

For each team, read its previous takes first. A new take must do one of these:
- **Spot a real change** vs. last season or vs. earlier this season (`↑ improvement` / `↓ decline`).
  These are the priority: say what moved and by how much.
- **Confirm** an earlier take with new evidence (`confirmed`), naming which take.
- **Reverse** an earlier take that the data now contradicts (`reversed`). Own it, because that makes good content.
- **Start a new storyline** (`new`), for expansion teams or a player emerging.

Never repeat an earlier take with the same angle. If the only story is the same one, find a different angle
(special teams, a period split, goaltending, home/road, the standings, or a standout player).

Rules for takes:
- **The take is for TikTok.** It should be one short, punchy line, about 12 words at most, said in one breath on camera.
  No stat dumps and no clauses joined with colons or semicolons. Numbers go in `Evidence:`, not in the take.
  Good examples:
  - "Callie Shanahan might be the answer in net that NY never had last year."
  - "Same Montreal: one goal is enough when Desbiens is in net."
  - "Kristen Campbell just stole Vancouver a win."
  - "Seattle's defense finally showed up: just 14 shots allowed."
  - "BOS power play wins games."
  - "Nobody in the league is outshooting opponents like Vegas."
  Too long: "The East's best team last year opened by mustering 20 shots against the team that finished 12-15-3."
- **Be honest, positive or critical.** Lead with the real story. When a team is genuinely good, celebrate it.
  When a team is struggling, it's fine to say so plainly: "HAM is wildly inconsistent." "SJ is struggling to play cohesively."
  Lean positive when the evidence could go either way, and keep critical takes about the team's play, never personal.
  Either way the take has to be true and backed by numbers, and the other side goes in `Evidence:` as a watch item or bright spot.
- **Lean team-level, but player takes are fine.** Most takes should say something about the team: its offense,
  defense, special teams, standings, a franchise milestone or a trend. Make it about a player when that player is clearly
  driving the team's story, such as "Serdachny is running SEA's offense" or "Avi Adam is MTL's best rookie."
  There's no fixed cap. A single big night on its own usually belongs in `Evidence:`.
  - Instead of "Kirsten Simms put up five points in one night." → "Toronto went from the league's worst offense to one of, if not the, best."
- **Hedge to match the evidence.** Words like "once again", "huge", "like no other" or "best" need data behind them.
  When they go further than the numbers, soften the wording ("one of the best") or flag it in `Evidence:` with a caveat.
- Hot is fine, but every take needs the numbers behind it in `Evidence:`.
- Use team-level evidence over single-game noise when there's more than one game; say the sample size when it's small.
- Playoff chances come from the site's season simulation. Quote them as "our model gives them X%", not as a sure thing.
- Only call a player a debut or rookie if the digest flags them. "No prior PWHL reg-season games in DB"
  only means our DB has none; word it carefully.
- Every claim must match the digest exactly: period, time, scorer, shot counts.
- **Conference context is fair game, and often the better story:** "first place in the West", "two points
  clear of 5th in the East", a win over a conference rival. Use the conference standings from the digest, and
  never compare a team's place against the other conference. A cross-conference result doesn't swing the
  race the way a conference game does, so don't frame it as one.
- Words like "the East's best team" or "last year's worst team in the East" need the conference standings to back them up.
  2024-25 and 2025-26 had no conferences, so for last season say "the league's" instead.

## 3. Log it

Append a new entry to `docs/what_we_learned/LOG.md` (newest at the bottom) in the exact format shown at the top
of that file. The script parses `- **CODE** [tag] — take`, so keep that shape. Put the East teams under `### East`
and the West teams under `### West`, keeping the two teams from the same game next to each other. Each team gets:
- the take line,
- `Games:` with the team's record in the window and every game it played, oldest first, from that team's side.
  This line goes on screen, so keep it exactly in this shape:
  `Games: 2-1-0 · W 4-2 vs OTT · W 2-1 (SO) @ TOR · L 2-3 vs MTL`
  - Record is W-L-OTL for the window. OT and shootout losses count in the third number.
  - Each game: `W`/`L`, the team's goals first, then `vs` (home) or `@` (road) and the opponent's code,
    plus `(OT)` or `(SO)` when it went past regulation.
  - The digest prints this line for every team. Copy it as is. Never work a score out from the goal list,
    because shootout winners don't appear there.
- `Evidence:` with the numbers,
- `Clip:` with the game, period and time of the moment to cut for the video (use the goal times from the digest).
  `/what-we-learned-clips` adds a `Video:` line under it later.

Opening Weekend and Week 2 use an older `Final:` line (`AWAY x @ HOME y`) instead of `Games:`. Leave them as they are.

End the entry with a **Watch next time** list, one line for the East and one for the West, saying what the next
entry should check. That list is what keeps the series cumulative.

## 4. Report back

Give the user two things.

**1. The video cards**, one per team, East then West, in standings order within each conference. Each card is what goes
on screen for that team's segment: the team and its window record, every game it played with the score, then the take.
Put them in a code block so they copy cleanly:

```
EAST

BOS (3-0-0)
W 4-2 vs OTT · W 2-1 (SO) @ TOR · W 3-2 vs MTL
BOS power play wins games.

TOR (1-0-1)
W 10-2 vs HAM · L 1-2 (SO) vs BOS
Toronto went from the league's worst offense to one of, if not the, best.

WEST
...
```

The games line is the `Games:` line from the log without the record (the record sits next to the team code).

**2. The clipping tables**, two markdown tables, **East** then **West**:

```
**East**

| Team | Games | Take | Clip | Highlights |
|---|---|---|---|---|
| CODE | W 4-2 vs OTT<br>W 2-1 (SO) @ TOR | <take> | <AWAY @ HOME>, <period> <time>, <what happens> | <YouTube link of the clip's game> |

**West**

| Team | Games | Take | Clip | Highlights |
|---|---|---|---|---|
| ... |
```

List each game on its own line in the Games cell, separated by `<br>`. The Highlights cell is the link from the
digest's `Highlights:` line for the game the clip is from, so the clip can be cut from it; write "not posted yet"
when the digest says so. Never link a video the digest did not give.

**One email.** When this runs as the Saturday scheduled task, send everything above (the video cards, then the
clipping tables with their highlight links, then a link to the pull request with the log entry) in a single email.
Send no other email: a failed digest run already sends its own failure notice from GitHub.
Point them to the log. Don't commit unless asked.
For footage, `/what-we-learned-clips` cuts the clips with `scripts/download_clips.py` into `clips/` (gitignored).

## 5. When the takes are final: put them on the site

Megan usually rewrites the drafted takes. Once she has sent her final wording and it is in the log, copy that
entry's takes into `src/undertow/content/takes.json`, which shows each take on its game's review page under
"What we learned":

```bash
uv run python -m undertow.content.wwl_digest --write-takes              # the latest entry
uv run python -m undertow.content.wwl_digest --write-takes "Week 3"     # the entry whose title starts so
```

- A take goes on the game its `Clip:` line names, or else on the team's last game of the window. A team's earlier
  take for that game is replaced, so running it again after an edit is safe.
- Only ever do this with Megan's final words, never with drafted takes she hasn't approved: the site's rule is that
  takes are hers and never generated.
- Show her the `takes.json` diff, then ship it with the log change in one pull request (nothing goes to `main`
  directly).
