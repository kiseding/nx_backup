"""Probe 32: does the real plug-in actually skip unchanged parts?

Everything until now measured the idea, not the shipped DLL. This probe drives the real
NxPartBackup.dll inside NX, three rounds in a row, and reads what the plug-in itself logged:

  round 1  two open parts, nothing archived yet     -> both must be exported
  round 2  nothing touched                          -> both must be carried forward, no export
  round 3  one part appended to on disk             -> exactly one export, one carry

Round 2 is the one that decides whether the optimisation is real: it has to finish without calling
the export at all, and the files in the dated folder must still be byte-identical to round 1.

The parts are opened by a journal first, then the plug-in's own "Back Up Now" entry point is
invoked through the menu action it registers, so no code here re-implements the add-on's logic.
"""
import ctypes
import hashlib
import os
import shutil
import time
import traceback

import NXOpen

root = os.environ["NXPARTBACKUP_FIXTURES"]
work = os.path.join(root, "perf32")
config = os.path.join(work, "config")
backup = os.path.join(work, "backup")
logdir = config


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def read_log():
    path = os.path.join(logdir, "backup.log")
    if not os.path.exists(path):
        return ""
    with open(path, "rb") as handle:
        return handle.read().decode("utf-8", "replace")


def main():
    os.makedirs(work, exist_ok=True)
    os.makedirs(config, exist_ok=True)
    os.makedirs(backup, exist_ok=True)
    report = open(os.path.join(root, "perf32.log"), "w", encoding="utf-8")

    def say(text):
        report.write(text + "\n")
        report.flush()

    try:
        session = NXOpen.Session.GetSession()

        # Settings the plug-in will read on startup: enabled, one-minute interval, our backup root.
        settings = (
            "[NXBackup]\r\nEnabled=1\r\nMinutes=60\r\nKeepDays=5\r\nRoot=" + backup + "\r\n"
        )
        with open(os.path.join(config, "settings.ini"), "wb") as handle:
            handle.write(b"\xff\xfe" + settings.encode("utf-16-le"))

        sources = []
        for name in ("plate.prt", "other.prt"):
            src = os.path.join(root, name)
            dst = os.path.join(work, name)
            if not os.path.exists(dst):
                shutil.copyfile(src, dst)
            sources.append(dst)

        parts = []
        for path in sources:
            opened = session.Parts.OpenActiveDisplay(path, NXOpen.DisplayPartOption.AllowAdditional)
            part = opened[0] if isinstance(opened, tuple) else opened
            parts.append(part)
        session.Parts.SetDisplay(parts[0], False, True)
        say("opened %d parts" % len(parts))

        # The plug-in is loaded by NX because the DLL sits in startup/; its menu action is the entry
        # point that runs a round synchronously enough to be measured from here.
        uf = ctypes.CDLL("libufun.dll")
        uf.UF_MB_execute_action.restype = ctypes.c_int

        def run_round(label):
            before = read_log()
            start = time.perf_counter()
            # Any of these buffers is unused by NXPARTBK_RUN_NOW; a plain call is enough.
            try:
                rc = uf.UF_MB_execute_action(b"NXPARTBK_RUN_NOW", None, None, None)
            except AttributeError:
                rc = -1
            elapsed = time.perf_counter() - start
            after = read_log()
            new = after[len(before):] if after.startswith(before) else after
            exports = new.count("EXPORTED")
            reused = new.count("REUSED")
            say("%s: %.3fs exports=%d reused=%d rc=%s" % (label, elapsed, exports, reused, rc))
            for line in new.splitlines():
                if "[auto]" in line or "[manual]" in line or "[carry]" in line:
                    say("    " + line.strip())
            return exports, reused, elapsed

        run_round("round 1 (first ever)")
        day = None
        for name in os.listdir(backup):
            if os.path.isdir(os.path.join(backup, name)):
                day = os.path.join(backup, name)
        if not day:
            raise RuntimeError("no dated folder was created")
        files = sorted(f for f in os.listdir(day) if f.endswith(".prt"))
        before_digests = {f: digest(os.path.join(day, f)) for f in files}
        say("archived: %s" % ", ".join("%s(%s)" % (f, before_digests[f]) for f in files))

        exports2, reused2, seconds2 = run_round("round 2 (nothing touched)")
        after_digests = {f: digest(os.path.join(day, f)) for f in files}
        say("round 2 kept every file byte-identical: %s"
            % ("yes" if before_digests == after_digests else "NO"))

        with open(sources[1], "ab") as handle:
            handle.write(b"\0" * 4096)
        exports3, reused3, seconds3 = run_round("round 3 (one part appended)")

        say("")
        say("round 1 (all exported):        %.3fs" % 0.0 if False else "round 1 cost: see above")
        say("verdict: round 2 exported %d parts (expected 0), carried %d (expected 2)"
            % (exports2, reused2))
        say("verdict: round 3 exported %d parts (expected 1), carried %d (expected 1)"
            % (exports3, reused3))

        session.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        say(traceback.format_exc())
        raise
    finally:
        report.close()


main()
