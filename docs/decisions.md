# Decisions

## 2026-10-12: Hosting is Railway
Decided by Megan. Web, worker and Postgres as separate services in one Railway project, built from a Dockerfile with env-var config. Drops the Compose and Caddy parts of Plan.MD section 6; Railway provides TLS. Use a Postgres database separate from the PWHL analysis one, and a direct (non-pooled) connection so LISTEN/NOTIFY works. App name: Undertow Sports.

## 2026-10-12: Playoff timing (DECIDED by Megan: three 2-week rounds)
Plan.MD sections 3, 4.4, 4.5 and 4.7 updated to match. Commissioners should be told before the drafts.
Problem: with one-week rounds, Week 16 (Mar 29 to Apr 4) has 6 games league-wide and Las Vegas plays 0. Games per PWHL team in any one week range 0 to 3, so single-week rounds are noisy by nature.

Searched every layout of 3 playoff rounds of 1 to 3 weeks each, ending Apr 18 or Apr 11, using the 2026-27 schedule fixture. Best by far: **three 2-week rounds**.

| Round | Fantasy weeks | Dates | Games per PWHL team |
|---|---|---|---|
| Quarterfinal (seeds 3-6) | 13-14 | Mar 8 to Mar 21 | 2 to 4 |
| Semifinal | 15-16 | Mar 22 to Apr 4 | 2 to 4 |
| Final and 3rd place | 17-18 | Apr 5 to Apr 18 | 2 to 4 |

- Every team plays at least 2 games in every round. Current plan (1-week rounds) has a team with 0 in round 1.
- Spread is at most 2 games per team per round, the lowest of any layout. 3-week rounds are worse (spread 3-4).
- The season ends on the real last day, so end-of-season rest risk stays as in Plan 4.4.
- Cost: regular season becomes 12 weeks (Weeks 1-12) instead of 15. With 10 teams each plays 9 opponents once plus 3 repeats. Trade deadline moves from end of Week 13 to end of Week 11. Longer rounds also reduce variance, which suits about 1.6 games per week.
- Alternative if you want a longer regular season: 14 weeks with rounds of 2, 1, 1 weeks (Mar 22 start). Same worst-round spread but Week 17-18 rounds have a team with only 1 game.

The schedule can still change (postponements), so playoff round boundaries must be config, and a check script should re-run this analysis whenever the schedule sync detects changes.

## 2026-10-12: Phase 1 tooling choices
- Package management with `uv` (lockfile committed, Python pinned to 3.12 via `.python-version` to match the Docker image).
- Single Docker image for both services. `web` is the default command; `worker` overrides the start command to `python -m undertow.worker.main`. Migrations run as Railway's `preDeployCommand` on `web` only, so they cannot race.
- Worker takes a Postgres session-level advisory lock before starting APScheduler, so an accidental second worker instance idles instead of duplicating jobs.
- Local dev Postgres is published on host port 5433 because 5432 is already used on the shared dev box.
- Baseline Alembic revision is empty on purpose; tables arrive with Phase 2 once the schema is checked against the fixtures.
- Tailwind and Alpine are deferred until the first real page (Phase 3). Pages are unstyled for now.

## 2026-10-12: Phase 2 ingestion and scoring choices
- Primary keys of real-hockey tables are the HockeyTech IDs. Players found only in a box score get a bare row (insert-if-missing); roster sync is authoritative and overwrites.
- Game start time comes from `GameDateISO8601` (has a real offset). The feed's `date_time_played` is local time labelled `Z` and is ignored.
- Raw snapshots store the decoded JSON (JSONP stripped) with a SHA-256 of the canonical form; a response identical to the latest for the same URL is not stored again. Snapshot URLs never contain the API key.
- Shutout is derived: the team's only goalie to play, with 0 goals against. Goalie decision is one per (game, goalie) from `goalieLog` (W > OTL > SOL > L when stints differ). REG/OT/SO comes from the game's final status text.
- PP/SH points and GWG are derived from the goal list, which already excludes shootout goals.
- Conference (East/West) is a small data file keyed by feed team code (`data/conferences.json`), since the feed has no conference. Note LV is `VGS` in the feed.
- Scoring uses exact `Fraction` arithmetic so the 2/3 OT-win multiplier stays exact. `ScoringConfig.from_dict` treats a missing key as 0 (not scored), so league settings must always store the full `to_dict()`.
- Not yet built: `player_team_history` (needs mid-season move data), roster injury/LTIR status (not in the feed), and worker job registration for the syncs.

## 2026-10-13: Worker jobs and season replay
- Jobs (all in `worker`, each recorded in `job_run`, failures never stop the scheduler): `daily_sync` 04:30 ET (seasons, teams, schedule, rosters), `nightly_resync` 05:00 ET (schedule, then re-fetch the last 7 days of games), `poll_live` every 90 s, `reconcile_finals` every 30 min. Ingestion jobs are only registered when `HOCKEYTECH_KEY` is set. Seasons to sync come from `INGEST_SEASON_IDS` (comma-separated, default `11`).
- The live poll makes no requests unless a game is inside its window (10 min before start to 5 h after). It also picks up games the schedule already calls final but whose box score we never captured (`final_at` is null), so a schedule sync that flips a game to final cannot cause a missed box score.
- `game.final_at` is stamped the first time we see a box score final; `reconcile_count` tracks the +6 h and +24 h follow-up fetches.
- Season replay (`python -m undertow.ingest.replay`) drives these same jobs on a simulated clock, caching every response under `data/replay_cache/` (gitignored). The first run hits the live feed (throttled, about 130 requests); later runs are offline. Integrity checks: one W and one matching loss decision per game (L, OTL or SOL by result type), skater goals per team equal the team score minus the shootout-winning goal, and the opposing goalies' goals against match too.
- Not built: scoring recompute (needs leagues, Phase 7) and email alerts when polling fails during a game window (needs the email provider). `job_run` has the data for both.
- Replay findings that changed the code: box scores say `Final OT1` (schedule: `Final OT`), so result type is matched loosely; empty-net goals are stored per skater (`en_goals`) because they are not charged to the goalie; an empty goalie result means no decision. Details in `docs/feed.md`.
- Logging: the `httpx` logger is set to WARNING in both entry points because it logs full request URLs (including the API key) at INFO.

