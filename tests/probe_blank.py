"""Probe 17: hidden solids break the export. Find the exact rule and a safe workaround.

Measured so far (probe16):
  one block, exported                       -> rc=0
  two blocks, both shown, exported          -> rc=0
  two blocks, one BLANKED, exported         -> rc=65 Internal error   <-- the problem

Questions:
  q1  is one single blanked body enough to fail?
  q2  does exporting a blanked body alone fail?
  q3  does unblanking first and re-blanking afterwards give a good export?
  q4  does the blank/unblank cycle touch the undo marker or the saved file?
"""
import ctypes
import os
import traceback

import NXOpen
import NXOpen.Features
import NXOpen.GeometricUtilities

CURRENT_FILTER = (2, 3, 5, 6, 9, 70)

uf = ctypes.CDLL("libufun.dll")
for name, restype, argtypes in [
    ("UF_OBJ_cycle_all", ctypes.c_uint, [ctypes.c_uint, ctypes.c_uint]),
    ("UF_OBJ_ask_type_and_subtype", ctypes.c_int,
     [ctypes.c_uint, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]),
    ("UF_OBJ_ask_display_properties", ctypes.c_int, [ctypes.c_uint, ctypes.c_void_p]),
    ("UF_OBJ_set_blank_status", ctypes.c_int, [ctypes.c_uint, ctypes.c_int]),
    ("UF_PART_export_with_options", ctypes.c_int,
     [ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.c_void_p]),
    ("UF_get_fail_message", ctypes.c_int, [ctypes.c_int, ctypes.c_char_p]),
    ("UF_UNDO_set_mark", ctypes.c_int, [ctypes.POINTER(ctypes.c_uint)]),
    ("UF_UNDO_undo_to_mark", ctypes.c_int, [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)]),
]:
    getattr(uf, name).restype = restype
    getattr(uf, name).argtypes = argtypes


class ExportOptions(ctypes.Structure):
    _fields_ = [("new_part", ctypes.c_int), ("params_mode", ctypes.c_int),
                ("expression_mode", ctypes.c_int)]


class DispProps(ctypes.Structure):
    _fields_ = [("layer", ctypes.c_int), ("color", ctypes.c_int),
                ("blank_status", ctypes.c_int), ("line_width", ctypes.c_int),
                ("font", ctypes.c_int), ("highlight_status", ctypes.c_int)]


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


def type_of(tag):
    t, s = ctypes.c_int(), ctypes.c_int()
    uf.UF_OBJ_ask_type_and_subtype(ctypes.c_uint(tag), ctypes.byref(t), ctypes.byref(s))
    return t.value, s.value


def blank_of(tag):
    p = DispProps()
    uf.UF_OBJ_ask_display_properties(ctypes.c_uint(tag), ctypes.byref(p))
    return p.blank_status


def block(part, size, x, y=0.0):
    b = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
    try:
        b.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        b.SetOriginAndLengths(NXOpen.Point3d(float(x), float(y), 0.0), str(size), "20", "10")
        return b.CommitFeature()
    finally:
        b.Destroy()


def export(out, tags):
    if os.path.exists(out):
        os.remove(out)
    array = (ctypes.c_uint * len(tags))(*tags) if tags else None
    options = ExportOptions(1, 2, 0)
    return uf.UF_PART_export_with_options(out.encode("mbcs"), len(tags), array, ctypes.byref(options))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    case = os.environ.get("CASE", "q1")
    lines = []

    def log(text):
        lines.append(text)

    try:
        session = NXOpen.Session.GetSession()
        src = os.path.join(root, "q_%s.prt" % case)
        out = os.path.join(root, "q_%s_bak.prt" % case)
        for path in (src, out):
            if os.path.exists(path):
                os.remove(path)
        part = session.Parts.NewDisplay(src, NXOpen.Part.Units.Millimeters)
        block(part, 20, 0.0)
        block(part, 20, 50.0)
        body_tags = [b.Tag for b in part.Bodies]
        log("bodies=%s" % body_tags)
        tag = body_tags[-1]
        log("blank body rc=%d" % uf.UF_OBJ_set_blank_status(ctypes.c_uint(tag), 1))
        log("blank status now=%d" % blank_of(tag))

        save = part.Save(NXOpen.BasePart.SaveComponents.FalseValue,
                         NXOpen.BasePart.CloseAfterSave.FalseValue)
        log("after save: unsaved=%d modified=%s blank=%d" % (
            save.NumberUnsavedParts, part.IsModified, blank_of(tag)))
        save.Dispose()

        geo = [t for t in cycle(part) if type_of(t)[0] in CURRENT_FILTER]
        solid = [t for t in geo if type_of(t) == (70, 0)]
        log("geometry=%d solid bodies=%d blanked_bodies=%d" % (
            len(geo), len(solid), len([t for t in solid if blank_of(t)])))

        if case == "q1" or case == "q4":
            rc = export(out, geo)
            log("q1 export everything as-is: sent=%d rc=%d %s exists=%s" % (
                len(geo), rc, message(rc) if rc else "", os.path.exists(out)))

        if case == "q2":
            hidden_only = [t for t in solid if blank_of(t)]
            rc = export(out, hidden_only)
            log("q2 export only the blanked body: sent=%d rc=%d %s exists=%s" % (
                len(hidden_only), rc, message(rc) if rc else "", os.path.exists(out)))

        if case == "q3" or case == "q4":
            # Unblank every blanked geometry object, export, then put the blank flag back.
            flip = [t for t in geo if blank_of(t)]
            undo_before = ctypes.c_uint()
            log("undo mark before rc=%d mark=%d" % (uf.UF_UNDO_set_mark(ctypes.byref(undo_before)),
                                                   undo_before.value))
            for t in flip:
                uf.UF_OBJ_set_blank_status(ctypes.c_uint(t), 0)
            log("unblanked %d objects, modified=%s" % (len(flip), part.IsModified))
            rc = export(out, geo)
            log("q3 export after unblank: rc=%d %s exists=%s" % (
                rc, message(rc) if rc else "", os.path.exists(out)))
            for t in flip:
                uf.UF_OBJ_set_blank_status(ctypes.c_uint(t), 1)
            log("restored blank flags: %s" % [blank_of(t) for t in flip])
            undo_after = ctypes.c_uint()
            uf.UF_UNDO_set_mark(ctypes.byref(undo_after))
            log("undo mark after=%d (before=%d) modified=%s" % (
                undo_after.value, undo_before.value, part.IsModified))

            if os.path.exists(out):
                reopened, _ = session.Parts.OpenBaseDisplay(out)
                log("q3 reopened: bodies=%d curves=%d points=%d" % (
                    len([x for x in reopened.Bodies]), len([x for x in reopened.Curves]),
                    len([x for x in reopened.Points])))
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe17_%s.log" % case), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
