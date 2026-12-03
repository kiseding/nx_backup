"""Probe 38: load the shipped DLL the way NX does at startup, then watch the notice.

run_journal does not process USER_STARTUP (that only happens on a normal ugraf start), so the
plug-in never came up in probe37 and the log stayed silent. Here the DLL is loaded by hand and its
ufsta entry point called exactly once, which is what NX does on startup. Everything after that is
the plug-in's own scheduler: the probe only opens parts, sets a one-minute interval, and watches.

Two orderings have to hold for v3.4 to be correct:

  * [notice] appears in the log before the first EXPORTED line, not after it
  * the first export does not happen before the announced delay has passed
"""
import ctypes
import os
import shutil
import time
import traceback

import NXOpen

root = os.environ["NXPARTBACKUP_FIXTURES"]
work = os.path.join(root, "notice38")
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
    report = open(os.path.join(root, "notice38.log"), "w", encoding="utf-8")

    def say(text):
        report.write(text + "\n")
        report.flush()

    try:
        session = NXOpen.Session.GetSession()

        # One minute interval: the probe can afford to wait for a real scheduled round.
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

        # Load and start the plug-in the way NX does at launch.
        os.environ["NXPARTBACKUP_CONFIG_DIR"] = config
        handle = ctypes.WinDLL(dll)
        ufsta = handle.ufsta
        ufsta.restype = None
        ufsta.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int), ctypes.c_int]
        code = ctypes.c_int(-1)
        ufsta(None, ctypes.byref(code), 0)
        say("ufsta rc = %d" % code.value)
        say("log after startup: %d bytes" % len(read_log()))
        for line in read_log().splitlines()[:3]:
            say("    " + line.strip())

        # Watch for the notice and the export that follows it.
        started = time.perf_counter()
        notice_at = None
        export_at = None
        deadline = started + 130.0
        while time.perf_counter() < deadline:
            time.sleep(0.2)
            text = read_log()
            if notice_at is None:
                index = text.find("[notice]")
                if index >= 0:
                    notice_at = time.perf_counter()
                    say("notice at +%.1fs" % (notice_at - started))
                    line = [l for l in text.splitlines() if "[notice]" in l][0]
                    say("    " + line.strip())
            if export_at is None and ("EXPORTED" in text or "REUSED" in text):
                export_at = time.perf_counter()
                say("first archive line at +%.1fs" % (export_at - started))
                break

        text = read_log()
        say("notice seen: %s" % ("yes" if "[notice]" in text else "NO"))
        say("exports=%d reused=%d" % (text.count("EXPORTED"), text.count("REUSED")))
        if notice_at is not None and export_at is not None:
            gap = export_at - notice_at
            say("gap notice -> first archive: %.2fs (expected >= ~2.5s)" % gap)
            say("ordering correct: %s" % ("yes" if gap >= 2.0 else "NO"))
        else:
            say("ordering could not be measured (notice=%s export=%s)"
                % (notice_at is not None, export_at is not None))
        for line in text.splitlines():
            if "EXPORTED" in line or "REUSED" in line:
                say("    " + line.strip())

        day = None
        for name in os.listdir(backup):
            if os.path.isdir(os.path.join(backup, name)):
                day = os.path.join(backup, name)
        if day:
            say("archived: %s" % ", ".join(sorted(os.listdir(day))))
        else:
            say("no dated folder was created")

        handle2 = handle  # keep the DLL loaded for the duration of the probe
        session.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        say(traceback.format_exc())
        raise
    finally:
        report.close()


main()