# HockeyTech feed notes (Phase 0)

Probed Oct 12, 2026 with ~25 requests total, 2 s apart, User-Agent `UndertowSports-research/0.1 (contact email)`. Recorded responses are in `tests/fixtures/hockeytech/`. The feed is unofficial and undocumented; everything here was observed, not promised.

## Access
- Base: `https://lscluster.hockeytech.com/feed/index.php`
- Common params: `key=<appKey>&client_code=pwhl&fmt=json`
- The key and client code are embedded in the public `thepwhl.com/en/stats/` page (`var appKey`, `var clientCode`). **The key goes in config (`HOCKEYTECH_KEY`), never in code.** It is not repeated in this doc. The recorded fixtures do contain it in their `Parameters` block (it is the public site key, not a secret, but do not copy it into code or config files in the repo).
- Two response shapes: `modulekit` returns `{"SiteKit": {...}}` plain JSON. `statviewfeed` returns JSON wrapped in parentheses `( ... )` (JSONP style), so the adapter must strip them. `feed=gc` returns `{"GC": {...}}`.
- All numbers inside `modulekit` are **strings**. `statviewfeed gameSummary` uses real ints. The adapter must normalize.

## Endpoints verified

| Need | Request | Fixture |
|---|---|---|
| Season list | `feed=modulekit&view=seasons` | `seasons.json` |
| Teams | `feed=modulekit&view=teamsbyseason&season_id=N` | `teams_2026-27.json` |
| Schedule | `feed=modulekit&view=schedule&season_id=N` | `schedule_*.json` |
| Roster (per team) | `feed=modulekit&view=roster&team_id=T&season_id=N` | `roster_bos_*.json` |
| Player bio/career | `feed=statviewfeed&view=player&player_id=P&season_id=N&site_id=0&lang=en` | `player_52.json`. Used weekly per current player for birthplace, nationality and the bio (`info.bio`, an HTML list); the response is not stored. |
| **Box score (primary)** | `feed=statviewfeed&view=gameSummary&game_id=G` | `gamesummary_*.json` |
| Game summary (alt.) | `feed=gc&tab=gamesummary&game_id=G` | `gc_gamesummary_210.json` |
| Play-by-play | `feed=gc&tab=pxpverbose&game_id=G` | `pxp_210.json` |
| Season leaders table | `feed=statviewfeed&view=players&...` | **not usable yet**: returned a header-only response with the parameters I tried. Not needed, since we compute totals from game lines. |

## IDs and seasons
- Player, team, game and season IDs are stable integers. The same player ID (e.g. 52) appears in rosters, box scores, and play-by-play. `person_id` is a separate cross-season ID (52 -> 54).
- Seasons: **11 = 2026-27 Regular Season** (feed says Dec 4, 2026 to Apr 19, 2027), **10 = 2026-27 Pre-Season**, 9 = 2026 Playoffs, **8 = 2025-26 Regular Season**, 7 = 2025-26 Preseason, 6 = 2025 Playoffs, 5 = 2024-25 Reg, and so on back to season 1. **2025-26 (season 8) is fully retrievable, 120 games, all Final.** Good for replay testing and rankings.
- Teams 2026-27 (12): BOS 1, MIN 2, MTL 3, NY 4, OTT 5, TOR 6, SEA 8, VAN 9, DET 10, HAM 11, **LV = id 12 with code `VGS`**, SJ 13. ID 7 is unused. Use the **ID** as the key. Abbreviations differ from the plan (VGS, not LV).
- Team names in the feed: "PWHL Las Vegas", "PWHL San Jose", "PWHL Detroit", "PWHL Hamilton" (placeholders, no nickname yet), and "Montréal Victoire" (accent).

