"""Probe 25: an unparameterised sheet body, built through UFUN instead of a builder.

The earlier sheet probe (probe_sheet.py) lost its section curves because the extrude builder
selection rule is fussy in a journal. This version uses UF_MODL_create_extruded, which takes a
plain object list, so the only thing under test is what we actually care about: the sheet body.

What is checked, for a part that contains
  - a sheet body extruded from an open line      (no features own it, no parameters)
  - a hidden sheet body
  - a sheet body on a switched-off layer
  - a few bare curves and a point
is that the export carries every one of them, keeping the blank flag and the layer.
"""
import ctypes
import os
import traceback

import NXOpen

GEOMETRY = (2, 3, 5, 6, 9, 70, 139)

uf = ctypes.CDLL("libufun.dll")


class V(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("z", ctypes.c_double)]


class D(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("z", ctypes.c_double)]


class DispProps(ctypes.Structure):
    _fields_ = [("layer", ctypes.c_int), ("color", ctypes.c_int), ("blank_status", ctypes.c_int),
                ("line_width", ctypes.c_int), ("font", ctypes.c_int), ("highlight", ctypes.c_int)]


class ExportOptions(ctypes.Structure):
    _fields_ = [("new_part", ctypes.c_int), ("params_mode", ctypes.c_int),
                ("expression_mode", ctypes.c_int)]


def decl(name, restype, argtypes):
    fn = getattr(uf, name)
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


cycle_all = decl("UF_OBJ_cycle_all", ctypes.c_uint, [ctypes.c_uint, ctypes.c_uint])
ask_type = decl("UF_OBJ_ask_type_and_subtype", ctypes.c_int,
                [ctypes.c_uint, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)])
ask_disp = decl("UF_OBJ_ask_display_properties", ctypes.c_int,
                [ctypes.c_uint, ctypes.POINTER(DispProps)])
set_blank = decl("UF_OBJ_set_blank_status", ctypes.c_int, [ctypes.c_uint, ctypes.c_int])
set_layer = decl("UF_OBJ_set_layer", ctypes.c_int, [ctypes.c_uint, ctypes.c_int])
ask_body_type = decl("UF_MODL_ask_body_type", ctypes.c_int,
                     [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)])
ask_body_feats = decl("UF_MODL_ask_body_feats", ctypes.c_int,
                      [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)])
export_opts = decl("UF_PART_export_with_options", ctypes.c_int,
                   [ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint),
                    ctypes.POINTER(ExportOptions)])
fail_message = decl("UF_get_fail_message", ctypes.c_int, [ctypes.c_int, ctypes.c_char_p])

# list plumbing
create_list = decl("UF_MODL_create_list", ctypes.c_int, [ctypes.POINTER(ctypes.c_void_p)])
put_list = decl("UF_MODL_put_list_item", ctypes.c_int, [ctypes.c_void_p, ctypes.c_uint])
delete_list = decl("UF_MODL_delete_list", ctypes.c_int, [ctypes.POINTER(ctypes.c_void_p)])
create_extruded = decl(
    "UF_MODL_create_extruded", ctypes.c_int,
    [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_double),
     ctypes.POINTER(ctypes.c_double), ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)])
class LineCoords(ctypes.Structure):
    _fields_ = [("start_point", ctypes.c_double * 3), ("end_point", ctypes.c_double * 3)]


create_line = decl("UF_CURVE_create_line", ctypes.c_int,
                   [ctypes.POINTER(LineCoords), ctypes.POINTER(ctypes.c_uint)])
create_point = decl("UF_CURVE_create_point", ctypes.c_int,
                    [ctypes.POINTER(ctypes.c_double * 3), ctypes.POINTER(ctypes.c_uint)])
ask_line = decl("UF_CURVE_ask_line_data", ctypes.c_int,
                [ctypes.c_uint, ctypes.POINTER(V), ctypes.POINTER(V)])
update = decl("UF_MODL_update", ctypes.c_int, [])


def message(code):
    buf = ctypes.create_string_buffer(133)
    fail_message(code, buf)
    return buf.value.decode("mbcs", "replace")


def cycle(part):
    out, obj = [], 0
    while True:
        obj = cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
        if obj == 0:
            return out
        out.append(obj)


def type_of(tag):
    t, s = ctypes.c_int(), ctypes.c_int()
    ask_type(ctypes.c_uint(tag), ctypes.byref(t), ctypes.byref(s))
    return t.value, s.value


def disp_of(tag):
    p = DispProps()
    ask_disp(ctypes.c_uint(tag), ctypes.byref(p))
    return p


def blank_of(tag):
    return disp_of(tag).blank_status


def layer_of(tag):
    return disp_of(tag).layer


def body_type(tag):
    kind = ctypes.c_int()
    rc = ask_body_type(ctypes.c_uint(tag), ctypes.byref(kind))
    return rc, kind.value


def make_line(x1, y1, x2, y2):
    coords = LineCoords()
    coords.start_point[0], coords.start_point[1], coords.start_point[2] = x1, y1, 0.0
    coords.end_point[0], coords.end_point[1], coords.end_point[2] = x2, y2, 0.0
    tag = ctypes.c_uint()
    rc = create_line(ctypes.byref(coords), ctypes.byref(tag))
    return rc, tag.value


def extrude(tag, height):
    lst = ctypes.c_void_p()
    create_list(ctypes.byref(lst))
    put_list(lst, ctypes.c_uint(tag))
    limits = (ctypes.c_char_p * 2)(b"0", str(height).encode("ascii"))
    origin = (ctypes.c_double * 3)(0.0, 0.0, 0.0)
    axis = (ctypes.c_double * 3)(0.0, 0.0, 1.0)
    feats = ctypes.c_void_p()
    rc = create_extruded(lst, b"0", limits, origin, axis, 0, ctypes.byref(feats))
    # Keep the lists alive: NX frees the feature list itself, the object list is ours to free.
    if feats:
        try:
            delete_list(ctypes.byref(feats))
        except Exception:
            pass
    if lst:
        delete_list(ctypes.byref(lst))
    update()
    return rc


