"""Probe 39: the 3-second notice, observed in a session whose event loop actually runs.

probe38 loaded the DLL correctly but slept on NX's UI thread, so the threadpool timer's pulse was
never dispatched and no round ever started. This probe pumps the message queue instead, which is
what an interactive NX does for a living.

Checks, in order:
  1. the shipped DLL starts its scheduler and logs the version banner
  2. a scheduled round raises [notice] before it exports anything
  3. the first archive line follows the notice by roughly the announced delay
  4. the archive really lands in the dated folder
"""
import ctypes
import os
import shutil
import sys
import time
import traceback

import NXOpen

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pump as pumper  # noqa: E402  (the journal directory is on sys.path once NX runs it)

root = os.environ["NXPARTBACKUP_FIXTURES"]
work = os.path.join(root, "notice39")
config = os.path.join(work, "config")
backup = os.path.join(work, "backup")
dll = os.environ["NXPARTBACKUP_DLL"]


def read_log():
    path = os.path.join(config, "backup.log")
    if not os.path.exists(path):
        return ""
    with open(path, "rb") as handle:
        return handle.read().decode("utf-8", "replace")


def main():
    os.makedirs(work, exist_ok=True)
    os.makedirs(config, exist_ok=True)
    os.makedirs(backup, exist_ok=True)
    report = open(os.path.join(root, "notice39.log"), "w", encoding="utf-8")

    def say(text):
        report.write(text + "\n")
        report.flush()

    try:
        session = NXOpen.Session.GetSession()

        # One minute interval. The probe pumps until the round appears, so the wait is bounded but
        # generous; the scheduler's first due time is one minute after ufsta.
        settings = "[NXBackup]\r\nEnabled=1\r\nMinutes=1\r\nKeepDays=5\r\nRoot=" + backup + "\r\n"
        with open(os.path.join(config, "settings.ini"), "wb") as handle:
            handle.write(b"\xff\xfe" + settings.encode("utf-16-le"))

        sources = []
        for name in ("plate.prt", "other.prt"):
            dst = os.path.join(work, name)
            if not os.path.exists(dst):
                shutil.copyfile(os.path.join(root, name), dst)
            sources.append(dst)

        parts = []
        for path in sources:
            opened = session.Parts.OpenActiveDisplay(path, NXOpen.DisplayPartOption.AllowAdditional)
            parts.append(opened[0] if isinstance(opened, tuple) else opened)
        session.Parts.SetDisplay(parts[0], False, True)
        say("opened %d parts" % len(parts))

        os.environ["NXPARTBACKUP_CONFIG_DIR"] = config
        library = ctypes.WinDLL(dll)
        ufsta = library.ufsta
        ufsta.restype = None
        ufsta.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int), ctypes.c_int]
        code = ctypes.c_int(-1)
        ufsta(None, ctypes.byref(code), 0)
        say("ufsta rc = %d" % code.value)
        for line in read_log().splitlines()[:2]:
            say("    " + line.strip())

        started = time.perf_counter()
        # First wait for the pulse to prove the scheduler is alive at all.
        alive = pumper.pump_until(lambda: "定时信号" in read_log(), 20.0)
        say("scheduler pulse handled: %s (+%.1fs)" % (alive, time.perf_counter() - started))

        notice_seen = pumper.pump_until(lambda: "[notice]" in read_log(), 110.0)
        notice_time = time.perf_counter() - started
        say("notice at +%.1fs: %s" % (notice_time, "yes" if notice_seen else "NO"))
        for line in read_log().splitlines():
            if "[notice]" in line:
                say("    " + line.strip())
                break

        archived = pumper.pump_until(
            lambda: "EXPORTED" in read_log() or "REUSED" in read_log(), 40.0)
        archive_time = time.perf_counter() - started
        text = read_log()
        say("first archive line at +%.1fs: %s" % (archive_time, "yes" if archived else "NO"))
        say("exports=%d reused=%d" % (text.count("EXPORTED"), text.count("REUSED")))

        if notice_seen and archived:
            gap = archive_time - notice_time
            say("gap notice -> archive: %.2fs (announced 3s)" % gap)
            say("ordering correct: %s" % ("yes" if gap >= 2.0 else "NO"))

        # The batch may still be running; give it room to finish before looking at the folder.
        pumper.pump(6.0)
        day = None
        for name in os.listdir(backup):
            if os.path.isdir(os.path.join(backup, name)):
                day = os.path.join(backup, name)
        say("archived: %s" % (", ".join(sorted(os.listdir(day))) if day else "no dated folder"))

        session.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
        _ = library
    except Exception:
        say(traceback.format_exc())
        raise
    finally:
        report.close()


main()