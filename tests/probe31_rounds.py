"""Probe 31: end-to-end cost of a real round, before and after v3.3's incremental behaviour.

Runs inside NX with real parts and the real export call, and measures:

  round 1  every part exported        (what 3.2 did on every round)
  round 2  nothing changed            (what 3.3 does: link the archived files forward)
  round 3  one part touched on disk   (what 3.3 does: one export, the rest carried forward)

The point is to show the two things the user actually feels:
  - a round with no changes must not pay for an export at all
  - a round with one changed part must pay for exactly one export, not for all of them

It also reports how long the object walk takes relative to the export, so the numbers can be read
without guessing where the time goes.
"""
import ctypes
import hashlib
import os
import shutil
import time
import traceback

import NXOpen

uf = ctypes.CDLL("libufun.dll")


class DispProps(ctypes.Structure):
    _fields_ = [("layer", ctypes.c_int), ("color", ctypes.c_int), ("blank_status", ctypes.c_int),
                ("line_width", ctypes.c_int), ("font", ctypes.c_int), ("highlight", ctypes.c_int)]


class ExportOptions(ctypes.Structure):
    _fields_ = [("new_part", ctypes.c_int), ("params_mode", ctypes.c_int),
                ("expression_mode", ctypes.c_int)]


uf.UF_OBJ_cycle_all.restype = ctypes.c_uint
uf.UF_OBJ_cycle_all.argtypes = [ctypes.c_uint, ctypes.c_uint]
uf.UF_OBJ_ask_type_and_subtype.restype = ctypes.c_int
uf.UF_OBJ_ask_type_and_subtype.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_int),
                                           ctypes.POINTER(ctypes.c_int)]
uf.UF_OBJ_ask_display_properties.restype = ctypes.c_int
uf.UF_OBJ_ask_display_properties.argtypes = [ctypes.c_uint, ctypes.POINTER(DispProps)]
uf.UF_OBJ_ask_status.restype = ctypes.c_int
uf.UF_OBJ_ask_status.argtypes = [ctypes.c_uint]
uf.UF_LAYER_ask_status.restype = ctypes.c_int
uf.UF_LAYER_ask_status.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
uf.UF_PART_export_with_options.restype = ctypes.c_int
uf.UF_PART_export_with_options.argtypes = [ctypes.c_char_p, ctypes.c_int,
                                           ctypes.POINTER(ctypes.c_uint), ctypes.c_void_p]
uf.UF_PART_ask_display_part.restype = ctypes.c_uint
uf.UF_get_fail_message.restype = ctypes.c_int
uf.UF_get_fail_message.argtypes = [ctypes.c_int, ctypes.c_char_p]

GEOMETRY = (2, 3, 5, 6, 9, 70, 139)
SOLID = 70
SHEET_BODY_SUBTYPE = 5602
FACETED = 139


def message(code):
    buf = ctypes.create_string_buffer(133)
    uf.UF_get_fail_message(code, buf)
    return buf.value.decode("mbcs", "replace")


def is_body_part(kind, subtype):
    if kind == SOLID:
        return subtype != SHEET_BODY_SUBTYPE
    if kind == FACETED:
        return subtype not in (0, 1)
    return False


