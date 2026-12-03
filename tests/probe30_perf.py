"""Probe 30: where a backup round actually spends its time.

v3.3 makes a round incremental (carry unchanged parts forward) and gates exports on the user having
paused. Both changes depend on one assumption: per-object bookkeeping is cheap compared to the
export itself, and an export costs roughly linearly in the number of objects. If bookkeeping were
the expensive half, carrying a part forward would save little.

This probe builds parts of growing size, then times three phases separately for each:
  1. the object walk the add-on does (cycle + type filter + aliveness + layer status)
  2. the same walk with the layer status cached per layer number, as v3.3 does it
  3. the export itself

It also checks that the layer cache returns exactly what the per-object query returns, so the
speed-up cannot come from a wrong answer.
"""
import ctypes
import os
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

GEOMETRY = (2, 3, 5, 6, 9, 70, 139)
SOLID = 70
SHEET_BODY_SUBTYPE = 5602
FACETED = 139


def is_body_part(kind, subtype):
    if kind == SOLID:
        return subtype != SHEET_BODY_SUBTYPE
    if kind == FACETED:
        return subtype not in (0, 1)
    return False


def walk(part_tag, cache_layers):
    """Same walk the add-on does, with or without the per-layer cache."""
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
        if uf.UF_OBJ_ask_status(obj) != 3:      # UF_OBJ_ALIVE
            continue
        objects.append(obj)
        props = DispProps()
        if uf.UF_OBJ_ask_display_properties(obj, ctypes.byref(props)):
            continue
        if props.blank_status == 1:             # UF_OBJ_BLANKED
            hidden += 1
            continue
        layer = props.layer
        if layer < 1 or layer > 256:
            continue
        if cache_layers:
            if layer not in layers:
                status = ctypes.c_int(0)
                layers[layer] = -2 if uf.UF_LAYER_ask_status(layer, ctypes.byref(status)) else status.value
            if layers[layer] == 2:              # UF_LAYER_INACTIVE_LAYER
                hidden += 1
        else:
            status = ctypes.c_int(0)
            if not uf.UF_LAYER_ask_status(layer, ctypes.byref(status)) and status.value == 2:
                hidden += 1
    return objects, hidden


def main():
    root = os.environ["NXPARTBACKUP_FIXTURES"]
    session = NXOpen.Session.GetSession()
    log = open(os.path.join(root, "perf.log"), "w", encoding="utf-8")

    def say(text):
        log.write(text + "\n")
        log.flush()

    try:
        for count in (200, 2000, 6000):
            path = os.path.join(root, "perf_%d.prt" % count)
            if os.path.exists(path):
                os.remove(path)
            part = session.Parts.NewDisplay(path, NXOpen.Part.Units.Millimeters)
            # Bare lines: cheap to create in bulk, and each one is a separate object in the walk,
            # which is exactly the cost being measured.
            for i in range(count):
                x = (i % 60) * 2.0
                y = (i // 60) * 2.0
                part.Curves.CreateLine(NXOpen.Point3d(x, y, 0.0), NXOpen.Point3d(x + 1.0, y, 0.0))
            part.Save(NXOpen.BasePart.SaveComponents.FalseValue,
                      NXOpen.BasePart.CloseAfterSave.FalseValue)
            # The export requires a display part ("the operation fails if there is no display
            # part"). A part created by NewDisplay is not automatically the display part of the
            # session, so it is set explicitly before anything is timed.
            session.Parts.SetDisplay(part, False, True)
            part_tag = part.Tag
            disp = uf.UF_PART_ask_display_part()
            if disp != part_tag:
                say("%d lines: display part is %d, not %d" % (count, disp, part_tag))

            start = time.perf_counter()
            objects_cached, hidden_cached = walk(part_tag, True)
            cached_s = time.perf_counter() - start

            start = time.perf_counter()
            objects_plain, hidden_plain = walk(part_tag, False)
            plain_s = time.perf_counter() - start

            target = os.path.join(root, "perf_%d_bak.prt" % count)
            if os.path.exists(target):
                os.remove(target)
            arr = (ctypes.c_uint * len(objects_cached))(*objects_cached)
            opts = ExportOptions(1, 2, 0)
            start = time.perf_counter()
            rc = uf.UF_PART_export_with_options(target.encode("mbcs"), len(objects_cached),
                                               arr, ctypes.byref(opts))
            export_s = time.perf_counter() - start

            ok = (len(objects_cached) == len(objects_plain) and hidden_cached == hidden_plain)
            say("%d lines: walk(cached)=%.3fs walk(plain)=%.3fs export=%.3fs objects=%d hidden=%d rc=%d %s"
                % (count, cached_s, plain_s, export_s, len(objects_cached), hidden_cached, rc,
                   "OK" if ok else "MISMATCH"))
            if not ok:
                raise RuntimeError("cached and plain walk disagree at %d lines" % count)
            if os.path.exists(target):
                os.remove(target)
            session.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        say(traceback.format_exc())
        raise
    finally:
        log.close()


main()
