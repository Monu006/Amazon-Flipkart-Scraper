"""Keep the display and system awake during a scrape on Windows.

This uses the supported Windows execution-state API, not mouse/keyboard input.
It cannot suppress the Windows lock screen or an organization's inactivity policy.
The assertion applies only to the thread that calls SetThreadExecutionState.
"""
from __future__ import annotations

import ctypes
import logging
import sys

log = logging.getLogger(__name__)

ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
ES_CONTINUOUS = 0x80000000


class WindowsAwakeGuard:
    """Call from the scrape worker thread; release from that SAME thread."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self.active = False
        self.message = "Off"
        self._set_execution_state = None

    def __enter__(self) -> "WindowsAwakeGuard":
        if not self.enabled:
            return self
        if sys.platform != "win32":
            self.message = "Unavailable (Windows only)"
            return self
        try:
            # WinDLL is intentionally loaded only on Windows; not imported at module load.
            api = ctypes.WinDLL("kernel32", use_last_error=True).SetThreadExecutionState
            api.argtypes = [ctypes.c_uint]
            api.restype = ctypes.c_uint
            result = api(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
            if not result:
                raise OSError(getattr(ctypes, "get_last_error", lambda: 0)(), "SetThreadExecutionState failed")
            self._set_execution_state = api
            self.active = True
            self.message = "Keeping display and system awake"
        except Exception as exc:
            self.message = "Could not enable Windows keep-awake"
            log.warning("Keep-awake request failed; scrape will continue: %s", exc)
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        if not self.active or self._set_execution_state is None:
            return
        try:
            if not self._set_execution_state(ES_CONTINUOUS):
                log.warning("Could not reset Windows execution state at end of scrape")
        except Exception as exc:
            log.warning("Could not reset Windows execution state: %s", exc)
        finally:
            self.active = False
            self.message = "Released"
