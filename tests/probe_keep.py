"""Probe 19: what actually lands in the exported file when things are hidden?

Everything here uses BODY / CURVE / POINT tags (what the interactive Blank acts on),
never feature tags, so the export itself succeeds.

  base     two visible bodies                       -> the reference
  blank    one body blanked                         -> is it still inside?
  layer    one body moved to a hidden layer         -> is it still inside?
  noface   one body on a hidden layer + body hidden -> both kept?
  curves   visible + blanked + hidden-layer lines and points

Every case reopens the export and counts bodies / curves / points, and also reports
blank status and layer of what came back: a backup is only good if the content is
there, not just the count.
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
    ("UF_OBJ_set_layer", ctypes.c_int, [ctypes.c_uint, ctypes.c_int]),
    ("UF_LAYER_set_status", ctypes.c_int, [ctypes.c_int, ctypes.c_int]),
    ("UF_PART_export_with_options", ctypes.c_int,
     [ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.c_void_p]),
    ("UF_get_fail_message", ctypes.c_int, [ctypes.c_int, ctypes.c_char_p]),
]:
    getattr(uf, name).restype = restype
    getattr(uf, name).argtypes = argtypes

UF_LAYER_INACTIVE_LAYER = 4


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


def props_of(tag):
    p = DispProps()
    uf.UF_OBJ_ask_display_properties(ctypes.c_uint(tag), ctypes.byref(p))
    return p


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


def describe(part, label):
    out = []
    bodies = [b.Tag for b in part.Bodies]
    curves = [c.Tag for c in part.Curves]
    points = [p.Tag for p in part.Points]
    out.append("    %-11s bodies=%d curves=%d points=%d" % (label, len(bodies), len(curves), len(points)))
    for name, tags in (("body", bodies), ("curve", curves), ("point", points)):
        for tag in tags:
            p = props_of(tag)
            out.append("      %s tag=%d layer=%d blank=%d" % (name, tag, p.layer, p.blank_status))
    return out


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    case = os.environ.get("CASE", "base")
    lines = []

    def log(text):
        lines.append(text)

    try:
        session = NXOpen.Session.GetSession()
        src = os.path.join(root, "k_%s.prt" % case)
        out = os.path.join(root, "k_%s_bak.prt" % case)
        for path in (src, out):
            if os.path.exists(path):
                os.remove(path)
        part = session.Parts.NewDisplay(src, NXOpen.Part.Units.Millimeters)

        if case in ("base", "blank", "layer", "both"):
            block(part, 20, 0.0)
            block(part, 20, 50.0)
            bodies = [b.Tag for b in part.Bodies]
            if case in ("blank", "both"):
                log("blank body rc=%d" % uf.UF_OBJ_set_blank_status(ctypes.c_uint(bodies[-1]), 1))
            if case in ("layer", "both"):
                log("move body rc=%d" % uf.UF_OBJ_set_layer(ctypes.c_uint(bodies[0]), 20))
                log("hide layer rc=%d" % uf.UF_LAYER_set_status(20, UF_LAYER_INACTIVE_LAYER))
        else:
            line_a = part.Curves.CreateLine(NXOpen.Point3d(0.0, 0.0, 0.0), NXOpen.Point3d(40.0, 0.0, 0.0))
            line_b = part.Curves.CreateLine(NXOpen.Point3d(0.0, 10.0, 0.0), NXOpen.Point3d(40.0, 10.0, 0.0))
            line_c = part.Curves.CreateLine(NXOpen.Point3d(0.0, 20.0, 0.0), NXOpen.Point3d(40.0, 20.0, 0.0))
            pt_a = part.Points.CreatePoint(NXOpen.Point3d(10.0, 0.0, 0.0))
            pt_b = part.Points.CreatePoint(NXOpen.Point3d(30.0, 0.0, 0.0))
            log("blank line rc=%d" % uf.UF_OBJ_set_blank_status(ctypes.c_uint(line_b.Tag), 1))
            log("line layer rc=%d" % uf.UF_OBJ_set_layer(ctypes.c_uint(line_c.Tag), 30))
            log("hide layer rc=%d" % uf.UF_LAYER_set_status(30, UF_LAYER_INACTIVE_LAYER))
            log("blank point rc=%d" % uf.UF_OBJ_set_blank_status(ctypes.c_uint(pt_b.Tag), 1))

        save = part.Save(NXOpen.BasePart.SaveComponents.FalseValue,
                         NXOpen.BasePart.CloseAfterSave.FalseValue)
        log("saved unsaved=%d modified=%s" % (save.NumberUnsavedParts, part.IsModified))
        save.Dispose()

        log("source:")
        lines.extend(describe(part, "before"))

        geo = [t for t in cycle(part) if type_of(t)[0] in CURRENT_FILTER]
        rc = export(out, geo)
        log("export sent=%d rc=%d %s exists=%s size=%s" % (
            len(geo), rc, message(rc) if rc else "", os.path.exists(out),
            os.path.getsize(out) if os.path.exists(out) else "-"))

        if os.path.exists(out):
            reopened, _ = session.Parts.OpenBaseDisplay(out)
            log("export:")
            lines.extend(describe(reopened, "after"))
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe19_%s.log" % case), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
