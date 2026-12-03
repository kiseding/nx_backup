"""Probe 29: what did the tainted export actually contain?

probe28 showed a dead tag in the export list does not fail the call - both exports returned 0
and both wrote a file. That weakens the reason for filtering, so this probe compares the two
outputs object by object: if the tainted file contains anything the clean one lacks, or holds
a junk body, dropping the tag would be losing content, and that matters more than the failure
mode I originally assumed.
"""
import ctypes
import os
import traceback

import NXOpen

uf = ctypes.CDLL("libufun.dll")


class DispProps(ctypes.Structure):
    _fields_ = [("layer", ctypes.c_int), ("color", ctypes.c_int), ("blank_status", ctypes.c_int),
                ("line_width", ctypes.c_int), ("font", ctypes.c_int), ("highlight", ctypes.c_int)]


def decl(name, restype, argtypes):
    fn = getattr(uf, name)
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


cycle_all = decl("UF_OBJ_cycle_all", ctypes.c_uint, [ctypes.c_uint, ctypes.c_uint])
ask_type = decl("UF_OBJ_ask_type_and_subtype", ctypes.c_int,
                [ctypes.c_uint, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)])
ask_status = decl("UF_OBJ_ask_status", ctypes.c_int, [ctypes.c_uint])
ask_disp = decl("UF_OBJ_ask_display_properties", ctypes.c_int,
                [ctypes.c_uint, ctypes.POINTER(DispProps)])
ask_body_type = decl("UF_MODL_ask_body_type", ctypes.c_int,
                     [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)])
ask_bbox = decl("UF_MODL_ask_bounding_box", ctypes.c_int,
                [ctypes.c_uint, ctypes.POINTER(ctypes.c_double * 6)])


def describe(part):
    rows = []
    obj = 0
    while True:
        obj = cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
        if obj == 0:
            break
        t, s = ctypes.c_int(), ctypes.c_int()
        ask_type(ctypes.c_uint(obj), ctypes.byref(t), ctypes.byref(s))
        if t.value not in (2, 3, 5, 6, 9, 70, 139):
            continue
        p = DispProps()
        ask_disp(ctypes.c_uint(obj), ctypes.byref(p))
        row = [t.value, s.value, p.layer, p.blank_status, ask_status(ctypes.c_uint(obj))]
        if t.value == 70 and s.value == 0:
            kind = ctypes.c_int(-1)
            ask_body_type(ctypes.c_uint(obj), ctypes.byref(kind))
            box = (ctypes.c_double * 6)()
            ask_bbox(ctypes.c_uint(obj), ctypes.byref(box))
            row += [kind.value, round(box[0], 2), round(box[1], 2), round(box[2], 2),
                    round(box[3], 2), round(box[4], 2), round(box[5], 2)]
        else:
            row += [None] * 7
        rows.append(tuple(row))
    return rows


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(str(text))

    try:
        session = NXOpen.Session.GetSession()
        results = {}
        for name in ("dead28_clean.prt", "dead28_tainted.prt"):
            path = os.path.join(root, name)
            if not os.path.exists(path):
                log("%s missing" % name)
                continue
            part, _ = session.Parts.OpenBaseDisplay(path)
            rows = describe(part)
            results[name] = rows
            log("== %s  geometry objects=%d" % (name, len(rows)))
            bodies = [r for r in rows if r[0] == 70 and r[1] == 0]
            log("   bodies=%d" % len(bodies))
            for r in bodies:
                log("   body kind=%-6s layer=%-4d blank=%d status=%d bbox=[%.1f,%.1f,%.1f]-[%.1f,%.1f,%.1f]"
                    % (r[5], r[2], r[3], r[4], r[6], r[7], r[8], r[9], r[10], r[11]))
            log("   points=%d lines=%d" % (sum(1 for r in rows if r[0] == 2),
                                           sum(1 for r in rows if r[0] == 3)))
            part.Close(NXOpen.BasePart.CloseWholeTree.FalseValue,
                       NXOpen.BasePart.CloseModified.CloseModified, None)

        if len(results) == 2:
            clean = results["dead28_clean.prt"]
            tainted = results["dead28_tainted.prt"]
            extra = [r for r in tainted if r not in clean]
            missing = [r for r in clean if r not in tainted]
            log("rows only in tainted=%d" % len(extra))
            for r in extra:
                log("   + %s" % (r,))
            log("rows only in clean=%d" % len(missing))
            for r in missing:
                log("   - %s" % (r,))
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe29.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
