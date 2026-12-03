"""Probe 21: three concrete gaps left after probe19/probe20.

probe19 proved blank status and layer survive the export.
probe20 showed NX also carries *dependent* objects automatically (datums appeared in the
output even though they were never in the object list).

What is still unknown, and what this probe measures:

  sheet   an unparameterised sheet body (extruded from an open line) - is it type 70/0
          and does it survive?
  csys    a user-created coordinate system (type 45) that nothing depends on
  datum   a standalone datum plane / axis that no feature references
  free    a free point and a free line that no feature owns
  featblank  blanking a *feature* (what the part navigator does) instead of a body

Every case writes to its own file name and closes the reopened part, so a loaded
destination can never make a later export fail with 640004.
"""
import ctypes
import os
import traceback

import NXOpen
import NXOpen.Features
import NXOpen.GeometricUtilities

BASE_FILTER = (2, 3, 5, 6, 9, 70)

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
    ("UF_CSYS_create_matrix", ctypes.c_int, [ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_uint)]),
    ("UF_CSYS_create_csys", ctypes.c_int, [ctypes.POINTER(ctypes.c_double), ctypes.c_uint,
                                           ctypes.POINTER(ctypes.c_uint)]),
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


def interesting(part, wanted):
    return [(t, type_of(t)) for t in cycle(part) if type_of(t)[0] in wanted]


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
    case = os.environ.get("CASE", "free")
    lines = []

    def log(text):
        lines.append(text)

    try:
        session = NXOpen.Session.GetSession()
        src = os.path.join(root, "g_%s.prt" % case)
        out = os.path.join(root, "g_%s_bak.prt" % case)
        for path in (src, out):
            if os.path.exists(path):
                os.remove(path)
        part = session.Parts.NewDisplay(src, NXOpen.Part.Units.Millimeters)

        if case == "sheet":
            line = part.Curves.CreateLine(NXOpen.Point3d(0.0, 0.0, 0.0), NXOpen.Point3d(40.0, 0.0, 0.0))
            extrude = part.Features.CreateExtrudeBuilder(NXOpen.Features.Feature.Null)
            try:
                section = part.Sections.CreateSection(0.0095, 0.01, 0.5)
                extrude.Section = section
                extrude.Direction = NXOpen.Vector3d(0.0, 1.0, 0.0)
                extrude.Limits.StartExtend.Value.SetFormula("0")
                extrude.Limits.EndExtend.Value.SetFormula("30")
                extrude.Commit()
            finally:
                extrude.Destroy()
            log("sheet body created, bodies=%d" % len([b for b in part.Bodies]))

        elif case == "csys":
            block(part, 20, 0.0)
            matrix = ctypes.c_uint()
            uf.UF_CSYS_create_matrix((ctypes.c_double * 9)(1, 0, 0, 0, 1, 0, 0, 0, 1),
                                     ctypes.byref(matrix))
            csys = ctypes.c_uint()
            rc = uf.UF_CSYS_create_csys((ctypes.c_double * 3)(80.0, 0.0, 0.0), matrix,
                                        ctypes.byref(csys))
            log("csys rc=%d tag=%d" % (rc, csys.value))

        elif case == "datum":
            block(part, 20, 0.0)
            for kind, builder in (("plane", part.Features.CreateDatumPlaneBuilder),
                                  ("axis", part.Features.CreateDatumAxisBuilder)):
                try:
                    b = builder(NXOpen.Features.Feature.Null)
                except Exception as error:
                    log("%s builder unavailable: %s" % (kind, error))
                    continue
                try:
                    b.Commit()
                    log("%s committed" % kind)
                except Exception as error:
                    log("%s commit failed: %s" % (kind, error))
                finally:
                    b.Destroy()

        elif case == "free":
            part.Curves.CreateLine(NXOpen.Point3d(0.0, 0.0, 0.0), NXOpen.Point3d(40.0, 0.0, 0.0))
            part.Points.CreatePoint(NXOpen.Point3d(20.0, 20.0, 0.0))
            log("free line and point created")

        elif case == "featblank":
            block(part, 20, 0.0)
            second = block(part, 20, 50.0)
            log("blank feature rc=%d" % uf.UF_OBJ_set_blank_status(ctypes.c_uint(second.Tag), 1))
            log("feature blank flag=%d" % blank_of(second.Tag))

        save = part.Save(NXOpen.BasePart.SaveComponents.FalseValue,
                         NXOpen.BasePart.CloseAfterSave.FalseValue)
        log("saved unsaved=%d modified=%s" % (save.NumberUnsavedParts, part.IsModified))
        save.Dispose()

        wanted = set(BASE_FILTER) | {45, 196, 197, 43, 139}
        log("source types of interest=%s" % [(t, ty) for t, ty in interesting(part, wanted)])

        for label, types in (("current", set(BASE_FILTER)), ("extended", wanted)):
            tags = [t for t in cycle(part) if type_of(t)[0] in types]
            target = out if label == "current" else out.replace("_bak.prt", "_ext_bak.prt")
            rc = export(target, tags)
            exists = os.path.exists(target)
            log("export %-8s types=%s sent=%d rc=%d %s exists=%s" % (
                label, sorted(types), len(tags), rc, message(rc) if rc else "", exists))
            if exists:
                reopened, _ = session.Parts.OpenBaseDisplay(target)
                log("        reopened types of interest=%s" % [
                    (t, ty) for t, ty in interesting(reopened, wanted)])
                log("        reopened bodies=%d curves=%d points=%d" % (
                    len([x for x in reopened.Bodies]), len([x for x in reopened.Curves]),
                    len([x for x in reopened.Points])))
                reopened.Close(NXOpen.BasePart.CloseWholeTree.FalseValue,
                               NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe21_%s.log" % case), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
