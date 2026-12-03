"""Probe 10: keep "new part" (部件规格：新的) as the primary path, but have a working
fallback for NX builds where the new-part export refuses to run unless the
<name>_bak.prt already exists (the user's experience on older UG).

Two shapes are measured:
  A) 新的 onto a path that does not exist              -> the current add-on behaviour
  B) 新的 onto a path that exists                      -> expected 640004
  C) empty part created first, display part restored, then export as 现有的
     into it (new_part = FALSE)                        -> the fallback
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

        source = os.path.join(root, "chain.prt")
        if os.path.exists(source):
            os.remove(source)
        part = session.Parts.NewDisplay(source, NXOpen.Part.Units.Millimeters)
        builder = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
        builder.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
        builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        builder.SetOriginAndLengths(NXOpen.Point3d(0.0, 0.0, 0.0), "40", "40", "40")
        builder.Commit()
        builder.Destroy()
        tags = geometry(part)
        source_tag = part.Tag
        log("source objects=%d tag=%d" % (len(tags), source_tag))

        # A) new part, absent destination: what the add-on does today.
        a = os.path.join(root, "chain_a_bak.prt")
        if os.path.exists(a):
            os.remove(a)
        rc = export(a, tags, 1)
        log("A new/absent rc=%d %s exists=%s bodies=%s" % (
            rc, message(rc) if rc else "", os.path.exists(a),
            len(list(session.Parts.OpenBaseDisplay(a)[0].Bodies)) if os.path.exists(a) else 0))

        # B) new part onto an existing file.
        b = os.path.join(root, "chain_b_bak.prt")
        if os.path.exists(b):
            os.remove(b)
        rc = export(b, tags, 1)
        rc2 = export(b, tags, 1)
        log("B new/existing rc=%d %s" % (rc2, message(rc2) if rc2 else ""))

        # C) fallback: pre-create the empty part, restore the display part, export as existing.
        c = os.path.join(root, "chain_c_bak.prt")
        if os.path.exists(c):
            os.remove(c)
        blank = session.Parts.NewDisplay(c, NXOpen.Part.Units.Millimeters)
        blank.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
        blank.Close(NXOpen.BasePart.CloseWholeTree.TrueValue, NXOpen.BasePart.CloseModified.CloseModified, None)
        log("C blank exists=%s display_after_close=%s" % (
            os.path.exists(c), session.Parts.Display.FullPath.split("\\")[-1] if session.Parts.Display else "NONE"))
        set_rc = uf.UF_PART_set_display_part(ctypes.c_uint(source_tag))
        log("C set_display rc=%d now=%s" % (
            set_rc, session.Parts.Display.FullPath.split("\\")[-1] if session.Parts.Display else "NONE"))
        rc = export(c, tags, 0)
        log("C blank+existing rc=%d %s size=%d" % (
            rc, message(rc) if rc else "", os.path.getsize(c) if os.path.exists(c) else 0))
        if os.path.exists(c):
            reopened, _ = session.Parts.OpenBaseDisplay(c)
            log("C reopened bodies=%d features=%s" % (
                len(list(reopened.Bodies)), ",".join(f.Name for f in list(reopened.Features))))
        log("display at end=%s work=%s" % (
            session.Parts.Display.FullPath.split("\\")[-1] if session.Parts.Display else "NONE",
            session.Parts.Work.FullPath.split("\\")[-1] if session.Parts.Work else "NONE"))
    except Exception:
        lines.append(traceback.format_exc())

    with open(os.path.join(root, "probe10.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
