#!/usr/bin/env python3
"""
hub_router.py — Hub failover/auto-return shared across Arch services.

Primary: Umbrel
Reserve: Oracle
(addresses come from ~/.config/spook/hosts.json, never from the repo)

- Prefers Umbrel when healthy (/healthz returns 200)
- Fails over to Oracle when Umbrel is down
- Automatically returns to Umbrel using exponential backoff
  once /healthz recovers
- Thread-safe, no external dependencies
"""
import logging
import os
import threading
import time
from typing import Callable, Optional

from spook_hosts import ip as _host_ip

try:
    import requests
except Exception:
    requests = None

PRIMARY = os.environ.get("SPOOK_HUB_PRIMARY") or f"http://{_host_ip('umbrel')}:5000"
RESERVE = os.environ.get("SPOOK_HUB_RESERVE") or f"http://{_host_ip('oracle')}:5000"
HEALTHZ = "/healthz"

_logger = logging.getLogger("spook.hub_router")


class HubRouter:
    def __init__(
        self,
        primary_url: str = PRIMARY,
        reserve_url: str = RESERVE,
        healthz_path: str = HEALTHZ,
        min_backoff: float = 5.0,
        max_backoff: float = 300.0,
        factor: float = 2.0,
        timeout: float = 3.0,
    ):
        self._primary = primary_url.rstrip("/")
        self._reserve = reserve_url.rstrip("/")
        self._healthz = healthz_path
        self._min_backoff = min_backoff
        self._max_backoff = max_backoff
        self._factor = factor
        self._timeout = timeout
        self._lock = threading.RLock()
        self._use_reserve = False
        self._backoff = min_backoff
        self._last_check = 0.0
        self._check_interval = 5.0  # minimum interval between health checks
        self._on_failover: Optional[Callable[[bool], None]] = None  # called with True=reserve, False=primary

    def set_failover_callback(self, callback: Callable[[bool], None]):
        """Called when active hub changes: callback(True) -> reserve, callback(False) -> primary."""
        with self._lock:
            self._on_failover = callback

    def _check_health(self, url: str) -> bool:
        if requests is None:
            return False
        try:
            r = requests.get(f"{url}{self._healthz}", timeout=self._timeout)
            return r.status_code == 200 and (r.text or "").strip().upper() == "OK"
        except Exception:
            return False

    def _maybe_check_primary(self) -> bool:
        """Check primary health if backoff elapsed. Returns True if primary is healthy."""
        now = time.monotonic()
        if now - self._last_check < self._check_interval:
            return False
        self._last_check = now
        if self._check_health(self._primary):
            # Primary recovered: reset backoff and return to primary
            with self._lock:
                if self._use_reserve:
                    self._use_reserve = False
                    self._backoff = self._min_backoff
                    _logger.info("HubRouter: primary recovered, returning to Umbrel")
                    if self._on_failover:
                        try:
                            self._on_failover(False)
                        except Exception:
                            pass
            return True
        else:
            # Primary still down: increase backoff
            with self._lock:
                self._backoff = min(self._backoff * self._factor, self._max_backoff)
            return False

    def get_active_url(self) -> str:
        """Return currently active hub URL (primary or reserve)."""
        with self._lock:
            if not self._use_reserve:
                return self._primary
            # If using reserve, check if it's time to try primary again
            if time.monotonic() - self._last_check >= self._backoff:
                if self._maybe_check_primary():
                    return self._primary
            return self._reserve

    def force_primary(self):
        """Force use of primary (e.g., after explicit user action)."""
        with self._lock:
            self._use_reserve = False
            self._backoff = self._min_backoff
            if self._on_failover:
                try:
                    self._on_failover(False)
                except Exception:
                    pass

    def force_reserve(self):
        """Force use of reserve (e.g., for testing)."""
        with self._lock:
            self._use_reserve = True
            if self._on_failover:
                try:
                    self._on_failover(True)
                except Exception:
                    pass

    def is_using_reserve(self) -> bool:
        with self._lock:
            return self._use_reserve

    def mark_primary_unhealthy(self):
        """Call when a request to primary fails (triggers failover)."""
        with self._lock:
            if not self._use_reserve:
                self._use_reserve = True
                self._last_check = time.monotonic()
                _logger.warning("HubRouter: primary marked unhealthy, failing over to Oracle")
                if self._on_failover:
                    try:
                        self._on_failover(True)
                    except Exception:
                        pass


# Global instance for simple usage
_default_router = HubRouter()


def get_hub_url() -> str:
    """Get current active hub URL (global instance)."""
    return _default_router.get_active_url()


def mark_hub_unhealthy():
    """Mark primary as unhealthy (global instance)."""
    _default_router.mark_primary_unhealthy()


def force_primary_hub():
    _default_router.force_primary()


def force_reserve_hub():
    _default_router.force_reserve()


def set_failover_callback(callback: Callable[[bool], None]):
    _default_router.set_failover_callback(callback)