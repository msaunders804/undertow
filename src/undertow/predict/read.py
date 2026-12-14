"""Read stored predictions. This is the only predictions module the web app imports; it runs no
model code and does not import the model (the playoff race uses `standings`, which only adds up
results).

A prediction is returned only if it was stored before the game's start time and its run is
published. Where a game has several (an early one and a day-of one), the latest wins.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from undertow.data.models.competition import PWHL_ID
from undertow.predict import season_sim, track_record


@dataclass(frozen=True)
class PregamePrediction:
    game_id: int
    made_at: datetime
    model_version: str
    p_home_reg_win: float
    p_home_ot_so_win: float
    p_away_ot_so_win: float
    p_away_reg_win: float
    exp_goals_home: float  # regulation
    exp_goals_away: float
    p_home_win_lo: float  # 10th to 90th percentile of the home win chance
    p_home_win_hi: float
    top_scores: list  # [["2-2", 0.11], ...] most likely scores after regulation, home first
    lineup_assumptions: dict
    home_games_played: int  # games each team had played when the prediction was made
    away_games_played: int

    @property
    def p_home_win(self) -> float:
        return self.p_home_reg_win + self.p_home_ot_so_win

    @property
    def p_away_win(self) -> float:
        return self.p_away_reg_win + self.p_away_ot_so_win

    @property
    def p_overtime(self) -> float:
        """Chance the game is tied after regulation (goes to overtime, maybe a shootout)."""
        return self.p_home_ot_so_win + self.p_away_ot_so_win


_LATEST = text(
    """
    SELECT DISTINCT ON (p.game_id) p.*, r.model_version
    FROM analytics.game_prediction p
    JOIN analytics.model_run r ON r.id = p.model_run_id
    JOIN game g ON g.id = p.game_id
    WHERE p.game_id = ANY(:ids) AND r.published AND p.made_at < g.start_utc
    ORDER BY p.game_id, p.made_at DESC, p.id DESC
    """
)


def latest_pregame_predictions(
    session: Session, game_ids: list[int]
) -> dict[int, PregamePrediction]:
    """The latest prediction stored before puck drop for each of the given games.

    Games with no such prediction are simply absent from the result: callers must show "no
    prediction", never compute one after the fact.
    """
    if not game_ids:
        return {}
    out = {}
    for r in session.execute(_LATEST, {"ids": list(game_ids)}).mappings():
        assumptions = r["lineup_assumptions"] or {}
        out[r["game_id"]] = PregamePrediction(
            game_id=r["game_id"],
            made_at=r["made_at"],
            model_version=r["model_version"],
            p_home_reg_win=r["p_home_reg_win"],
            p_home_ot_so_win=r["p_home_ot_so_win"],
            p_away_ot_so_win=r["p_away_ot_so_win"],
            p_away_reg_win=r["p_away_reg_win"],
            exp_goals_home=r["exp_goals_home"],
            exp_goals_away=r["exp_goals_away"],
            p_home_win_lo=r["p_home_win_lo"],
            p_home_win_hi=r["p_home_win_hi"],
            top_scores=r["top_scores"],
            lineup_assumptions=assumptions,
            home_games_played=int(assumptions.get("home_games_played", 0)),
            away_games_played=int(assumptions.get("away_games_played", 0)),
        )
    return out


def latest_pregame_prediction(session: Session, game_id: int) -> PregamePrediction | None:
    return latest_pregame_predictions(session, [game_id]).get(game_id)


# ---- what the public page shows ----

EARLY_SEASON_GAMES = 10  # until a team has played this many, its rating is mostly the projection


@dataclass(frozen=True)
class GameCard:
    game_id: int
    start_utc: datetime
    status: str  # scheduled / live / final
    started: bool
    home_name: str
    away_name: str
    home_code: str
    away_code: str
    home_goals: int
    away_goals: int
    result_type: str | None
    prediction: PregamePrediction | None
    season_id: int = 0
    home_team_id: int = 0
    away_team_id: int = 0

    @property
    def home_pct(self) -> int:
        return round(self.prediction.p_home_win * 100)

    @property
    def away_pct(self) -> int:
        return 100 - self.home_pct  # so the two always add to 100 on the page

    @property
    def overtime_pct(self) -> int:
        return round(self.prediction.p_overtime * 100)

    @property
    def range_pct(self) -> tuple[int, int]:
        return round(self.prediction.p_home_win_lo * 100), round(
            self.prediction.p_home_win_hi * 100
        )

    @property
    def early_season(self) -> bool:
        p = self.prediction
        return min(p.home_games_played, p.away_games_played) < EARLY_SEASON_GAMES

    @property
    def favourite_won(self) -> bool | None:
        """For a finished game: did the side we gave the better chance win? None if it was 50-50
        or the game is not final."""
        if self.status != "final" or self.prediction is None or self.home_pct == 50:
            return None
        return (self.home_pct > 50) == (self.home_goals > self.away_goals)


_GAMES = text(
    """
    SELECT g.id, g.start_utc, g.status, g.home_goals, g.away_goals, g.result_type,
           g.season_id, g.home_team_id, g.away_team_id,
           h.name AS home_name, h.code AS home_code, a.name AS away_name, a.code AS away_code
    FROM game g
    JOIN pro_team h ON h.id = g.home_team_id
    JOIN pro_team a ON a.id = g.away_team_id
    WHERE g.season_id = ANY(:seasons) AND g.start_utc >= :since AND g.start_utc <= :until
    ORDER BY g.start_utc, g.id
    """
)


def week_view(
    session: Session,
    season_ids: list[int],
    now: datetime,
    days_ahead: int = 7,
    days_back: int = 3,
) -> tuple[list[GameCard], list[GameCard]]:
    """(upcoming games in the next week, games that started in the last few days, newest first).

    Every card carries the latest prediction stored before that game started, or None. Nothing
    is computed here.
    """
    rows = (
        session.execute(
            _GAMES,
            {
                "seasons": list(season_ids),
                "since": now - timedelta(days=days_back),
                "until": now + timedelta(days=days_ahead),
            },
        )
        .mappings()
        .all()
    )
    predictions = latest_pregame_predictions(session, [r["id"] for r in rows])
    upcoming, recent = [], []
    for r in rows:
        started = r["status"] != "scheduled" or r["start_utc"] <= now
        card = GameCard(
            game_id=r["id"],
            start_utc=r["start_utc"],
            status=r["status"],
            started=started,
            home_name=r["home_name"],
            away_name=r["away_name"],
            home_code=r["home_code"],
            away_code=r["away_code"],
            home_goals=r["home_goals"],
            away_goals=r["away_goals"],
            result_type=r["result_type"],
            prediction=predictions.get(r["id"]),
            season_id=r["season_id"],
            home_team_id=r["home_team_id"],
            away_team_id=r["away_team_id"],
        )
        (recent if started else upcoming).append(card)
    return upcoming, recent[::-1]


# ---- track record ----

EASTERN = ZoneInfo("America/New_York")
EARLY_RECORD_GAMES = track_record.EARLY_GAMES  # re-exported: `web` imports only this module

_FINISHED = text(
    """
    SELECT g.id, g.start_utc, g.home_goals, g.away_goals, g.result_type,
           h.city AS home_city, h.name AS home_name, a.city AS away_city, a.name AS away_name
    FROM game g
    JOIN pro_team h ON h.id = g.home_team_id
    JOIN pro_team a ON a.id = g.away_team_id
    WHERE g.season_id = ANY(:seasons) AND g.status = 'final' AND g.home_goals <> g.away_goals
    ORDER BY g.start_utc, g.id
    """
)


def season_record(session: Session, season_ids: list[int]) -> track_record.Record:
    """Every finished game of these seasons against the last prediction stored before it
    started. A game with none saved in time is counted as missing, never predicted afterwards."""
    rows = session.execute(_FINISHED, {"seasons": list(season_ids)}).mappings().all()
    predictions = latest_pregame_predictions(session, [r["id"] for r in rows])
    calls = []
    for r in rows:
        p = predictions.get(r["id"])
        if p is None:
            continue
        calls.append(
            track_record.Call(
                game_id=r["id"],
                start_utc=r["start_utc"],
                day=r["start_utc"].astimezone(EASTERN).date(),
                home=r["home_city"] or r["home_name"],
                away=r["away_city"] or r["away_name"],
                home_goals=r["home_goals"],
                away_goals=r["away_goals"],
                result_type=r["result_type"],
                p_home_win=p.p_home_win,
                p_overtime=p.p_overtime,
            )
        )
    return track_record.summarize(calls, missing=len(rows) - len(calls))


# ---- playoff race ----

# Re-exported so `web` needs nothing from `predict` but this module.
PLAYOFF_SPOTS = season_sim.PLAYOFF_SPOTS

_ODDS = text(
    """
    SELECT o.model_run_id, r.created_at, o.pro_team_id, o.playoff_pct, o.first_pct,
           o.proj_points, o.proj_points_lo, o.proj_points_hi, o.points_now, o.games_played
    FROM analytics.season_odds o
    JOIN analytics.model_run r ON r.id = o.model_run_id
    WHERE o.season_id = :season AND r.published
      AND o.model_run_id IN (
          SELECT DISTINCT o2.model_run_id
          FROM analytics.season_odds o2
          JOIN analytics.model_run r2 ON r2.id = o2.model_run_id
          WHERE o2.season_id = :season AND r2.published
          ORDER BY o2.model_run_id DESC LIMIT 2
      )
    ORDER BY o.model_run_id DESC
    """
)
_TEAMS = text(
    f"SELECT id, code, name, city, conference FROM pro_team WHERE competition_id = {PWHL_ID}"
)
_SEASON_RESULTS = text(
    """
    SELECT home_team_id, away_team_id, home_goals, away_goals, result_type
    FROM game WHERE season_id = :season AND status = 'final' ORDER BY start_utc, id
    """
)


@dataclass(frozen=True)
class RaceRow:
    team_id: int
    code: str
    name: str
    city: str  # the short name narrow screens show
    conference: str
    playoff_pct: float
    change: float | None  # against the snapshot before, in share points; None if there is none
    first_pct: float
    proj_points: float
    proj_points_lo: int
    proj_points_hi: int
    # Live, from results so far (may be ahead of the snapshot).
    points: int
    games_played: int
    record: str  # regulation wins - overtime/shootout wins - overtime/shootout losses - losses
    conference_place: int
    league_place: int

    @property
    def pct(self) -> int:
        return round(self.playoff_pct * 100)

    @property
    def change_pts(self) -> int | None:
        return None if self.change is None else round(self.change * 100)


@dataclass(frozen=True)
class RaceView:
    made_at: datetime
    rows: tuple[RaceRow, ...]  # best playoff chance first
    snapshot_games: int  # games the snapshot had seen
    games_now: int

    def in_conference(self, conference: str) -> tuple[RaceRow, ...]:
        return tuple(r for r in self.rows if r.conference == conference)

    @property
    def conferences(self) -> tuple[str, ...]:
        return tuple(sorted({r.conference for r in self.rows}))


def playoff_race(session: Session, season_id: int) -> RaceView | None:
    """The latest stored snapshot of playoff chances, with today's standings beside it. None if
    no snapshot is stored. Nothing is simulated here."""
    from undertow.predict import standings

    stored = session.execute(_ODDS, {"season": season_id}).mappings().all()
    if not stored:
        return None
    latest_run = stored[0]["model_run_id"]
    latest = [r for r in stored if r["model_run_id"] == latest_run]
    before = {r["pro_team_id"]: r["playoff_pct"] for r in stored if r["model_run_id"] != latest_run}
    teams = {r["id"]: r for r in session.execute(_TEAMS).mappings()}
    results = [
        (r[0], r[1], r[2], r[3], r[4] or "REG")
        for r in session.execute(_SEASON_RESULTS, {"season": season_id})
    ]
    ids = [r["pro_team_id"] for r in latest]
    lines = standings.table(ids, results)
    league_order = standings.rank(ids, lines, results)
    conf_place: dict[int, int] = {}
    for conference in {teams[t]["conference"] for t in ids}:
        members = [t for t in ids if teams[t]["conference"] == conference]
        for place, t in enumerate(standings.rank(members, lines, results), start=1):
            conf_place[t] = place
    rows = []
    for r in latest:
        t = r["pro_team_id"]
        line = lines[t]
        rows.append(
            RaceRow(
                team_id=t,
                code=teams[t]["code"],
                name=teams[t]["name"],
                city=teams[t]["city"] or teams[t]["name"],
                conference=teams[t]["conference"] or "",
                playoff_pct=r["playoff_pct"],
                change=(r["playoff_pct"] - before[t]) if t in before else None,
                first_pct=r["first_pct"],
                proj_points=r["proj_points"],
                proj_points_lo=r["proj_points_lo"],
                proj_points_hi=r["proj_points_hi"],
                points=line.points,
                games_played=line.gp,
                record=(
                    f"{line.reg_wins}-{line.ot_wins + line.so_wins}"
                    f"-{line.ot_losses}-{line.reg_losses}"
                ),
                conference_place=conf_place[t],
                league_place=league_order.index(t) + 1,
            )
        )
    rows.sort(key=lambda r: (-r.playoff_pct, -r.proj_points, r.name))
    return RaceView(
        made_at=stored[0]["created_at"],
        rows=tuple(rows),
        snapshot_games=sum(r["games_played"] for r in latest) // 2,
        games_now=len(results),
    )
