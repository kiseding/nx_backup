"""Probe 6: curve-only part, correct type whitelist, and an already existing destination.

Answers three questions for the add-on:
  1. can a part with no solid bodies be exported (curves only)?
  2. does the exported file really contain the unsaved curve?
  3. what happens when the destination file already exists?
"""
import ctypes
import os
import traceback

import NXOpen

GEOMETRY_TYPES = (2, 3, 5, 6, 9, 70)   # point, line, circle, conic, spline, solid

uf = ctypes.CDLL("libufun.dll")
uf.UF_OBJ_cycle_all.restype = ctypes.c_uint
uf.UF_OBJ_cycle_all.argtypes = [ctypes.c_uint, ctypes.c_uint]
uf.UF_OBJ_ask_type_and_subtype.restype = ctypes.c_int
uf.UF_OBJ_ask_type_and_subtype.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_int),
                                           ctypes.POINTER(ctypes.c_int)]
uf.UF_PART_export_with_options.restype = ctypes.c_int
uf.UF_PART_export_with_options.argtypes = [ctypes.c_char_p, ctypes.c_int,
                                           ctypes.POINTER(ctypes.c_uint), ctypes.c_void_p]
uf.UF_get_fail_message.restype = ctypes.c_int
uf.UF_get_fail_message.argtypes = [ctypes.c_int, ctypes.c_char_p]


class ExportOptions(ctypes.Structure):
    _fields_ = [("new_part", ctypes.c_int), ("params_mode", ctypes.c_int),
                ("expression_mode", ctypes.c_int)]


def message(code):
    buf = ctypes.create_string_buffer(133)
    uf.UF_get_fail_message(code, buf)
    return buf.value.decode("mbcs", "replace")


def cycle(part):
    tags, obj = [], 0
    while True:
        obj = uf.UF_OBJ_cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
        if obj == 0:
            return tags
        tags.append(obj)


def kinds(part):
    result = {}
    for tag in cycle(part):
        t, s = ctypes.c_int(), ctypes.c_int()
        uf.UF_OBJ_ask_type_and_subtype(ctypes.c_uint(tag), ctypes.byref(t), ctypes.byref(s))
        result[(t.value, s.value)] = result.get((t.value, s.value), 0) + 1
    return dict(sorted(result.items()))


def geometry(part):
    picked = []
    for tag in cycle(part):
        t, s = ctypes.c_int(), ctypes.c_int()
        uf.UF_OBJ_ask_type_and_subtype(ctypes.c_uint(tag), ctypes.byref(t), ctypes.byref(s))
        if t.value in GEOMETRY_TYPES:
            picked.append(tag)
    return picked


def export(out, tags, new_part=1):
    array = (ctypes.c_uint * len(tags))(*tags) if tags else None
    options = ExportOptions(new_part, 2, 0)
    return uf.UF_PART_export_with_options(out.encode("mbcs"), len(tags), array, ctypes.byref(options))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(text)

    try:
        session = NXOpen.Session.GetSession()
        path = os.path.join(root, "curve2.prt")
        out = os.path.join(root, "curve2_bak.prt")
        for p in (path, out):
            if os.path.exists(p):
                os.remove(p)
        part = session.Parts.NewDisplay(path, NXOpen.Part.Units.Millimeters)
        part.Curves.CreateLine(NXOpen.Point3d(0.0, 0.0, 0.0), NXOpen.Point3d(50.0, 0.0, 0.0))
        part.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
        part.Curves.CreateLine(NXOpen.Point3d(0.0, 20.0, 0.0), NXOpen.Point3d(50.0, 20.0, 0.0))
        log("modified=%s histogram=%s" % (part.IsModified, kinds(part)))

        tags = geometry(part)
        rc = export(out, tags)
        log("export geometry(%d) rc=%d %s exists=%s size=%d" % (
            len(tags), rc, message(rc) if rc else "", os.path.exists(out),
            os.path.getsize(out) if os.path.exists(out) else 0))
        log("source modified=%s parts_in_session=%d" % (part.IsModified, len([p for p in session.Parts])))

        # Existing destination: run the same call again onto the same file.
        rc2 = export(out, tags)
        log("export again onto existing file rc=%d %s" % (rc2, message(rc2) if rc2 else ""))

        part2, _ = session.Parts.OpenBaseDisplay(out)
        log("output histogram=%s lines=%d" % (kinds(part2), len([c for c in part2.Curves])))
    except Exception:
        lines.append(traceback.format_exc())

    with open(os.path.join(root, "probe6.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