## Game status and result type (schedule feed)
- `status`: `1` scheduled, `4` final. In-progress and intermission values are **not yet observed** (no live game to look at). Also watch `started`, `final`, `period`, `game_clock`, `intermission`.
- `game_status` is a display string: `"Final"`, `"Final OT"`, `"Final SO"` (2025-26: 90 / 20 / 10 games). **This is the regulation vs OT vs SO marker** needed for goalie win scaling. Scheduled games show the start time here instead.
- `overtime` and `shootout` flags also exist per game. `hasShootout` and an `OT1` period id appear in the box score.
- `last_modified` exists per game, useful to skip unchanged games.
- Postponements, Takeover Tour: `venue_name`, `venue_location`, `schedule_notes`, `time_tbd`, `date_tbd` are all present; `timezone` is `America/Toronto` for 173 games and `America/New_York` for 7. `location` is a venue ID. **Nothing flags a Takeover Tour game directly**; infer from venue != home arena.

## Stats available per game (box score)

**Skaters** (`homeTeam.skaters[].stats`): `goals, assists, points, penaltyMinutes, plusMinus, faceoffAttempts, faceoffWins, shots, hits, blockedShots, toi`. Also `starting` and `status`.

**Goalies** (`goalies[].stats`): `timeOnIce, shotsAgainst, goalsAgainst, saves`. Goalies who did not play have zeros and `timeOnIce: null`.

Confirmed available: **G, A, SOG, PIM, +/-, hits, blocks, faceoffs, TOI, SA, SV, GA.** So **hits (0.1) and blocks (0.5) can stay in the default scoring table.**

**Not in the box line, must be derived:**
- **PPG/PPA, SHG/SHA:** each goal under `periods[].goals[]` has `properties.isPowerPlay`, `isShortHanded`, `isEmptyNet`, `isPenaltyShot`, `isGameWinningGoal`, plus `scoredBy` and `assists[]`. Power-play points = goals + assists on goals with `isPowerPlay=1` (same for short-handed). Use the goal list, not the box line.
- **GWG:** `properties.isGameWinningGoal`.
- **Shutout:** derive: goalie played the full game and `goalsAgainst == 0`. Not a field.
- **Goalie decision:** `goalieLog[]` has one row per goalie stint with `result` of **`W`, `L`, `SOL`** (and presumably `OTL`; not yet seen, so verify with an OT-loss fixture). Combined with `game_status` (`Final OT` / `Final SO`), this gives regulation win vs OT/SO win. In game 210 the winning goalie has several stints all marked `W`; take **one** decision per (game, goalie), not one per stint.
- **Shootout goals:** verified on game 227 (SO). Skater `goals` and goalie `goalsAgainst` **exclude** shootout goals (skater sum 1, GA sum 1 for the winner), and `periods[].goals[]` lists only regulation/OT goals. Only the **team** `stats.goals` and the schedule's `home/visiting_goal_count` add the +1 for the shootout winner. Shootout attempts are in `shootoutDetails`. So scoring from player lines already matches the plan's convention; never use team goal totals for player scoring. One game checked; confirm on a second SO game.

Position values in box scores and rosters are **granular: `C, LW, RW, LD, RD, G`** (the roster feed also has a bare `F`/`D` for a few unsigned players). Map to **F** (C, LW, RW, F), **D** (LD, RD, D), **G** in the adapter. Keep the raw value in the raw snapshot.

## Roster feed
- `status` on 2026-27 preseason rosters includes `Signed`, `Camp Invitee`, `None`, so it is not the plan's active/injured/LTIR enum. Needs a mapping, and the injury and LTIR signal is **not confirmed to exist**. Check again once training-camp rosters are announced (Oct 18).
- Roster feed is per team. 12 requests per full sync. Contains `player_id, person_id, first_name, last_name, tp_jersey_number, position, shoots, birthdate, height, status, team_id, rookie, veteran_status`. Headshots: `assets.leaguestat.com/pwhl/{240x240|120x160}/{player_id}.jpg`.

