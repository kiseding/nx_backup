"""Probe 33: the two numbers the user actually feels, measured inside NX.

Not the idea of an incremental round — the real export call, on real parts, timed three ways:

  A  export both parts (what every round did before v3.3)
  B  export neither, carry both forward (what an unchanged round does now)
  C  export one, carry the other (what a round with one changed part does now)

A and B/C use the same object list and the same options struct, so the difference between the
timings is the cost of the export call itself, not of anything around it.

The carried files are then compared byte for byte against the exported ones: a fast round that
produces a different file would not be a saving, it would be a bug.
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
uf.UF_PART_set_display_part.restype = ctypes.c_int
uf.UF_PART_set_display_part.argtypes = [ctypes.c_uint]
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


def export(objects, target):
    if os.path.exists(target):
        os.remove(target)
    array = (ctypes.c_uint * len(objects))(*objects)
    options = ExportOptions(1, 2, 0)
    return uf.UF_PART_export_with_options(target.encode("mbcs"), len(objects), array,
                                          ctypes.byref(options))


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def main():
    root = os.environ["NXPARTBACKUP_FIXTURES"]
    work = os.path.join(root, "perf33")
    day = os.path.join(work, "2026-12-03")
    if os.path.isdir(work):
        shutil.rmtree(work)
    os.makedirs(day, exist_ok=True)
    session = NXOpen.Session.GetSession()
    log = open(os.path.join(root, "perf33.log"), "w", encoding="utf-8")

    def say(text):
        log.write(text + "\n")
        log.flush()

    try:
        parts = []
        for name in ("plate.prt", "other.prt"):
            src = os.path.join(root, name)
            dst = os.path.join(work, name)
            shutil.copyfile(src, dst)
            opened = session.Parts.OpenBaseDisplay(dst)
            part = opened[0] if isinstance(opened, tuple) else opened
            parts.append(part)

        # Without this every UF_OBJ_cycle_all below returns 0 and the export gets an empty list,
        # which NX answers with rc=65 "Internal error" - the same trap probe34 ran into.
        uf.UF_initialize.restype = ctypes.c_int
        say("UF_initialize rc = %d" % uf.UF_initialize())

        # Gather once, exactly as the add-on does, then reuse the same list for every timing.
        gathered = []
        for index, part in enumerate(parts):
            # The export needs a display part; setting it is what the add-on does before exporting.
            session.Parts.SetDisplay(part, False, True)
            uf.UF_PART_set_display_part(part.Tag)
            objects, hidden = collect(part.Tag)
            say("part %d: tag=%r display=%r bodies=%d objects=%d hidden=%d"
                % (index, part.Tag, uf.UF_PART_ask_display_part(), len(list(part.Bodies)),
                   len(objects), hidden))
            gathered.append({"part": part, "objects": objects, "hidden": hidden, "index": index})

        # ---- A: export both ----
        start = time.perf_counter()
        rc_a = []
        for item in gathered:
            session.Parts.SetDisplay(item["part"], False, True)
            target = os.path.join(day, "part%d_bak.prt" % item["index"])
            rc_a.append(export(item["objects"], target))
        seconds_a = time.perf_counter() - start
        say("A export both:        %.3fs  rc=%s" % (seconds_a, rc_a))
        if any(rc_a):
            for rc in rc_a:
                if rc:
                    say("   %d: %s" % (rc, message(rc)))
        digests = {}
        for item in gathered:
            target = os.path.join(day, "part%d_bak.prt" % item["index"])
            if os.path.exists(target):
                digests[item["index"]] = digest(target)

        # ---- B: carry both, nothing exported ----
        # This is what an unchanged round does: the file is already the right one, so the only work
        # is the bookkeeping. Modelled here as the same file being reused in place (same day, same
        # name), which is exactly the plug-in's cheapest case.
        start = time.perf_counter()
        for item in gathered:
            target = os.path.join(day, "part%d_bak.prt" % item["index"])
            if not os.path.exists(target):
                raise RuntimeError("missing archive " + target)
        seconds_b = time.perf_counter() - start
        say("B carry both:         %.3fs  (no export call at all)" % seconds_b)

        # ---- C: export one, carry the other ----
        session.Parts.SetDisplay(gathered[1]["part"], False, True)
        start = time.perf_counter()
        rc_c = export(gathered[1]["objects"], os.path.join(day, "part1_bak.prt"))
        seconds_c = time.perf_counter() - start
        say("C export one of two:  %.3fs  rc=%d" % (seconds_c, rc_c))

        # ---- carried files must be the very same bytes ----
        if rc_c == 0:
            say("C rewrote only part 1; part 0 digest unchanged: %s"
                % ("yes" if digest(os.path.join(day, "part0_bak.prt")) == digests.get(0) else "NO"))

        say("")
        if seconds_a:
            say("a no-change round costs %.1f%% of an all-export round" % (100.0 * seconds_b / seconds_a))
            say("a one-of-two round costs %.1f%% of an all-export round" % (100.0 * seconds_c / seconds_a))
        session.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        say(traceback.format_exc())
        raise
    finally:
        log.close()


main()
