"""Probe 15: staged checks for hidden objects.

Each stage saves its own part and exports it, so one bad stage cannot poison the rest.

  s1  three blocks, one blanked, one on a hidden layer      -> solids only
  s2  lines: one visible, one blanked, one on a hidden layer
  s3  points: one visible, one blanked
  s4  s2 + s3 together (curves and points, no solids)
"""
import ctypes
import os
import traceback

import NXOpen
import NXOpen.Features
import NXOpen.GeometricUtilities

CURRENT_FILTER = (2, 3, 5, 6, 9, 70)
UF_PART_MAINTAIN_ALL_PARAMS = 2
UF_PART_COPY_EXP_DEEPLY = 0
UF_LAYER_INACTIVE_LAYER = 4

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


def histogram(part):
    result = {}
    for tag in cycle(part):
        key = type_of(tag)
        result[key] = result.get(key, 0) + 1
    return dict(sorted(result.items()))


def summary(part, label):
    lines = []
    counts = {}
    for tag in cycle(part):
        t, s = type_of(tag)
        if t not in CURRENT_FILTER:
            continue
        p = props_of(tag)
        key = (t, "blank" if p.blank_status else "shown", p.layer)
        counts[key] = counts.get(key, 0) + 1
    for key in sorted(counts):
        lines.append("  %s type=%d %s layer=%d count=%d" % (label, key[0], key[1], key[2], counts[key]))
    return lines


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
    options = ExportOptions(1, UF_PART_MAINTAIN_ALL_PARAMS, UF_PART_COPY_EXP_DEEPLY)
    return uf.UF_PART_export_with_options(out.encode("mbcs"), len(tags), array, ctypes.byref(options))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(text)

    session = NXOpen.Session.GetSession()

    def stage(name, build):
        part_path = os.path.join(root, "h_%s.prt" % name)
        out_path = os.path.join(root, "h_%s_bak.prt" % name)
        try:
            for path in (part_path, out_path):
                if os.path.exists(path):
                    os.remove(path)
            part = session.Parts.NewDisplay(part_path, NXOpen.Part.Units.Millimeters)
            build(part)
            save = part.Save(NXOpen.BasePart.SaveComponents.FalseValue,
                             NXOpen.BasePart.CloseAfterSave.FalseValue)
            save.Dispose()
            log("[%s] saved part, modified=%s" % (name, part.IsModified))
            lines.extend(summary(part, name))
            tag_lists = [
                ("current", [t for t in cycle(part) if type_of(t)[0] in CURRENT_FILTER]),
                ("all", cycle(part)),
            ]
            for label, tags in tag_lists:
                rc = export(out_path, tags)
                exists = os.path.exists(out_path)
                log("[%s] export %-7s sent=%d rc=%d %s exists=%s" % (
                    name, label, len(tags), rc, message(rc) if rc else "", exists))
                if exists:
                    reopened, _ = session.Parts.OpenBaseDisplay(out_path)
                    log("        reopen histogram=%s" % histogram(reopened))
                    log("        reopen bodies=%d curves=%d points=%d features=%d" % (
                        len([x for x in reopened.Bodies]), len([x for x in reopened.Curves]),
                        len([x for x in reopened.Points]), len([x for x in reopened.Features])))
                    reopened.CloseBaseDisplay(NXOpen.BasePart.CloseWholeTree.FalseValue,
                                              NXOpen.BasePart.CloseModified.CloseModified, None)
                    os.remove(out_path)
        except Exception:
            log("[%s] FAILED\n%s" % (name, traceback.format_exc()))

    def solids(part):
        block(part, 20, 0.0)
        hidden = block(part, 20, 50.0)
        layered = block(part, 20, 100.0)
        log("  blank status rc=%d" % uf.UF_OBJ_set_blank_status(ctypes.c_uint(hidden.Tag), 1))
        log("  set layer rc=%d" % uf.UF_OBJ_set_layer(ctypes.c_uint(layered.Tag), 20))
        log("  hide layer rc=%d" % uf.UF_LAYER_set_status(20, UF_LAYER_INACTIVE_LAYER))

    def curves(part):
        part.Curves.CreateLine(NXOpen.Point3d(0.0, 0.0, 0.0), NXOpen.Point3d(40.0, 0.0, 0.0))
        blank = part.Curves.CreateLine(NXOpen.Point3d(0.0, 10.0, 0.0), NXOpen.Point3d(40.0, 10.0, 0.0))
        layered = part.Curves.CreateLine(NXOpen.Point3d(0.0, 20.0, 0.0), NXOpen.Point3d(40.0, 20.0, 0.0))
        log("  blank line rc=%d" % uf.UF_OBJ_set_blank_status(ctypes.c_uint(blank.Tag), 1))
        log("  line layer rc=%d" % uf.UF_OBJ_set_layer(ctypes.c_uint(layered.Tag), 30))
        log("  hide layer rc=%d" % uf.UF_LAYER_set_status(30, UF_LAYER_INACTIVE_LAYER))

    def points(part):
        part.Points.CreatePoint(NXOpen.Point3d(10.0, 0.0, 0.0))
        blank = part.Points.CreatePoint(NXOpen.Point3d(30.0, 0.0, 0.0))
        log("  blank point rc=%d" % uf.UF_OBJ_set_blank_status(ctypes.c_uint(blank.Tag), 1))

    def mixed(part):
        curves(part)
        points(part)

    stage("solids", solids)
    stage("curves", curves)
    stage("points", points)
    stage("mixed", mixed)

    with open(os.path.join(root, "probe15.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
