"""Probe 20: which object types may be added to the export whitelist?

The add-on currently forwards only types 2,3,5,6,9,70. Everything else in the part is
dropped before the export even starts - that is the real "content is missing" risk, not
the hidden flag (probe19 showed blank status and layer survive the export intact).

This probe adds one candidate type at a time to a part that also holds a block, exports
`geometry + candidate`, and reports:
  - whether the type shows up in UF_OBJ_cycle_all at all
  - the export return code
  - whether the object survived in the reopened file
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


def histogram(part):
    result = {}
    for tag in cycle(part):
        key = type_of(tag)
        result[key] = result.get(key, 0) + 1
    return dict(sorted(result.items()))


def block(part, size, x, y=0.0):
    b = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
    try:
        b.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        b.SetOriginAndLengths(NXOpen.Point3d(float(x), float(y), 0.0), str(size), "20", "10")
        b.CommitFeature()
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
    kind = os.environ.get("KIND", "csys")
    lines = []

    def log(text):
        lines.append(text)

    try:
        session = NXOpen.Session.GetSession()
        src = os.path.join(root, "t_%s.prt" % kind)
        out = os.path.join(root, "t_%s_bak.prt" % kind)
        for path in (src, out):
            if os.path.exists(path):
                os.remove(path)
        part = session.Parts.NewDisplay(src, NXOpen.Part.Units.Millimeters)
        block(part, 20, 0.0)

        if kind == "csys":
            origin = (ctypes.c_double * 3)(100.0, 0.0, 0.0)
            matrix = ctypes.c_uint()
            ok = uf.UF_CSYS_create_matrix((ctypes.c_double * 9)(1, 0, 0, 0, 1, 0, 0, 0, 1),
                                         ctypes.byref(matrix))
            log("create_matrix rc=%d" % ok)
            csys = ctypes.c_uint()
            rc = uf.UF_CSYS_create_csys(origin, matrix, ctypes.byref(csys))
            log("create_csys rc=%d tag=%d" % (rc, csys.value))
        elif kind == "datum":
            plane = part.Features.CreateDatumPlaneBuilder(NXOpen.Features.Feature.Null)
            try:
                plane.Commit()
            finally:
                plane.Destroy()
            axis = part.Features.CreateDatumAxisBuilder(NXOpen.Features.Feature.Null)
            try:
                axis.Commit()
            finally:
                axis.Destroy()
            log("datum plane and axis created")
        elif kind == "pattern":
            curve = part.Curves.CreateLine(NXOpen.Point3d(0.0, 30.0, 0.0), NXOpen.Point3d(40.0, 30.0, 0.0))
            log("line for pattern created tag=%d" % curve.Tag)
        elif kind == "arc":
            part.Curves.CreateArc(NXOpen.Point3d(0.0, 0.0, 0.0), NXOpen.Point3d(20.0, 0.0, 0.0),
                                  NXOpen.Point3d(10.0, 10.0, 0.0))
            log("arc created")
        elif kind == "ellipse":
            part.Curves.CreateEllipse(NXOpen.Point3d(0.0, 0.0, 0.0), 30.0, 15.0, 0.0, 0.0, 360.0, 0.0)
            log("ellipse created")
        elif kind == "spline":
            part.Curves.CreateSpline([NXOpen.Point3d(0.0, 60.0, 0.0), NXOpen.Point3d(10.0, 70.0, 5.0),
                                      NXOpen.Point3d(20.0, 60.0, 0.0)])
            log("spline created")
        elif kind == "point":
            part.Points.CreatePoint(NXOpen.Point3d(5.0, 5.0, 5.0))
            log("point created")

        save = part.Save(NXOpen.BasePart.SaveComponents.FalseValue,
                         NXOpen.BasePart.CloseAfterSave.FalseValue)
        log("saved unsaved=%d modified=%s" % (save.NumberUnsavedParts, part.IsModified))
        save.Dispose()

        hist = histogram(part)
        log("histogram=%s" % hist)
        interesting = [k for k in hist if k[0] not in BASE_FILTER]
        log("types outside the current whitelist: %s" % interesting)

        geometry = [t for t in cycle(part) if type_of(t)[0] in BASE_FILTER]
        for label, extra in (("without", ()), ("with", tuple(k[0] for k in interesting))):
            wanted = set(BASE_FILTER) | set(extra)
            tags = [t for t in cycle(part) if type_of(t)[0] in wanted]
            rc = export(out, tags)
            exists = os.path.exists(out)
            log("export %-8s extra=%s sent=%d rc=%d %s exists=%s" % (
                label, extra, len(tags), rc, message(rc) if rc else "", exists))
            if exists:
                reopened, _ = session.Parts.OpenBaseDisplay(out)
                log("        reopened histogram=%s" % histogram(reopened))
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe20_%s.log" % kind), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
