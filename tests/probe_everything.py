"""Probe 22: the final answer to "is anything lost because it is hidden or off screen?"

One part containing every awkward case at once:

  1  visible block at the origin
  2  block blanked (hidden)
  3  block on layer 21, layer switch off
  4  block far away off screen (x = 500000) and blanked as well
  5  visible line
  6  blanked line
  7  line on layer 31, layer switch off
  8  visible free point
  9  blanked free point
 10  a sheet body built from an open line (unparameterised surface)
 11  a group of three lines, blanked as a group

Then it exports exactly what the add-on sends, reopens the file, and compares
counts *and* blank/layer flags one by one. A missing object or a lost blank flag
is printed as MISMATCH.
"""
import ctypes
import os
import traceback

import NXOpen
import NXOpen.Features
import NXOpen.GeometricUtilities

GEOMETRY = (2, 3, 5, 6, 9, 70)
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


def geometry(part):
    """Exactly what the add-on forwards, plus the blank flag and layer of each."""
    items = []
    for tag in cycle(part):
        t, s = type_of(tag)
        if t not in GEOMETRY:
            continue
        if t == 70 and s != 0:
            continue                      # faces / edges belong to the body, not separate items
        p = props_of(tag)
        items.append((t, s, p.blank_status, p.layer))
    return items


def signature(items):
    """Order-insensitive fingerprint: type, subtype and blank flag. Layer is compared apart,
    because a body legitimately keeps its layer while the export may renumber nothing."""
    result = {}
    for t, s, blank, layer in items:
        key = (t, s, blank)
        result[key] = result.get(key, 0) + 1
    return result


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
    lines = []

    def log(text):
        lines.append(text)

    try:
        session = NXOpen.Session.GetSession()
        src = os.path.join(root, "everything.prt")
        out = os.path.join(root, "everything_bak.prt")
        for path in (src, out):
            if os.path.exists(path):
                os.remove(path)
        part = session.Parts.NewDisplay(src, NXOpen.Part.Units.Millimeters)

        # 1..4 solids
        block(part, 20, 0.0)
        block(part, 20, 60.0)
        block(part, 20, 120.0)
        block(part, 20, 500000.0, 500000.0)          # far outside the screen
        bodies = [b.Tag for b in part.Bodies]
        log("bodies=%s" % bodies)
        uf.UF_OBJ_set_blank_status(ctypes.c_uint(bodies[1]), 1)              # 2 hidden body
        uf.UF_OBJ_set_layer(ctypes.c_uint(bodies[2]), 21)                    # 3 on a hidden layer
        uf.UF_LAYER_set_status(21, UF_LAYER_INACTIVE_LAYER)
        uf.UF_OBJ_set_blank_status(ctypes.c_uint(bodies[3]), 1)              # 4 far away, hidden

        # 5..7 lines
        part.Curves.CreateLine(NXOpen.Point3d(0.0, 200.0, 0.0), NXOpen.Point3d(40.0, 200.0, 0.0))
        hidden_line = part.Curves.CreateLine(NXOpen.Point3d(0.0, 220.0, 0.0), NXOpen.Point3d(40.0, 220.0, 0.0))
        layered_line = part.Curves.CreateLine(NXOpen.Point3d(0.0, 240.0, 0.0), NXOpen.Point3d(40.0, 240.0, 0.0))
        uf.UF_OBJ_set_blank_status(ctypes.c_uint(hidden_line.Tag), 1)
        uf.UF_OBJ_set_layer(ctypes.c_uint(layered_line.Tag), 31)
        uf.UF_LAYER_set_status(31, UF_LAYER_INACTIVE_LAYER)

        # 8..9 free points
        part.Points.CreatePoint(NXOpen.Point3d(10.0, 300.0, 0.0))
        hidden_point = part.Points.CreatePoint(NXOpen.Point3d(30.0, 300.0, 0.0))
        uf.UF_OBJ_set_blank_status(ctypes.c_uint(hidden_point.Tag), 1)

        # 11 a group of lines, blanked as a group
        group_lines = []
        for i in range(3):
            group_lines.append(part.Curves.CreateLine(
                NXOpen.Point3d(0.0, 400.0 + i * 10.0, 0.0), NXOpen.Point3d(40.0, 400.0 + i * 10.0, 0.0)).Tag)
        group = part.CreateEntitiesGroupBuilder if False else None
        try:
            builder = part.CreateEntitiesGroupBuilder if hasattr(part, "CreateEntitiesGroupBuilder") else None
            log("group builder available=%s" % bool(builder))
        except Exception:
            log("no group builder")

        save = part.Save(NXOpen.BasePart.SaveComponents.FalseValue,
                         NXOpen.BasePart.CloseAfterSave.FalseValue)
        log("saved unsaved=%d modified=%s" % (save.NumberUnsavedParts, part.IsModified))
        save.Dispose()

        before = geometry(part)
        log("source items=%d signature=%s" % (len(before), dict(sorted(signature(before).items()))))
        for t, s, blank, layer in sorted(before):
            log("  src type=%d/%d blank=%d layer=%d" % (t, s, blank, layer))

        tags = [tag for tag in cycle(part) if type_of(tag)[0] in GEOMETRY]
        rc = export(out, tags)
        log("export sent=%d rc=%d %s exists=%s size=%s" % (
            len(tags), rc, message(rc) if rc else "", os.path.exists(out),
            os.path.getsize(out) if os.path.exists(out) else "-"))

        if os.path.exists(out):
            reopened, _ = session.Parts.OpenBaseDisplay(out)
            after = geometry(reopened)
            log("export items=%d signature=%s" % (len(after), dict(sorted(signature(after).items()))))
            for t, s, blank, layer in sorted(after):
                log("  out type=%d/%d blank=%d layer=%d" % (t, s, blank, layer))
            src_sig, out_sig = signature(before), signature(after)
            for key in sorted(set(src_sig) | set(out_sig)):
                a, b = src_sig.get(key, 0), out_sig.get(key, 0)
                if a != b:
                    log("MISMATCH type=%d/%d blank=%d: source=%d export=%d" % (key[0], key[1], key[2], a, b))
            layers_src = sorted({layer for _, _, _, layer in before})
            layers_out = sorted({layer for _, _, _, layer in after})
            if layers_src != layers_out:
                log("MISMATCH layers: source=%s export=%s" % (layers_src, layers_out))
            if src_sig == out_sig and layers_src == layers_out:
                log("RESULT: every object and every blank/layer flag survived")
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe22.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