## 2026-27 calendar (180 games, 30 per team, confirmed)
- First game **Sat Dec 5, 2026**, last game **Sun Apr 18, 2027**. (The season record says Dec 4 to Apr 19; use the game dates.)
- **All-Star break:** no games Feb 28 to Mar 9. The fantasy week Mon Mar 1 to Sun Mar 7 is empty and skipped, as planned. The feed doesn't label it.
- **No holiday break:** games every week Dec 7 to Feb 28. Lowest weeks: Dec 5 opening (6 games, merged into Week 1), Mar 29 week (6 games), Mar 15 (8), Feb 8 (8).
- Games per fantasy week with the plan's calendar: W1 16 (Dec 5-13), then W2 9, W3 9, W4 11, W5 10, W6 10, W7 10, W8 9, W9 11, W10 8, W11 12, W12 11, W13 10 (Mar 8-14), W14 8, W15 11, **W16 6 (Mar 29-Apr 4)**, W17 10, W18 9. That matches the plan's 18 weeks. (W2-W12 from the weekly counts; week labels are from the plan's numbering.)

### Playoff-week imbalance (Plan 4.4 check) — **needs your decision**
Games per PWHL team:
- **W16 (Mar 29-Apr 4):** 1 game for everyone, except TOR with 2 and **LV with 0**. Every Las Vegas player scores nothing in the first fantasy playoff round.
- **W17:** most teams 2; HAM 1, NY 1, OTT 1, LV 1.
- **W18:** BOS, DET, NY, OTT, TOR, LV 2; HAM, MIN, MTL, SEA, SJ, VAN 1.
This is a bigger imbalance than the plan assumed. See [decisions.md](decisions.md) for the proposed fix (three 2-week playoff rounds). Other options: the "playoffs end one week before the regular season ends" setting (Plan 4.4), or 2-week playoff rounds. Raise with the commissioners before the draft, since it changes player value (especially for LV players).

## Findings from the full 2025-26 replay (Oct 13, 2026)
All 120 games of season 8 were fetched and checked (see `undertow.ingest.replay`). Zero integrity problems after the fixes below.
- **Result text differs by feed:** the schedule says `Final OT`, the box score says **`Final OT1`**. Match loosely (`FINAL` + `SO`/`OT` anywhere). Matching only the schedule spelling silently scored OT wins as regulation wins.
- **`OTL` exists** as a goalie result (20 games), alongside `L` (90) and `SOL` (10). Every game has exactly one `W` and one loss-type decision. Shootout games: 10, with skater goals equal to team score minus the shootout-winning goal in every one, so the shootout convention holds on all of them.
- **Empty-net goals are not charged to the goalie.** A team's skater goals can exceed the opposing goalies' goals against by the number of empty-net goals (`properties.isEmptyNet`). This happened in 34 regulation games.
- **Relief goalies** can appear in `goalieLog` with an empty `result` (6 cases): no decision.
- **Shutouts:** 30 across the season using "only goalie to play, 0 goals against".
- Roster fetches for 2025-26 returned 219 distinct players across the 8 teams; every position mapped to F, D or G.
- Request cost: 1 schedule, 1 seasons, 1 teams, 8 rosters and 120 box scores, about 130 requests at 2 s spacing (about 5 minutes).

## Open items for later
1. In-progress and intermission `status` values and update latency. Seen Dec 13, 2026 in the box score's `details.status`: `In Progress (16:45 remaining in 3rd)`, and `In Progress (0:00 remaining in 2nd)` between periods (no separate intermission word seen yet). The schedule feed's live values and the overtime and shootout wording are still unseen.
2. ~~`OTL` goalie result and a second shootout game~~: seen in the replay cache (`data/replay_cache/`, not committed). Promote one OTL game and one empty-net game to `tests/fixtures/hockeytech/` if a unit test needs them.
3. Bulk "season stats" table (`view=players`): not needed for scoring, skip unless rankings require it.
4. Roster status for injuries/LTIR: see above.
5. Terms of use unchanged: low volume, aggressive caching, identifying User-Agent.

## Play-by-play findings (all 282 regular-season games of 2024, 2024-25, 2025-26; Nov 12, 2026)
Request: `feed=gc&tab=pxpverbose&game_id=G` (cached as `pxp_G.json`). Fetched for each game being played on every live poll (rows replaced, response not kept), then once more when it goes final (kept). Stored in `shot_event` and `penalty_event` (migration 0010); the full response is also in `raw_snapshot`.
- **Event types:** `shot` (on net), `blocked_shot`, `goal`, `penaltyshot`, `penalty`, `goalie_change`, `faceoff`, `hit`. **There are no missed-net or wide shots**, so an xG model sees only shots on net and blocked attempts.
- **Goals appear twice:** as a `shot` carrying `game_goal_id`, and as a `goal` event with the power-play, empty-net and short-handed flags. The parser merges them into one row. Across all games, every goal matched a shot, and goals per team equal box-score skater goals in every game (shootout goals are in neither).
- **Shots on net per team match box-score shots** in 556 of 564 team-games, and all 564 are within 1.
- **Clock:** `s` is seconds elapsed **within the period**, not the game. Period 4 is overtime.
- **Coordinates are normalised by team, not by period:** in every period including OT, the home team shoots toward low x (mean about 130) and the away team toward high x (mean about 465). The rink is about 600 wide and 300 tall in feed units; x ranges roughly 7 to 591. Normalise (mirror away shots) in analysis code, not at ingest. Blocked shots also carry an `orientation` field (0/1) that is not yet understood; it is in the raw snapshot.
- **Faceoffs and hits** (stored in `ice_event`, migration 0018) carry `x_location`/`y_location` in the same team-normalised frame as shots, and name their period `period` (a number) where shots use `period_id`; other events use `period` for a word such as "1st". A faceoff's `id` repeats within a game and its `location_id` follows the physical rink (it flips each period), so neither is relied on.
- **Wrong-end stretches:** the team-normalised frame depends on the arena's scorer switching ends each period. In about 1 game in 15 a stretch (often the start of a period) is entered turned around, for both teams. `content/location_repair.py` detects and turns these back at read time; see docs/decisions.md.
- **Strength state** is given only for goals. For other shots, rebuild it from `penalty_event` and the clock.
- **Data gaps:** 13 shots have no goalie (empty net). Penalty shots have no coordinates (9 in all). Penalties by the bench or team name "player 0" with no name (treated as no player). One real shooter id (275) has no profile, only null names; the shot is kept with a blank-name player row.


## Findings from Game in Review (Dec 8, 2026)
- **`gameSummary` extras used by the game pages**, read from the stored raw snapshot: `details.attendance`, `mostValuablePlayers` (the three stars, first star first), `periods[].stats` (`homeShots`, `visitingShots` per period), `periods[].goals[]` (`time` is the clock within the period, plus `scoredBy`, `assists`, `properties`), each team's `stats.powerPlayGoals` and `stats.powerPlayOpportunities`, and `shootoutDetails` (`winningTeam`, and per attempt `shooter`, `isGoal`, `isGameWinningGoal`).
- **Team `stats.shots` counts the deciding shootout goal as a shot** for 18 of the 28 shootout winners (2024 to 2026), so it can be one more than the shots taken in play. Shots by period added up always equal the shots the opposing goalies faced (plus empty-net goals) and, in all but one game, the skater lines (one regulation game has skater lines a shot short for both teams). Use the per-period sum as a team's shots on goal.
- **Shot coordinates are not always trustworthy within a game.** The orientation rule above holds (home attacks low x, away high x, every period), but 21 of 288 games have more than 10% of shots plotted in the shooter's own half, or a goal scored on a goalie plotted at the wrong end. They look like stretches entered with the ends flipped (game 367: 9 of 55 shots, all in the third period). Check per game before drawing a shot map.
- **Play-by-play timestamps can bunch up:** several shots sometimes share nearly the same second, which shows as a tall step in a cumulative chart. The counts are still right.
