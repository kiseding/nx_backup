"""Probe 5: which object types can be exported, and does a curve-only part work?

Logs the type/subtype histogram that UF_OBJ_cycle_all returns, then tries to export a
filtered set. Used to decide the whitelist for the add-on.
"""
import ctypes
import os
import traceback

import NXOpen

uf = ctypes.CDLL("libufun.dll")
uf.UF_OBJ_cycle_all.restype = ctypes.c_uint
uf.UF_OBJ_cycle_all.argtypes = [ctypes.c_uint, ctypes.c_uint]
uf.UF_OBJ_ask_type_and_subtype.restype = ctypes.c_int
uf.UF_OBJ_ask_type_and_subtype.argtypes = [ctypes.c_uint,
                                           ctypes.POINTER(ctypes.c_int),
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


def cycle_all(part):
    tags, obj = [], 0
    while True:
        obj = uf.UF_OBJ_cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
        if obj == 0:
            return tags
        tags.append(obj)


def hist(part):
    kinds = {}
    for tag in cycle_all(part):
        t, s = ctypes.c_int(), ctypes.c_int()
        if uf.UF_OBJ_ask_type_and_subtype(ctypes.c_uint(tag), ctypes.byref(t), ctypes.byref(s)) == 0:
            kinds[(t.value, s.value)] = kinds.get((t.value, s.value), 0) + 1
    return kinds


def export(out, tags):
    if os.path.exists(out):
        os.remove(out)
    array = (ctypes.c_uint * len(tags))(*tags) if tags else None
    options = ExportOptions(1, 2, 0)
    return uf.UF_PART_export_with_options(out.encode("mbcs"), len(tags), array, ctypes.byref(options))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(text)

    try:
        session = NXOpen.Session.GetSession()
        path = os.path.join(root, "curve.prt")
        if os.path.exists(path):
            os.remove(path)
        part = session.Parts.NewDisplay(path, NXOpen.Part.Units.Millimeters)
        part.Curves.CreateLine(NXOpen.Point3d(0.0, 0.0, 0.0), NXOpen.Point3d(50.0, 0.0, 0.0))
        part.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
        part.Curves.CreateLine(NXOpen.Point3d(0.0, 20.0, 0.0), NXOpen.Point3d(50.0, 20.0, 0.0))
        log("curve part modified=%s histogram=%s" % (part.IsModified, sorted(hist(part).items())))

        all_tags = cycle_all(part)
        rc_all = export(os.path.join(root, "curve_all.prt"), all_tags)
        log("export all(%d) rc=%d %s" % (len(all_tags), rc_all, message(rc_all) if rc_all else ""))

        # Curves only: UF_line_type == 11, UF_curve_type == 11? keep anything that is not 70/x
        picked = []
        for tag in all_tags:
            t, s = ctypes.c_int(), ctypes.c_int()
            uf.UF_OBJ_ask_type_and_subtype(ctypes.c_uint(tag), ctypes.byref(t), ctypes.byref(s))
            if t.value in (11, 12, 13, 14, 15, 16):
                picked.append(tag)
        rc_curve = export(os.path.join(root, "curve_lines.prt"), picked)
        log("export curves(%d) rc=%d %s exists=%s" % (
            len(picked), rc_curve, message(rc_curve) if rc_curve else "",
            os.path.exists(os.path.join(root, "curve_lines.prt"))))
    except Exception:
        lines.append(traceback.format_exc())

    with open(os.path.join(root, "probe5.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
