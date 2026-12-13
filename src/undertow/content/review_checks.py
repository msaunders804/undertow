"""Cross-checks run before a review is shown. Pure.

Each check compares two stored sources that should agree. When they do not, the section built
from them is hidden (never shown with a wrong number) and the problem is listed so it can be
logged. Section keys:

- `box`: player lines disagree with the final score. Hides everything built from player lines
  (scoring summary, standouts, storylines).
- `scoring`: the goal list disagrees with the score. Hides the scoring summary and the
  storylines that read it.
- `goalies`: goalie lines do not add up. Hides the goalie table and goalie storylines.
- `shots`: team shot totals disagree between sources. Hides shot numbers and shot storylines.
- `flow`: play-by-play disagrees with the box score. Hides the game-flow chart and shot map.
- `shot_map`: shot locations look unreliable. Hides the shot map only.
"""

from dataclasses import dataclass, field

from undertow.content.game_facts import GameFacts
from undertow.content.review_config import CONFIG, ReviewConfig


@dataclass(frozen=True)
class Checks:
    hidden: frozenset[str] = frozenset()
    problems: tuple[str, ...] = field(default_factory=tuple)

    def ok(self, *sections: str) -> bool:
        return not any(s in self.hidden for s in sections)


def wrong_side_share(facts: GameFacts) -> float | None:
    """Share of located shots on goal plotted in the shooting team's own half. The feed has the
    home team attacking low x and the away team high x in every period (docs/feed.md)."""
    located = [s for s in facts.shots if s.on_goal and s.x is not None and s.y is not None]
    if not located:
        return None
    wrong = sum(1 for s in located if (s.x > 300) == s.is_home and s.x != 300)
    return wrong / len(located)


def check(facts: GameFacts, config: ReviewConfig = CONFIG) -> Checks:
    hidden: set[str] = set()
    problems: list[str] = []

    def fail(section: str, message: str) -> None:
        hidden.add(section)
        problems.append(f"game {facts.game_id} [{section}]: {message}")

    teams = (facts.away, facts.home)
    # A game being played can be tied, has no winner yet, and its play-by-play is fetched a
    # moment after its box score, so the checks that need an ending or an exact match wait.
    live = facts.live
    if facts.home_goals == facts.away_goals and not live:
        fail("box", "final score is a tie")
    for team in teams:
        expected = facts.goals_in_play(team.id)
        skater_goals = sum(s.goals for s in facts.team_skaters(team.id))
        if skater_goals != expected:
            fail("box", f"{team.code} skater goals {skater_goals} vs score {expected}")
        if facts.summary is not None:
            listed = sum(1 for g in facts.summary.goals if g.team_id == team.id)
            if listed != expected:
                fail("scoring", f"{team.code} listed goals {listed} vs score {expected}")
    if facts.summary is not None:
        winners = [g for g in facts.summary.goals if g.game_winner]
        if (
            not live
            and facts.result_type != "SO"
            and (len(winners) != 1 or winners[0].team_id != facts.winner.id)
        ):
            fail("scoring", "no single game-winning goal for the winning team")
        if any(not g.scorer for g in facts.summary.goals):
            fail("scoring", "a goal has no scorer")
        if facts.result_type == "SO" and (
            facts.summary.shootout is None
            or facts.summary.shootout.winner_team_id not in (None, facts.winner.id)
        ):
            fail("scoring", "shootout details disagree with the result")

    for team in teams:
        opponent = facts.opponent(team.id)
        goalies = facts.team_goalies(team.id)
        if not goalies:
            fail("goalies", f"{team.code} has no goalie line")
            continue
        for g in goalies:
            if g.saves + g.goals_against != g.shots_against:
                fail("goalies", f"{g.name}: saves + goals against != shots against")
        # Empty-net goals are scored on nobody, so they are not in any goalie's line.
        empty_net = sum(s.en_goals for s in facts.team_skaters(opponent.id))
        allowed = sum(g.goals_against for g in goalies) + empty_net
        if allowed != facts.goals_in_play(opponent.id):
            fail("goalies", f"{team.code} goals against {allowed} vs opponent score")
        faced = sum(g.shots_against for g in goalies) + empty_net
        if abs(faced - facts.team_shots(opponent.id)) > config.shot_tolerance:
            fail("shots", f"{team.code} goalies faced {faced} vs {opponent.code} shots")

    for team in teams:
        box = facts.team_shots(team.id)
        skater_shots = facts.skater_shots(team.id)
        if abs(box - skater_shots) > config.shot_tolerance:
            fail("shots", f"{team.code} team shots {box} vs skater shots {skater_shots}")
        if facts.summary is not None:
            # The team total may add one for a shootout winner's deciding goal, never more.
            total = facts.summary.team_shots.get(team.id)
            extra = 1 if facts.result_type == "SO" and team.id == facts.winner.id else 0
            if total is not None and not 0 <= total - box <= extra:
                fail("shots", f"{team.code} team total {total} vs shots by period {box}")
        if facts.shots and not live:
            on_goal = [s for s in facts.shots if s.on_goal and s.team_id == team.id]
            if abs(len(on_goal) - box) > config.shot_tolerance:
                fail("flow", f"{team.code} play-by-play shots {len(on_goal)} vs box {box}")
            goals = sum(1 for s in on_goal if s.is_goal)
            if goals != facts.goals_in_play(team.id):
                fail("flow", f"{team.code} play-by-play goals {goals} vs score")
    if facts.shots and any(s.team_id not in (facts.home.id, facts.away.id) for s in facts.shots):
        fail("flow", "a shot belongs to neither team")

    if facts.shots:
        on_goal = [s for s in facts.shots if s.on_goal]
        located = [s for s in on_goal if s.x is not None and s.y is not None]
        if not on_goal or len(located) / len(on_goal) < config.shot_map_min_located:
            fail("shot_map", "too many shots have no location")
        else:
            share = wrong_side_share(facts)
            if share is not None and share > config.shot_map_max_wrong_side:
                fail("shot_map", f"{share:.0%} of shots are plotted in the shooter's own half")
            # A goal scored on a goalie from the far half means the ends are flipped.
            if any(
                s.is_goal and not s.empty_net and (s.x > 300) == s.is_home and s.x != 300
                for s in located
            ):
                fail("shot_map", "a goal is plotted at the wrong end")

    if "box" in hidden:
        hidden.update({"scoring"})
    if "flow" in hidden:
        hidden.add("shot_map")
    return Checks(frozenset(hidden), tuple(problems))
