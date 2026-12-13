"""SQLite persistence for the single badminton league.

One league lives in this database (single fixed room). Every write runs in a
`BEGIN IMMEDIATE` transaction and bumps a monotonic `version`, which clients use
to tell whether their view is stale. Scores are stored one row per match so a
score entered on one court never overwrites a different match entered on another.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone, timedelta

from league import (
    LETTERS,
    MODES,
    PER_MATCH,
    TARGET_POINTS,
    default_match_count,
    generate_schedule,
    get_even_match_options,
)

KST = timezone(timedelta(hours=9))

#: meta key holding the epoch seconds of the last write (drives keep-alive).
LAST_MODIFIED_KEY = "last_modified_ts"
#: Default sleep-prevention window after the last write (2 hours).
KEEP_ALIVE_WINDOW_S = 7200.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS league (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    mode          TEXT    NOT NULL,
    player_count  INTEGER NOT NULL,
    match_count   INTEGER NOT NULL,
    target_points INTEGER NOT NULL,
    names         TEXT    NOT NULL,
    started       INTEGER NOT NULL DEFAULT 0,
    updated_at    TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS matches (
    idx   INTEGER PRIMARY KEY,
    team1 TEXT NOT NULL,
    team2 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scores (
    idx INTEGER PRIMARY KEY,
    s1  TEXT NOT NULL DEFAULT '',
    s2  TEXT NOT NULL DEFAULT ''
);
"""

DEFAULT_MODE = "doubles"
DEFAULT_PLAYERS = 6
DEFAULT_TARGET = 11


class ApiError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _now() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def _epoch() -> float:
    """Current epoch seconds; separate so tests can freeze it."""
    return time.time()


def _encode_score(value) -> str:
    if value is None or value == "":
        return ""
    return str(int(value))


def _decode_score(value: str):
    return "" if value in (None, "") else int(value)


