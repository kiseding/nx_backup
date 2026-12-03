"""Probe 40: watch a real NX session and prove the 3-second notice comes before any export.

This runs inside NX's own GUI process (ugraf.exe), so UF_UI_get_default_parent() returns a real
top-level window — the condition the earlier probes could not meet. The plug-in's scheduler then
behaves exactly as it does for a user:

  * the round is announced with a Windows notification
  * nothing is exported for the announced 3 seconds
  * the export happens afterwards, and the round completes

Everything is read from the plug-in's own log, so a suppressed balloon still leaves evidence.
"""
import os
import time
import traceback

import NXOpen

root = os.environ["NXPARTBACKUP_FIXTURES"]
work = os.path.join(root, "notice40")
config = os.path.join(work, "config")
report_path = os.path.join(root, "notice40.log")
deadline_seconds = 200.0


def read_log():
    path = os.path.join(config, "backup.log")
    if not os.path.exists(path):
        return ""
    with open(path, "rb") as handle:
        return handle.read().decode("utf-8", "replace")


def main():
    report = open(report_path, "w", encoding="utf-8")

    def say(text):
        report.write(text + "\n")
        report.flush()

    try:
        session = NXOpen.Session.GetSession()
        parts = []
        for name in ("plate.prt", "other.prt"):
            opened = session.Parts.OpenActiveDisplay(os.path.join(work, name),
                                                    NXOpen.DisplayPartOption.AllowAdditional)
            parts.append(opened[0] if isinstance(opened, tuple) else opened)
        session.Parts.SetDisplay(parts[0], False, True)
        say("opened %d parts" % len(parts))

        start = time.perf_counter()
        say("waiting up to %.0f s for the scheduler..." % deadline_seconds)
        while time.perf_counter() - start < deadline_seconds:
            time.sleep(0.2)
            text = read_log()
            if "EXPORTED" in text or "REUSED" in text or "[notice]" in text:
                # Give the round a moment to finish once something shows up.
                time.sleep(4.0)
                break

        text = read_log()
        say("--- log ---")
        for line in text.splitlines():
            say(line)
        say("--- checks ---")
        say("startup line: %s" % ("yes" if "[startup]" in text else "NO"))
        say("notice line:  %s" % ("yes" if "[notice]" in text else "NO"))
        say("export line:  %s" % ("yes" if "EXPORTED" in text or "REUSED" in text else "NO"))
        say("batch line:   %s" % ("yes" if "[batch]" in text else "NO"))

        # Ordering: the notice must be written before the first export of the round.
        notice_at = text.find("[notice]")
        export_at = text.find("EXPORTED")
        reused_at = text.find("REUSED")
        first_work = min([i for i in (export_at, reused_at) if i >= 0], default=-1)
        say("notice before first export: %s" % ("yes" if notice_at >= 0 and
                                                (first_work < 0 or notice_at < first_work) else "NO"))
        try:
            session.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
        except Exception:
            pass
    except Exception:
        say(traceback.format_exc())
    finally:
        report.close()


main()
