"""What We Learned: the on-screen games line, the log, and copying takes into takes.json."""

import json
from datetime import date

import pytest

from undertow.content import takes as takes_module
from undertow.content import wwl_digest as wwl
from undertow.content.wwl_digest import Result

D1, D2, D3 = date(2026, 12, 9), date(2026, 12, 12), date(2026, 12, 16)
WEEK = [
    Result(372, D1, "OTT", "BOS", 2, 4, ""),
    Result(380, D2, "BOS", "TOR", 2, 1, "SO"),
    Result(383, D3, "MTL", "BOS", 2, 3, ""),
    Result(371, D1, "HAM", "TOR", 2, 10, ""),
]

LOG = """# What We Learned — Take Log

```
## <Title> (YYYY-MM-DD → YYYY-MM-DD)
### East
- **CODE** [tag] — take sentence.
```

---

## Opening Weekend (2026-12-05 → 2026-12-06)
### East
- **TOR** [↑ improvement] — Toronto can actually score now.
  - Clip: TOR @ OTT, OT 0:49, Dalton's winner.

## Week 2 (2026-12-07 → 2026-12-16)
### East
- **BOS** [new] — BOS power play wins games.
  - Games: 3-0-0 · W 4-2 vs OTT · W 2-1 (SO) @ TOR · W 3-2 vs MTL
  - Clip: MTL @ BOS, P3 7:07, Newhook's PP game-winner.
- **TOR** [↑ improvement] — Toronto went from the league's worst offense to one of the best.
  - Clip: HAM @ TOR, P3 17:09, Simms completes the hat trick.
- **NY** [new] — NY has the stamina to threaten huge comebacks.
  - Clip: NY @ DET, P3 14:43, Holopainen's second goal.
"""


def test_the_games_line_reads_from_the_teams_side_oldest_first():
    assert wwl.games_line("BOS", WEEK) == (
        "Games: 3-0-0 · W 4-2 vs OTT · W 2-1 (SO) @ TOR · W 3-2 vs MTL"
    )
    # A shootout loss is a loss on the line and counts in the third number of the record.
    assert wwl.games_line("TOR", WEEK) == "Games: 1-0-1 · W 10-2 vs HAM · L 1-2 (SO) vs BOS"
    assert wwl.games_line("SEA", WEEK) == "Games: 0-0-0"


def test_each_game_lists_its_official_highlight_for_the_clip_list():
    from undertow.content.highlights_job import PageHighlight

    video = PageHighlight("video", "abc123", "Highlights via Toronto Sceptres on YouTube.", "T")
    assert wwl.highlight_line(video) == (
        "- Highlights: https://www.youtube.com/watch?v=abc123 "
        "(Highlights via Toronto Sceptres on YouTube)"
    )
    assert wwl.highlight_line(PageHighlight("waiting")) == "- Highlights: not posted yet"
    assert "none posted" in wwl.highlight_line(PageHighlight("none"))
    assert wwl.highlight_line(None) == "- Highlights: could not be read"


def test_points_follow_the_league_rule():
    assert wwl.points("BOS", WEEK) == 3 + 2 + 3
    assert wwl.points("TOR", WEEK) == 3 + 1
    assert wwl.points("HAM", WEEK) == 0


def test_the_log_gives_its_last_window_and_every_teams_earlier_takes():
    assert wwl.last_logged_until(LOG) == date(2026, 12, 16)
    assert wwl.last_logged_until("no entries yet") is None
    takes = wwl.prior_takes(LOG)
    assert takes["TOR"] == [
        "Opening Weekend (2026-12-05 → 2026-12-06): Toronto can actually score now.",
        "Week 2 (2026-12-07 → 2026-12-16): Toronto went from the league's worst offense to "
        "one of the best.",
    ]
    assert "CODE" not in takes  # the format notes above the first entry are not an entry


def test_a_take_goes_on_the_game_its_clip_names_or_else_the_teams_last_game():
    body = wwl.entries(LOG)[-1][1]
    placed = wwl.entry_takes(body, WEEK)
    assert placed[383] == [("BOS", "BOS power play wins games.")]  # the clip's game, not 372
    assert placed[371] == [
        ("TOR", "Toronto went from the league's worst offense to one of the best.")
    ]
    assert all(team != "NY" for pairs in placed.values() for team, _ in pairs)  # no NY game

    no_clip = "- **BOS** [new] — Boston again.\n  - Evidence: numbers.\n"
    assert wwl.entry_takes(no_clip, WEEK) == {383: [("BOS", "Boston again.")]}


def test_merging_replaces_a_teams_take_on_that_game_and_keeps_everything_else():
    existing = {
        "_about": "kept",
        "383": [{"team": "BOS", "text": "old"}, {"team": "MTL", "text": "Montreal's"}],
        "365": [{"team": "VAN", "text": "untouched"}],
    }
    merged = wwl.merge_takes(existing, {383: [("BOS", "new")], 371: [("TOR", "ten")]})
    assert list(merged) == ["_about", "365", "371", "383"]
    assert merged["383"] == [{"team": "MTL", "text": "Montreal's"}, {"team": "BOS", "text": "new"}]
    assert merged["371"] == [{"team": "TOR", "text": "ten"}]
    assert merged["365"] == existing["365"]


def test_takes_json_is_written_one_take_per_line_and_reads_back_the_same():
    real = json.loads(takes_module.TAKES_PATH.read_text())
    text = wwl.takes_json_text(real)
    assert json.loads(text) == real
    sample = wwl.takes_json_text({"_about": "x", "1": [{"team": "BOS", "text": "Hé"}]})
    assert sample == '{\n  "_about": "x",\n  "1": [\n    {"team": "BOS", "text": "Hé"}\n  ]\n}\n'


@pytest.mark.db
def test_the_digest_shows_a_shootout_as_one_on_every_line(loaded):
    """Game 227: Montreal won 2-1 at Toronto in a shootout (2025-26, season 8)."""
    day = date(2025, 12, 17)
    digest = wwl.build_digest(loaded, 8, day, day, LOG)
    assert "MTL 2 @ TOR 1 (SO)" in digest
    assert "- Games: 1-0-0 · W 2-1 (SO) @ TOR" in digest
    assert "- Games: 0-0-1 · L 1-2 (SO) vs MTL" in digest
    assert "Toronto can actually score now." in digest  # earlier takes are carried along
    empty = wwl.build_digest(loaded, 8, date(2025, 7, 1), date(2025, 7, 2), LOG)
    assert empty.startswith("No finished games")
