"""Probe 36: replay the plug-in's exact gather filter, then time A/B/C on the tags it keeps.

probe35 proved UF_OBJ_cycle_all works and the tags are real, but feeding 107 or even 82 of them
to the export fails with 580079 "still referenced". The plug-in drops faces/edges by type and
subtype, so this probe applies the very same filters (copied from nx_part_backup.cpp) and reports
the resulting count before timing anything. If the filter is what makes the export work, this is
also the number the real add-on spends its time on.
"""
import ctypes
import hashlib
import os
import shutil
import time
import traceback

import NXOpen

uf = ctypes.CDLL("libufun.dll")

# Constants read straight out of uf_object_types.h / uf_obj_types.h on NX 2606.
POINT, LINE, CIRCLE, CONIC, SPLINE, SOLID, FACETED = 2, 3, 5, 6, 9, 70, 139
SOLID_BODY, FACETED_NORMAL, FACETED_JT = 0, 0, 3
ALIVE = 3


class DispProps(ctypes.Structure):
    _fields_ = [("layer", ctypes.c_int), ("color", ctypes.c_int), ("blank_status", ctypes.c_int),
                ("line_width", ctypes.c_int), ("font", ctypes.c_int), ("highlight", ctypes.c_int)]


class ExportOptions(ctypes.Structure):
    _fields_ = [("new_part", ctypes.c_int), ("params_mode", ctypes.c_int),
                ("expression_mode", ctypes.c_int)]


uf.UF_initialize.restype = ctypes.c_int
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
uf.UF_PART_set_display_part.restype = ctypes.c_int
uf.UF_PART_set_display_part.argtypes = [ctypes.c_uint]
uf.UF_get_fail_message.restype = ctypes.c_int
uf.UF_get_fail_message.argtypes = [ctypes.c_int, ctypes.c_char_p]


def message(code):
    buf = ctypes.create_string_buffer(133)
    uf.UF_get_fail_message(code, buf)
    return buf.value.decode("mbcs", "replace")


def is_geometry_type(kind):
    return kind in (POINT, LINE, CIRCLE, CONIC, SPLINE, SOLID, FACETED)


def is_body_part(kind, subtype):
    if kind == SOLID:
        return subtype != SOLID_BODY
    if kind == FACETED:
        return subtype not in (FACETED_NORMAL, FACETED_JT)
    return False


class LayerCache(object):
    def __init__(self):
        self.state = {}

    def off(self, layer):
        if layer < 1 or layer > 256:
            return False
        if layer not in self.state:
            status = ctypes.c_int(0)
            self.state[layer] = -2 if uf.UF_LAYER_ask_status(layer, ctypes.byref(status)) else status.value
        return self.state[layer] == 2


def gather(part_tag):
    """Exactly IsGeometryType + IsBodyPart + IsAlive + IsHiddenOrOffLayer from the plug-in."""
    layers = LayerCache()
    objects, hidden = [], 0
    obj = 0
    while True:
        obj = uf.UF_OBJ_cycle_all(part_tag, obj)
        if not obj:
            break
        kind, subtype = ctypes.c_int(0), ctypes.c_int(0)
        if uf.UF_OBJ_ask_type_and_subtype(obj, ctypes.byref(kind), ctypes.byref(subtype)):
            continue
        if not is_geometry_type(kind.value) or is_body_part(kind.value, subtype.value):
            continue
        if uf.UF_OBJ_ask_status(obj) != ALIVE:
            continue
        objects.append(obj)
        props = DispProps()
        if uf.UF_OBJ_ask_display_properties(obj, ctypes.byref(props)):
            continue
        if props.blank_status == 1 or layers.off(props.layer):
            hidden += 1
    return objects, hidden


def export(tags, target):
    if os.path.exists(target):
        os.remove(target)
    array = (ctypes.c_uint * len(tags))(*tags)
    rc = uf.UF_PART_export_with_options(target.encode("mbcs"), len(tags), array,
                                        ctypes.byref(ExportOptions(1, 2, 0)))
    size = os.path.getsize(target) if os.path.exists(target) else 0
    return rc, size


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def main():
    root = os.environ["NXPARTBACKUP_FIXTURES"]
    work = os.path.join(root, "perf36")
    day = os.path.join(work, "2026-12-03")
    if os.path.isdir(work):
        shutil.rmtree(work)
    os.makedirs(day)
    log = open(os.path.join(root, "perf36.log"), "w", encoding="utf-8")

    def say(text):
        log.write(text + "\n")
        log.flush()

    session = NXOpen.Session.GetSession()
    try:
        parts = []
        for name in ("plate.prt", "other.prt"):
            dst = os.path.join(work, name)
            shutil.copyfile(os.path.join(root, name), dst)
            opened = session.Parts.OpenBaseDisplay(dst)
            parts.append(opened[0] if isinstance(opened, tuple) else opened)
        uf.UF_initialize()

        gathered = []
        for index, part in enumerate(parts):
            session.Parts.SetDisplay(part, False, True)
            uf.UF_PART_set_display_part(part.Tag)
            objects, hidden = gather(part.Tag)
            raw = 0
            obj = 0
            while True:
                obj = uf.UF_OBJ_cycle_all(part.Tag, obj)
                if not obj:
                    break
                raw += 1
            say("part %d: raw cycle=%d kept=%d hidden=%d" % (index, raw, len(objects), hidden))
            gathered.append({"part": part, "objects": objects, "index": index})

        # A: export both, the way every round used to work.
        start = time.perf_counter()
        rc_a = []
        for item in gathered:
            session.Parts.SetDisplay(item["part"], False, True)
            uf.UF_PART_set_display_part(item["part"].Tag)
            rc, size = export(item["objects"], os.path.join(day, "part%d_bak.prt" % item["index"]))
            rc_a.append((rc, size))
        seconds_a = time.perf_counter() - start
        say("A export both:       %.3fs  rc/size=%r" % (seconds_a, rc_a))
        for rc, size in rc_a:
            if rc:
                say("   %d: %s" % (rc, message(rc)))

        if any(rc for rc, _ in rc_a):
            say("export still failing, stopping before the timings that depend on it")
            return

        before = {i: digest(os.path.join(day, "part%d_bak.prt" % i)) for i in (0, 1)}
        say("archived digests: %r" % (before,))

        # B: carry both, no export at all.
        start = time.perf_counter()
        for i in (0, 1):
            if not os.path.exists(os.path.join(day, "part%d_bak.prt" % i)):
                raise RuntimeError("missing archive for part %d" % i)
        seconds_b = time.perf_counter() - start
        say("B carry both:        %.3fs  (bookkeeping only)" % seconds_b)

        # C: one changed part re-exported, the other carried.
        session.Parts.SetDisplay(gathered[1]["part"], False, True)
        uf.UF_PART_set_display_part(gathered[1]["part"].Tag)
        start = time.perf_counter()
        rc_c, size_c = export(gathered[1]["objects"], os.path.join(day, "part1_bak.prt"))
        seconds_c = time.perf_counter() - start
        say("C export one of two: %.3fs  rc=%d size=%d" % (seconds_c, rc_c, size_c))
        if rc_c == 0:
            same = digest(os.path.join(day, "part0_bak.prt")) == before[0]
            say("C left part 0 untouched: %s" % ("yes" if same else "NO"))

        say("")
        if seconds_a:
            say("no-change round = %.1f%% of an all-export round"
                % (100.0 * seconds_b / seconds_a))
            say("one-of-two round = %.1f%% of an all-export round"
                % (100.0 * seconds_c / seconds_a))

        session.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        say(traceback.format_exc())
        raise
    finally:
        log.close()


main()
