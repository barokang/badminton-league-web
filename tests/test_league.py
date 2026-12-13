from __future__ import annotations

import pytest

from league import (
    PER_MATCH,
    compute_rankings,
    default_match_count,
    generate_schedule,
    get_even_match_options,
)


@pytest.mark.parametrize("mode", ["singles", "doubles"])
@pytest.mark.parametrize("n", range(4, 13))
def test_even_options_always_exist_and_are_balanced(mode, n):
    options = get_even_match_options(mode, n)
    assert options, f"no balanced option for {n} players ({mode})"
    per = PER_MATCH[mode]
    for m in options:
        assert (m * per) % n == 0
        assert 6 <= m <= 24

    in_range = [m for m in options if 10 <= m <= 16]
    if in_range:
        # when a 10~16 balanced count exists, only those are offered
        assert options == in_range


def test_default_match_count_is_offered():
    for mode in ("singles", "doubles"):
        for n in range(4, 13):
            assert default_match_count(mode, n) in get_even_match_options(mode, n)


@pytest.mark.parametrize("mode", ["singles", "doubles"])
@pytest.mark.parametrize("n", [4, 5, 6, 7, 9, 10, 11, 12])
def test_schedule_gives_everyone_the_same_number_of_games(mode, n):
    per = PER_MATCH[mode]
    team_size = per // 2
    for m in get_even_match_options(mode, n):
        schedule = generate_schedule(mode, n, m, seed_offset=7)
        assert len(schedule) == m
        appearances = [0] * n
        for match in schedule:
            players = match["team1"] + match["team2"]
            assert len(match["team1"]) == team_size
            assert len(match["team2"]) == team_size
            assert len(set(players)) == per, "a player appears twice in one match"
            for p in players:
                assert 0 <= p < n
                appearances[p] += 1
        expected = (m * per) // n
        assert set(appearances) == {expected}


def test_doubles_partners_are_varied():
    schedule = generate_schedule("doubles", 8, 14, seed_offset=3)
    pairs: dict[tuple[int, int], int] = {}
    for match in schedule:
        for team in (match["team1"], match["team2"]):
            key = tuple(sorted(team))
            pairs[key] = pairs.get(key, 0) + 1
    # 8 players over 14 matches: everyone plays 7 games, so an ideal pairing
    # uses each of the 28 pairs exactly once.
    assert max(pairs.values()) <= 2
    assert sum(pairs.values()) == 28


def test_schedule_rejects_unbalanced_requests():
    with pytest.raises(ValueError):
        generate_schedule("doubles", 7, 11)
    with pytest.raises(ValueError):
        generate_schedule("singles", 3, 11)
    with pytest.raises(ValueError):
        generate_schedule("doubles", 2, 12)


def test_rankings_order_wins_then_points_then_difference():
    names = ["가", "나", "다", "라"]
    matches = [
        {"team1": [0], "team2": [1]},
        {"team1": [2], "team2": [3]},
        {"team1": [0], "team2": [2]},
        {"team1": [1], "team2": [3]},
    ]
    scores = {
        "0": {"s1": 11, "s2": 5},   # 가 승
        "1": {"s1": 11, "s2": 9},   # 다 승
        "2": {"s1": 11, "s2": 8},   # 가 승
        "3": {"s1": 11, "s2": 4},   # 나 승
    }
    result = compute_rankings(4, names, matches, scores)
    order = [s["name"] for s in result["stats"]]
    # 가 2승 22득점, 다 1승 19득점, 나 1승 16득점, 라 0승
    assert order == ["가", "다", "나", "라"]
    assert result["completed"] == 4
    top = result["stats"][0]
    assert top["wins"] == 2 and top["played"] == 2 and top["pointsFor"] == 22


def test_rankings_breaks_ties_on_points_then_difference():
    names = ["A", "B", "C"]
    matches = [
        {"team1": [0], "team2": [2]},
        {"team1": [1], "team2": [2]},
    ]
    scores = {
        0: {"s1": 11, "s2": 3},   # A 승, 득점 11
        1: {"s1": 11, "s2": 8},   # B 승, 득점 11 / 실점 8
    }
    stats = compute_rankings(3, names, matches, scores)["stats"]
    # equal wins and points -> better point difference first (B: +3, A: +8) => A first
    assert [s["name"] for s in stats[:2]] == ["A", "B"]
    assert stats[2]["name"] == "C"


def test_unfinished_matches_are_ignored():
    matches = [{"team1": [0], "team2": [1]}]
    result = compute_rankings(2, ["A", "B"], matches, {0: {"s1": 11, "s2": ""}})
    assert result["completed"] == 0
    assert result["stats"][0]["played"] == 0
