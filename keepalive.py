"""Keep the free Render instance awake for a while after the last edit.

Render's free web services spin down after about 15 minutes without an incoming
*public* HTTP request, and the next visitor then waits roughly 50 seconds for
the cold start.  During a league we want that wait gone, but only for the
stretch where people are actually entering scores: 2 hours after the last write
(league start, score entry, score reset, record restore).  After that window the
pings stop so the instance can sleep normally again and the account's free
instance hours are not burned on an idle league.

The health request has to go out to the public URL (so it passes through
Render's router) rather than to 127.0.0.1, because only requests through the
router reset the sleep timer.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import urllib.request

#: How long after the last edit the instance is kept awake (2 hours).
KEEP_ALIVE_WINDOW_S = 7200.0
#: How often the keep-alive loop checks and pings (10 minutes).
DEFAULT_INTERVAL_S = 600.0
#: Fallback public address when Render does not inject RENDER_EXTERNAL_URL.
DEFAULT_BASE_URL = "https://badminton-league-web.onrender.com"
PING_TIMEOUT_S = 20.0

log = logging.getLogger("badminton.keepalive")


def resolve_base_url(explicit: str | None = None) -> str:
    """Public origin to ping: explicit value, then Render's own env, then the known URL."""
    raw = explicit or os.environ.get("RENDER_EXTERNAL_URL") or DEFAULT_BASE_URL
    return raw.rstrip("/")


def http_get(url: str, timeout: float = PING_TIMEOUT_S) -> int:
    """Plain GET, used for the health ping (standard library only, no extra dependency)."""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "badminton-league-keepalive/1.0"},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return int(response.status)


class KeepAlive:
    """Decides whether the instance should still be kept awake, and pings if so.

    `tick()` is synchronous and fully injectable (`ping`, `clock`) so the
    conditions can be tested without a server or a network.
    """

    def __init__(
        self,
        store,
        base_url: str | None = None,
        interval: float = DEFAULT_INTERVAL_S,
        window: float = KEEP_ALIVE_WINDOW_S,
        ping=None,
        clock=time.time,
    ) -> None:
        self.store = store
        self.base_url = resolve_base_url(base_url)
        self.health_url = self.base_url + "/api/health"
        self.interval = float(interval)
        self.window = float(window)
        self.ping = ping or http_get
        self.clock = clock
        self.pings_sent = 0
        self.last_ping_at: float | None = None

    # -- conditions ---------------------------------------------------------
    def should_ping(self, now: float | None = None) -> bool:
        now = self.clock() if now is None else now
        return self.store.keep_alive_active(now, self.window)

    def tick(self, now: float | None = None) -> bool:
        """Ping the public URL once if a running league was edited within the window."""
        now = self.clock() if now is None else now
        if not self.store.keep_alive_active(now, self.window):
            return False
        try:
            status = self.ping(self.health_url)
        except Exception as exc:  # network hiccup or cold start timeout: retry next tick
            log.warning("keep-alive ping failed for %s: %s", self.health_url, exc)
            return False
        self.pings_sent += 1
        self.last_ping_at = now
        log.info(
            "keep-alive ping sent to %s (status=%s, %d sent, last edit %.0fs ago)",
            self.health_url,
            status,
            self.pings_sent,
            now - (self.store.last_modified_ts() or now),
        )
        return True

    # -- background loop ----------------------------------------------------
    async def run_forever(self) -> None:
        """Wait one interval, then check every interval for the life of the process."""
        log.info(
            "keep-alive loop started: %s every %.0fs, window %.0fs",
            self.health_url,
            self.interval,
            self.window,
        )
        while True:
            await asyncio.sleep(self.interval)
            await asyncio.to_thread(self.tick)
