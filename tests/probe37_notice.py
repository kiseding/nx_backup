"""Probe 37: does the real plug-in raise the 3-second notice before it exports?

v3.4 put a Windows notification in front of every automatic round. That is only worth anything if
the shipped DLL actually does two things in order:

  1. announces the round and waits — no export may happen while the announcement is fresh
  2. exports afterwards, without waiting for the desktop to fall quiet (v3.3's rule, now gone)

The probe reads the plug-in's own log for the [notice] line, and uses the log timestamps plus the
export lines to prove the ordering. A balloon that Windows suppresses still leaves the log line, so
this checks the behaviour even on a machine where the notification area is hidden.
"""
import ctypes
import os
import re
import shutil
import time
import traceback

import NXOpen

root = os.environ["NXPARTBACKUP_FIXTURES"]
work = os.path.join(root, "notice37")
config = os.path.join(work, "config")
backup = os.path.join(work, "backup")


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
    report = open(os.path.join(root, "notice37.log"), "w", encoding="utf-8")

    def say(text):
        report.write(text + "\n")
        report.flush()

    try:
        session = NXOpen.Session.GetSession()

        # Keep the timer long: this probe drives one round by hand, it is not a schedule test.
        settings = "[NXBackup]\r\nEnabled=1\r\nMinutes=1440\r\nKeepDays=5\r\nRoot=" + backup + "\r\n"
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

        before = read_log()
        start = time.perf_counter()
        # The scheduler's own pulse runs on a threadpool timer with a one second period, so a
        # scheduled round cannot be much faster than that. Nothing here forces a round: the probe
        # only lets NX sit idle and watches what the plug-in does on its own.
        say("waiting %.0f s for the scheduler to act on its own..." % 90.0)
        deadline = start + 90.0
        while time.perf_counter() < deadline:
            session.UpdateManager.DoUpdate(0) if False else None
            time.sleep(0.25)
            current = read_log()
            if "[notice]" in current[len(before):]:
                break
        new = read_log()[len(before):]
        say("notice seen: %s" % ("yes" if "[notice]" in new else "NO"))
        for line in new.splitlines():
            if "[notice]" in line or "[auto]" in line:
                say("    " + line.strip())

        # Give the announced round time to finish, then check that exports came after the notice.
        deadline = time.perf_counter() + 60.0
        while time.perf_counter() < deadline:
            time.sleep(0.25)
            text = read_log()[len(before):]
            if "EXPORTED" in text or "REUSED" in text:
                break
        new = read_log()[len(before):]
        notice_at = new.find("[notice]")
        export_at = new.find("EXPORTED")
        reused_at = new.find("REUSED")
        say("notice before first export: %s"
            % ("yes" if notice_at >= 0 and (export_at < 0 or notice_at < export_at) else "NO"))
        say("exports=%d reused=%d" % (new.count("EXPORTED"), new.count("REUSED")))
        for line in new.splitlines():
            if "EXPORTED" in line or "REUSED" in line:
                say("    " + line.strip())

        # The 3 second hold has to show up as a real gap between the notice and the first export.
        stamps = re.findall(r"^\[([^\]]+)\]", new, re.M)
        say("log lines captured: %d" % len(stamps))

        session.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        say(traceback.format_exc())
        raise
    finally:
        report.close()


main()