class Store:
    def __init__(self, path: str):
        self.path = path
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_lock = threading.Lock()
        self._init_db()

    # -- connection helpers -------------------------------------------------
    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 15000")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_db(self) -> None:
        with self._init_lock:
            conn = self.connect()
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = NORMAL")
                conn.executescript(SCHEMA)
                row = conn.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
                if row is None:
                    names = list(LETTERS[:12])
                    count = default_match_count(DEFAULT_MODE, DEFAULT_PLAYERS)
                    conn.execute("INSERT INTO meta(key, value) VALUES ('version', '0')")
                    conn.execute(
                        "INSERT INTO league(id, mode, player_count, match_count, target_points, names, started, updated_at)"
                        " VALUES (1, ?, ?, ?, ?, ?, 0, ?)",
                        (DEFAULT_MODE, DEFAULT_PLAYERS, count, DEFAULT_TARGET, json.dumps(names), _now()),
                    )
            finally:
                conn.close()

    @contextlib.contextmanager
    def write(self):
        """Serialised write transaction; bumps `version` when it commits."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'version'")
            # Every write counts as an edit: this is what keeps the free instance
            # awake for the next two hours (see keepalive.py). Reads never touch it.
            conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (LAST_MODIFIED_KEY, repr(_epoch())),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    # -- reads --------------------------------------------------------------
    def version(self) -> int:
        conn = self.connect()
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
            return int(row["value"]) if row else 0
        finally:
            conn.close()

    def last_modified_ts(self) -> float | None:
        """Epoch seconds of the last successful write, or None before the first one."""
        conn = self.connect()
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (LAST_MODIFIED_KEY,)).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        try:
            return float(row["value"])
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return None

    def league_started(self) -> bool:
        conn = self.connect()
        try:
            row = conn.execute("SELECT started FROM league WHERE id = 1").fetchone()
            return bool(row["started"]) if row else False
        finally:
            conn.close()

    def keep_alive_active(self, now: float | None = None, window: float = KEEP_ALIVE_WINDOW_S) -> bool:
        """True while a running league was edited less than `window` seconds ago."""
        now = _epoch() if now is None else now
        if not self.league_started():
            return False
        ts = self.last_modified_ts()
        return ts is not None and (now - ts) < window

    def keep_alive_until(self, window: float = KEEP_ALIVE_WINDOW_S) -> float | None:
        """Epoch seconds when the keep-alive window closes (None if nothing is running)."""
        if not self.league_started():
            return None
        ts = self.last_modified_ts()
        return None if ts is None else ts + window

    def get_state(self) -> dict:
        conn = self.connect()
        try:
            ver = conn.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
            league = conn.execute("SELECT * FROM league WHERE id = 1").fetchone()
            matches = [
                {"team1": json.loads(r["team1"]), "team2": json.loads(r["team2"])}
                for r in conn.execute("SELECT team1, team2 FROM matches ORDER BY idx")
            ]
            scores: dict[str, dict] = {}
            for r in conn.execute("SELECT idx, s1, s2 FROM scores ORDER BY idx"):
                if r["s1"] == "" and r["s2"] == "":
                    continue
                scores[str(r["idx"])] = {"s1": _decode_score(r["s1"]), "s2": _decode_score(r["s2"])}
            return {
                "version": int(ver["value"]) if ver else 0,
                "started": bool(league["started"]),
                "settings": {
                    "mode": league["mode"],
                    "playerCount": league["player_count"],
                    "matchCount": league["match_count"],
                    "targetPoints": league["target_points"],
                    "names": json.loads(league["names"]),
                },
                "matches": matches,
                "scores": scores,
                "updatedAt": league["updated_at"],
            }
        finally:
            conn.close()

    # -- writes -------------------------------------------------------------
    @staticmethod
    def validate_settings(mode: str, player_count: int, match_count: int, target_points: int, names: list[str]) -> tuple[str, int, int, int, list[str]]:
        if mode not in MODES:
            raise ApiError(422, "mode must be 'singles' or 'doubles'")
        if not isinstance(player_count, int) or not 4 <= player_count <= 12:
            raise ApiError(422, "playerCount must be between 4 and 12")
        if target_points not in TARGET_POINTS:
            raise ApiError(422, "targetPoints must be one of 11, 15, 21, 25")
        allowed = get_even_match_options(mode, player_count)
        if match_count not in allowed:
            raise ApiError(
                422,
                f"matchCount {match_count} would not give every player the same number of games; "
                f"allowed for {player_count} players ({mode}): {allowed}",
            )
        if not isinstance(names, list) or len(names) < player_count:
            raise ApiError(422, "names must contain a name for every player")
        if len(names) > 32:
            raise ApiError(422, "too many names")
        cleaned: list[str] = []
        for i, name in enumerate(names):
            if not isinstance(name, str):
                raise ApiError(422, "each name must be a string")
            name = name.strip()[:20]
            cleaned.append(name or (LETTERS[i] if i < len(LETTERS) else f"P{i + 1}"))
        while len(cleaned) < 12:
            cleaned.append(LETTERS[len(cleaned)] if len(cleaned) < len(LETTERS) else f"P{len(cleaned) + 1}")
        return mode, player_count, match_count, target_points, cleaned

    def start_league(
        self,
        mode: str,
        player_count: int,
        match_count: int,
        target_points: int,
        names: list[str],
        regenerate: bool = False,
        seed_offset: int | None = None,
    ) -> dict:
        mode, player_count, match_count, target_points, names = self.validate_settings(
            mode, player_count, match_count, target_points, names
        )
        if seed_offset is None:
            seed_offset = int(datetime.now().timestamp() * 1000) % 100000

        with self.write() as conn:
            row = conn.execute("SELECT mode, player_count, match_count, started FROM league WHERE id = 1").fetchone()
            shape_changed = (
                row["mode"] != mode
                or row["player_count"] != player_count
                or row["match_count"] != match_count
            )
            rebuild = bool(regenerate) or not row["started"] or shape_changed
            conn.execute(
                "UPDATE league SET mode = ?, player_count = ?, match_count = ?, target_points = ?,"
                " names = ?, started = 1, updated_at = ? WHERE id = 1",
                (mode, player_count, match_count, target_points, json.dumps(names), _now()),
            )
            if rebuild:
                schedule = generate_schedule(mode, player_count, match_count, seed_offset)
                conn.execute("DELETE FROM matches")
                conn.execute("DELETE FROM scores")
                conn.executemany(
                    "INSERT INTO matches(idx, team1, team2) VALUES (?, ?, ?)",
                    [(i, json.dumps(m["team1"]), json.dumps(m["team2"])) for i, m in enumerate(schedule)],
                )
        return self.get_state()

    def set_score(self, idx: int, s1, s2, has_s1: bool, has_s2: bool) -> dict:
        if not has_s1 and not has_s2:
            raise ApiError(422, "provide s1 and/or s2")
        for label, has, value in (("s1", has_s1, s1), ("s2", has_s2, s2)):
            if has and value is not None and (not isinstance(value, int) or isinstance(value, bool)):
                raise ApiError(422, f"{label} must be an integer or empty")
            if has and value is not None and not 0 <= value <= 99:
                raise ApiError(422, f"{label} must be between 0 and 99")

        with self.write() as conn:
            total = conn.execute("SELECT COUNT(*) AS c FROM matches").fetchone()["c"]
            if idx < 0 or idx >= total:
                raise ApiError(404, f"match {idx} not found")
            row = conn.execute("SELECT s1, s2 FROM scores WHERE idx = ?", (idx,)).fetchone()
            cur1 = row["s1"] if row else ""
            cur2 = row["s2"] if row else ""
            new1 = _encode_score(s1) if has_s1 else cur1
            new2 = _encode_score(s2) if has_s2 else cur2
            conn.execute(
                "INSERT INTO scores(idx, s1, s2) VALUES (?, ?, ?)"
                " ON CONFLICT(idx) DO UPDATE SET s1 = excluded.s1, s2 = excluded.s2",
                (idx, new1, new2),
            )
            new1_out = _decode_score(new1)
            new2_out = _decode_score(new2)

        return {
            "version": self.version(),
            "match": {"idx": idx, "s1": new1_out, "s2": new2_out},
        }

    def reset_scores(self) -> dict:
        with self.write() as conn:
            conn.execute("DELETE FROM scores")
        return self.get_state()

    def restore(self, mode, player_count, match_count, target_points, names, matches, scores) -> dict:
        """Put back a league snapshot saved by a client (used after the free
        instance restarts and wipes its SQLite file). Refuses when a league is
        already running so a stale browser copy cannot overwrite live play."""
        mode, player_count, match_count, target_points, names = self.validate_settings(
            mode, player_count, match_count, target_points, names
        )
        per = PER_MATCH[mode]
        team_size = per // 2
        if not isinstance(matches, list) or len(matches) != match_count:
            raise ApiError(422, f"matches must contain exactly {match_count} matches")

        cleaned: list[tuple[list[int], list[int]]] = []
        appearances = [0] * player_count
        for i, match in enumerate(matches):
            if not isinstance(match, dict):
                raise ApiError(422, f"match {i} is malformed")
            try:
                team1 = [int(p) for p in match["team1"]]
                team2 = [int(p) for p in match["team2"]]
            except (KeyError, TypeError, ValueError):
                raise ApiError(422, f"match {i} is malformed") from None
            if len(team1) != team_size or len(team2) != team_size:
                raise ApiError(422, f"match {i} has the wrong number of players")
            players = team1 + team2
            if len(set(players)) != per or any(p < 0 or p >= player_count for p in players):
                raise ApiError(422, f"match {i} repeats or misnumbers a player")
            for p in players:
                appearances[p] += 1
            cleaned.append((team1, team2))
        expected = (match_count * per) // player_count
        if set(appearances) != {expected}:
            raise ApiError(422, "every player must play the same number of games")

        clean_scores: dict[int, tuple[str, str]] = {}
        if not isinstance(scores, dict):
            raise ApiError(422, "scores must be an object")
        for key, value in scores.items():
            try:
                idx = int(key)
            except (TypeError, ValueError):
                raise ApiError(422, "score keys must be match numbers") from None
            if idx < 0 or idx >= match_count or not isinstance(value, dict):
                raise ApiError(422, f"score {key} is out of range")
            encoded = []
            for field in ("s1", "s2"):
                raw = value.get(field, "")
                if raw == "" or raw is None:
                    encoded.append("")
                    continue
                if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= 99:
                    raise ApiError(422, f"score {key}.{field} must be between 0 and 99")
                encoded.append(str(raw))
            clean_scores[idx] = (encoded[0], encoded[1])

        with self.write() as conn:
            row = conn.execute("SELECT started FROM league WHERE id = 1").fetchone()
            if row["started"]:
                raise ApiError(409, "이미 진행 중인 리그가 있어 저장된 기록을 복구할 수 없습니다")
            conn.execute(
                "UPDATE league SET mode = ?, player_count = ?, match_count = ?, target_points = ?,"
                " names = ?, started = 1, updated_at = ? WHERE id = 1",
                (mode, player_count, match_count, target_points, json.dumps(names), _now()),
            )
            conn.execute("DELETE FROM matches")
            conn.execute("DELETE FROM scores")
            conn.executemany(
                "INSERT INTO matches(idx, team1, team2) VALUES (?, ?, ?)",
                [(i, json.dumps(t1), json.dumps(t2)) for i, (t1, t2) in enumerate(cleaned)],
            )
            if clean_scores:
                conn.executemany(
                    "INSERT INTO scores(idx, s1, s2) VALUES (?, ?, ?)",
                    [(i, s1, s2) for i, (s1, s2) in clean_scores.items()],
                )
        return self.get_state()

    def health(self) -> dict:
        conn = self.connect()
        try:
            conn.execute("SELECT 1").fetchone()
            ver = conn.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
            return {"ok": True, "database": "ok", "version": int(ver["value"]) if ver else 0}
        finally:
            conn.close()
