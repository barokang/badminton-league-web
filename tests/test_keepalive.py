"""Keep-alive conditions: the free Render instance is held awake only for the
two hours after the last edit of a running league.

The clock is frozen so the 7,200-second window can be crossed instantly, and the
health request itself is replaced by a recorder so no test ever touches the
public site.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

import store as store_module
from app import create_app
from keepalive import KEEP_ALIVE_WINDOW_S, KeepAlive, resolve_base_url
from league import generate_schedule
from store import ApiError, Store

NOW = 1_800_000_000.0  # arbitrary fixed epoch


class FrozenClock:
    def __init__(self, value: float = NOW) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> float:
        self.value += seconds
        return self.value


@pytest.fixture()
def clock(monkeypatch) -> FrozenClock:
    clock = FrozenClock()
    monkeypatch.setattr(store_module, "_epoch", clock)
    return clock


@pytest.fixture()
def store(tmp_path) -> Store:
    return Store(str(tmp_path / "league.db"))


def _recorder():
    calls: list[str] = []

    def ping(url: str) -> int:
        calls.append(url)
        return 200

    return calls, ping


def _supervisor(store: Store, clock: FrozenClock, window: float = KEEP_ALIVE_WINDOW_S):
    calls, ping = _recorder()
    keep = KeepAlive(
        store,
        base_url="https://badminton-league-web.onrender.com",
        interval=600,
        window=window,
        ping=ping,
        clock=clock,
    )
    return keep, calls


def _start(store: Store) -> None:
    store.start_league(
        mode="doubles",
        player_count=6,
        match_count=15,
        target_points=11,
        names=list("ABCDEFGHIJKL"),
    )


def test_no_ping_when_nothing_has_been_edited(store, clock):
    keep, calls = _supervisor(store, clock)
    assert keep.should_ping() is False
    assert keep.tick() is False
    assert calls == []


def test_ping_right_after_a_start(store, clock):
    keep, calls = _supervisor(store, clock)
    _start(store)
    assert keep.should_ping() is True
    assert keep.tick() is True
    assert calls == ["https://badminton-league-web.onrender.com/api/health"]
    assert keep.pings_sent == 1


def test_ping_just_before_and_not_at_the_two_hour_mark(store, clock):
    keep, calls = _supervisor(store, clock)
    _start(store)

    clock.value = NOW + KEEP_ALIVE_WINDOW_S - 1
    assert keep.tick() is True

    clock.value = NOW + KEEP_ALIVE_WINDOW_S
    assert keep.should_ping() is False
    assert keep.tick() is False
    assert len(calls) == 1  # only the ping inside the window


def test_ping_stops_long_after_the_last_edit(store, clock):
    keep, calls = _supervisor(store, clock)
    _start(store)
    clock.value = NOW + KEEP_ALIVE_WINDOW_S + 3600
    assert keep.tick() is False
    assert calls == []


def test_reads_do_not_extend_the_window(store, clock):
    keep, calls = _supervisor(store, clock)
    _start(store)
    edited_at = clock.value

    store.get_state()
    store.health()
    store.version()
    assert store.last_modified_ts() == edited_at

    clock.value = edited_at + KEEP_ALIVE_WINDOW_S
    assert keep.tick() is False
    assert calls == []


@pytest.mark.parametrize("kind", ["score", "reset"])
def test_score_writes_push_the_window_forward(store, clock, kind):
    keep, calls = _supervisor(store, clock)
    _start(store)

    clock.value = NOW + KEEP_ALIVE_WINDOW_S - 300  # 5분 남은 시점에 점수 입력
    if kind == "score":
        store.set_score(0, 11, 9, has_s1=True, has_s2=False)
    else:
        store.reset_scores()
    edited_at = clock.value
    assert store.last_modified_ts() == edited_at

    clock.value = NOW + KEEP_ALIVE_WINDOW_S  # 첫 시작 기준으로는 이미 2시간
    assert keep.tick() is True
    assert len(calls) == 1


def test_restore_starts_a_fresh_window(store, clock):
    keep, calls = _supervisor(store, clock)
    # 6명 복식 15경기는 전원 10경기라 복구가 성립한다
    snapshot = generate_schedule("doubles", 6, 15)
    store.restore(
        mode="doubles",
        player_count=6,
        match_count=15,
        target_points=11,
        names=list("ABCDEFGHIJKL"),
        matches=snapshot,
        scores={},
    )
    assert store.last_modified_ts() == NOW
    assert keep.tick() is True
    assert calls == ["https://badminton-league-web.onrender.com/api/health"]


def test_failed_restore_does_not_refresh_the_window(store, clock):
    _start(store)
    clock.value = NOW + 1000
    keep, calls = _supervisor(store, clock)
    with pytest.raises(ApiError) as excinfo:
        store.restore(
            mode="doubles",
            player_count=6,
            match_count=15,
            target_points=11,
            names=list("ABCDEFGHIJKL"),
            matches=generate_schedule("doubles", 6, 15),
            scores={},
        )
    assert excinfo.value.status_code == 409  # 이미 진행 중인 리그
    assert store.last_modified_ts() == NOW  # the rejected write rolled back


def test_keep_alive_until_is_two_hours_after_the_last_edit(store, clock):
    assert store.keep_alive_until() is None
    _start(store)
    assert store.keep_alive_until() == NOW + KEEP_ALIVE_WINDOW_S


def test_ping_failure_is_retried_on_the_next_tick(store, clock):
    calls: list[str] = []

    def failing(url: str) -> int:
        calls.append(url)
        raise OSError("connection reset")

    keep = KeepAlive(store, base_url="https://example.test", ping=failing, clock=clock)
    _start(store)
    assert keep.tick() is False
    assert keep.pings_sent == 0
    assert len(calls) == 1
    keep.ping = lambda url: 200
    assert keep.tick() is True


def test_public_url_comes_from_render_env_then_known_host(monkeypatch):
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    assert resolve_base_url() == "https://badminton-league-web.onrender.com"
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://badminton-league-web.onrender.com/")
    assert resolve_base_url() == "https://badminton-league-web.onrender.com"
    keep = KeepAlive(Store.__new__(Store))  # base URL only, store unused
    assert keep.health_url == "https://badminton-league-web.onrender.com/api/health"
    assert resolve_base_url("https://other.test/") == "https://other.test"


def test_health_endpoint_reports_the_keep_alive_state(tmp_path, clock):
    app = create_app(str(tmp_path / "health.db"), keep_alive=False, keep_alive_url="https://example.test")
    app.state.store.start_league(
        mode="doubles",
        player_count=6,
        match_count=15,
        target_points=11,
        names=list("ABCDEFGHIJKL"),
    )
    body = TestClient(app).get("/api/health").json()
    assert body["ok"] is True
    info = body["keepAlive"]
    assert info["active"] is True
    assert info["windowSeconds"] == KEEP_ALIVE_WINDOW_S
    assert info["keepAliveUntil"].startswith("20")
    assert info["lastModifiedAt"] is not None
    assert info["pingsSent"] == 0
    assert info["lastPingAt"] is None


def test_health_endpoint_before_a_league_starts(tmp_path, clock):
    app = create_app(str(tmp_path / "idle.db"), keep_alive=False)
    info = TestClient(app).get("/api/health").json()["keepAlive"]
    assert info["active"] is False
    assert info["keepAliveUntil"] is None
    assert info["lastModifiedAt"] is None
    assert info["pingsSent"] == 0


def test_lifespan_runs_the_ping_loop_and_stops_on_shutdown(tmp_path, clock):
    calls: list[str] = []

    def ping(url: str) -> int:
        calls.append(url)
        return 200

    app = create_app(
        str(tmp_path / "loop.db"),
        keep_alive=True,
        keep_alive_interval=0.05,
        keep_alive_url="https://example.test/",
        keep_alive_ping=ping,
    )
    app.state.store.start_league(
        mode="doubles",
        player_count=6,
        match_count=15,
        target_points=11,
        names=list("ABCDEFGHIJKL"),
    )
    with TestClient(app):
        deadline = time.time() + 5
        while not calls and time.time() < deadline:
            time.sleep(0.02)
    assert calls, "the lifespan loop should have pinged the public health URL"
    assert set(calls) == {"https://example.test/api/health"}
    assert app.state.keep_alive.pings_sent >= 1
    assert app.state.keep_alive.last_ping_at is not None
    sent = len(calls)
    time.sleep(0.2)
    assert len(calls) == sent, "the loop must stop when the app shuts down"
