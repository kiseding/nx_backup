"""Pump the Windows message queue from a journal, delivering only the scheduler's pulse.

A journal runs on NX's UI thread. Merely sleeping there starves the scheduler: the threadpool timer
posts its pulse to this very thread, and the pulse is only handled when the queue is drained. That
is why the plug-in's log stayed silent in probe38 — a bug in the probe, not in the plug-in.

Dispatching is the dangerous part. A journal process is not ugraf.exe: DispatchMessageW into NX's own
frame windows raises an access violation, and even our own windows can hit NX calls that need a real
interactive session. So instead of a general dispatch loop this module delivers exactly one message
type — the plug-in's pulse, WM_APP+17 — to exactly the window that carries it, and *removes* every
other message from the queue without dispatching it. That is all the probe needs: the pulse is what
advances the round, and draining keeps the queue from filling up.
"""
import ctypes
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                wintypes.UINT, wintypes.UINT]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowExW.restype = wintypes.HWND

PULSE = 0x8000 + 17          # WM_APP + 17, the message the scheduler posts to itself
SCHEDULER_CLASS = "NxPartBackup.Scheduler.v34"


def scheduler_window():
    """The plug-in's message-only scheduler window, or None before it is created."""
    return user32.FindWindowExW(None, None, SCHEDULER_CLASS, None)


def _drain():
    """Deliver the scheduler pulse and drop everything else from the queue."""
    message = wintypes.MSG()
    handled = 0
    # PM_REMOVE = 1.
    while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
        handled += 1
        if message.message == 0x0012:      # WM_QUIT
            break
        if message.message != PULSE:
            continue                        # dropped on purpose: see the module docstring
        try:
            user32.DispatchMessageW(ctypes.byref(message))
        except OSError:
            pass                            # the pulse is fired-and-forget; a failed one is retried
    return handled


def pump(seconds, tick=0.01):
    """Drain the message queue for `seconds`, sleeping `tick` between attempts."""
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        if not _drain():
            time.sleep(tick)


def pump_until(predicate, seconds, tick=0.01):
    """Pump until predicate() is true or the deadline passes. Returns whether it became true."""
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        if predicate():
            return True
        if not _drain():
            time.sleep(tick)
    return predicate()