## 2026-10-14: Railway service settings are set in the dashboard
- First deploy: Railway did not apply `railway.toml` to the services (the web service showed no pre-deploy command or healthcheck), so migrations never ran and the worker failed with `relation "game" does not exist`. Fix: set the values in each service's dashboard settings, which take precedence over the file.
- `web`: Pre-deploy Command `alembic upgrade head`, Healthcheck Path `/healthz`. Start command is left blank so the Dockerfile `CMD` (uvicorn) is used.
- `worker`: Start Command `python -m undertow.worker.main`. Pre-deploy Command and Healthcheck Path stay empty (no HTTP server; migrations run from `web` only so they cannot race).
- `railway.toml` is kept as documentation of the intended web settings. If a new service or environment is created, re-check these fields by hand, and confirm in the deploy log that the pre-deploy step ran.
- Variables: `HOCKEYTECH_KEY` and `HOCKEYTECH_USER_AGENT` are set on `worker` only (nothing in `web` touches the feed). `DATABASE_URL` uses the `postgresql+psycopg://` scheme on the private (internal) host on both services.
- Branching: one branch per phase, each PR opened directly against `main` (stacked PRs merged into each other's branches left Phase 2 off `main` until a follow-up PR).

## 2026-10-14: Landing page and waitlist
- Brand foundation is in [brand.md](brand.md); design tokens live in `web/static/tokens.css` and every page styles from them. Dark is the default theme, with a light toggle remembered in `localStorage`.
- The landing page is for Undertow Fantasy only (the wider Undertow Sports site is a separate project). Wordmark only for now (no logo). It carries an "unofficial and unaffiliated" marker in the footer of every page.
- League marks: the brand owner decided official PWHL logos and photos may be used, with no monetisation. The landing page uses none of them (team names only as text), and the social posts are organic (no paid ads). Keep any league marks in one asset folder and one template partial so they can be removed in one change.
- The "sample screen" in the page is a CSS mock labelled as a sample, with placeholder names. Replace it with real screenshots or a demo video once the draft room exists.
- Signups go to `waitlist_signup` (migration 0005): email (lower-cased, unique, so repeats are a silent no-op), optional first name and fantasy experience, `utm_*` from the link, and `consented_at`. The form posts, then redirects to `/thanks` (same answer for duplicates, so the list cannot be probed for who has signed up).
- Spam: a hidden honeypot field (silently accepted and dropped) and an in-memory limit of 5 posts per 10 minutes per client IP (first `X-Forwarded-For` entry). The limiter resets on restart and is per process, which is fine for one web instance. No CSRF token on this form since there is no session yet; accounts (Phase 3) add CSRF.
- Form bodies are parsed with the standard library (`urllib.parse.parse_qs`, 8 KB cap) so the page needs no `python-multipart` dependency. Phase 3 will add it for login forms.
- No alerts or admin page yet (deferred). Read signups in Railway's Postgres Data tab. `CONTACT_EMAIL` (optional env var) is shown on the privacy page; until set, the page says to message the social accounts.
- Fonts (Sora, Inter) load from Google Fonts, which the privacy page discloses. Self-host them later if that matters.

## 2026-10-14: App shell and tab mockups (/preview)
- The four tabs (Matchup, Team, Players, League) are real Jinja templates under `web/templates/app/`, styled by `static/app.css` from the same tokens as the landing page. Mobile: fixed bottom tab bar; desktop (800px and up): tabs under the header. These templates are the design that later phases wire to real data.
- Until then they render at `/preview/{matchup,team,players,league}` on sample data from `web/preview_data.py`. Player names, teams and points there are invented, and every preview page carries a "sample data" banner. The previews are always on outside prod, and in prod only when `PREVIEW_ENABLED=true`. They are `noindex`.
- Matchup shows both lineups slot by slot with status (final, live, yet to play) and the stat line. Team shows the lineup, bench and IR with games this week and a lock indicator. Players has search, position and availability filters (client-side for the demo). League has the invite link, standings, this week's matchups and the activity feed.
- Lesson: `backdrop-filter` on the sticky header made the `position: fixed` bottom tabs position relative to the header. The tabs are now a sibling of the header, not a child.

## 2026-10-14: Preview mockups use real names and real 2025-26 stats
- `/preview` now shows real PWHL players, teams, positions and per-game stat lines from the 2025-26 season (week 4 of that season, Dec 15 to Dec 21), scored by our own scoring engine, so the demo shows what the app really computes.
- What is invented, and said so on every preview page: the two fantasy teams and their managers, the draft, the standings and the transactions. We never invent injuries, and we do not show a game as live (there is no live data for a past season); players are either done for the week or have games to come.
- `src/undertow/web/preview_data.json` is generated, not hand-edited: load the season into a throwaway local database (`uv run python -m undertow.ingest.replay --season 8 --offline`), then `uv run python -m undertow.web.build_preview --season 8`. The app only reads the committed JSON, so no database or feed is needed at runtime.
- Same unofficial-and-unaffiliated marker applies. Player names and stats are public facts; do not add photos or logos to the demo without revisiting the league-marks decision above.

## 2026-10-14: Preview v2 (bench, rivals, help tips, player pages, trending)
- Matchup shows both benches under the starters with their points, a "points left on the bench" total, and a highlight on each team's best bench performer when they beat a starter. Starters and bench names link to player pages. The scoreboard has a team-photo placeholder (initials) until the profile page exists (see [backlog.md](backlog.md)).
- Every one of the 10 sample teams has a real roster drafted by points per game, so League matchups link to a full matchup page (`/preview/matchup/{n}`, matchup 1 is the viewer's). Rosters are one goalie plus F, F, D, D on the bench because only 12 goalies had played enough games to draft.
- "Now" is week 8 of 2025-26 (Jan 12 to 18), picked as an early week with many games and a goalie just off a shutout. Season-to-date stats count only games before that week, so the player page's weekly history stops at week 7.
- Help tips: a `?` button (hover, keyboard focus or tap) with a plain-language explanation, via the `help` macro. First uses: Games, Lineup, Bench, IR, Locked, Trending, FP/game, PF, UTIL. Rule recorded in brand.md.
- Player pages exist for every player on a sample roster or in the Players tab; the featured one is the top forward on the viewer's team. Headlines are a placeholder card; building them is in the backlog.
- Players tab sorts by Trending (default), FP/game or Season, in the browser. Trending = last 3 games' average minus season average, plus a bonus for a goalie fresh off a shutout; the Hot tag appears at 1.0 or more. First-pass heuristic.
- League tab: the invite card is removed (leagues are managed by Undertow this season) and each matchup row links to its matchup page. This conflicts with Plan section 6 and Phase 3; recorded in the backlog to revisit.

## 2026-10-14: Draft room demo and the basic recommendation model
- `/preview/draft` is a full-screen practice draft: snake board (every team a column, your column highlighted, the pick on the clock glowing, → and ← showing direction), clock banner with your timer, a Recommended card with a plain-English reason and a "Draft" button, a confirm sheet ("Round 1, Pick 4: Select Name (F)?"), Players (search, position filter, queue star), Queue, My team (what the lineup still needs), a strip of the latest picks, and an auto-draft switch. The intro explains snake order, roster shape and Recommended in plain words, with `?` tips. You pick 4th of 10, 11 rounds (4 F including the UTIL flex, 2 D, 1 G, 4 bench), and the other nine teams are drafted by the computer.
- Plan section 5 is followed (board, banner, available players with search, queue, my roster, live pick feed). Drag-to-reorder for the queue is deferred (up/down buttons for now).
- One implementation of the rules: `services/draft.py` is pure (no HTTP or database) and holds snake order, needs, valuations, recommendations and computer picks. The page keeps the pick list in the browser and asks `POST /preview/draft/step` what happens next, so the demo cannot drift from the real rules. Query options for demos: `?autostart=1`, `?clock=<seconds>`, `?pace=<ms between computer picks>`.
- Model, deliberately basic: (1) points per game last season (2025-26, real, scored by our engine), shrunk toward the position average with a 4-game prior so a small sample does not top the list; (2) projected season points = shrunk rate times games, with games regressed 30% toward a full season; (3) value over replacement, where replacement is the best player who would not start (half a bench past the starters for F and D, the last team's starter for G); (4) a pick that fills a starting spot counts fully, bench depth counts 45% (a spare goalie 12%); (5) hard rules: at most 2 goalies, and once only enough picks remain to fill the starting spots every pick must fill one; (6) goalies are flagged and taken when the pool barely covers the teams that still need one. Computer teams pick the best fit 60% of the time and one of the next three otherwise, with a small fixed lean per team, seeded so a draft is repeatable.
- Result checked: every computer-drafted team ends with at least 4 F, 2 D and 1-2 G over many seeds; a first round mixes the four elite goalies with the top forwards and defenders. An earlier version put eight goalies in the first ten picks because its replacement-level goalie was too low; fixed by using the last starter as replacement. Goalies are genuinely valuable under the default scoring, so they still go early, and the recommendation explains why.
- Known limits are listed in [backlog.md](backlog.md) (injuries, schedule, no-history players, real average draft position). The draft room is always available outside prod and in prod only with `PREVIEW_ENABLED=true`.

## 2026-10-14: Landing page screenshots and static asset versioning
- The landing page's "A peek at the app" section is a swipeable row of six phone screens (draft room recommendation, draft board, Matchup, Team with a `?` tip open, Players on Trending, League), each with a one-line caption and alt text. The earlier CSS mock of a draft screen is removed. Images are 390x844 at 2x as WebP (about 75 KB each, lazy-loaded) in `static/demo/`.
- They come from the `/preview` pages (real 2025-26 PWHL players and stats, made-up teams). The "sample data" banner is cropped out of the images, and the section says in words that these are sample screens with real stats and made-up teams. League logos and photos are not in them.
- Regenerate them whenever the design changes: start the dev server, then `uv run --with websocket-client python scripts/capture_demo_screenshots.py` (needs Google Chrome; the script drives it through DevTools and plays the first draft rounds by hand for the board shot). `websocket-client` is not a project dependency.
- Static asset URLs now carry `?v=<hash of the static files>` (templates use `{{ v }}`), so a changed stylesheet, script or image always loads fresh after a deploy instead of coming from a browser's stale cache. Found while checking the screenshots: a reused browser profile served an old `site.css` and the new section looked unstyled. Visitors would have hit the same thing for a while after any CSS change.
- Also fixed on the way: the draft room's "Other good options" box picked up the FAQ `details` styling, and turning auto-draft off during its short delay still made the pick.

## 2026-10-15: Signup supports requesting a friend's league placement
- The landing signup form has an optional "Signing up with a friend? Their email" field (`commissioner_note`, free text up to 300 chars, migration 0006). It is stored as-is and read manually when placing people into the two leagues this season; there is no automated matching yet, since leagues are hand-assembled by Undertow for 2026-27 (see the League tab entry above). FAQ entry added explaining it.

## 2026-10-15: A bolder, two-tone brand mark
- Compared against a competitor (pdubfantasy.com): calm and uncluttered is right for the in-app screens, but the brand itself read as safe/generic next to their loud purple hero and distinctive logotype. Decision: spend personality on a few deliberate moments (logo, hero, primary CTA) rather than spreading it everywhere, keeping the flat-list app screens as they are.
- The wordmark now carries a small two-tone wave mark (blue wave, orange crest behind it, using `--primary`/`--accent`) in the header on every page and in `favicon.svg` — the smallest instance of the logo now shows the same wave. Landing hero gained a third wave layer in orange behind the existing two blue ones, with all three layers bumped in opacity. The primary button (`.btn`, used for every main CTA including the draft room's) is now a blue-to-orange gradient instead of flat blue.

## 2026-10-15: Fixed accessibility and alignment defects from design review
- `--accent` and `--border` in the light theme (`tokens.css`) are darkened from the original brand values (`#e85a38`→`#c54d30`, `#c9d9ea`→`#7489a6`) to meet WCAG contrast minimums: white button text on the old accent was 3.5:1 against a 4.5:1 requirement, and the old border was ~1.4:1 against a 3:1 requirement for interactive-component boundaries (1.4.11). Dark theme was already fine and is unchanged.
- The theme boot script (`base.html`) only read `localStorage`; a device with no stored preference always got the hardcoded dark default regardless of system theme. It now falls back to `prefers-color-scheme` when nothing is stored.
- `.page`'s padding shorthand (`padding: var(--space-5) 0 var(--space-6)`) was zeroing out `.wrap`'s horizontal gutter wherever both classes were combined on the same element — affected every page using `.page` (Privacy, About, Fantasy 101, and the homepage FAQ section, which also got a readability-width `max-width` it shouldn't have had since it's a landing-page section, not a standalone reading page). Changed to `padding-top`/`padding-bottom` only, and dropped `.page` from the homepage FAQ wrap.
- The screenshot carousel's dots used `role="tab"` with `aria-current` (not `aria-selected`), no `aria-controls`/tabpanel, and all six were tab stops — an incomplete tabs pattern. Simplified to plain buttons with `aria-current`, which is what they were already functionally doing.
- Carousel dot tap targets were 8×8px (below the 24px minimum, WCAG 2.5.8); now a 24×24 button with an 8px visual dot via `::before`. The carousel arrows were missing `font: inherit`, so their `‹ ›` glyphs rendered in the browser's default UI font instead of Inter.
- `draft-recommendation.webp` and `draft-board.webp` are regenerated with the draft room's own header (`.dr-top`, which has its own "Light mode" pill) hidden during capture, via the same CSS-injection technique already used to hide the sample-data banner — the duplicate pill read as a second, confusing piece of real UI.

## 2026-10-16: New-signup email alerts, via Resend
- Megan chose Resend over Postmark/SES for `TODO_MANUAL.md` item 8 (simplest setup, generous free tier). `services/notify.py` posts to the Resend API; `EMAIL_API_KEY` and `ALERT_EMAIL` were already placeholders in `.env.example`, plus a new `EMAIL_FROM` (must be on a domain verified with Resend — still Megan's manual setup step, not done yet).
- Fires once per *new* signup only (not the quiet duplicate no-op), from the `/signup` route in a threadpool so it can't block the response. Never raises: a failed send is logged and swallowed, since a broken alert must never break the visitor's signup. With no `EMAIL_API_KEY`/`ALERT_EMAIL` set (true today, until Megan finishes the Resend setup), it's a silent no-op.

## 2026-10-15: Phase 3 foundations: accounts, leagues, teams
What is built: email and password accounts, login sessions, leagues with settings, teams, membership with commissioner roles, an audit log, and pages to register, log in, join by invite link, create a league (staff) and edit settings (commissioner). Rules are in `services/league_rules.py` (pure), `services/auth.py` and `services/leagues.py`; migration 0007.
- **Table is `user_account`, not `user`.** `user` is a reserved word in Postgres, so the Plan's `user` table would need quoting everywhere.
- **Passwords** use argon2 (library defaults), 10 to 128 characters, no composition rules. Login timing is the same for an unknown email and a wrong password, and logins are rate limited per IP and per email.
- **Sessions** are random tokens in an HttpOnly, SameSite=Lax cookie (Secure in prod). Only the SHA-256 of the token is stored. 30 days, then log in again. A disabled account stops working immediately.
- **CSRF** on every state-changing form: a random cookie plus a hidden field holding an HMAC of it under `SECRET_KEY`. It works for logged-out forms too (login, register). `SECRET_KEY` must be a real secret before accounts open; the app refuses to start in prod with the default.
- **Roles:** `member`, `commissioner`, `co_commissioner` (the Plan listed `owner`, which is just "has a team"). Partial unique indexes allow one commissioner and one co-commissioner per league. A person who is not a member sees a 404 for a league, not a 403, so league ids are not revealed.
- **Only Undertow staff (`user_account.is_admin`) create leagues and assign commissioners.** This season's leagues are run by Undertow (see the League tab note in backlog.md). Staff is set directly in the database for now. Commissioners edit settings and see the invite link; they cannot replace each other.
- **Invite links:** each league has a secret `invite_code`, and anyone with the link who has an account can join until the league is full. Chosen for now because it needs no email system; the open question in backlog.md (do we need invite links at all, or does the commissioner add people?) still stands. Joining locks the league row, so simultaneous joins cannot overfill a league (tested with threads), and one team per person per league and unique team names (case-insensitive) are database constraints.
- **Settings** are integer columns plus the scoring config as exact strings. The web page edits the integers only; scoring values are not editable yet. Settings lock when the league leaves `setup`. Every change is written to `audit_log` with before and after.
- **Default playoff teams is 6, capped at the league size**, so a 4-team league does not fail its own validation. Warnings (not errors) appear when rosters would use over half the active player pool or when goalie slots exceed the 12 starting goalies in the PWHL.
- **Feature flag:** `ACCOUNTS_ENABLED` (off by default in prod, always on in dev and test) hides the account pages and the "My leagues" nav link until the launch checklist says accounts open.
- **Not done in Phase 3 yet:** commissioner wizard (draft order, seeded schedule, regenerate), invite emails, password reset, an account page (change name, password, timezone), a staff screen to make someone staff, editing scoring values, deleting an account. Draft order and schedule generation belong with Phases 5 and 7.

## 2026-10-15: Two IR spots, kept outside the roster
Decided by Megan. Each team has 2 injured reserve spots that are separate from the 11-player roster (7 starters plus 4 bench), so a team can own up to 13 players. This replaces the Plan's single IR spot counted inside 12 players, and settles a clash with the Fantasy 101 page. The draft stays 11 rounds. Plan.MD 4.1, Fantasy 101 and the league defaults (`roster_ir = 2`) are updated. The player-pool warning counts players on IR (10 teams use up to 130 of about 276), since an owned player is off the waiver wire. No schema change: the default lives in code.

## 2026-10-15: In-app chat (DECIDED by Megan; design only, nothing built)
Full write-up of what is left to build is in [backlog.md](backlog.md#chat-decided-not-built).
- **Scope:** a league room for each league, plus trade threads, so managers can negotiate trades inside Undertow. The draft room embeds the league room, and chat is wanted for the draft (Nov 30 to Dec 4).
- **Moderation:** the commissioner can delete messages in their league. Undertow staff can also remove messages and handle reports. A "report message" button goes to us.
- **Retention:** messages are kept for the season, and new members can read the history. Deletion is a soft delete (`deleted_at`), so a removed message can be audited. The privacy page must say this before launch.
- **Editing:** an author can edit their own message for 5 minutes after posting. Edited messages show an "edited" mark. After 5 minutes a message can only be deleted, not changed.
- **How it is built:** the same SSE and Postgres LISTEN/NOTIFY design as the draft and matchup (Plan.MD section 2). No new infrastructure and no third-party chat service. Rules live in `services/chat.py` with no HTTP code. All times are UTC.
- **Gating:** behind a `CHAT_ENABLED` flag, off by default. It depends on auth, leagues and teams (Plan Phase 3), so chat cannot ship before those.
- **Why trade threads are in scope:** trades are in the plan (Plan.MD transactions), and a trade offer with nowhere to discuss it pushes people to outside group chats. A trade thread belongs to one trade, is visible only to the two teams involved and the commissioner, and closes when the trade is accepted, rejected or withdrawn. Open: whether the commissioner can see trade threads or only league rooms. Assumed yes, since trades need commissioner oversight; confirm before building.

## 2026-10-15: One repo for fantasy, data and content (package restructure)
Decided by Megan: a single repo handles all Undertow work, including analysis for social media. Code moved with `git mv` (history follows the files), with no behaviour change: the same 225 tests pass, a fresh database migrates to 0007, and the Docker image builds and imports.

| Before | After |
|---|---|
| `db/` | `data/base.py`, `data/session.py` (import from `undertow.data`) |
| `models/` | `data/models/` |
| `migrations/` | `data/migrations/` (`alembic.ini` points at it; revision ids are unchanged, so Railway's existing `alembic_version` still matches) |
| `scoring/` | `fantasy/scoring/` |
| `services/draft, auth, leagues, league_rules, stat_lines, waitlist` | `fantasy/` |
| `services/notify.py` | `notify.py` (shared by every package) |
| `tests/scoring`, `tests/services` | `tests/fantasy/`; web tests moved to `tests/web/` |

- **New:** `content/` (analytics, stat notes, sims; empty scaffold) and `analysis/` at the repo root (notebooks and one-off work, never deployed: not copied into the image).
- **Kept as they were:** `ingest/`, `web/` and `config.py`. `worker/` also stays, because Railway's worker start command is `python -m undertow.worker.main` and renaming it would mean a dashboard change.
- **Rule:** nothing outside `web` imports `web`; `fantasy`, `content` and `ingest` use `data`. The only cross-link is `ingest/replay.py`, which uses `fantasy.scoring` to check replayed games.
- **Older entries** in this file still mention the old paths (`services/draft.py` and so on). They describe what was true when written, so they were left as they are.
- No import shims were left behind. Any branch or notebook that imports `undertow.db`, `undertow.models`, `undertow.scoring` or `undertow.services` needs its imports updated.

## 2026-10-15: Waitlist signup creates an account with a set-password link
Decided by Megan: joining the league interest list also makes an Undertow account, and the member gets an email with a link to choose a password, so they can log in and check their account for updates.
- **How it works:** the signup form still stores the waitlist row, then (when accounts are on) creates an account with no password (`user_account.password_hash` is now nullable; migration 0008) and emails a one-time link. The link opens `/account/set-password`, saves the password, signs them in and lands on `/account`. Nobody can log in to an account that has no password.
- **Links:** random tokens, stored only as a SHA-256 (new `auth_token` table), single use, and spent in the same statement that claims them so two requests cannot both win. The welcome link lasts 14 days; a "forgot password" link lasts 2 hours. Issuing a new link cancels the older one. A weak password does not spend the link. Setting a password signs out every other session. The pages send `Referrer-Policy: no-referrer` and `Cache-Control: no-store`, because the address carries the secret and the site loads Google Fonts.
- **Forgot password** (`/password/forgot`) doubles as "I never set one" and as a way to get a fresh link after the 14 days. It answers the same way for every address and sends the email after responding, so neither the wording nor the timing shows who has an account. Limits: 5 requests per IP per 10 minutes, and at most 3 emails per address per hour (silently), so it cannot be used to flood someone's inbox.
- **No duplicate or surprise emails:** a repeat signup, or an email that already has an account (including one made by registering directly), sends nothing.
- **Failure policy:** if creating the account or sending the email fails, the signup still succeeds and the error is logged. With no `EMAIL_API_KEY` nothing is sent; in dev the link is logged instead so the flow can be tried.
- **Existing signups:** `uv run python -m undertow.fantasy.onboarding` lists who would get an account (dry run); add `--send` to create them and email the links, spaced out for Resend's rate limit. It refuses to run without `EMAIL_API_KEY`, and running it again emails nobody twice.
- **Consent and privacy:** the checkbox now reads "create my Undertow account and email me about my league invite and updates", and the privacy page lists the account and the one password-link email. People who joined under the old wording agreed to "my league invite and Undertow updates"; the account and password link are part of getting that invite, but this is your call before running the backfill.
- **Account page** (`/account`, the default place to land after login): where things stand (their leagues, or "you're on the list, invite by Nov 20") and the key dates. Nav shows "Log in" or "My account" (based on whether a session cookie is present; the page itself checks it properly).
- **Key dates in one place:** `fantasy/key_dates.py` now feeds the landing page, Fantasy 101 and the account page, so a date change is one edit. Before this the same dates were typed on several pages and went stale twice.
- **Gating:** all of this stays behind `ACCOUNTS_ENABLED` in prod. While it is off, signup makes no account (the row is kept, so the backfill picks it up later) and the pages return 404.
- **Not built:** a feed of staff-posted updates (announcements). The account page shows status and dates only. Added to backlog.md.

## 2026-10-15: Account control in the header, theme toggle in the footer
Decided by Megan: the header's prime spot belongs to the account, because that is where members will personalize their profile and it shows at a glance whether you are logged in. The light/dark button moved to the footer on every page.
- **Header:** a "Log in" button when logged out; when logged in, the member's initial and name linking to `/account` (name hidden on narrow phones, with an `aria-label`). Hidden while `ACCOUNTS_ENABLED` is off in prod.
- **Real login state on every page:** a template context processor (`nav_context` in `web/app.py`) looks up the session cookie, so the header is right even on public pages, and a stale or ended session shows "Log in". It costs one query, only for visitors who send a session cookie, and a lookup failure falls back to "Log in" rather than breaking the page.
- **Theme button:** now in the footer of the public pages, the preview app shell and the draft room. It is no longer in any header. The draft room's top bar (exit, title) has no account control, since it is the pick clock.
- Shared pieces are in `templates/partials/` (`account_nav.html`, `theme_toggle.html`).

## 2026-10-15: A home page for signed-in members
Decided by Megan, from a brainstorm of what a logged-in member should land on.
- **Routing:** a signed-in member who opens `/` is redirected to `/home` (visitors still get the signup page). The wordmark goes to `/home` when signed in, and logging in or setting a password lands there. `/login` and `/register` also send a signed-in person home. The header account chip goes to `/account`, which is now the profile page (name, email, share card, log out) and the place the personalization work will go.
- **`/home` follows the member's league** (one league per person this season, so it uses the newest). With no league yet, which is everyone until Nov 20, it shows a progress strip (account, on the list, leagues assigned by Nov 20, draft, season opens), links for the meantime, and the share card. In a league before the draft, it shows the league, the teams joined, the member's team and the draft time. A started league (drafting, in season, playoffs, complete) shows a plain league card for now: the draft room and the Matchup tab plug in here when Phases 5 and 7 exist, so nothing on the page pretends they are built. The state choice is a pure function (`fantasy/home.py`). A switcher is added only if someone is ever in two leagues.
- **Draft time is stored per league** (`league.draft_at`, UTC; migration 0009), set by a commissioner or staff on the league page, only before the draft starts, and audited. It is typed in a North American zone (Eastern by default, from a short list), because a bare "7:00 PM" would otherwise be read as UTC. Members see it in Eastern with a day-level countdown, and the page converts it to the visitor's own time zone in the browser. With no time set, pages show the general draft window.
- **Share card:** the link members send to friends is the public front page (`BASE_URL` + `/`), with Copy and, on phones, Share buttons. It is on `/home` and `/account`.
- **Practice draft is public once accounts are open.** The welcome email and the home page point people at `/preview/draft`, so the router is now served in production when `ACCOUNTS_ENABLED` is on, even if `PREVIEW_ENABLED` is off. The other mockups (matchup, team, players, league) stay hidden. Its Exit link goes to `/home` (signed in) or `/` instead of a hidden mockup page.
- **Resilience:** the session lookup for "who is signed in" can no longer break a public page. If the database is unreachable, the visitor is treated as signed out.
- **Welcome email rewritten** to be warmer (exclamation marks, "SO excited for the PWHL season to begin… dive into Fantasy PWHL"), with the set-password link first, then the league and draft dates, then links to the practice draft, Fantasy 101, the home page, Who we are, and the front page to share.
- **Admin page:** staff tools (create a league, roles, draft times) will move to a dedicated admin page. Until then the "Create a league" link is on `/account` for staff and draft time is on the league page. Added to backlog.md.

## 2026-11-12: Predictions live in an `analytics` schema in the same database (DECIDED by Megan; design only, nothing built)
One Railway Postgres, two schemas: `public` (existing hockey and fantasy tables) and `analytics` (model runs, ratings, predictions, availability log). Reason: predictions and fantasy share the same players, games and results, and Postgres cannot join across databases; one database also means one backup and migration path. Predictions are public, shown only as probabilities and fair-odds equivalents (not betting content), and only derived ratings are published; raw third-party data stays local. A separate `undertow_model` role can read hockey tables and insert into `analytics`, nothing else; predictions are append-only and cannot be written after a game starts. A second Postgres service is only justified by lock contention, different retention needs, or a wish for hard isolation. Full design: [predictions-design.md](predictions-design.md). Supersedes nothing; the 2026-10-12 note about keeping the PWHL analysis database separate refers to an older standalone database, not this schema.

## 2026-11-12: History backfill uses its own loader, never `replay`, against production
`ingest/replay.py` drives the worker jobs and is only for a throwaway database. Against production it would mark the last replayed season current, overwrite every player's current team, jersey and status with old-season roster data, and overwrite team names. `ingest/backfill.py` loads past seasons without touching current state: it never sets `is_current`, never syncs rosters, creates missing teams but does not overwrite them, and creates players found only in old box scores as `inactive` with no team (so a retired player is never active or on a current team). It refuses any season the DB calls current or the worker syncs, prints the target host first, and needs `--allow-remote` for a non-localhost database. Roster sync now flips an `inactive` player to `active` when they appear on a roster (other availability statuses are left alone), so a backfilled player who later signs is not stuck inactive. Do not `pg_dump` a dev database that has run `replay` into production: its team and current-season data are wrong.

## 2026-11-16: Third-party NCAA data lives in a private `research` schema (DECIDED by Megan)
So work can continue from any computer, the cleaned NCAA rows are stored in the Railway Postgres, in a separate `research` schema (migration 0011, new tables only): `ncaa_game`, `ncaa_player_game` (one row per player per box score, about 80,000 rows, 17 MB), `draft_pick` (2024 to 2026 draft lists with schools) and `translation_training` (2024/2025 draftees: NCAA lines before the draft next to their first PWHL season). Rules: clean rows only, the raw JSON stays in local caches (`analysis/ncaa_pilot/data/`, gitignored); the web app never reads this schema; only derived ratings are ever published. Loaded by `analysis/ncaa_pilot/load_research.py` (replace-all, prints the target host, needs `--allow-remote` for a non-local database). The source is ncaa.com via the henrygd/ncaa-api wrapper, whose README states no NCAA terms of use, and we have not checked them; that is why nothing from here is published. This changes the earlier note in predictions-design.md that raw third-party data stays out of production: it is now stored privately, not published.

## 2026-11-17: Private leagues (league registration)

Until now only solo signups existed: people joined the waitlist and staff seated them in the two house leagues. Any member can now register their own league and invite friends.

- **Two kinds of league** (`league.kind`, migration 0012): `house` (created by staff, filled from the waitlist, staff are not members) and `private` (registered by a member). Existing leagues became `house`. Everything after creation (settings, draft time, roles, join) works the same for both.
- **Registering** (`leagues.register_league`, page `/leagues/new`): name, an even size from 4 to 12 (the existing database constraint), and the member's own team name. The league, its default settings, the commissioner membership, the team and the audit row are written in one transaction. The registrant is commissioner; staff can still manage every league. Staff can pick `house` on the same page, which keeps the old behaviour (no team for the staff member). A non-staff member who posts `kind=house` still gets a private league.
- **Limits, because anyone can do this:** 2 private leagues per person (counted under a row lock so two quick submits cannot pass the cap), 5 registrations per hour per person, and 10 invite sends per hour per person. Per league, at most 3 invites per seat.
- **Invites:** the league's secret invite link still does the joining. The commissioner can also email it (`league_invite` table, `notify.send_league_invite_email`). An address is emailed once per league: repeats, existing members and invalid addresses are skipped and reported on the page. When the person joins, the invite is marked accepted. The address is kept only for that, and the privacy page says so. Emails go out after the response, so a mail failure never breaks the page.
- **Solo signup is unchanged.** The landing page gains "start a league with friends" next to the waitlist form, and an FAQ entry.
- **Not done:** no "league must be full to draft" rule yet, because the live draft room (Plan phase 5) does not exist; when it does, it should refuse to start on an under-filled league. Filling a private league's open seats from the solo waitlist is deliberately not built. Plan.MD still says "2 leagues, 10 teams each" for the house leagues, which remains true; private leagues are additional.


## 2026-11-17: Real draft core (Plan phase 5, part 1: tables and rules, no pages yet)

Migration 0013 adds `draft`, `draft_pick` (model `DraftSelection`, so it does not clash with the NCAA `research.draft_pick`), `draft_queue` and `roster_entry`. Rules live in `fantasy/draft_room.py`; the older `fantasy/draft.py` stays the pure snake and recommendation logic used by the demo.

- **One lock per draft.** Pick, autopick, pause, resume and undo all start with `SELECT ... FOR UPDATE` on the draft row, so they run one at a time. Unique constraints (one pick per overall number, one pick per player per draft, one active roster row per player per league) are the backstop. Tested with threads: eight racing picks for one player make one pick; double-clicks by the team on the clock make one pick; an expiring timer racing a manual pick never double-picks.
- **Starting.** Commissioner or staff, league must be in `setup` and full (every seat has a member and a team). Order is a seeded shuffle with the seed stored; waiver priority is set as the reverse of the order (Plan 4.7); the league moves to `drafting`, which locks its settings. Rounds equal the league's starters plus bench (11 by default). Default pick timer 90 s, allowed 10 to 300.
- **Pick rules.** Only the team on the clock; the player must be active and undrafted; goalie cap from the league settings; and a pick may not leave the team unable to fill its starting lineup in the picks it has left (forwards include the flex spot). Autopick and manual picks use the same checks.
- **The clock** is a stored UTC deadline. The worker will call `due_draft_ids` and `autopick` each second (not wired yet). A manual pick after the deadline but before autopick runs is still accepted; whichever gets the lock first wins. Autopick takes the team's queue first, then the supplied ranking, skipping anyone the team may not take. The ranking is passed in on purpose: the real default rankings come with the Players work, and there is no hidden fallback.
- **Pause** stores the seconds left; resume restores them (at least 5). **Undo** (commissioner) removes the last pick and its roster row, gives that team a fresh clock, and reopens a just-completed draft.
- **Completion** sets the draft complete and the league `in_season`. Season schedule generation is not built yet, so nothing else happens at that point.
- **Not done:** the web pages and live updates, the worker job that runs autopick, the real default rankings, a commissioner-chosen draft order, and a "draft starts at the league's draft time" trigger (a commissioner starts it by hand for now).

## 2026-11-17: Default rankings and the draft clock job

- **Rankings** (`fantasy/rankings.py`): fantasy points per game from the stored box scores of the latest finished *regular* season before the season being drafted, using the standard scoring table, then valued by the demo draft's model (`draft.valuations`: shrink toward the position average, then value over replacement). The season is picked by name ("Regular Season"), never by `is_playoff` alone, because the feed does not flag a preseason (for example "2026-27 Pre-Season", id 10) as a playoff, and preseason games from Nov 22 would otherwise have replaced the real sample. Players with no history are valued at the position average. Found by running it on the real replayed 2025-26 data: 0 integrity problems, 219 players ranked, 13 without history.
- **Known judgement call:** the model puts the four best goalies in the top four overall, because each team starts one goalie and replacement level for goalies is the last team's starter. That follows the model's design (see backlog: tuning replacement levels), but it is the first thing to check against what experienced players expect before the real drafts.
- **Draft clock** (`draft_room.process_due_drafts`, worker job `draft_clock`, every second, `max_instances=1`): autopicks in every draft whose timer has run out. Each draft runs on its own session and its own error handling, and the rankings are computed at most once per tick. It runs even when HockeyTech ingestion is off, since it does not need the feed. It does not write `job_run` rows (one per second would swamp the table); failures go to the log.
- **Dev note:** replaying a season into a database that tests have since truncated can silently load nothing, because raw snapshots are deduplicated by hash and survive the truncate. Run `TRUNCATE raw_snapshot, job_run` first. Tests that need a player id that does not exist use `NO_SUCH_PLAYER`, because the dev database may hold real players.

## 2026-11-17: The real draft room (Plan phase 5, part 2: pages)

- **Pages:** `/leagues/{id}/draft` is a lobby until the draft starts (teams, and for the commissioner a start form with the pick timer), then the room. The room reuses the demo's look (`draft.css`, `app.css`) and layout; `static/draft_live.js` replaces the demo's `draft.js`. Linked from the league page and the member home.
- **The server owns the draft.** The browser polls `GET /leagues/{id}/draft/state` (about every 1.5 s, 5 s in a background tab) and sends picks, queue changes and commissioner controls back (`POST .../pick`, `.../queue`, `.../control`; start is a normal form post). It never decides whose turn it is or whether a pick is legal; a refused pick returns the reason plus the current state, so a lost race just updates the screen. Polling was chosen over SSE or LISTEN/NOTIFY because it is much less to get wrong this close to the drafts, and each poll is one small query set; revisit if a league is slow. The local clock counts down between polls from the server's `seconds_left`.
- **Who can see what:** members and staff only; anyone else gets a 404 so the league's existence is not revealed. Only the team on the clock is sent recommendations; queues are private. JSON requests carry the CSRF token in `X-CSRF-Token`; picks are rate limited (30 per minute per person). Emails are never sent to the page.
- **Ratings basis is shown, not assumed.** The room says which season the ratings come from, and warns, to the commissioner in the lobby and to everyone in the room, when no past-season stats are loaded (every player would then be rated the same and autopick would be close to random). The season used is the league's own season, passed to rankings and to autopick (`Ranking` now takes `(session, season_id)`), not whichever season happens to be flagged current. Before the real drafts: confirm the production database has the 2025-26 box scores (the history backfill) and look at the ratings line in the room.
- **Staff who are not in the league** can watch and use the commissioner controls. **Not built yet:** a personal auto-draft toggle (the timer-based autopick covers an absent manager, but it waits the full pick time), a commissioner-chosen draft order, a sound or push alert when you are on the clock (the tab title changes), and the draft starting by itself at the league's draft time.
- **Verified in a real browser** (headless Chrome against a dev server on replayed 2025-26 data): login, the on-the-clock state, recommendation, queueing a player, a pick through the confirm sheet, pause and resume, the desktop layout, and no JavaScript errors; and the worker's autopick on the same data.

## 2026-11-17: Public stats pages and the staff overview

- **Stats (`/stats`, `/stats/player/{id}`, public, no login):** every player's stats from the latest finished regular season, with the fantasy points they would have scored under the standard table (the one every league starts with, shown on the page). Scoring is the existing pure engine run game by game on final games only, exact fractions, rounded only for display (half up). Verified against the real replayed 2025-26 season: Kelly Pannek 77.0 points over 30 games (2.57 per game), and her category breakdown sums to the total. The table sorts, searches and filters in the browser (everything is in the page); the player page adds the category breakdown, rank, and a scored game log. Season totals are cached for 10 minutes and pages for 5, because the numbers only change when a game is corrected. Seasons are recognised by the feed's "Regular Season" name, the same rule rankings use, so a preseason never shows up. Public on purpose (content for people who have not signed up), and it shows only data the app already stores; the "unofficial and unaffiliated" notice is on the page.
- **Staff overview (`/admin`, staff only, read-only):** every league with its kind, status, teams filled, commissioner, draft state and progress, and pending invites, plus site counts (accounts, accounts without a password, waitlist, open seats). Non-staff, including signed-in members, get a 404 so the page's existence is not revealed. A "needs attention" column flags: full league with the draft not started, no draft time set, draft time passed, draft paused, and a live draft whose clock ran out more than 20 s ago (the worker is probably down). It is read-only on purpose; actions stay on the league pages and keep writing to the audit log.
- **How other sites do this, and why we did it this way:** the usual options are a framework admin (Django admin, or SQLAdmin and Starlette-Admin for FastAPI), a BI or database tool (Metabase, Retool), or a hand-built staff page. We already have an `is_admin` flag, an audit log and our own templates, and what we need first is a view, not a data editor, so a small hand-built read-only page is the least risk. If staff later need to edit rows in bulk, SQLAdmin behind the same flag is the natural next step; Metabase on a read-only database role is the natural answer for questions we have not thought of yet. Never expose a general admin to non-staff, and give any future write action an audit-log entry.

## 2026-11-18: Lineups, locks, the fantasy calendar and matchup schedules (Plan phases 7, part 1)

Migration 0014 adds `fantasy_week`, `lineup_slot`, `lineup_lock` and `matchup`. No pages yet; scoring a matchup and the Team, Matchup and League tabs come next.

- **Calendar** (`fantasy/season_calendar.py`): built from the stored schedule, not hard-coded. Weeks run Monday to Sunday in Eastern time, the opening weekend is merged into the first full week, and a week with no games (the All-Star break) is skipped without using up a week number. Checked against the real 2026-27 schedule through the database path: 18 weeks, Week 1 Dec 5 to 13 (16 games), Week 12 ends Feb 28, playoff rounds 13-14, 15-16, 17-18, and every real team plays at least 2 games in every round (`thin_rounds` re-checks this). The Eastern date derived from the stored UTC start time agrees with the date the feed prints for all 180 games. Which weeks are regular season is a league setting (12 by default), so the calendar is per season, not per league. A worker job rebuilds it daily at 04:45 ET (and once at startup); weeks that have started are never changed by a later sync, so a postponement cannot renumber history. Known risk: a game moved into the empty All-Star week would shift the numbers of later, not-yet-started weeks; the admin overview and logs are where that would show.
- **Matchup schedules** (`fantasy/schedule.py`): the circle method, seeded; the seed is stored in the audit log (`schedule.generate`). Proven with randomised tests (every size 4 to 12, 1 to 30 weeks, many seeds): every team plays once each week, no team meets the same opponent two weeks running (the only way is the same round twice in a row, so the order of rounds is reshuffled at each cycle boundary), and any two teams meet at most one more time than any other pair. For 10 teams over 12 weeks that is 30 pairs meeting once and 15 twice, three repeats per team. Home and away alternate for repeat meetings. Created automatically when a draft completes (never allowed to fail the draft); a commissioner or staff can redraw before Week 1 starts (`schedule.regenerate`); if the calendar was missing, `python -m undertow.fantasy.schedule LEAGUE_ID` creates it and the admin overview flags the league until then.
- **Lineups** (`fantasy/lineups.py`): one `lineup_slot` row per rostered player (F, D, UTIL, G, BN, IR). Every drafted player is placed in the same transaction as the pick (own position, then flex for a forward or defender, then bench), and undoing a pick removes the slot, so lineups always match rosters. A repair step in the lock job places anyone missing a slot. Moves: owner, commissioner or staff (a commissioner's edit is audited as `lineup.edit`); a full slot needs a named player to swap with; position rules (flex takes F or D; IR only for injured or long-term-injured players) and slot limits come from the league settings.
- **The lock**: a player cannot be moved once their real game has started on the current fantasy day, which rolls over at 04:00 Eastern so a late West-coast game still counts as the day it was played. Only games of the league's own season count (a preseason game never locks anyone). When a game starts, the worker (every 30 s) writes a `lineup_lock` row per rostered player in it, freezing the slot they were in; only players whose frozen slot is a starting slot will score, so moving a player afterwards never rewrites a game that already happened. Locks are written only for leagues whose draft is complete and only for games that started after the draft finished, so nobody scores for games played before their team existed. The feed has only scheduled, live and final statuses (no postponed), so a game counts as started when it is live or its start time has passed; if the schedule later says it is scheduled again with a later start, its locks are released.
- **Found by tests, worth remembering:** the database driver reports no row count for `INSERT ... SELECT`, so counts come from `RETURNING`.
- **Not built yet:** scoring a matchup from the locks and box scores, matchup status and finalization, the Team, Matchup and League tabs, standings, and playoffs.

## 2026-11-18: Scoring a team's week, and the real Team tab (Plan phase 7, part 2)

- **Scoring** (`fantasy/matchup_scoring.py`): a team's week is every game its players played in the week's Eastern dates, scored with the existing engine and counted only where the player's slot frozen at puck drop (`lineup_lock`) was a starting one. Always recomputed from stored box scores; nothing is added up incrementally, so a stat correction just changes the next answer. Exact fractions throughout, rounded only for display. A live game counts what has happened so far. A game with no lock (the team did not exist yet) is shown but never counted. A player dropped after scoring keeps their points in the week they scored them. A playoff round (two weeks) is the sum over both weeks. Week status is scheduled until the week's first game starts, final when every game in it is final, live in between. Nothing is cached yet: a week is a few dozen rows.
- **Verified against real data** (a 4-team league drafted by the real autopick on the replayed 2025-26 season, the lock job run day by day over the whole season, then compared with an independent calculation built from each starter's game log filtered by date): 72 of 72 team-weeks matched exactly over 810 counted games. The 11 players who changed teams during 2025-26 had to be excluded, and that is a property of the simulation, not the service: it freezes each player's "current team" at the end of the season, whereas in a real season the roster sync keeps `pro_team_id` current and the lock uses the team at puck drop. If roster syncs ever lag a trade by more than a day, that player's first games for the new team would not lock; the daily 04:30 ET sync makes that unlikely.
- **A bug this found, now fixed:** the stats pages' game log (PR #28) labelled games with the UTC date, so an evening game showed as the next day (7 pm Eastern on Jan 13 is 00:00 UTC on Jan 14). It is now the Eastern date, with a regression test. Display only; stats totals were never affected.
- **Team tab** (`/leagues/{id}/team`, `/leagues/{id}/team/{team_id}`, `?week=N`): the lineup (starters with an empty row for each open spot, bench, IR) with games this week, points this week, the next game, and a lock icon on anyone whose game has started today. Any member can look at any team in the league; only that team's owner, the commissioner or staff get Move buttons, and only for the current week (past and future weeks are read-only). Move opens a sheet listing only moves the server would accept (`lineups.move_options`, which uses the same rules as `move_player`, with a test that every offered move is accepted), and the server checks again when one is chosen. The shared app layout now serves real pages too (`tabs` list, no sample banner); the design previews are unchanged. Real tabs so far: Team, Draft, Stats, League; Matchup and League standings come next.
- **Not built yet:** the Matchup tab, standings, matchup finalization (3 days after the week ends), playoffs.

## 2026-11-18: Matchup tab, standings and finalization (Plan phase 7, part 3)

- **Finalization** (`fantasy/matchup_jobs.py`, worker job `matchup_status`, every 5 minutes): a matchup's status follows its weeks (scheduled, live, final once every game in the week is final). Three days after the last week ends (`FINALIZE_AFTER_DAYS`, Plan 2.3) its two totals are stored as exact fractions in text (`"33/10"`) and the matchup is `finalized`; a later stat correction can never change it (tested). A week with unfinished games is never finalized. Weeks that have not begun and leagues that are not in season are not touched.
- **Standings** (`fantasy/standings.py`): only matchups whose week is over count. Finalized ones use their stored totals; final-but-not-finalized ones are scored live and mark the table "provisional". A win is 2, a tie 1; ties in that are ordered by points for, then name. Comparison is on exact totals, so a tie is a real tie. The full playoff tiebreak (head to head, then a seeded coin flip) is applied when playoff seeds are set, not here.
- **Matchup tab** (`/leagues/{id}/matchup`, `?week=N`, `/leagues/{id}/matchup/{matchup_id}`): your team is always on the left. Scoreboard with totals, who leads (or "won by" once final), and status; the two lineups paired slot by slot with each player's status (playing now, games to play, done, none), a short stat line and points; the week's other matchups. A player is shown in the slot they were frozen in when points counted, else their current starting slot. While the week is live the page re-fetches itself every 30 seconds and swaps in the fresh scoreboard (the server does all the scoring). **League tab** (`/leagues/{id}/standings`): standings, this week's matchups with live totals, and results by week; league settings and members stay on `/leagues/{id}` behind the league name at the top. Tabs are now Matchup, Team, League, Stats, plus Draft only while a draft can still happen (`web/nav.py`).
- **Verified on real data:** a 4-team league drafted by the real autopick on the replayed 2025-26 season and played out with the real lock job; the real job finalized all 24 matchups; every team's points-for equals the sum of its already-verified weekly totals; points for equal points against across the league; each team has 12 results; headless Chrome shows the Matchup and League tabs on mobile and desktop with no JavaScript errors.
- **Key dates changed** (`fantasy/key_dates.py`): leagues are now assigned and invites emailed **starting Nov 20**, as people sign up (was "by Nov 20"), and sign-ups close **Dec 1** (was Nov 15). Every page reads these from one place, so the landing page, Fantasy 101, the member home and the welcome email changed together. This is copy only: nothing in the app cuts off sign-ups on a date, so the form stays open until someone removes it. The draft window is still shown as Nov 30 to Dec 4, so a league filled from late sign-ups drafts at the end of that window.
- **Not built yet:** playoffs (seeding, bracket), a commissioner's manual finalize, a flag on the staff overview for a week that is more than 3 days past its end but still has unfinished games.

## 2026-12-08: Game in Review (public game pages)

- **What it is:** two public, no-login pages. `/games` lists the coming week (Eastern times, venue) and finished games as cards, twelve to a page, newest first. `/games/{game_id}` is the Game in Review for a finished game: headline, three storylines, three stars, a game-flow chart, a shot map, the scoring summary, goalies, team numbers, skater standouts, the season series, and the box score folded away. "Games" is in the public header.
- **Dynamic routes on this app, not a static site.** The product plan (in the PWHLByTheNumbers repo) assumed a static pipeline on another database. These pages are instead ordinary routes that read this app's own Postgres, exactly like `/stats`: built on request, cached in memory (5 minutes for a game from the last 3 days, an hour for older ones) and sent with `Cache-Control: public, max-age=300`. No new table and no migration. A correction in the feed shows up on the page by itself after the worker's next re-fetch.
- **Where the facts come from:** `skater_game_stats`, `goalie_game_stats` and `game` for the numbers; `shot_event` for the two charts; and the newest stored raw box score (`raw_snapshot`) for what the tables do not hold: goal times and assists, attendance, the three stars, power plays and shots by period. The raw snapshot is found by its exact URL (`feed.game_summary_urls`), so the lookup uses the index. Nothing in `content/` calls the feed.
- **Layout:** `content/game_facts.py` (load and parse), `content/review_checks.py` (cross-checks), `content/storylines.py` (detectors), `content/review_charts.py` (chart geometry), `content/game_review.py` (assemble, cache, index lists), `content/review_config.py` (every threshold, weight and priority). `web/games.py` and two templates do the rest. The builder is pure (facts in, review out), so it is tested without a database.
- **Tone is enforced by construction.** Every sentence is a fixed phrasing filled with numbers (two phrasings per detector, picked by game id so a game always reads the same). Every storyline is something that went right for one team. The page leads with the top three by priority and always includes at least one for each team, so the team that lost gets its bright spot; a low-priority "top skater" line guarantees there is always one. Concerns appear only as numbers in the tables. Sentences avoid pronouns ("Tia Chan's first PWHL regular-season game: 20 saves on 22 shots").
- **Detectors built:** franchise first (first game, goal, win), goalie steal, shutout, strong night in goal, comeback and the lead the other team built, overtime winner, late go-ahead goal (last 2 minutes), third-period game-winner, shootout win, debut and first goal, hat trick / 3 points / 2 goals / 2 points, shot edge (8 or more shots), power-play winner or a 2-goal power-play edge, perfect penalty kill, biggest crowd of the season so far.
- **Deviations from the plan's table, on purpose:** shot edge fires on a margin of 8 shots, not a 60% share (the plan's own example, 32-23, is 58%); the plan's 3-point threshold for a multi-point night is kept, with lower-priority lines for 2 goals and 2 points; "biggest crowd" is judged against the season to date at the time the page is viewed, needs 4 finished games, and disappears from an old page once a bigger crowd happens.
- **No upset, odds-swing, win-probability or playoff-odds content.** No prediction was stored before these games, so anything shown would have been worked out after the fact. Those sections are absent, not empty. The upcoming list has one marked place (`UpcomingGame.home_win_probability`, and a commented block in `games.html`) where a pre-game win chance can be shown once the predictions work stores one.
- **"First" is only claimed when the database can prove it.** Debut, first-goal and franchise-first lines need every earlier regular-season game (all earlier regular seasons, and this season up to the game) to be final with a box score. If production is missing any of the 2024, 2024-25 or 2025-26 history, those detectors stay silent instead of calling a veteran a debutant. The wording is always "regular-season", because playoff and preseason games are not counted.
- **Validation before display** (`review_checks.py`): skater goals must equal the score (without the shootout winner's extra goal); the goal list must match too and have exactly one game-winner; each goalie's saves plus goals against must equal shots against, and goals against plus empty-net goals must equal the opponent's score; team shots must be within 1 of the skater lines and of the shots goalies faced; play-by-play shots must be within 1 of the box score and its goals must match exactly. A failed check hides the sections built from that data and logs a warning; the score always shows. Across the 288 stored finals, every game passes every check except the shot-location one.
- **Team shots are the box score's shots by period, added up.** That equals the skater lines and the shots the opposing goalies faced in all but one of the 288 games (where the skater lines are a shot short). The box score's single team total is not used: for 18 of the 28 shootout winners it is one higher, because it counts the deciding shootout goal as a shot.
- **Shot coordinates were checked against known goals before drawing a map.** Across all four seasons the home team shoots at low x and the away team at high x in every period, and every goal scored on a goalie in the six opening-weekend games is plotted in front of the correct net. But some games have a batch of shots plotted in the shooter's own half (game 367: 9 of 55, all in the third period). So the shot map is shown per game only when at most 10% of shots are in the wrong half and no goal scored on a goalie is at the wrong end; otherwise the map is left out and the game-flow chart, which needs only times, stays. That hides the map for 21 of 288 games, including game 367.
- **Charts** are inline SVG drawn by the template from geometry worked out in Python: no chart library and no script. Both use the two brand colours (away blue, home orange; checked for colour-blind separation in both themes), a legend, a text description for screen readers and the same sentence as a visible caption. The flow chart prints shot totals only when play-by-play matches the box score exactly.
- **Worker: play-by-play is now part of the normal path.** It is fetched once when a game is first seen final, and again with each reconcile (+6 h and +24 h): 3 requests per game. A new job, `play_by_play_catch_up`, runs daily at 05:15 Eastern and once at worker startup; it fetches play-by-play for finals of the synced seasons from the last 14 days that have no shots stored (at most 12 per run) and makes no request when none are missing. A play-by-play failure never blocks a box score.
- **Stats page:** the intro now says "this season so far" for the current season and names the season otherwise, with a line saying which game date the totals run through.
- **Not built:** share cards, social slides, the newsletter block, human or drafted "takes", an "updated after a correction" note (the page carries only "numbers last checked"), streak and career-milestone detectors, goals saved above expected, and team logos on these pages.

## 2026-12-08: Game predictions v1: the model, storage, and the job that stores them before puck drop

Implements the model in the PWHLByTheNumbers plan "prediction-model-rework.md" (steps 1 and 2) here, on the storage design in [predictions-design.md](predictions-design.md). Code is `src/undertow/predict/`.

- **Why the worker stores predictions by itself.** A prediction counts for the track record only if it was stored before the game started, and nobody has to remember to run anything: the worker job `store_predictions` runs at startup and every 30 minutes. For each scheduled game in the next 7 days it stores a prediction if the current model version has none, and one more on game day from 06:00 Eastern (after the 04:30 and 05:00 syncs, so it sees last night's results). The track record uses the latest row made before puck drop. When nothing is due it only reads. It runs even when ingestion is off, records each run in `job_run`, and `PREDICTION_JOB_ENABLED=false` turns it off.
- **Tables (migration 0015, new schema and tables only):** `analytics.model_run` (one per execution that stored something: version, git commit, knobs, league constants, how many games were used), `analytics.team_rating` (each team's rating in that run and the numbers behind it), `analytics.game_prediction` (four outcome probabilities, expected regulation goals, a 10th-to-90th percentile range for the home win chance, the three most likely regulation scores, and the assumptions JSON including the assumed starting goalie).
- **Integrity is in the database.** An insert trigger overwrites `made_at` with the database clock and refuses the row if the game's start time has passed or the game is no longer `scheduled`. Predictions and ratings cannot be updated or deleted; a run can only be unpublished or given a note; `TRUNCATE` is refused while a table holds rows (so `TRUNCATE game CASCADE`, which dev tools and tests use, keeps working on a database with no predictions and is refused on one that has them: that is intended). A check constraint requires the four probabilities to sum to 1.
- **Follow-up that needs Megan in the Railway console:** the design's separate insert-only `undertow_model` role is not created. Until it is, the app's own database role owns these tables and could switch the triggers off; the triggers stop mistakes and casual edits, not a determined owner. The role step: create `undertow_model`, grant it `SELECT` on the hockey tables and `INSERT, SELECT` on `analytics`, move table ownership to a role the app does not log in as, and give the job its own `DATABASE_URL`.
- **Deferred from the design doc:** `player_rating`, `availability_status`, the two views (the read function `predict.read.latest_pregame_predictions` does the view's job in code), and the `/predictions/game/{id}`, `/ratings` and `/track-record` pages.
- **The prior** (`predict/prior.py`, run by hand; output committed as `predict/prior_2026_27.json`) is a port of `player_projection.py`: player ratings from seasons 8, 5 and 1 (weights 1, 0.5, 0.25), teams rebuilt from current rosters (`player.pro_team_id`), then pulled 75% (attack) and 50% (goals against) of the way back to average. It does **not** use the 2026-27 preseason games the original used, because those box scores are not in our database. Production reads only the JSON, never research code or past seasons, so the job works on a database with no history loaded.
- **League constants, re-derived from our 282 games** rather than copied from the plan: regulation goals per team per game 2.275 (the plan's 2.4 includes overtime goals and shootout winners), overtime rate 27.3%, home win rate 54.6%. Fitting two equal teams to those gives **H = 1.121** (plan: 1.129) and **d = 1.584** (plan: 1.626). Shootouts decided 28 of 77 tied games (36%), not the plan's 18 of 77 (23%); ours is counted from `game.result_type`. Home teams won only 47% of those 77 tied games, so the half-strength overtime tilt is kept small on purpose.
- **Ratings** follow the plan's formula (shots k = 6, shooting % k = 50, save % k = 30, this season's games only). One addition: each finishing rate gets one league-average game added before the log is taken, so a shutout does not produce log(0). League averages for the ratios come from this season's games.
- **Model version** is `predict.MODEL_VERSION`. Bump it on any change that can alter a stored probability (code, knobs or the prior file); the job then stores fresh rows under the new version and old rows stay.
- **Runs are stored as published.** Whether anything is shown publicly is decided by the page flag, not per run; unpublishing a run is how a bad one is withdrawn.

## 2026-12-08: Backtest of the game model (v1.0.0): beats the baselines, narrowly; the ship rule as written is not met

`uv run python -m undertow.predict.backtest` predicts all 282 games of seasons 1, 5 and 8 one game day at a time, each from information available before that day (ratings from earlier days, a prior and league constants from earlier seasons only). Full numbers are in `src/undertow/predict/backtest_results.json`.

| Pooled, 282 games | Log loss | Brier | 3-way log loss |
|---|---|---|---|
| **Model** | **0.6793** | 0.2432 | 1.0765 |
| Elo, fair home edge, 50% carry-over | 0.6838 | 0.2455 | 1.0810 |
| Home rate (54.6%) | 0.6889 | 0.2479 | 1.0820 |
| Prior only (never updated) | 0.6894 | 0.2481 | 1.0854 |
| Coin flip | 0.6931 | 0.2500 | 1.0902 |
| Elo exactly as in `elo_baseline.py` (its +100 home edge is far too big) | 0.7038 | 0.2549 | 1.1076 |

- **What it means.** The model has the best pooled log loss, but the margin is small and almost all of it comes from 2025-26 (0.662 against 0.667 for the fair Elo and 0.685 for the home rate). In 2024 and 2024-25 nothing beat a coin flip by more than noise, and in 2024-25 the model (0.693) was slightly worse than the home rate (0.691) and the prior alone (0.688). A paired bootstrap says the model beats the fair Elo in about 78% of resamples and the home rate in about 90%: encouraging, not proof.
- **Ship rule: not passed as written.** It beats every baseline on pooled log loss (pass), but one calibration bin with 20 or more games is off by more than 10 points: when the model said 60-70% (32 games, average 62.6%) the home team won 75%. That is the model being too cautious, and with 32 games the gap is within sampling noise (about plus or minus 8 points), but the rule is the rule, so the public page stays behind its flag until Megan decides. The other large bins: 40-50% predicted 46.8%, actual 54.8% (73 games); 50-60% predicted 54.4%, actual 51.2% (170 games).
- **Overtime:** predicted 26.9% pooled, actual 27.3%.
- **Knobs were not changed.** The small grid on seasons 1 and 5 (k for shots 3/6/12/24, shooting 25/50/100, saves 15/30/60, overtime tilt 0/0.5/1) ranged from 0.6874 to 0.7048; the plan's values (6, 50, 30, 0.5) scored 0.692 and the best cell sat on the edge of the grid (trust shooting and save percentage even less). A gap of 0.004 on 162 games is noise, so the plan's values stay. Season 8 was looked at once, with those values. The uncertainty knob sigma0 (0.10) does not affect single-game probabilities' centre, so the game backtest cannot tune it; it stays a guess until the season simulation is backtested.
- **Baselines.** The "legacy composite" baseline lives in the other repo and is skipped. Elo is reported twice: as written in `elo_baseline.py`, and a fair version (home edge set to the league home rate, half of last season's rating carried over), which is the harder one to beat.
- **Known soft spots in the backtest.** The priors for seasons 5 and 8 are built from the players who went on to dress that season (opening-day rosters are not stored), which helps the model and the prior-only baseline alike. Season 1 has no earlier PWHL data, so its league constants are outside round numbers (2.5 goals, 23% overtime, 54% home). The fixed 54.6% and 27.3% used by the simple baselines are pooled over all three seasons, a small peek that only makes them harder to beat. Season checkpoints for the simulation (projected-points error, playoff-odds Brier) are not built.

## 2026-12-08: Public `/predictions` page (behind a flag)

- **What it shows:** the next 7 days of games, each with both teams' chance of winning (whole percentages that add to 100) and the chance of overtime, when the prediction was saved, an "early season: mostly our preseason projection" note while either team has played fewer than 10 games, a plain "how to read this" section (a 60% team loses about 4 in 10), and "analysis for fans, not betting advice". Below that, games from the last 3 days with the final score next to what was said beforehand, which is the start of a visible track record.
- **Only stored, pregame predictions.** The page reads `predict.read.week_view` and never runs the model. A game with no prediction saved before its start says so; nothing is ever filled in afterwards. If the schedule later moves a start time to before a stored prediction, that prediction stops being shown.
- **No fair odds in v1**, although the design doc allowed them: percentages are easier for newcomers and keep the page clearly away from betting. No expected goals, likely scores or uncertainty range on the page either (all are stored; the range rests on an untuned guess, sigma0 = 0.10). A test checks the page for betting words.
- **Flag:** `PREDICTIONS_ENABLED` (default false). Like the other flags, the page is always on outside production. The header link appears only when it is on. Megan turns it on in Railway after reading the backtest entry above; the worker stores predictions either way, so the track record starts regardless.
- **For the `/games` pages:** call `undertow.predict.read.latest_pregame_predictions(session, [game ids])` (or `latest_pregame_prediction(session, game_id)`); it returns the latest published prediction saved before each game's start, with `p_home_win`, `p_away_win`, `p_overtime`, expected goals, likely scores and the assumptions. Games with none are absent from the result.
- **Not built:** the season simulation (projected points, playoff chances, tiebreakers), the track-record and per-game history pages, team logos on the page, and a goalie-change override (an announced change is not picked up; the assumed starter is only recorded).

## 2026-12-08: Opening-weekend behaviour of the ratings (checked, with one soft spot)

Run on the six opening-weekend games. Ten of twelve teams' projected season points moved by about 3 or less from the preseason number once the points they actually earned are counted, and San Jose (outshot Minnesota 32-23, lost 3-1) went **up** in rating (strength -0.037 to 0.000) as the plan wanted. Preseason projected points span 42.9 (Vegas) to 48.6 (Montréal); Vancouver 45.5 and San Jose 43.7 sit close to the old projection's 45.8 and 43.0.

**Soft spot:** Vancouver beat Seattle 3-2 while being outshot 34-14. With shots at k = 6, that one lopsided game moved Vancouver's projection down about 3 points (45.5 to 42.6) and Seattle's up about 3 (43.7 to 46.6), which is more than the plan's "barely moves after one game" target of about 1 point. This is the plan's formula applied as written, not a bug, and the tuning grid gave no reason to slow the shots weight (faster was, if anything, slightly better on seasons 1 and 5). Worth knowing when reading this week's Vancouver and Seattle numbers; a cap on a single game's shot ratio is the obvious fix to test in the backtest if it keeps bothering us.

## 2026-12-08: A public "How our predictions work" page

- **`/how-predictions-work`** (public, no login, no database; `web/methods.py`): a plain-language explainer of the game model for readers new to hockey numbers: what goes in, how fast each number is trusted, an opening-weekend example, the backtest results including where the model did no better than a coin flip and the calibration group that missed our own bar, what the model cannot see, and how predictions are kept honest.
- **Always on, even while `/predictions` is behind `PREDICTIONS_ENABLED`.** Megan asked for the method to be published for anyone interested; explaining the method does not depend on showing this week's numbers. It is linked from the site footer and from `/predictions`, and its back link points home while the predictions page is off.
- **Numbers are read, not typed.** The trust table reads `game_model.Params`, and the results tables read the committed `backtest_results.json` and `prior_2026_27.json`, so re-running the backtest or changing a setting updates the page. The prose around them (for example "no better than a coin flip in the first two seasons") is hand-written and must be re-read when the backtest changes; a test pins the key phrases.
- **Same language rules as `/predictions`:** chances, never calls; no betting words (tested).

## 2026-12-08: Design refresh of the public game pages (people, team marks, the wave)

Megan's feedback on the first version of `/games`: "pretty boring ... very basic and AI generated". The pages were same-weight outlined boxes with no people, no team identity and none of the brand's signature moves. Changes, all from `docs/brand.md`:

- **People first.** Player photos on storylines, the three stars, goal scorers and standouts; team logos on the scoreboard, results and upcoming games. All league marks and photos go through ONE partial (`templates/partials/marks.html`), as the brand doc requires, and each falls back to text (team code chip, player initials) if an image is missing or removed. Images are loaded from the league's public asset host, not copied.
- **A real scoreboard.** The score is the biggest thing on the page, inside a hero band that ends in the brand wave (the same markup and motion rules as the landing page).
- **One lead story.** The top storyline is told big with a face and its numbers; the others are quieter. Each carries a short kicker ("Goalie steal", "Comeback"); firsts, debuts, shutouts and crowds get the warm accent.
- **Megan's voice.** A "What we learned" block with her photo shows her own one-line takes per team (`content/takes.json`, seeded from the weekly What We Learned log for the six opening-weekend games). Hand-written only, never generated; a game with no entry shows nothing.
- **Games index.** The latest game is a feature card; upcoming games show a "Today" tag and, when a prediction was stored before the game and the predictions page is on, a win-chance bar. Nothing is computed at render time.
- **Header.** Nav links sit on their own scrolling row on a phone instead of wrapping, and the current section is marked.
- **Not done:** the predictions and stats pages keep their old look; share images; a face on the index feature card.

## 2026-12-08: The front page is now a hub; the fantasy sign-up page moved to `/fantasy`

Megan asked for a home page that "intuitively leads people where they want to go", with pictures, and that hooks into both the predictions for upcoming games and the reviews of past ones. Until now `/` was the fantasy sign-up form, written for the preseason.

- **`/` (signed out):** a hero that says what Undertow is, with the next game in it (team marks, time, and the win chance if one was stored before the game and the predictions page is on); "Last time out", the latest Game in Review with its lead storyline, the player's photo and the three stars, plus the three games before it; four doors worded as the visitor's question ("What happened?" Games, "Who's likely to win?" Predictions, "Who's playing well?" Stats, "Want to play along?" Fantasy); and a short note from Megan with her photo. Data comes from `games.front_page_context`; if it cannot be read the page still renders without the game sections.
- **`/fantasy`:** the old landing page, unchanged, including the sign-up form. `POST /signup` is unchanged. "Fantasy" is in the header nav. The share link members send to friends, the Fantasy 101 back link and its FAQ link now point at `/fantasy`.
- **Signed-in members** are still sent from `/` (and `/fantasy`) to `/home`, so they do not see the hub unless they log out. Worth revisiting.
- **Old links:** anything already shared as `undertowsports.com/?utm_...` now lands on the hub, not the form. The hub links to Fantasy in the nav and in the doors.
- The front page is cached privately for 2 minutes, not publicly, because signed-in visitors get a redirect from the same URL.

## 2026-12-08: Photos and team marks on the predictions, stats and explainer pages; wordmark is "undertow"

Megan liked the new home page and asked for the logos and images to reach the subpages, and for the word "Fantasy" to come off the top-left wordmark (the site is now more than the fantasy game).

- **`/predictions`:** the hero band and wave; each game card shows both team marks with the win chance as the biggest number. Finished games link to their Game in Review.
- **`/stats`:** the hero band with four leader cards (top three skaters and the top goalie, by fantasy points, with photos); a small photo and team mark on every table row. Sorting uses `data-v`, so the images do not change the sort order.
- **`/stats/player/{id}`:** a large photo, the team mark, and the position in words.
- **`/how-predictions-work`:** the hero band, and the opening-weekend example drawn as a small scoreboard with the shots bar and the goalie's photo. The figure's numbers are hand-typed to match the hand-written example beside it. The page still loads with no database (the marks fall back to team codes).
- **Marks by team code:** `logo_code` in `partials/marks.html` and `web.games.logos_by_code`, for pages whose rows carry a team code and not an id. Still one partial for all league imagery.
- **Wordmark:** "undertow" only. Page titles that say "Undertow Fantasy" are unchanged.
- **Not done:** Who we are, Fantasy 101 and the fantasy sign-up page keep their look.

## 2026-12-08: Sign-ups are closed; `/fantasy` is now Fantasy 101

Megan: sign-ups are closed and the sign-up page is no longer needed; make the fantasy page the Fantasy 101 guide, with a note up top to join us next year.

- **New setting `SIGNUPS_OPEN`, default off.** Off: `/fantasy` serves the Fantasy 101 guide (to members and visitors alike) under a "Sign-ups are closed for this season. Join us next year" note; `/fantasy-101` redirects there, so links in emails already sent still work; `POST /signup` stores nothing and redirects to `/fantasy`; the header has one "Fantasy" link; the front-page door reads "How does fantasy work?"; and the "know someone who'd love this?" share card is hidden on member pages, because its link invites people to a sign-up that is closed.
- **On:** everything behaves as before (sign-up page at `/fantasy`, guide at `/fantasy-101`). The sign-up page and its code are kept so next season is a one-line switch, not a rebuild. Tests run with it on by default so the sign-up flow stays covered; one test covers the closed path.
- The note points people to TikTok and Instagram to hear when sign-ups reopen. No "next year" email list is collected: the existing form creates an account for this season, which is not what a next-year list should do.

## 2026-12-08: Playoff race page and the weekly season simulation

Megan asked for a model of who makes the playoffs and in what order, on a page that updates weekly: a chart with each team's logo and chance, current points and place, conferences highlighted, one chart overall and one per conference. She chose weekly updates and to leave Walter Cup chances out for now.

- **Method (`predict/season_sim.py`, pure):** start from the real results, play out every remaining game 10,000 times with the same game model as `/predictions`, drawing each team's rating from its uncertainty once per run, and rank each conference with the league's tiebreak order (`predict/standings.py`). Playoff chance is the share of runs a team finishes in its conference's top 4. Also stored: chance of first place, chance of each place, projected points with a 10th to 90th percentile range. 10,000 runs take about ten seconds in plain Python.
- **Tiebreak order:** points, points percentage, regulation wins, regulation plus overtime wins, total wins, head-to-head (share of available points among the tied teams, odd game dropped), goal difference, goals for, coin flip. Simplification: a partly broken three-way tie falls through to goal difference instead of restarting the procedure. Re-check the league's page each season.
- **Storage (migration 0016):** `analytics.season_odds`, one row per team per run, append-only with the same triggers as the other analytics tables. The run is a `model_run` named `season_sim`, and the simulation is seeded with the run id so a snapshot can be reproduced.
- **Weekly (`predict/season_job.py`):** due once Monday 06:00 Eastern has passed with no snapshot since. The worker checks hourly and at startup, so the first deploy stores one straight away and a missed Monday is caught up. On under the existing `PREDICTION_JOB_ENABLED`.
- **Page `/playoff-race`** (public, served with the predictions pages under `PREDICTIONS_ENABLED`): the whole league ranked by chance, then East and West with a line under 4th. Each row has the logo, a bar, the change since the last snapshot, and today's points, games and place read live from results (so they can be ahead of the Monday chances; the page says so). East is the brand blue and West the coral everywhere. No betting words (tested); the address avoids the word "odds".
- **Backtest (`predict/season_backtest.py`, results committed):** seasons 1, 5 and 8 at 0, 25, 50 and 75% of the schedule, 80 team checkpoints. Brier score 0.189 for the simulation, 0.187 for "points so far with all teams equal", 0.233 for "every team the same chance". Confident calls held up (given 75%+: 92% predicted, 92% made it; under 25%: 8% vs 10%), the middle was rough (25 to 50%: 39% predicted, 56% made it; 50 to 75%: 63% vs 53%). Before the halfway mark it did not beat giving every team the same chance. Final points landed inside the stated range about 80% of the time, as intended. Those seasons had one table of 6 or 8 teams, so this tests the method, not this season's format. The page states all of this.
- **Not tuned.** `sigma0` 0.2 and `k_shots` 12 were tried and changed nothing measurable, so the game model's settings are untouched. The soft spot noted earlier stands: after one lopsided game Seattle (lost, outshot Vancouver 34 to 14) sits above Vancouver (won). That is the model as designed; the "It's early" note on the page covers it.
- **Not done:** Walter Cup chances and the bracket; a chart of each team's chance over time (the snapshots are being kept for it); a section on the explainer page.

## 2026-12-08: Team pages, and every team logo links to one

Megan asked to click a team's logo anywhere on the site and land on a team overview: stats, top scorers, fantasy impact, and a punchy narrative on how the team is playing and what it needs to improve.

- **`/teams/{code}`** (public, lower-case team code; other cases redirect) and **`/teams`** (all teams by conference). "Teams" is in the header and on the front page.
- **The narrative is templated, not generated** (`content/team_profile.py`), the same rule as Game in Review storylines. A headline from the record read against the shot count ("Winning, but living dangerously.", "Better than the record says."), a one-paragraph summary, then up to two "What's working" and two "What to work on" sentences. A measure is a strength in the league's top third and something to work on in the bottom third; a mid-table team gets neither. Megan's own voice stays in the hand-written takes on game pages.
- **Six measures**, each ranked against the league with a "?" tip: shots a game, shots allowed, shots that go in, shots stopped, power-play goals a game, penalty minutes a game. Tied teams share the better place.
- **Early-season honesty:** until a team has played 5 games the page says it is a first impression and that ranks jump around.
- **Also on the page:** points, conference place and goals; the stored playoff chance and next-game win chance (only when the predictions pages are on, read from stored snapshots, never computed); top five scorers with photos; the team's best fantasy scorers with league rank and two or three templated fantasy notes (a goalie note only when her total is above zero); next three games; last five results linking to Game in Review.
- **Logos as links:** the mark macros in `partials/marks.html` now emit a link to the team page. Where a mark sits inside a card that is already a link (front page and games cards, stats leader cards) it is a span with `data-team`, and a few lines of script in `base.html` send a click on it to the team page, because a link cannot be nested in a link. Those in-card marks are not keyboard-focusable; the team page is reachable from the header instead.
- **Not done:** a full roster, past seasons, season-long charts, hand-written notes per team.

## 2026-12-08: Playoff race page uses compact tables, not cards

Megan found the one-card-per-team rows "too AI generated and clunky". The three charts are now standings-style tables: one line per team with hairlines, a small logo, the chance bar and percentage, then points, games played, place and projected points. The playoff line is a dashed rule under 4th place. Narrow screens drop the less important columns (games played, place, then projected points) and show city names; from 900px the two conference tables sit side by side. The per-row sentence is replaced by one legend line under the tables. Team names link to team pages.

## 2026-12-08: Game-changers on the predictions page

Megan asked for a "game-changer" on each predicted game: what could win it for the less likely team, and what would lock it in for the leader (her example: Hamilton at Toronto).

- **Two templated sentences per upcoming game** (`content/game_changer.py`), shown under the win chances: "Swing it" for the team with the lower chance and "Seal it" for the other. Level chances treat the home team as the leader.
- **Built from the six team measures on the team pages**, each paired with what the opponent gives up: shots against shots allowed, finishing against goaltending, power play against penalties, and the three mirror images. The pairing chosen is something the team itself does well (its league place counts double), against an opponent weak at stopping it, or strong at the thing the team has to stop. A measure the team is in the bottom third for is never the story; staying out of the box is only the story against a top-third power play; the second sentence is never the mirror image of the first.
- **Wording:** "seal it", not "lock it in": "lock" is on the list of betting words the pages are tested against.
- **Not generated, not a prediction.** The sentences do not change the percentages and are not stored with them; they are rebuilt from current season numbers on each page load, so they can change between page loads as games are played. A team with no games this season gets none. A failure building them is logged and the page still shows its percentages.
- **Early season:** with a game or two each the numbers behind them are thin (a team "scores 1.00 a game on the power play" after one goal). The "How to read this" list says so.

### Revised the same day after code review

The first version could say things the numbers did not support. Changes:

- **A strength is only called a strength in the top third of the league.** Before, a middling or even bottom-third measure could be worded as one ("allow only", "steady goaltending") when nothing better was left. Now a team with no top-third measure gets a neutral sentence about the opponent's biggest strength and what to do about it ("seal it if they hold down the shots"), or no sentence. A game can show one sentence, or none.
- **A zero or a league-wide tie is not a strength** (`Measure.tied`, `Measure.empty`). Before anyone has a power-play goal every team is "first" on 0.00. This lives in `Measure.standing`, so the team pages' "What's working" list gets the same fix.
- **An attacking strength is not the story against a top-third defence** of the same kind (no "flood the net" against the team that allows the fewest shots).
- **Nothing until six teams have played** (`MIN_TEAMS`): league places among two or three teams mean nothing.
- **Level chances name no leader.** The stored (unrounded) chances decide which team gets which sentence; when the page shows them as even, both say "win it" and both are tagged "Win it".
- **Each game uses its own season's numbers and teams are matched by id**, not the first configured season and the team code (`GameCard` now carries `season_id`, `home_team_id`, `away_team_id`).
- **A database error building them no longer breaks the page:** the failed transaction is rolled back, and logos are read first.
- No possessive is built from a team name ("the Toronto power play", not "Toronto's").

## 2026-12-09: Record book, and a notice when a record falls

Megan asked for a PWHL record tracker after Toronto beat Hamilton 10-2 on December 8, with a notice on the site and on the game's page when a record is broken.

- **Worked out from our own box scores, never typed in** (`content/records.py`). Every finished regular-season game is walked oldest first and the best mark kept for each record, so each record carries its history: who set it, who tied it, what it replaced. Nine single-game records to start: goals by a team, biggest win, goals by both teams, shots by a team, and points, goals, assists and shots by a player, saves by a goalie.
- **"In our records", not the league's official book.** The page and the "?" tip say so. Regular season only: playoff and preseason games are not loaded everywhere, and mixing them would make the claim unclear. The goal a team is awarded for winning a shootout does not count toward goal records.
- **Nothing is claimed on a partial history.** `RecordBook.complete` needs every regular season on file to have games and every finished game to have both box scores; otherwise the page says the book is not ready and no storyline or banner appears. For a few minutes after a game ends and before its box score is stored, the book is therefore hidden rather than wrong.
- **Not news in the league's first weeks.** A record "broken" before 60 regular-season games had been played is only the first time something happened (`MIN_EARLIER_GAMES`).
- **Three places a broken record shows:** the Game in Review leads with it (storyline `league_record`, priority 96, above a franchise first; a tie is `league_record_tied`, 72); a strip at the top of every page for 5 days, which a reader can dismiss (remembered in the browser, per record); and `/records`, with a "Just broken" list for 21 days.
- **One story per night per team.** A rout breaks several team records at once (10 goals, an 8-goal win, 12 combined). The team gets one storyline that leads with the first record in the book's order and folds the rest into "It was also…". A player gets her own.
- **Computed on request and cached for 5 minutes**, not stored: about 290 games and 12,000 player lines, under a second. No table, no migration, no worker job. If social posts later need "has this been posted", that state belongs with the posting job, not here.
- **The banner is a template global** (`web/records.banner`) so every page gets it without each route passing it. It reads the cached book and only opens a database session when the cache has run out; on failure it returns nothing and waits a minute.
- **Not done yet:** season and career records (most goals in a season, all-time leaders), attendance records, playoff records.

## 2026-12-09: Share images and a post queue (Facebook, stage 1)

Megan wants Facebook to be the most automated channel: static images and stats, no video. Weekly playoff race, game reviews, and a post whenever a record falls.

- **Two stages.** Stage 1 (this change): the site draws the picture and writes the caption for every post, and `/share` lists what is ready so posting is save, copy, paste. Stage 2 (not built): the worker posts to the Facebook Page itself. Stage 2 needs a Facebook Page, a Meta developer app and a Page access token, and possibly Meta's business verification, all of which only Megan can set up; stage 1 works without any of it and stage 2 will reuse its pictures and captions unchanged.
- **Three post kinds** (`content/share.py`): a night of games (scores, each game's top storyline), the playoff race (after each weekly update), and a broken record (one post per game, the lead record first, the rest listed under "Also that night"). Captions are templated from the same sentences the pages show; nothing is generated.
- **Pictures are drawn with Pillow** (`content/share_image.py`), not by screenshotting pages: no browser in the container, and it draws in well under a second. Pillow is the one new dependency. Sora and Inter are bundled in `content/fonts/` (SIL Open Font License) so the pictures match the site.
- **Two shapes:** 1080×1350 for posts (the tallest a phone feed shows in full) and 1200×630 for link previews. Every page now names a link-preview picture (`og:image`); game pages, the playoff race and the record book have their own. `og:title` and `og:description` now follow each page's own title and description (they were fixed to the old "Undertow Fantasy" text on every page).
- **A busy night is scores only.** One game gets its top three storylines, two get one each, three or four get none, a fifth is a line of text: a sentence cut short to fit says less than no sentence. The caption always carries every game and its storyline.
- **Team logos in pictures** follow the existing decision to use league marks (docs/brand.md). They are fetched from the league's asset host on first use and kept in memory; a logo that cannot be fetched is drawn as the team code. `web/share.load_logos` is the one place to switch them off. Tests never fetch.
- **`/share` is public, unlinked and noindex**, not behind a login: it holds nothing that is not already on the site, and it has to be easy to open on a phone. It keeps no record of what has been posted; that state will live with the stage 2 posting job.
- **No player photos in pictures yet.** Reposting league photos to Facebook is a bigger step than showing them on the site; ask Megan first.

### Record book and share images: revised the same day after code review

- **The record book can no longer take a page down.** Stat rows for a game that went final between the two reads are skipped until the next read, and a failure reading the book leaves a review without record storylines instead of failing it (`load_facts`).
- **A review built while the book was not ready is cached for one minute**, not up to an hour (`GameFacts.records_settled`), so a record storyline cannot disappear from an old game for long.
- **The banner never reads the database on a page render.** It uses the book in memory, even a few minutes stale, and asks for a fresh one on a background thread. After a cold start the first page view has no banner; the next one does. Only one rebuild of the book runs at a time.
- **"It has now been done N times" counts performances**, not distinct names, so the same team doing it twice counts twice.
- **A game night is offered only when it is over:** every regular-season game that Eastern day is final with its box score. A game still unfinished 12 hours after its start is treated as a stale schedule row (the feed has no "postponed" status) and no longer holds the night back. Nights are read by date (`game_review.nights`), not from the first page of the games index, so a busy week cannot drop part of a night.
- **A night's picture address carries its game ids** (`?g=368-369-370`), and the picture cache is keyed the same way, so a changed night is never served an old picture by our cache or a browser's.
- **The picture cache does not remember misses**, keys on the parsed date, and drops its oldest entry when full instead of everything.
- **Logos are fetched together under one four-second deadline** per picture, off the request thread; whatever has not arrived is drawn as the team code this time and is in memory for the next picture.
- **`web` takes `PLAYOFF_SPOTS` from `predict.read`**, keeping the rule that `read.py` is the only part of `predict` that `web` imports (this also fixes the same slip in `web/playoffs.py`).

## 2026-12-10: Hands-off Facebook posting (stage 2)

The worker can now post to the Facebook Page by itself. It posts exactly what `/share` offers, so there is one source for what is worth posting and how it reads.

- **Three modes, off by default.** `FACEBOOK_MODE` is `off` (no job is scheduled), `preview` (nothing reaches Facebook; each post is emailed to `ALERT_EMAIL` at the moment it would have gone out) or `live`. Preview exists so the timing and wording can be watched for a week or two before anything is public. Previews are remembered under their own channel, so a previewed post still goes out after the switch to live.
- **When posts go out.** A broken record goes as soon as the game has ended and its box score is in, at any hour. A night of games goes at 8:00 Eastern the next morning, when people read, and only once every game that night is finished. The playoff race goes at 9:00 Eastern on the day its numbers were made. Nothing but a record is posted between 10pm and 8am Eastern.
- **No backlog floods.** Each kind has a shelf life (record 36 hours, night 30 hours, race 3 days). Switching the job on, or a long outage, never dumps old news onto the Page. One post per run, runs ten minutes apart, record first.
- **Never twice.** `social_post` (new table, migration 0017) holds one row per channel and post key. A posted key is never sent again. A failed post is retried on later runs, three attempts in all.
- **Held, not wrong.** A night in which any game review failed a data check is held back; it can still be posted by hand from `/share` after a look.
- **The token.** `FACEBOOK_PAGE_TOKEN` is a Page access token, set only as a Railway variable on the worker. It is sent in the request body, never in an address, and no error message or log line includes it. If Facebook rejects the token or its permissions (codes 190, 10, 200, 283) the post is not counted as failed; an email goes to `ALERT_EMAIL` at most once a day, and posting resumes on its own when the token is replaced.
- **How it posts.** One photo post per item through the Pages API (`POST /v27.0/{page-id}/photos` with `url` and `caption`); Facebook fetches the picture from our own `/share/...png` address, so `BASE_URL` on the worker must be the public site address.
- **Known overlap.** A record game gets two posts: the record card that night and the game-night post the next morning. They show different things (the record against the old mark; the game's storylines), so both stay.
- **Not verified here.** Nothing has been posted to a real Page from this code; the client is tested against a stand-in. Whether Meta shows posts publicly while its app is in development mode is unconfirmed, which is another reason to start in preview and then check the first live post by eye.

## 2026-12-10: Momentum chart on the Game in Review

The league's public feed has no time of possession and no zone time; those need puck tracking. What it does have is every shot attempt with a time. The momentum chart uses that as a stand-in for "who was pressing".

- **What it counts.** For each minute of the game, every shot attempt (on goal or blocked) from two minutes before that minute to two minutes after it, away minus home. One bar per minute: above the line for the away team, below for the home team, taller for a bigger gap. Goals are dots on the scoring team's side.
- **Why a five-minute window.** A single minute holds one or two attempts, which is noise. Five minutes is short enough to show a push and long enough to be steady. The window never crosses an intermission.
- **Why every attempt counts the same.** One rule a reader can check by counting. Weighting by shot danger would make the bars a second opinion on the shot map instead of a picture of pressure.
- **The words.** A templated takeaway gives the minutes each team had more of the attempts, the even minutes, and the longest spell of at least six minutes in a row. If the two teams are within six minutes of each other the pressure is called shared.
- **What it is not.** It is never called possession. The "?" note says so, and says that missed shots are not in the feed and that teams which are behind usually shoot more.
- **When it shows.** Under the same data check as the game-flow chart: if play-by-play disagrees with the box score, both are hidden.
- **Also fixed.** The game-flow chart's right margin was too narrow for a label such as "HAM 26", which was cut off.

## 2026-12-10: Territory bar on the Game in Review

A stand-in for zone time, which the feed does not have. It answers "where was the game played?".

- **What it counts.** Everything in a game that has a spot on the ice: shot attempts (on goal and blocked), faceoffs and hits, about 160 a game. Each is put in one of three parts by its x position: the away team's end (home attacking, x under 225), the middle, or the home team's end (x over 375). The lines are the blue lines the shot map already draws.
- **Why the locations can be trusted.** Checked across 289 games: of shots taken within eight seconds after a faceoff at one end, 90% were by the team attacking that end, so faceoffs and hits are in the same frame as shots (home attacks low x in every period). The feed's faceoff `location_id` is not: it follows the physical rink and flips each period, so it is not used.
- **Events, not minutes.** The share is of events, and the page says so. It is called Territory, never zone time or possession.
- **New table `ice_event`** (migration 0018) for faceoffs and hits, written with the rest of play-by-play. The feed's faceoff ids repeat within a game, so rows are keyed by their position in the event list.
- **Old games** are filled by a worker job, `fill_ice_events`, from the play-by-play responses already in `raw_snapshot`. It makes no requests. All 289 local games took 13 seconds; after that each hourly run is one query.
- **When it shows.** Only when the game has faceoffs or hits stored and at least 80 located events, and under the same checks as the shot map (a game whose shot locations look wrong gets no territory bar either). Shots alone are never shown as territory.
- **The words.** Templated: the two ends' shares, or "split almost evenly" inside four points; and the period that tilted most when one did by at least 15 points on at least 25 events.
- **Layout.** Home attacking is on the left, as on the shot map.
- **Migration order.** 0018 follows 0017 (`social_post`), so this branch includes the Facebook posting branch.

## 2026-12-10: Repairing shots entered at the wrong end

Some games lost their shot map and territory bar because more than 10% of shots were plotted in the shooter's own half. Looking at them, most were one mistake: the scorer at the arena did not switch ends when the teams did, so a stretch of play came through turned around, usually from the start of a period until someone noticed. San Jose's first two home games both had it.

- **The repair** (`content/location_repair.py`, pure). A run of at least four located shot attempts in a row, in one period, all at the wrong end, is a turned-around stretch. Its shots, and the faceoffs and hits inside it, are turned back by a half turn of the rink (x and y both flip; the feed's own faceoff spots confirm the error is a rotation). A run that starts with the period's first shot is taken from the start of the period, and one that reaches its last shot to the end.
- **Why four.** In clean games about 1 to 2% of shots sit in the shooter's own half, so four in a row by chance is roughly one in ten million. Over all 289 stored games the rule touched 15, every one a game that was already failing the check, and no clean game.
- **Read time, not ingest.** The database keeps the feed's coordinates exactly as given (the existing rule: normalise in analysis code). The repair runs whenever a game is loaded, so it is a standing part of the pipeline: every new game is checked and repaired the same way with nothing to remember to run. Each repair is logged.
- **The check still has the last word.** After the repair the same checks run. A game that still has more than 10% of shots at the wrong end, or a goal scored on a goalie from the far half, keeps its location charts hidden. Scattered wrong-end shots are not touched: there is no way to know where they belong.
- **Said on the page.** A repaired game carries a note under the shot map and territory bar naming the stretch and the number of shot attempts turned around.
- **Result on stored games.** 21 games had the location charts hidden; 9 come back, 12 stay hidden (10 of them for a goal plotted at the wrong end outside any clear stretch).

## 2026-12-10: Repairing a goal entered at the wrong net

The stretch repair above left 12 games hidden, 10 of them for one reason: a single goal plotted at the wrong end. Last night's Seattle at San Jose game was a new one (a Seattle goal drawn beside Seattle's own net).

- **The rule.** A goal scored on a goalie that is plotted inside the far zone (beyond the far blue line, the end the scoring team defends) was clicked at the wrong net. It is turned around on its own, after any stretches are turned back.
- **Why this is safe for goals and not for shots.** A goal on a goalie from 125 feet or more does not happen in practice, so the plotted spot is certainly wrong, and a spot beside one net is the mirror of a spot beside the other. An ordinary shot from far out is unusual but real, so single shots are never moved. Empty-net goals can come from anywhere and are left alone. A wrong-half goal that is not inside the far zone is also left alone, and the check hides the charts.
- **Said on the page.** The note names the goal by its time.
- **Result on stored games.** The rule moved goals in 9 games, all already hidden. Location charts are now hidden in 4 of 289 games (down from 21 before either repair); those 4 have more than 10% of shots scattered at the wrong end with no clear stretch.

## 2026-12-10: Competitions (one site, many leagues)

Undertow is to cover more leagues than the PWHL (next: LOVB volleyball, Unrivaled and Upshot basketball). Megan's decisions: one website, one database, one worker whose league jobs can be split out later by a setting; every league under its own address prefix (`/pwhl/...`), with the old hockey addresses redirecting.

- **`competition` table** (migration 0019). Called competition because `league` is a fantasy league. The PWHL is row 1.
- **`competition_id` and `source_id`** on `season`, `pro_team`, `player`, `game`. `source_id` is the source's own id as text (some sources use UUIDs); `(competition_id, source_id)` is unique.
- **Ids do not change.** PWHL rows keep the HockeyTech integer as primary key, so no foreign key, link or test moves. Rows for any other competition take ids from the sequence `league_entity_id_seq`, which starts at 10,000,000.
- **The database default for `competition_id` is the PWHL.** Hockey code, fixtures and raw SQL written before competitions existed keep working unchanged. Code for any other competition always sets it.
- **Additive only.** No table or column was renamed. `game.home_goals` / `away_goals` hold the score in the sport's own unit (goals, sets won, points); the model exposes them as `home_score` / `away_score` too.
- **Tables any competition can use:** `game_segment` (score by set, quarter or period), `player_game_line` and `team_game_line` (box score lines as JSON; keys and labels come from the league's spec). Hockey keeps its typed tables.
- **Every hockey read that had no league filter now has one** (teams, upcoming games, regular seasons, the current season, the active player pool, live polling and reconciling). Reads already limited to a season id were left alone: a season belongs to one competition.
- **Not done, on purpose:** a unique index on one current season per competition and on team code per competition. The live database cannot be inspected from here, and a failed index would stop a deploy; lookups filter by competition instead.
- **Downgrade** removes the columns and tables, and refuses to run if another competition has rows.
- **File move:** `RawSnapshot`, `JobRun` and `SocialPost` are in `data/models/core.py`; the tables are unchanged.

## 2026-12-10: LOVB data: not without permission

The check that the plan required before any LOVB code (docs/feed_lovb.md). The data is well structured, but LOVB's terms forbid automated collection and use of their marks without written permission. So: no LOVB results reader is built. Open to Megan: ask LOVB for permission; show the schedule from LOVB's own calendar feed; enter results by hand.

## 2026-12-10: League registry, league addresses and worker job groups

- **Registry** (`undertow/leagues/`). One `LeagueSpec` per league: slug, name, sport, timezone, hashtags, the header sections it has, and a function that registers its worker jobs. `LEAGUES` lists what the site shows; a name the code does not know is ignored, so a typo cannot take the site down.
- **Addresses.** The PWHL's pages are at `/pwhl/games`, `/pwhl/teams`, `/pwhl/stats`, `/pwhl/records`, `/pwhl/predictions`, `/pwhl/playoff-race`. Every old address (`/games/371`, `/teams/tor`, with any query) answers with a permanent redirect (308), because they are in Facebook captions, emails and bookmarks. `/share/...` pictures, accounts, fantasy and email-linked pages did not move.
- **Captions** now carry the `/pwhl/...` form. `social_post` keys for the PWHL are unchanged, so nothing is posted twice.
- **Header.** Its section links come from the league's spec. A row of leagues above it appears only when the site shows more than one. Pages that belong to no league (home, accounts, fantasy) show the first league's sections.
- **Template names.** The header's values are `site_league`, `site_leagues`, `site_section`: a context processor's values replace a page's own, and fantasy pages already have a `league`.
- **Worker job groups.** `core` is the site-wide and fantasy jobs; each league is a group of its own (`leagues/pwhl.py` holds the hockey jobs, ids and schedules unchanged). `WORKER_LEAGUES` picks the groups a worker runs; empty means all. Each group has its own Postgres advisory lock and a worker takes all of its groups' locks or none, so a group cannot run twice however services are divided. `core` keeps the original lock number, so an old and a new worker cannot both run during a deploy.
- **Left for later:** the hockey modules stay where they are (`content/`, `predict/`, `ingest/`), reached through the PWHL spec. Moving them into a hockey package would touch most tests for no gain today.

## 2026-12-10: LOVB basics, read from lovb.com at Megan's decision

The data check (above) found that LOVB's terms forbid automated reading without permission. Megan emailed LOVB asking for it on Dec 10 and decided to read in the meantime, accepting that LOVB may ask us to stop. So the reader is built to be easy to defend and easy to switch off.

- **Off until switched on.** `LEAGUES` defaults to `pwhl`. LOVB pages and jobs exist only when `LEAGUES` includes `lovb` (web and worker). Removing it again turns both off; the stored rows stay.
- **One page, read rarely** (`ingest/lovb.py`, the only LOVB access). The season's schedule page carries every match with its set scores. It is read once each morning (05:40 Eastern) and at worker start, and otherwise only while a result is awaited: every 20 minutes from 90 minutes after a match starts until its result is in, for at most four hours. Never faster than one request in five seconds. No live scoring.
- **Says who it is.** The User-Agent names Undertow and its address (`LOVB_USER_AGENT`).
- **No LOVB marks.** Teams are shown as a code chip and their name in text. The codes (ATX, SLC...) are ours; the league publishes none. Logos wait for written permission.
- **Final means a result.** The site leaves `game_status` at "scheduled" after a match, so a match is final when one side has three sets. A match part-way through is "live" with no score shown.
- **Placeholder ids.** The opening match is listed as `first-serve` before it gets a number. A match not found by id is matched on season, teams and start time, and takes the real id when it appears, so it is never stored twice.
- **Postseason** matches go in a season of their own (`is_playoff`), so standings count the regular season only. A playoff "golden set" is counted in sets won, as the league counts it, but not shown as a set yet.
- **Standings** (`content/league_standings.py`, pure) follow LOVB's stated rule: share of matches won; teams level are split by matches among them, then sets and points in those, then sets and points over the season. A team's record counts every match; the ranking is within its conference.
- **Basic pages for any league** (`web/league_pages.py`, `templates/league/`, `content/league_view.py`): matches, one match set by set, standings, teams, one team. Built from the league's spec; nothing in them is LOVB-specific. The home page lists other leagues under "Also on Undertow".
- **Generic store** (`ingest/league_store.py`): rows found by `(competition_id, source_id)`, ids from the shared sequence. The `lovb` competition row is created on first sync, not by a migration.
- **Tests** build a small page in LOVB's shape in code (`tests/leagues/lovb_fixture.py`); LOVB's own pages are not committed.
- **Not built:** box scores (the match page), past seasons, records, predictions, social posts.

## 2026-12-10: PWHL basics page and glossary

Undertow says it is for newcomers and had nothing that explained the sport. `/pwhl/basics` does: how a game works, how you win, the standings, penalties, the rules that are the PWHL's own, the season, and a glossary.

- **Our own words.** Facts were checked against the league's beginner's guide and the 2026-27 rule announcement, then written from scratch. The page says it is not the official rules and links to the rulebook, the beginner's guide and the Professor Puck lessons on thepwhl.com.
- **Left out because we could not confirm them:** how many shooters a shootout has, playoff series lengths, and the number of games in the season.
- **One meaning per word.** The glossary (`content/glossary.py`) reuses the "?" sentences from the game pages (`storylines.TIPS`); a test fails if a hockey word explained on a game page is missing from it. Words the game pages do not explain (offside, icing, Jailbreak...) are written there.
- **Every word has an anchor** (`/pwhl/basics#power-play`), so pages and social posts can link to one word.
- **Where it shows:** second in the PWHL's header, a card on the home page, and "New to hockey?" in the footer.
- **Prose lives in the template** (`basics_pwhl.html`) so Megan can edit it directly. Each league gets its own page; the team quiz and "who should I cheer for" write-ups are Megan's to write and are not built.

## 2026-12-10: CI and a post-deploy check

- **CI is on and required.** `.github/workflows/ci.yml` runs lint, the format check, migrations on an empty database and the tests on every pull request. `main` accepts changes only through a pull request whose `test` check passed; this applies to admins too. Merged branches delete themselves.
- **A check after each deploy.** `.github/workflows/post-deploy.yml` runs `scripts/check_site.py` after every merge to `main`, every six hours, and by hand. The script is standard library only. It fetches each public section, two old addresses that must redirect, the first game, team and share picture the list pages link to, and fails with one line per problem. A failure is reported by GitHub's own email to whoever merged.
- **Testing the right release.** `/healthz` now reports the first 12 characters of the deployed commit (the repository is public, so this tells nobody anything new). After a merge the check waits up to 20 minutes for the site to report that commit before fetching pages, so it never passes on the release being replaced. If the wait runs out, that is itself the failure: the deploy did not finish.
- **What this does not do:** it does not stop a bad release, it reports one. Holding a release back needs a staging environment, which is the next step.

## 2026-12-10: One header menu per league

- **Why:** the header listed every PWHL page (seven links) and was about to gain a second league's. It wrapped on phones and left no room to grow.
- **What:** each league is one entry in the header; its name opens a menu of its pages. Fantasy and Who we are stay as plain links. The separate league bar above the header is gone, since the menus do its job.
- **How:** a `<details>` element, so it opens without scripts and works with a keyboard; a few lines of script close it on a click elsewhere or Escape and keep one open at a time. The league you are in is outlined, and the page you are on is marked inside its menu.
- **Record notice:** it now shows on the home page and PWHL pages only (not on login, fantasy or Who we are), and on phones it is cut to two lines.
- **Small fixes found in the same review:** the stats search box had lost its styling (its rule lived in a stylesheet that page does not load); the "?" buttons take a tap over 44px while looking the same; page openings waste less room on phones.

## 2026-12-10: Undertow Sports everywhere, log in out of the header, and phone fixes

- **Name:** every browser tab title ends "| Undertow Sports"; none says "Undertow Fantasy". Emails to fantasy members still say Undertow Fantasy and were left alone, since they are about the fantasy game.
- **Log in** is no longer a header button. Almost no visitor needs it, and it was the loudest thing on every page. It is a plain link in the footer, so fantasy league members and staff can still find it. Signed-in users still see their account in the header.
- **Copy:** the home page and Who we are speak of women's sports, not only the PWHL. The home page's content is still hockey until another league is switched on.
- **Phones:** less empty room under page openings; the predictions page leads with the first game and moves the early-season note below the list; the stats table fades at its right edge and says it scrolls; each record in the record book is a card.

## 2026-12-10: The rest of the design review

- **Where am I:** with a league's pages inside a menu, every PWHL page's small label above its heading now starts with the league ("PWHL · Stats", "PWHL · Record book"), the way the shared league pages already did. The games page no longer has the season typed into its label.
- **Fantasy 101** opens with its label, heading and one-line summary; the "sign-ups are closed" notice comes after them.
- **Footer:** the links are a wrapping row, each 44px tall, in place of one sentence of small underlined text. Log in is the last of them.
- **Empty band under page openings:** reduced on wider screens too.

## 2026-12-10: LOVB's earlier seasons

- **What:** the two seasons before this one (2024-25 and 2025-26) are loaded and kept: every match, its result and its set scores. `LOVB_PAST_SEASONS` (default `2025,2026`) names them by the year each ended in; empty loads none.
- **How:** a job that runs once each time the worker starts. It asks lovb.com for a season's schedule page only if that season is not already stored with every match finished, so it costs one request per season, once.
- **Why now:** records and predictions for volleyball will need history, and the first reader only followed the current season.
- **Shown where:** nowhere yet. The league's pages show the current season; an earlier season is never marked current.
- **Postseason:** 2025's five title matches were tagged "LOVB Finals", not "Playoffs", so that word now marks postseason too. Playoff seasons are now flagged as such (they were stored unflagged).
- **Not settled:** the seven "LOVB Classic" matches of February 2025 are stored with the regular season. Whether the league counted them in its standings has not been checked.



## 2026-12-11: What stood out leads with the game, not the goalie

- **The problem:** a goalie line led 100 of the 289 regular-season games since 2024 and sat in the top three of about 215. "The goalie did well" is true most nights, so it said little, and it pushed out what was particular to the game.
- **Goalies now:** a goalie gets a storyline only for a shutout or an unusually busy night (38 or more shots faced, about 1 start in 13, with a save percentage of at least .900). The "goalie steal" and "strong night in goal" lines are removed; the goalie table still shows every goalie's numbers. A goalie's first game is still noted as a debut. After the change a goalie line leads 53 games (50 of them shutouts) and is in the top three of 84.
- **Who carried the play:** a new line from three measures the page already shows: shots on goal, minutes with the pressure (momentum chart) and share of the game in each end (territory). Clearly ahead on all three (by 8 shots, 12 minutes and 10 percentage points) is "controlled the game", or "carried the play and still lost". Ahead on two with the other team ahead on none is the smaller "had more of the play". If the measures disagree, nothing is said.
- **Checked against history:** 63 of 289 games have a team ahead on all three, and that team lost 36 of them, because a team that is behind pushes harder. So the line never says the better team won or lost, only who had the play, and the "?" says so.
- **One big period:** three or more goals by a team in one period is a storyline.
- **Not repeated:** when a play line already gives the shot count, the separate "outshot" line is dropped.
- **Still thin:** on quiet nights the third slot is often the penalty kill or a team's top shooter. More detectors can follow once we see which games read flat.

## 2026-12-11: Leagues of one sport share a header menu

- **Decision:** a league spec can name a `menu`. Leagues naming the same one share a single
  header entry ("Volleyball"), and inside it each league's name heads its own links. A league
  that names none keeps a menu under its own name (PWHL).
- **Why:** Megan asked for "Volleyball" in the header with LOVB and MLV inside it. One entry per
  league would crowd the header again as leagues are added; one per sport grows slowly.
- **Addresses do not change:** pages stay at `/lovb/...`; only the header groups them.

## 2026-12-11: Major League Volleyball, read from mlvb.com's feed

- **Decision:** MLV is a league in the registry (`leagues/mlv.py`, reader `ingest/mlv.py`),
  inside the Volleyball menu, switched on by adding `mlv` to `LEAGUES`.
- **Permission:** the site's terms forbid automated reading. Megan emailed the league on
  2026-12-11 and chose to read in the meantime and stop if asked, as with LOVB. So: a light
  schedule, every request identified as Undertow, no league logos.
- **How light:** one read each morning and reads every 20 minutes only while a result is
  awaited. A read is two requests; the team and schedule lists are asked for once a day.
- **Shared code:** storing a schedule, loading past seasons once and the three jobs moved out
  of `leagues/lovb.py` into `leagues/match_league.py`; LOVB and MLV both use it. LOVB's job
  names and behaviour are unchanged.
- **Sets won only:** the feed has no points per set, so `LeagueSpec.segment_points` is off for
  MLV and its pages leave points out. Box scores (VolleyStation) are a later step.
- **What is ours, not the league's:** team codes (the site's are uneven: "Vegas Thrill",
  "NorCal") and conferences (the feed has none; East and West are from the league's 2027
  announcement). Tied teams are ordered by our volleyball rules, and the page says the league's
  may differ.
- **Postseason** is recognised by a match's title ("No. 1 ... vs. No. 4 ...", "Championship",
  "Semi Finals", "Finals"); the feed has no flag for it. All-star matches and seed stand-ins are
  skipped because their sides are not clubs. A postponed row is skipped; its replay is a new row.
- **Empty schedule page:** when no match is within two weeks, the matches page shows the first
  week of what comes next. This applies to every league on the shared pages.

## 2026-12-11: The wordmark names the sport on a league's pages

- **Decision:** on a league's pages the header reads "undertow hockey" or "undertow
  volleyball" (the sport from the league's spec, in the small grey style the old "fantasy" tag
  used). The home page and pages of no league read plain "undertow".
- **Why:** Megan asked for it, so a visitor always knows which sport they are in now that the
  site covers more than one.


## 2026-12-13: A score strip along the top of the PWHL's pages

- **Decision:** the home page and every PWHL page carry a strip above the header: every result
  of the season under way (the season of the latest game to start), oldest on the left, then
  any live game, then the next Eastern day of games. A result with a box score links to its
  Game in Review. Data from `content/scoreboard.py`; served as an HTML fragment at
  `/pwhl/scoreboard`. Left off the draft rooms and `/share`.
- **Why a fragment loaded by the page:** pages are cached for five minutes and the base
  template must not touch the database. The fragment is cached for 30 seconds while a game is
  live (two minutes otherwise, plus 20 seconds in memory), and the page asks again every minute
  until no game is live.
- **The clock is the feed's status text** from the 90-second live poll, shown as given ("2nd
  Period"), or "Live" when it carries a start time or nothing. The feed's in-progress text has
  not been seen yet (docs/feed.md, open item 1); check the strip during the first live game.

## 2026-12-13: Score strip: live first, one week of results, bigger tiles

- **Decision:** the strip now reads left to right: live games, the next day of games, then
  results from the last seven days, newest first (`RESULT_DAYS`). It always opens at the left.
  Tiles are sized to the screen, about four and a half on a computer and two and a half on a
  phone, with the scrollbar hidden (the strip still scrolls).
- **Why:** Megan asked for it. What is on now matters most, and a whole season was more than
  the strip needs; the games page has the rest.
- **Clock:** the feed's live status is "In Progress (16:45 remaining in 3rd)" (seen Dec 13,
  2026), shown as "3rd 16:45", and "End of 2nd" when the clock reads 0:00. Other wording is shown
  as given.

## 2026-12-13: Live gamecast, with play-by-play fetched during games

- **Decision:** a game being played has a page at its usual address, `/pwhl/games/{id}`: the
  score and clock, a timeline of goals and penalties (newest first), game flow, momentum, the
  shot map, goalies, team numbers, who is standing out, and the box score. At the final horn
  the same address serves the Game in Review. The score strip's live boxes link to it. Built by
  `content/gamecast.py` from `load_facts(..., live=True)`, so the review's code draws both.
- **Play-by-play while a game is on.** `poll_live` now also fetches the play-by-play of each
  game being played, one more request per live game every 90 seconds (Megan's call, for the
  live shot map and game flow). Its rows (shots, penalties, faceoffs, hits) are replaced each
  poll, but the response is **not** saved to `raw_snapshot`: each is a longer copy of the last,
  about 4 to 5 MB a game in all. The final one is fetched and kept when the game goes final, as
  before, and the +6 h and +24 h re-fetches still run. Nothing else reads these rows for a game
  that is not final (checked: only `content/game_facts.py` reads them).
- **Live checks:** the review's cross-checks run in a live mode that skips what needs an ending
  (a tie, one game-winning goal, the shootout) and does not compare play-by-play counts with
  the box score, which is fetched a moment earlier. A section that fails is still hidden.
- **Nothing needing an ending is shown live:** no headline, three stars, goalie decisions or
  game-winning goal tag, and no storylines yet (present-tense ones are a later step). No
  fantasy points.
- **Fresh:** the page is cached for 30 seconds (20 in memory) and fetches itself every minute,
  swapping in the new numbers and keeping open sections open. Charts stop at the clock, worked
  out from the box score's status ("In Progress (16:45 remaining in 3rd)").
- **Shared markup:** the charts, team numbers and box score sections moved to
  `partials/game_parts.html`, used by both pages. The score strip's classes became `tk-`
  because the review's scoreboard already used `sb-`.

## 2026-12-13: Pre-game pages for games on the score strip

- **Decision:** a scheduled game on the score strip (today's, or the next day with games) has a
  page at `/pwhl/games/{id}` before it starts; later games do not, yet (Megan's call). Once the
  game starts the address is the gamecast, with the same pre-game sections folded under "Before
  the game", and at the final horn it is the review. Built by `content/pregame.py`.
- **What it tells, all templated from stored numbers:** records and places; what a regulation
  win would change in the standings (only said when the place would change); playoff chances
  and the stored pre-game win chance, only while predictions are on; the last meeting with its
  review's top storyline; this season's series and the all-time record between the teams
  (every regular-season and playoff game we hold); each team's last five results; who is on a
  roll (3+ points over the team's last five games, point streaks of 3+); this season's skaters
  who have done well against this opponent before (2+ games, 2+ points, any season and any team
  they played for); goalies' recent starts; the team-page measures side by side, and the
  game-changer sentences (worded "win it" for both teams when no chance is stored).
- **Playoffs:** a game in a playoff season is told as part of its series: game number, series
  score, earlier games, and whether it can end the series ("A win sends Ottawa through. Lose,
  and Hamilton's season is over"; a deciding game says so). Records and measures come from the
  regular season before it; regular-season stakes are left out. Form runs across the regular
  season and the playoffs. Series length is `PLAYOFF_SERIES_WINS` (3: best of five, as every
  PWHL series so far); change it there if the league changes the format.
- **No starter is named:** the feed does not announce starting goalies, so the page says who
  has been starting and says it cannot say who will.
- **Overtime clock:** in overtime the feed writes "3:42 remaining in 1st OT". The strip and the
  gamecast read the whole period name (`game_facts.period_number`): "OT 3:42", "2OT", "End of
  OT". The strip's own fix went out first on its own (#72).


## 2026-12-13: Connections between the players in a game (DECIDED by Megan)
A "Connections" section on the pre-game page, the gamecast and the Game in Review: who is facing a former team, old teammates now on opposite sides, college and national teammates, drafted by tonight's opponent, birthdays, a visitor born near the arena, and milestones within reach. Code: `content/connections.py` (pure detectors plus one loader), config in `content/schools.json` and `content/hometowns.json`.
- **Rosters by season** (`roster_spot`, migration 0020). Box scores alone miss a backup goalie who never played (the case that started this: San Jose's goalie was Montréal's backup the season before). The roster sync now records every roster it reads; past seasons are filled once by the `roster_history` job (about 30 requests; history only, so an old roster never moves a player or makes them active). Nobody is removed from a season's roster: a player released mid-season was still on it.
- **Player profiles** (`player_bio`): birthplace, nationality and the league's bio as plain lines. The `player_bios` job fetches each current-roster player's profile when missing or a week old, at most 40 an hour (about 200 the first time). Megan approved the requests. The 40 KB response is not kept in `raw_snapshot`; only the parsed fields.
- **Bios publish automatically** (Megan's choice; she reviews them on the live site). They are prose, so the reading is cautious: a college counts only in a line about college hockey and only by a phrase in `schools.json` (nicknames several schools share are left out); "college teammates" only when the years both bios give overlap, else "both played college hockey at"; a teammate named in a bio is quoted as written, not paraphrased; national teams only for the Olympics, World Championship and U18 worlds, grouped per event. Bio-based items say where they come from.
- A goalie is called "backup" or "starting" only when the games played that season give a clear order; otherwise the sentence says "played in goal for". In a played game the subject's line from it is added ("In this game: 31 saves on 33 shots and the win.").
- Up to six per game, birthdays and former teams first. A failure in this section leaves it out rather than breaking the page.

## 2026-12-14: Official highlight videos on the Game in Review (DECIDED by Megan)
The PWHL's highlights are spread over thirteen YouTube channels and some games never get one. The Game in Review now shows the official video for its game, found automatically.
- **Embed only.** The page uses YouTube's own player from `youtube-nocookie.com`, loaded when tapped (the thumbnail comes from YouTube). We store a video's id, title and channel, nothing else: no download, clip or re-host, ever. Only the league's and teams' own channels are read.
- **Channels** (`content/youtube_channels.json`): the league and all twelve teams, resolved from the handles Megan gave with `channels.list` forHandle; no id is guessed. (`@PWHL_Hamilton` is an empty channel; Hamilton's is `@PWHLHamilton`.)
- **Short highlights only, never full games.** The league's channel posts edited full games (1 h 14 min) titled like highlights ("PWHL: Boston Fleet at Toronto Sceptres | December 12, 2026"). Megan wants only the short highlight videos, so the running time of each candidate is read with `videos.list` (1 unit per 50 videos) and anything over 20 minutes is turned away; real highlights run 2 to 15 minutes. The running time is stored. Titles saying "condensed" or "full game" are turned away by title too.
- **Quota.** Only 1-unit calls: `playlistItems.list` on each channel's uploads playlist and `videos.list` for running times; never `search.list` (100). The `highlights` worker job runs every 30 minutes and makes no calls when no game has finished in the last 8 days; a run is 13 or 14 units, so at most about 700 a day against 10,000. Spending is kept per Pacific day (`youtube_quota`), logged every run, warned at 80%, and shown on `/admin/highlights`.
- **What counts as a highlight** (`content/highlights.py`): the title says so ("Highlights", "Faits saillants"), or it is only the two teams and a date (Detroit's format; the league uses it for its full games, which the running-time check turns away). Press conferences, single goals, player reels, locker-room videos and preseason are not. Team names come from `pro_team` plus `content/team_aliases.json` (new brand names, accent-free spellings, other abbreviations); one-word names count only as written ("Charge", not "in charge") or in an all-capitals title.
- **Matching.** High confidence: both teams named, a game between them started 0 to 7 days before the video, and it is the game meant (the title's date is its date, or it is their only game that week, or it started within 48 hours of the video when the earlier one did not). Anything less is low: stored, logged, listed for review, never shown. Every match is kept; the page shows a hand-added one first, then the league's, then the home team's, then the away team's.
- **No video:** "Highlights not posted yet" until 48 hours after the final, then "No official highlights were posted for this game", and the game is recorded in `highlight_gap` (marked filled if one turns up later).
- **Override:** `/admin/highlights` (staff only) attaches a video to a game or removes one; a removed video is never brought back by the job. The same is available from the command line.
- **First run.** The job's first run reads back to the start of the season. A dry run on 2026-12-14 against this season's 16 finished games: 15 matched to a short team highlight, 14 league full games turned away, no low-confidence matches, 14 quota units. The one gap (Hamilton at Montréal, December 5) has no short highlight anywhere: Hamilton's channel posts clips, Montréal posted only its press conference.

## 2026-12-14: A track record page for the game predictions

- **Decision:** `/pwhl/track-record` ("How we've done" in the PWHL menu) shows every finished
  game of the season against the last prediction saved before it started. `predict/
  track_record.py` does the sums (pure); `predict/read.py` loads the games.
- **Leads with calibration, not right and wrong:** the top of the page sets the average chance
  we gave our favourites beside how often they won, then the same by size of favourite. The
  count against "always the home team" and a coin flip comes second, with the reason. This
  matches what the methods page already says about not counting right and wrong.
- **Honest by construction:** nothing is computed after the fact. A finished game with no
  prediction saved in time is counted as missing and said so. Under 30 games the page says it is
  too early to judge; a group under 10 games is greyed.
- **The game-day prediction is the one judged**, since it is the last one saved before the game.
- **PWHL only**, like the predictions themselves. Playoff chances are not scored here.

## 2026-12-14: Connections fold into one line per shared link

- **Decision:** lines that say the same thing about different players become one sentence
  (`connections.grouped`): players who left the same team in the same season ("A, B and C all
  played for Montréal last season"), players from one college, and old teammates from one
  club. A line that stands alone keeps its full wording and detail (games, points, draft).
- **Why:** after an offseason of many moves the section was a wall of near-identical lines,
  and the cap of six meant one former team could use up the whole list.
- **Only what is true of everyone is said:** "played for" becomes "were with" if anyone in the
  group never got into a game; "first game against them since" is added only when it holds
  for all; "college teammates (years)" only when every pair shares the same years, otherwise
  "all played college hockey at X, some of them together".
- **Former players are grouped per side**, so each line is about one team's players facing
  their old club.
- **In a played game** a group's note names each player who did something ("In this game:
  Abstreiter 40 saves on 44 shots; Rattray 1 goal").
- **Bio quotes:** a bio line over 40 words is cut to the piece that names the player; the
  league runs many unrelated facts together with "...".
- **Follow-up, same day:** at most two college lines a game (real teammates first, then the
  biggest group), since most players went to one of a dozen colleges and those lines were
  filling the list; and a two-player former-team line names whose note it is.
- **Changed the same day, at Megan's request:** the lines quoting a league bio that names an
  opponent are gone (the detector is removed), and a shared college is a connection only when
  the players were teammates there. The same school in different years is no longer shown.
  College lines are grouped by school and years, so everyone in a line overlapped.


## 2026-12-23: The draft clock runs only while a draft is live

The worker used to run the draft clock (autopick when a pick timer runs out) every second, all year. Drafts happen once a season, so the rest of the year it was wasted work, and its two log lines a second buried everything else in the worker log. A `draft_watch` job now checks every 10 seconds whether any draft is live and switches the one-second clock on or off. A draft that is started or resumed gets its clock within 10 seconds; the shortest pick timer is 10 seconds, so at worst an expired pick is made a few seconds late, never skipped.

## 2026-12-23: Posting to Instagram as well as Facebook

The posting job now posts the same queue to the Instagram account linked to the Facebook Page.
- **One job, one record per network.** Each network has its own mode (`FACEBOOK_MODE`, `INSTAGRAM_MODE`: off, preview or live) and its own rows in `social_post` (`instagram`, `instagram-preview`). A post that fails on one network never holds up the other, and nothing goes out twice on either. Each run sends at most one post per network.
- **Same token.** Instagram's content publishing goes through the same Graph API with the Page access token, once that token carries `instagram_basic` and `instagram_content_publish`, so there is no second secret. `INSTAGRAM_USER_ID` is the Page's `instagram_business_account`, not the Page id. `facebook.py` stays the only code that talks to Meta.
- **JPEG pictures.** Instagram takes no PNG, so every post picture is also served as `.jpg` (the same drawing, converted once and cached). The pictures are already 1080×1350, Instagram's 4:5 portrait size.
- **"Link in bio".** Links in Instagram captions cannot be tapped, so each link in the caption becomes "link in bio". The profile's bio should link to the site.
- **Publishing takes two steps.** Create a container from the picture's address, wait until Instagram reports it ready (checked every 3 seconds, up to 10 times), then publish it. A container Instagram cannot prepare counts as a failed attempt like any other; a token or permission error emails the owner, at most once a day, as for Facebook.

## 2026-12-23: What We Learned moves here from PWHLByTheNumbers

Megan's weekly What We Learned video (one take per team for a stretch of games) was built in the PWHLByTheNumbers repo, which is retired. It now lives here, next to the data it reads.
- **A digest, not a writer.** `content/wwl_digest.py` lays out every finished game in a window and, per team, its games, record, last season's baseline, playoff chances and every earlier take. It reads the database through `load_facts` and `build_review`, the same as the Game in Review, so its scores, OT/SO labels and storylines match the site. It never reads the feed and has no update step, because the worker keeps the database current.
- **The takes stay a person's words.** They are kept in `docs/what_we_learned/LOG.md` (moved with its history, so a new take is always checked against the old ones). Claude may draft takes for Megan to rewrite, but only her final wording reaches the site: `--write-takes` copies a log entry into `content/takes.json`, putting each take on the game its `Clip:` line names, or else the team's last game of the window. Running it again after an edit replaces that team's take on that game.
- **On-screen games line.** Each team gets `Games: 2-1-0 · W 4-2 vs OTT · L 1-2 (SO) @ TOR`, printed by the digest from the game rows, never worked out from the goal list (shootout winners are not in it).
- **Video clips are not part of the site.** `scripts/download_clips.py` (yt-dlp and ffmpeg, retries YouTube's random 403s) cuts clips into `clips/`, which is gitignored and left out of the Docker image along with `.claude/`.
- **The workflow lives in two Claude skills** under `.claude/skills/` (`what-we-learned`, `what-we-learned-clips`). A weekly cloud scheduled task runs the first on Saturday mornings with a read-only database login, opens a pull request with the drafted entry and emails Megan the video cards.

## 2026-12-26: GitHub Actions runs the What We Learned digest

The Saturday Claude task could not run the digest: its connection to Postgres fails in Claude's cloud sessions, which appear to carry only web traffic, even with the Railway host allowed.
- **The digest runs in GitHub Actions** (`.github/workflows/wwl-digest.yml`, Saturdays 11:17 UTC and by hand), and the Claude task reads the result from the `wwl-digest` branch. This is an exception to "scheduled jobs run only in `worker`": it writes nothing to the database and nothing on the site depends on it.
- **The branch is a mailbox, not history.** It holds one commit with one file, replaced each run. A failed run publishes nothing, so the reader must check the `Generated:` line.
- **The window ends yesterday (Eastern).** Ending on the day of a morning run would mark that day as covered before its games were played, and the next entry would skip them.
- **The repo is public,** so the digest is too. The database address is the `WWL_DATABASE_URL` secret (a read-only login), and a failure logs only the kind of error, because the full message names the host and user.
