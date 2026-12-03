"""Probe 12: the user's exact sequence for 部件规格 = 新的.

"先在备份文件夹里建一个同名+'_bak'的 prt 文件" - create the same-named _bak.prt in
the backup folder first, THEN export with new part.

Three shapes, because the difference matters:
  A) blank created, left open as the display/work part, export 新的 to the same path
  B) blank created, left open, export 现有的 to the same path
  C) blank created and closed, export 新的 to the same path
"""
import ctypes
import os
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
uf.UF_PART_ask_display_part.restype = ctypes.c_uint
uf.UF_PART_set_display_part.restype = ctypes.c_int
uf.UF_PART_set_display_part.argtypes = [ctypes.c_uint]
uf.UF_get_fail_message.restype = ctypes.c_int
uf.UF_get_fail_message.argtypes = [ctypes.c_int, ctypes.c_char_p]


class ExportOptions(ctypes.Structure):
    _fields_ = [("new_part", ctypes.c_int), ("params_mode", ctypes.c_int),
                ("expression_mode", ctypes.c_int)]


def message(code):
    buf = ctypes.create_string_buffer(133)
    uf.UF_get_fail_message(code, buf)
    return buf.value.decode("mbcs", "replace")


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


def export(out, tags, new_part):
    array = (ctypes.c_uint * len(tags))(*tags)
    options = ExportOptions(new_part, 2, 0)
    return uf.UF_PART_export_with_options(out.encode("mbcs"), len(tags), array, ctypes.byref(options))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(str(text))

    try:
        session = NXOpen.Session.GetSession()

        source = os.path.join(root, "seq.prt")
        if os.path.exists(source):
            os.remove(source)
        part = session.Parts.NewDisplay(source, NXOpen.Part.Units.Millimeters)
        builder = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
        builder.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
        builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        builder.SetOriginAndLengths(NXOpen.Point3d(0.0, 0.0, 0.0), "45", "35", "25")
        builder.Commit()
        builder.Destroy()
        tags = geometry(part)
        source_tag = part.Tag
        log("source objects=%d" % len(tags))

        def fresh(name):
            path = os.path.join(root, name)
            if os.path.exists(path):
                os.remove(path)
            return path

        # A) blank kept open as the display part, then export 新的 onto it.
        a = fresh("seq_a_bak.prt")
        blank = session.Parts.NewDisplay(a, NXOpen.Part.Units.Millimeters)
        blank.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
        log("A blank saved size=%d display=%s open=%d" % (
            os.path.getsize(a),
            session.Parts.Display.FullPath.split("\\")[-1],
            len(list(session.Parts))))
        rc = export(a, tags, 1)
        log("A new/blank-open rc=%d %s size=%d" % (
            rc, message(rc) if rc else "", os.path.getsize(a) if os.path.exists(a) else 0))

        # B) same blank, export 现有的.
        uf.UF_PART_set_display_part(ctypes.c_uint(source_tag))
        rc = export(a, tags, 0)
        log("B existing/blank-open rc=%d %s size=%d" % (
            rc, message(rc) if rc else "", os.path.getsize(a) if os.path.exists(a) else 0))

        # C) blank closed, export 新的.
        if session.Parts.Display and session.Parts.Display.FullPath.lower() == a.lower():
            session.Parts.Display.Close(NXOpen.BasePart.CloseWholeTree.TrueValue,
                                        NXOpen.BasePart.CloseModified.CloseModified, None)
        uf.UF_PART_set_display_part(ctypes.c_uint(source_tag))
        c = fresh("seq_c_bak.prt")
        blank = session.Parts.NewDisplay(c, NXOpen.Part.Units.Millimeters)
        blank.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
        blank.Close(NXOpen.BasePart.CloseWholeTree.TrueValue, NXOpen.BasePart.CloseModified.CloseModified, None)
        uf.UF_PART_set_display_part(ctypes.c_uint(source_tag))
        rc = export(c, tags, 1)
        log("C new/blank-closed rc=%d %s size=%d" % (
            rc, message(rc) if rc else "", os.path.getsize(c) if os.path.exists(c) else 0))

        for label, path in (("A", a), ("B", a), ("C", c)):
            if not os.path.exists(path):
                continue
            reopened, _ = session.Parts.OpenBaseDisplay(path)
            log("%s reopened bodies=%d" % (label, len(list(reopened.Bodies))))
            reopened.Close(NXOpen.BasePart.CloseWholeTree.TrueValue,
                           NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        lines.append(traceback.format_exc())

    with open(os.path.join(root, "probe12.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