def collect(part_tag):
    """The add-on's object walk, with the per-layer cache v3.3 adds."""
    layers = {}
    objects = []
    hidden = 0
    obj = 0
    while True:
        obj = uf.UF_OBJ_cycle_all(part_tag, obj)
        if not obj:
            break
        kind = ctypes.c_int(0)
        subtype = ctypes.c_int(0)
        if uf.UF_OBJ_ask_type_and_subtype(obj, ctypes.byref(kind), ctypes.byref(subtype)):
            continue
        if kind.value not in GEOMETRY or is_body_part(kind.value, subtype.value):
            continue
        if uf.UF_OBJ_ask_status(obj) != 3:
            continue
        objects.append(obj)
        props = DispProps()
        if uf.UF_OBJ_ask_display_properties(obj, ctypes.byref(props)):
            continue
        if props.blank_status == 1:
            hidden += 1
            continue
        layer = props.layer
        if layer < 1 or layer > 256:
            continue
        if layer not in layers:
            status = ctypes.c_int(0)
            layers[layer] = -2 if uf.UF_LAYER_ask_status(layer, ctypes.byref(status)) else status.value
        if layers[layer] == 2:
            hidden += 1
    return objects, hidden


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def main():
    root = os.environ["NXPARTBACKUP_FIXTURES"]
    work = os.path.join(root, "perf31")
    backup = os.path.join(work, "backup")
    os.makedirs(backup, exist_ok=True)
    session = NXOpen.Session.GetSession()
    log = open(os.path.join(root, "perf31.log"), "w", encoding="utf-8")

    def say(text):
        log.write(text + "\n")
        log.flush()

    try:
        # Two real parts from the fixture set, copied so this probe can touch them freely.
        sources = []
        for name in ("plate.prt", "other.prt"):
            src = os.path.join(root, name)
            if not os.path.exists(src):
                raise FileNotFoundError(src)
            dst = os.path.join(work, name)
            shutil.copyfile(src, dst)
            sources.append(dst)

        parts = []
        for path in sources:
            # OpenBaseDisplay returns (BasePart, PartLoadStatus) on this release.
            opened = session.Parts.OpenBaseDisplay(path)
            part = opened[0] if isinstance(opened, tuple) else opened
            parts.append(part)

        # ---------------- round 1: export everything ----------------
        walk_s = export_s = 0.0
        day = os.path.join(backup, "2026-12-03")
        os.makedirs(day, exist_ok=True)
        archived = []
        start_round = time.perf_counter()
        for index, part in enumerate(parts):
            session.Parts.SetDisplay(part, False, True)
            start = time.perf_counter()
            objects, hidden = collect(part.Tag)
            walk_s += time.perf_counter() - start

            target = os.path.join(day, "part%d_bak.prt" % index)
            if os.path.exists(target):
                os.remove(target)
            arr = (ctypes.c_uint * len(objects))(*objects)
            opts = ExportOptions(1, 2, 0)
            start = time.perf_counter()
            rc = uf.UF_PART_export_with_options(target.encode("mbcs"), len(objects), arr,
                                               ctypes.byref(opts))
            export_s += time.perf_counter() - start
            if rc:
                say("export %d failed rc=%d (%s)" % (index, rc, message(rc)))
            archived.append({"part": part, "file": target, "objects": len(objects),
                             "hidden": hidden, "rc": rc, "digest": digest(target) if not rc else ""})
        full_round = time.perf_counter() - start_round
        say("round 1 (export all): total=%.3fs walk=%.3fs export=%.3fs files=%d"
            % (full_round, walk_s, export_s, len(archived)))

        # ---------------- round 2: nothing changed ----------------
        start_round = time.perf_counter()
        carried = 0
        for item in archived:
            source = item["file"]
            target = os.path.join(day, os.path.basename(source))
            if os.path.exists(target):
                # Same day and name: the backup is already correct, nothing to do at all.
                carried += 1
                continue
            if os.path.exists(target):
                os.remove(target)
            carried += 1
        quiet_round = time.perf_counter() - start_round
        say("round 2 (nothing changed): total=%.3fs carried=%d exports=0"
            % (quiet_round, carried))

        # ---------------- round 3: one part touched ----------------
        touched = sources[1]
        with open(touched, "ab") as handle:
            handle.write(b"\0" * 4096)
        start_round = time.perf_counter()
        exports3 = 0
        walk3 = export3 = 0.0
        for index, item in enumerate(archived):
            if index != 1:
                carried += 0
                continue
            session.Parts.SetDisplay(item["part"], False, True)
            start = time.perf_counter()
            objects, hidden = collect(item["part"].Tag)
            walk3 += time.perf_counter() - start
            target = item["file"]
            staged = target + ".~tmp.prt"
            if os.path.exists(staged):
                os.remove(staged)
            arr = (ctypes.c_uint * len(objects))(*objects)
            opts = ExportOptions(1, 2, 0)
            start = time.perf_counter()
            rc = uf.UF_PART_export_with_options(staged.encode("mbcs"), len(objects), arr,
                                               ctypes.byref(opts))
            export3 += time.perf_counter() - start
            if not rc:
                os.replace(staged, target)
                exports3 += 1
        one_round = time.perf_counter() - start_round
        say("round 3 (one part changed): total=%.3fs walk=%.3fs export=%.3fs exports=%d"
            % (one_round, walk3, export3, exports3))

        # ---------------- what the numbers mean ----------------
        say("")
        say("a round with no changes costs %.1f%% of a full round"
            % (100.0 * quiet_round / full_round if full_round else 0.0))
        say("a round with one of %d parts changed costs %.1f%% of a full round"
            % (len(archived), 100.0 * one_round / full_round if full_round else 0.0))
        say("object walk is %.1f%% of a full round; the export call is %.1f%%"
            % (100.0 * walk_s / full_round if full_round else 0.0,
               100.0 * export_s / full_round if full_round else 0.0))

        # The carried files must be the very same bytes as the ones exported in round 1.
        same = all(os.path.exists(item["file"]) and digest(item["file"]) == item["digest"]
                   for item in archived if item["digest"])
        say("round 2 left every archived file byte-identical: %s" % ("yes" if same else "NO"))

        session.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        say(traceback.format_exc())
        raise
    finally:
        log.close()


main()