def export(out, tags):
    if os.path.exists(out):
        os.remove(out)
    array = (ctypes.c_uint * len(tags))(*tags) if tags else None
    opts = ExportOptions(1, 2, 0)   # new part, keep all parameters, copy referenced expressions
    return export_opts(out.encode("mbcs"), len(tags), array, ctypes.byref(opts))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(str(text))

    for name in os.listdir(root):
        if name.startswith("sheet25"):
            try:
                os.remove(os.path.join(root, name))
            except OSError:
                pass

    try:
        session = NXOpen.Session.GetSession()
        src = os.path.join(root, "sheet25.prt")
        out = os.path.join(root, "sheet25_bak.prt")
        if os.path.exists(src):
            os.remove(src)
        part = session.Parts.NewDisplay(src, NXOpen.Part.Units.Millimeters)

        # Three sheets from three open lines: plain, to be hidden, to be put on a dead layer.
        made = []
        for i, (x0, height) in enumerate([(0.0, 40.0), (100.0, 30.0), (200.0, 25.0)]):
            rc, line = make_line(x0, 0.0, x0 + 50.0, 0.0)
            log("line %d rc=%d tag=%s %s" % (i, rc, line, message(rc) if rc else ""))
            rc2 = extrude(line, height)
            log("extrude %d rc=%d %s" % (i, rc2, message(rc2) if rc2 else ""))
            made.append(line)

        coords = (ctypes.c_double * 3)(0.0, -50.0, 0.0)
        pt = ctypes.c_uint()
        rc = create_point(ctypes.byref(coords), ctypes.byref(pt))
        log("point rc=%d tag=%s %s" % (rc, pt.value, message(rc) if rc else ""))

        bodies = [b.Tag for b in part.Bodies]
        log("bodies=%d tags=%s" % (len(bodies), bodies))
        for tag in bodies:
            log("  body %s type=%s kind=%s layer=%d blank=%d"
                % (tag, type_of(tag), body_type(tag), layer_of(tag), blank_of(tag)))

        # Hide the second sheet and move the third one onto a switched-off layer.
        if len(bodies) >= 2:
            rc = set_blank(ctypes.c_uint(bodies[1]), 1)
            log("blank body %s rc=%d %s" % (bodies[1], rc, message(rc) if rc else ""))
        if len(bodies) >= 3:
            rc = set_layer(ctypes.c_uint(bodies[2]), 120)
            log("set layer 120 on body %s rc=%d %s" % (bodies[2], rc, message(rc) if rc else ""))
            # Layer 120 must be switched off for the "off layer" case to mean anything.
            try:
                session.Parts.Work.Layers.SetState(120, NXOpen.Layer.State.Hidden)
                log("layer 120 state -> hidden via NXOpen")
            except Exception as error:
                log("layer state via NXOpen failed: %s" % error)

        save = part.Save(NXOpen.BasePart.SaveComponents.FalseValue,
                         NXOpen.BasePart.CloseAfterSave.FalseValue)
        log("saved unsaved=%d" % save.NumberUnsavedParts)
        save.Dispose()

        hist = {}
        for tag in cycle(part):
            key = type_of(tag)
            hist[key] = hist.get(key, 0) + 1
        log("histogram=%s" % dict(sorted(hist.items())))

        tags = [t for t in cycle(part) if type_of(t)[0] in GEOMETRY]
        log("exporting %d objects" % len(tags))

        before = {}
        for tag in tags:
            before[tag] = (type_of(tag), blank_of(tag), layer_of(tag))

        rc = export(out, tags)
        log("export rc=%d %s exists=%s size=%s"
            % (rc, message(rc) if rc else "", os.path.exists(out),
               os.path.getsize(out) if os.path.exists(out) else "-"))

        if os.path.exists(out):
            reopened, _ = session.Parts.OpenBaseDisplay(out)
            after = {}
            hist2 = {}
            for tag in cycle(reopened):
                key = type_of(tag)
                hist2[key] = hist2.get(key, 0) + 1
                if key[0] in GEOMETRY:
                    after[tag] = (key, blank_of(tag), layer_of(tag))
            log("reopened histogram=%s" % dict(sorted(hist2.items())))

            want = {k: v for k, v in before.items() if v[0][0] in GEOMETRY}
            log("exported geometry in source=%d, reopened geometry=%d"
                % (len(want), len(after)))

            def shape(t):
                return (t[0][0], t[1], t[2] if t[2] <= 256 else t[2])

            left = list(after.values())
            missing = []
            for tag, info in want.items():
                target = (info[0][0], info[1], info[2])
                match = None
                for candidate in left:
                    if (candidate[0][0], candidate[1], candidate[2]) == target:
                        match = candidate
                        left.remove(candidate)
                        break
                if match is None:
                    missing.append((tag, info))
            log("missing after export=%d" % len(missing))
            for tag, info in missing:
                log("  MISSING source tag=%s type=%s blank=%d layer=%d"
                    % (tag, info[0], info[1], info[2]))
            log("bodies in source=%d, bodies in backup=%d"
                % (sum(1 for t in want.values() if t[0][0] == 70),
                   sum(1 for v in after.values() if v[0][0] == 70)))
            for tag, info in sorted(after.items()):
                log("  out tag=%s type=%s blank=%d layer=%d" % (tag, info[0], info[1], info[2]))

            reopened.Close(NXOpen.BasePart.CloseWholeTree.TrueValue,
                           NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe25.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
