from __future__ import annotations

import socket
import threading
import time

import httpx
import pytest
import uvicorn

from app import create_app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def base_url(tmp_path):
    app = create_app(str(tmp_path / "league.db"))
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(200):
        try:
            httpx.get(url + "/api/health", timeout=0.5)
            break
        except Exception:
            time.sleep(0.05)
    else:  # pragma: no cover
        raise RuntimeError("server did not start")
    yield url
    server.should_exit = True
    thread.join(timeout=5)


def _start(url, **overrides):
    payload = {
        "mode": "doubles",
        "playerCount": 6,
        "matchCount": 15,
        "targetPoints": 11,
        "names": ["가", "나", "다", "라", "마", "바", "사", "아", "자", "차", "카", "타"],
        "regenerate": False,
    }
    payload.update(overrides)
    res = httpx.post(url + "/api/start", json=payload, timeout=30)
    assert res.status_code == 200, res.text
    return res.json()


def test_initial_state_is_a_fresh_league(base_url):
    res = httpx.get(base_url + "/api/state", timeout=10)
    assert res.status_code == 200
    data = res.json()
    assert data["started"] is False
    assert data["matches"] == []
    assert data["scores"] == {}
    assert data["settings"]["playerCount"] == 6
    assert data["version"] >= 0


def test_index_page_is_served(base_url):
    res = httpx.get(base_url + "/", timeout=10)
    assert res.status_code == 200
    assert "배드민턴 리그전" in res.text
    assert res.headers["cache-control"].startswith("no-store")


def test_start_creates_a_balanced_schedule(base_url):
    data = _start(base_url)
    assert data["started"] is True
    assert len(data["matches"]) == 15
    counts = [0] * 6
    for match in data["matches"]:
        for p in match["team1"] + match["team2"]:
            counts[p] += 1
    assert counts == [10] * 6
    assert data["version"] >= 1


def test_start_rejects_unbalanced_match_count(base_url):
    res = httpx.post(
        base_url + "/api/start",
        json={"mode": "doubles", "playerCount": 7, "matchCount": 11, "targetPoints": 11, "names": list("ABCDEFGHIJKL")},
        timeout=10,
    )
    assert res.status_code == 422
    assert "same number of games" in res.json()["detail"]


def test_start_rejects_bad_player_count(base_url):
    res = httpx.post(
        base_url + "/api/start",
        json={"mode": "doubles", "playerCount": 13, "matchCount": 15, "targetPoints": 11, "names": []},
        timeout=10,
    )
    assert res.status_code == 422


def test_score_roundtrip_persists_over_http(base_url):
    _start(base_url)
    res = httpx.put(base_url + "/api/matches/0/score", json={"s1": 11, "s2": 9}, timeout=10)
    assert res.status_code == 200
    body = res.json()
    assert body["match"] == {"idx": 0, "s1": 11, "s2": 9}

    state = httpx.get(base_url + "/api/state", timeout=10).json()
    assert state["scores"]["0"] == {"s1": 11, "s2": 9}
    assert state["version"] == body["version"]


def test_partial_score_update_keeps_the_other_side(base_url):
    _start(base_url)
    httpx.put(base_url + "/api/matches/1/score", json={"s1": 7}, timeout=10)
    httpx.put(base_url + "/api/matches/1/score", json={"s2": 5}, timeout=10)
    state = httpx.get(base_url + "/api/state", timeout=10).json()
    assert state["scores"]["1"] == {"s1": 7, "s2": 5}

    # clearing one side with null leaves the other
    httpx.put(base_url + "/api/matches/1/score", json={"s1": None}, timeout=10)
    state = httpx.get(base_url + "/api/state", timeout=10).json()
    assert state["scores"]["1"] == {"s1": "", "s2": 5}


def test_score_validation(base_url):
    _start(base_url)
    assert httpx.put(base_url + "/api/matches/99/score", json={"s1": 11}, timeout=10).status_code == 404
    assert httpx.put(base_url + "/api/matches/0/score", json={"s1": 100}, timeout=10).status_code == 422
    assert httpx.put(base_url + "/api/matches/0/score", json={"s1": -1}, timeout=10).status_code == 422
    assert httpx.put(base_url + "/api/matches/0/score", json={}, timeout=10).status_code == 422


def test_reset_scores_keeps_the_schedule(base_url):
    data = _start(base_url)
    httpx.put(base_url + "/api/matches/0/score", json={"s1": 11, "s2": 4}, timeout=10)
    res = httpx.post(base_url + "/api/scores/reset", timeout=10)
    assert res.status_code == 200
    body = res.json()
    assert body["scores"] == {}
    assert body["matches"] == data["matches"]
    assert body["started"] is True


def test_starting_again_with_the_same_settings_keeps_scores(base_url):
    _start(base_url)
    httpx.put(base_url + "/api/matches/2/score", json={"s1": 11, "s2": 8}, timeout=10)
    again = _start(base_url, names=["가", "나", "다", "라", "마", "바", "사", "아", "자", "차", "카", "파"])
    assert again["scores"]["2"] == {"s1": 11, "s2": 8}
    assert again["settings"]["names"][11] == "파"


def test_regenerate_clears_scores(base_url):
    _start(base_url)
    httpx.put(base_url + "/api/matches/2/score", json={"s1": 11, "s2": 8}, timeout=10)
    again = _start(base_url, regenerate=True)
    assert again["scores"] == {}
    assert again["started"] is True


def test_concurrent_score_updates_from_many_courts(base_url):
    """Twelve clients post different matches at the same time: nothing is lost."""
    data = _start(base_url, playerCount=12, matchCount=12)
    assert len(data["matches"]) == 12
    start_version = data["version"]

    errors: list[str] = []

    def post(idx: int) -> None:
        try:
            res = httpx.put(
                base_url + f"/api/matches/{idx}/score",
                json={"s1": 11, "s2": idx},
                timeout=30,
            )
            if res.status_code != 200:
                errors.append(f"{idx}: {res.status_code} {res.text}")
        except Exception as exc:  # pragma: no cover
            errors.append(f"{idx}: {exc!r}")

    threads = [threading.Thread(target=post, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=40)

    assert errors == []
    state = httpx.get(base_url + "/api/state", timeout=10).json()
    for idx in range(12):
        assert state["scores"][str(idx)] == {"s1": 11, "s2": idx}, f"score {idx} was overwritten"
    assert state["version"] == start_version + 12


def test_concurrent_partial_updates_on_one_match_merge(base_url):
    _start(base_url)
    results: list[int] = []

    def put(field: str, value: int) -> None:
        res = httpx.put(base_url + "/api/matches/3/score", json={field: value}, timeout=30)
        results.append(res.status_code)

    t1 = threading.Thread(target=put, args=("s1", 11))
    t2 = threading.Thread(target=put, args=("s2", 6))
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)

    assert results == [200, 200]
    state = httpx.get(base_url + "/api/state", timeout=10).json()
    assert state["scores"]["3"] == {"s1": 11, "s2": 6}


def test_settings_change_on_start_rebuilds_the_schedule(base_url):
    _start(base_url)
    rebuilt = _start(base_url, playerCount=8, matchCount=12)
    assert rebuilt["settings"]["playerCount"] == 8
    assert len(rebuilt["matches"]) == rebuilt["settings"]["matchCount"]
    assert rebuilt["scores"] == {}
