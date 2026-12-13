"""Badminton league logic: even match-count options, schedule generation, rankings.

Pure functions with no I/O so they can be unit tested and reused by the API.
The behaviour mirrors the original in-app mini app (`mini-apps/badminton-league`).
"""

from __future__ import annotations

import random
from typing import Any, Iterable

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
PER_MATCH = {"singles": 2, "doubles": 4}
MODES = ("singles", "doubles")
TARGET_POINTS = (11, 15, 21, 25)


def get_even_match_options(mode: str, player_count: int) -> list[int]:
    """Match counts in 10..16 where every player plays the same number of games.

    When no such count exists (e.g. 9 players), fall back to the nearest balanced
    counts in a wider 6..24 range so a league can still run evenly.
    """
    per = PER_MATCH[mode]
    options = [m for m in range(10, 17) if (m * per) % player_count == 0]
    if not options:
        options = [m for m in range(6, 25) if (m * per) % player_count == 0]
    return options


def default_match_count(mode: str, player_count: int) -> int:
    even = get_even_match_options(mode, player_count)
    for preferred in (14, 15, 12):
        if preferred in even:
            return preferred
    in_range = [m for m in even if 10 <= m <= 16]
    if in_range:
        return in_range[len(in_range) // 2]
    return even[0]


def _split_doubles(picked: list[int], partner: list[list[int]], opponent: list[list[int]], rnd: random.Random):
    p0, p1, p2, p3 = picked
    partitions = (
        ((p0, p1), (p2, p3)),
        ((p0, p2), (p1, p3)),
        ((p0, p3), (p1, p2)),
    )
    best = partitions[0]
    best_cost = float("inf")
    for team1, team2 in partitions:
        partner_cost = partner[team1[0]][team1[1]] * 100 + partner[team2[0]][team2[1]] * 100
        opp_cost = (
            opponent[team1[0]][team2[0]]
            + opponent[team1[0]][team2[1]]
            + opponent[team1[1]][team2[0]]
            + opponent[team1[1]][team2[1]]
        )
        cost = partner_cost + opp_cost * 5 + rnd.random() * 0.5
        if cost < best_cost:
            best_cost = cost
            best = (team1, team2)
    return list(best[0]), list(best[1])


def generate_schedule(mode: str, player_count: int, match_count: int, seed_offset: int = 0) -> list[dict[str, list[int]]]:
    """Build a schedule where everyone plays the same number of games.

    Randomised greedy over several trials: pick the players who still owe games,
    rest those who just played, then split doubles teams to avoid repeating
    partners and opponents. Returns [{"team1": [...], "team2": [...]}, ...].
    """
    if mode not in PER_MATCH:
        raise ValueError(f"unknown mode: {mode}")
    per = PER_MATCH[mode]
    n = player_count
    m = match_count
    if n < per:
        raise ValueError("not enough players for this mode")
    if m < 1:
        raise ValueError("match count must be positive")
    if (m * per) % n != 0:
        raise ValueError("players would not play an equal number of games")

    total_slots = m * per
    base, extra = divmod(total_slots, n)
    target = [base + (1 if i < extra else 0) for i in range(n)]

    best_schedule: list[dict[str, list[int]]] | None = None
    best_cost = float("inf")
    trials = 160

    for t in range(trials):
        rnd = random.Random(((t + 1 + seed_offset * 97) * 2654435761) % (2**32))
        played = [0] * n
        last_played = [-10] * n
        partner = [[0] * n for _ in range(n)]
        opponent = [[0] * n for _ in range(n)]
        schedule: list[dict[str, list[int]]] = []

        for round_idx in range(m):
            candidates = list(range(n))
            rnd.shuffle(candidates)
            candidates.sort(key=lambda p: (-(target[p] - played[p]), -(round_idx - last_played[p])))
            picked = candidates[:per]

            if mode == "singles":
                team1, team2 = [picked[0]], [picked[1]]
            else:
                team1, team2 = _split_doubles(picked, partner, opponent, rnd)
                team1 = sorted(team1)
                team2 = sorted(team2)

            for p in picked:
                played[p] += 1
                last_played[p] = round_idx

            if mode == "doubles":
                for a, b in (team1, team2):
                    partner[a][b] += 1
                    partner[b][a] += 1
            for a in team1:
                for b in team2:
                    opponent[a][b] += 1
                    opponent[b][a] += 1

            schedule.append({"team1": team1, "team2": team2})

        if mode == "doubles":
            partners = [partner[i][j] for i in range(n) for j in range(i + 1, n)]
            max_partner = max(partners)
            partner_spread = max_partner - min(partners)
        else:
            max_partner = 0
            partner_spread = 0

        opponents = [opponent[i][j] for i in range(n) for j in range(i + 1, n)]
        opp_spread = max(opponents) - min(opponents)
        game_diff = max(played) - min(played)
        cost = game_diff * 10000 + partner_spread * 200 + max_partner * 20 + opp_spread * 5

        if cost < best_cost:
            best_cost = cost
            best_schedule = schedule
            if game_diff == 0 and partner_spread <= 1 and opp_spread <= 1:
                break

    assert best_schedule is not None
    if mode == "doubles":
        _reduce_repeated_partners(best_schedule, n)
    return best_schedule


def _reduce_repeated_partners(schedule: list[dict[str, list[int]]], n: int, max_passes: int = 30) -> None:
    """Local search: swap players between two matches to shrink repeated pairs.

    A swap keeps every player's number of games unchanged (each player just
    changes which match they play), so the balanced fixture list is preserved.
    """
    counts = [[0] * n for _ in range(n)]
    for match in schedule:
        for a, b in (match["team1"], match["team2"]):
            counts[a][b] += 1
            counts[b][a] += 1

    def cost(c: int) -> int:
        return c * (c - 1)

    for _ in range(max_passes):
        changed = False
        for i in range(len(schedule)):
            for j in range(i + 1, len(schedule)):
                mi, mj = schedule[i], schedule[j]
                players_i = mi["team1"] + mi["team2"]
                players_j = mj["team1"] + mj["team2"]
                for key_i in ("team1", "team2"):
                    for pi in range(2):
                        p = mi[key_i][pi]
                        r = mi[key_i][1 - pi]
                        for key_j in ("team1", "team2"):
                            for pj in range(2):
                                q = mj[key_j][pj]
                                s = mj[key_j][1 - pj]
                                if p == q or p in players_j or q in players_i:
                                    continue
                                if p == s or q == r:
                                    continue
                                pr, qs, ps, qr = counts[p][r], counts[q][s], counts[p][s], counts[q][r]
                                old = cost(pr) + cost(qs) + cost(ps) + cost(qr)
                                new = cost(pr - 1) + cost(qs - 1) + cost(ps + 1) + cost(qr + 1)
                                if new >= old:
                                    continue
                                mi[key_i][pi], mj[key_j][pj] = q, p
                                counts[p][r] -= 1
                                counts[r][p] -= 1
                                counts[q][s] -= 1
                                counts[s][q] -= 1
                                counts[p][s] += 1
                                counts[s][p] += 1
                                counts[q][r] += 1
                                counts[r][q] += 1
                                players_i = mi["team1"] + mi["team2"]
                                players_j = mj["team1"] + mj["team2"]
                                changed = True
        if not changed:
            break


def _score_value(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def compute_rankings(
    player_count: int,
    names: Iterable[str],
    matches: list[dict[str, Any]],
    scores: dict[Any, dict[str, Any]],
) -> dict[str, Any]:
    """Rank players: wins desc, total points desc, point difference desc, index asc."""
    names = list(names)
    stats = []
    for idx in range(player_count):
        name = names[idx].strip() if idx < len(names) and isinstance(names[idx], str) else ""
        stats.append(
            {
                "idx": idx,
                "name": name or LETTERS[idx],
                "played": 0,
                "wins": 0,
                "losses": 0,
                "pointsFor": 0,
                "pointsAgainst": 0,
            }
        )

    completed = 0
    for idx, match in enumerate(matches):
        sc = scores.get(idx, scores.get(str(idx), {})) or {}
        s1 = _score_value(sc.get("s1"))
        s2 = _score_value(sc.get("s2"))
        if s1 is None or s2 is None:
            continue
        completed += 1
        team1_win = s1 > s2
        team2_win = s2 > s1
        for p in match["team1"]:
            stats[p]["played"] += 1
            stats[p]["pointsFor"] += s1
            stats[p]["pointsAgainst"] += s2
            if team1_win:
                stats[p]["wins"] += 1
            elif team2_win:
                stats[p]["losses"] += 1
        for p in match["team2"]:
            stats[p]["played"] += 1
            stats[p]["pointsFor"] += s2
            stats[p]["pointsAgainst"] += s1
            if team2_win:
                stats[p]["wins"] += 1
            elif team1_win:
                stats[p]["losses"] += 1

    stats.sort(
        key=lambda s: (
            -s["wins"],
            -s["pointsFor"],
            -(s["pointsFor"] - s["pointsAgainst"]),
            s["idx"],
        )
    )
    for pos, s in enumerate(stats, start=1):
        s["rank"] = pos
        s["diff"] = s["pointsFor"] - s["pointsAgainst"]

    return {"stats": stats, "completed": completed}
