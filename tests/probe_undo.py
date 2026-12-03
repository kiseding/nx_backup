"""Probe 8: does Export Part keep the undo list intact?

The user's hard requirement is that the background backup must not break Ctrl+Z.
Probe 3 showed the export leaves the source part untouched on disk and unmodified
in memory, but it never checked the undo list. This probe does:

  1. open a part, build a block, save it
  2. set an undo mark
  3. build a second block (unsaved edit, exactly what the user is doing while
     the timer fires)
  4. export the part's geometry to <name>_bak.prt, the way the add-on does
  5. read back undo mark count, the modified flag, display/work part
  6. undo back to the mark and check the second block is really gone

If the export pushed an undo barrier or cleared marks, step 5 or 6 fails.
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


def blocks(part):
    return [f for f in part.Features if f.GetType().Name in ("Block", "BlockFeature")]


def marks(session):
    try:
        return [(m.MarkId, m.MarkName) for m in session.UndoMarkList()] if hasattr(session, "UndoMarkList") else None
    except Exception:
        return "error: " + traceback.format_exc().splitlines()[-1]


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(str(text))

    try:
        session = NXOpen.Session.GetSession()
        work = session.Parts.Work

        source = os.path.join(root, "undo.prt")
        if os.path.exists(source):
            os.remove(source)
        part = session.Parts.NewDisplay(source, NXOpen.Part.Units.Millimeters)
        builder = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
        builder.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
        builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        builder.SetOriginAndLengths(NXOpen.Point3d(0.0, 0.0, 0.0), "50", "50", "50")
        builder.Commit()
        builder.Destroy()
        part.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
        log("stage1 saved features=%d modified=%s" % (len(list(part.Features)), part.IsModified))

        mark = session.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "before-export")
        log("undo mark set id=%d" % mark)

        builder = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
        builder.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
        builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        builder.SetOriginAndLengths(NXOpen.Point3d(80.0, 0.0, 0.0), "30", "30", "30")
        builder.Commit()
        builder.Destroy()
        log("stage3 added a block: features=%d modified=%s" % (len(list(part.Features)), part.IsModified))

        before_marks = session.GetNewestUndoMark(NXOpen.Session.MarkVisibility.Visible)
        before_features = len(list(part.Features))
        before_tags = geometry(part)
        log("before export: newest_mark=%s features=%d objects=%d" % (before_marks, before_features, len(before_tags)))

        destination = os.path.join(root, "undo_bak.prt")
        if os.path.exists(destination):
            os.remove(destination)
        array = (ctypes.c_uint * len(before_tags))(*before_tags)
        options = ExportOptions(1, 2, 0)
        rc = uf.UF_PART_export_with_options(destination.encode("mbcs"), len(before_tags),
                                           array, ctypes.byref(options))
        log("export rc=%d %s exists=%s size=%s" % (
            rc, message(rc) if rc else "", os.path.exists(destination),
            os.path.getsize(destination) if os.path.exists(destination) else 0))

        after_marks = session.GetNewestUndoMark(NXOpen.Session.MarkVisibility.Visible)
        log("after export: newest_mark=%s features=%d modified=%s display=%s work=%s" % (
            after_marks, len(list(part.Features)), part.IsModified,
            session.Parts.Display.FullPath.split("\\")[-1], session.Parts.Work.FullPath.split("\\")[-1]))
        log("undo intact: newest mark untouched=%s" % (after_marks == before_marks))

        try:
            session.UndoToMark(mark, "before-export")
            log("undo ok: features=%d modified=%s" % (len(list(part.Features)), part.IsModified))
        except Exception:
            log("undo FAILED: " + traceback.format_exc().splitlines()[-1])
    except Exception:
        lines.append(traceback.format_exc())

    with open(os.path.join(root, "probe8.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
