"""Probe 7: does NX 2606 need (or refuse) a pre-created destination part?

The user reports that choosing "new part" in File > Export > Part requires an
existing <name>_bak.prt in the backup folder first. Probe 6 showed a second
export onto the same path fails with 640004 "File already exists", but that
call reused a path NX had already exported to in the same session. This probe
puts a real part file there before the very first export, which is the case the
user describes.
"""
import ctypes
import os
import shutil
import traceback

import NXOpen

GEOMETRY_TYPES = (2, 3, 5, 6, 9, 70)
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


def kinds(part):
    result, obj = {}, 0
    while True:
        obj = uf.UF_OBJ_cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
        if obj == 0:
            break
        t, s = ctypes.c_int(), ctypes.c_int()
        uf.UF_OBJ_ask_type_and_subtype(ctypes.c_uint(obj), ctypes.byref(t), ctypes.byref(s))
        result[(t.value, s.value)] = result.get((t.value, s.value), 0) + 1
    return dict(sorted(result.items()))


def geometry(part):
    picked, obj = [], 0
    while True:
        obj = uf.UF_OBJ_cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
        if obj == 0:
            return picked
        t, s = ctypes.c_int(), ctypes.c_int()
        uf.UF_OBJ_ask_type_and_subtype(ctypes.c_uint(obj), ctypes.byref(t), ctypes.byref(s))
        if t.value in GEOMETRY_TYPES:
            picked.append(obj)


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

        # A placeholder part, made by NX itself, sitting exactly where the export
        # will write. That is what "pre-create <name>_bak.prt" means in practice.
        seed = os.path.join(root, "seed.prt")
        if os.path.exists(seed):
            os.remove(seed)
        blank = session.Parts.NewDisplay(seed, NXOpen.Part.Units.Millimeters)
        blank.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
        blank.Close(NXOpen.BasePart.CloseWholeTree.TrueValue, NXOpen.BasePart.CloseModified.CloseModified, None)
        log("seed created size=%d in_session=%d" % (os.path.getsize(seed), len([p for p in session.Parts])))

        source = os.path.join(root, "curve3.prt")
        if os.path.exists(source):
            os.remove(source)
        part = session.Parts.NewDisplay(source, NXOpen.Part.Units.Millimeters)
        part.Curves.CreateLine(NXOpen.Point3d(0.0, 0.0, 0.0), NXOpen.Point3d(60.0, 0.0, 0.0))
        part.Curves.CreateLine(NXOpen.Point3d(0.0, 30.0, 0.0), NXOpen.Point3d(60.0, 30.0, 0.0))
        tags = geometry(part)
        log("source objects=%d histogram=%s" % (len(tags), kinds(part)))

        # Case A: destination already holds a real part file.
        existing = os.path.join(root, "curve3_bak.prt")
        if os.path.exists(existing):
            os.remove(existing)
        shutil.copyfile(seed, existing)
        rc = export(existing, tags)
        size = os.path.getsize(existing) if os.path.exists(existing) else 0
        log("A pre-created destination rc=%d %s size=%d (seed was %d)" % (
            rc, message(rc) if rc else "", size, os.path.getsize(seed)))

        # Case B: destination missing, the way the add-on does it today.
        fresh = os.path.join(root, "curve3_fresh_bak.prt")
        if os.path.exists(fresh):
            os.remove(fresh)
        rc2 = export(fresh, tags)
        log("B absent destination rc=%d %s exists=%s" % (
            rc2, message(rc2) if rc2 else "", os.path.exists(fresh)))

        # Read both back to see whether the geometry survived.
        for label, path in (("A", existing), ("B", fresh)):
            if not os.path.exists(path):
                log("%s no file" % label)
                continue
            opened, _ = session.Parts.OpenBaseDisplay(path)
            log("%s reopened histogram=%s curves=%d" % (label, kinds(opened), len([c for c in opened.Curves])))
    except Exception:
        lines.append(traceback.format_exc())

    with open(os.path.join(root, "probe7.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
