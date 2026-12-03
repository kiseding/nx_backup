"""Probe 28: does a dead tag really break the export?

probe27 found a tag in the backup part that answered "EID does not exist" and "Solid Object
Input Are Not Alive". The production code now filters tags with UF_OBJ_ask_status, but that
filter is only worth having if the alternative actually fails. This probe is the control:
export the same part twice, once with only live tags and once with the dead tag included.

To get a genuinely dead tag, a body is created and then deleted; NX keeps handing the stale
tag back from whatever list we kept, which is exactly the situation being defended against.
"""
import ctypes
import os
import traceback

import NXOpen

uf = ctypes.CDLL("libufun.dll")

GEOMETRY = (2, 3, 5, 6, 9, 70, 139)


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
ask_status = decl("UF_OBJ_ask_status", ctypes.c_int, [ctypes.c_uint])
ask_disp = decl("UF_OBJ_ask_display_properties", ctypes.c_int,
                [ctypes.c_uint, ctypes.POINTER(DispProps)])
delete_obj = decl("UF_OBJ_delete_object", ctypes.c_int, [ctypes.c_uint])
export_opts = decl("UF_PART_export_with_options", ctypes.c_int,
                   [ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint),
                    ctypes.POINTER(ExportOptions)])
fail_message = decl("UF_get_fail_message", ctypes.c_int, [ctypes.c_int, ctypes.c_char_p])
update = decl("UF_MODL_update", ctypes.c_int, [])

create_list = decl("UF_MODL_create_list", ctypes.c_int, [ctypes.POINTER(ctypes.c_void_p)])
put_list = decl("UF_MODL_put_list_item", ctypes.c_int, [ctypes.c_void_p, ctypes.c_uint])
delete_list = decl("UF_MODL_delete_list", ctypes.c_int, [ctypes.POINTER(ctypes.c_void_p)])
create_extruded = decl(
    "UF_MODL_create_extruded", ctypes.c_int,
    [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_char_p),
     ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double), ctypes.c_int,
     ctypes.POINTER(ctypes.c_void_p)])


class LineCoords(ctypes.Structure):
    _fields_ = [("start_point", ctypes.c_double * 3), ("end_point", ctypes.c_double * 3)]


create_line = decl("UF_CURVE_create_line", ctypes.c_int,
                   [ctypes.POINTER(LineCoords), ctypes.POINTER(ctypes.c_uint)])


def message(code):
    buf = ctypes.create_string_buffer(133)
    fail_message(ctypes.c_int(code), buf)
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


def status_name(tag):
    return {0: "DELETED", 1: "TEMPORARY", 2: "CONDEMNED", 3: "ALIVE"}.get(
        ask_status(ctypes.c_uint(tag)), "?")


def make_sheet(x0, height):
    coords = LineCoords()
    coords.start_point[0], coords.start_point[1], coords.start_point[2] = x0, 0.0, 0.0
    coords.end_point[0], coords.end_point[1], coords.end_point[2] = x0 + 50.0, 0.0, 0.0
    tag = ctypes.c_uint()
    rc = create_line(ctypes.byref(coords), ctypes.byref(tag))
    if rc:
        return rc, 0
    lst = ctypes.c_void_p()
    create_list(ctypes.byref(lst))
    put_list(lst, ctypes.c_uint(tag.value))
    limits = (ctypes.c_char_p * 2)(b"0", str(height).encode("ascii"))
    origin = (ctypes.c_double * 3)(0.0, 0.0, 0.0)
    axis = (ctypes.c_double * 3)(0.0, 0.0, 1.0)
    feats = ctypes.c_void_p()
    rc = create_extruded(lst, b"0", limits, origin, axis, 0, ctypes.byref(feats))
    if feats:
        delete_list(ctypes.byref(feats))
    delete_list(ctypes.byref(lst))
    update()
    return rc, tag.value


def export(out, tags):
    if os.path.exists(out):
        os.remove(out)
    array = (ctypes.c_uint * len(tags))(*tags) if tags else None
    opts = ExportOptions(1, 2, 0)
    return export_opts(out.encode("mbcs"), len(tags), array, ctypes.byref(opts))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(str(text))

    try:
        session = NXOpen.Session.GetSession()
        src = os.path.join(root, "dead28.prt")
        if os.path.exists(src):
            os.remove(src)
        part = session.Parts.NewDisplay(src, NXOpen.Part.Units.Millimeters)

        rc, line1 = make_sheet(0.0, 30.0)
        log("sheet A rc=%d line=%s %s" % (rc, line1, message(rc) if rc else ""))
        rc, line2 = make_sheet(100.0, 30.0)
        log("sheet B rc=%d line=%s %s" % (rc, line2, message(rc) if rc else ""))

        bodies = [b.Tag for b in part.Bodies]
        log("bodies=%s" % bodies)
        victim = bodies[-1] if bodies else 0
        live = [b for b in bodies if b != victim]
        log("live=%s victim=%s" % (live, victim))

        # Collect the live tag list first: this is what a cycle-based collection would hand over.
        usable = []
        for tag in cycle(part):
            t = type_of(tag)[0]
            if t not in GEOMETRY:
                continue
            if type_of(tag)[0] == 70 and type_of(tag)[1] not in (0,):
                continue
            usable.append(tag)
        log("live export list (%d): %s" % (len(usable), usable))

        # Make the victim tag actually dead, and keep it in the list on purpose.
        rc = delete_obj(ctypes.c_uint(victim))
        log("delete victim rc=%d %s" % (rc, message(rc) if rc else ""))
        update()
        log("victim status after delete=%s" % status_name(victim))

        tainted = usable + [victim]
        rc = export(os.path.join(root, "dead28_tainted.prt"), tainted)
        log("EXPORT WITH DEAD TAG: %d objects rc=%d %s exists=%s"
            % (len(tainted), rc, message(rc) if rc else "",
               os.path.exists(os.path.join(root, "dead28_tainted.prt"))))

        # Control: the same list filtered the way the production code filters.
        clean = [t for t in tainted if ask_status(ctypes.c_uint(t)) == 3]
        rc = export(os.path.join(root, "dead28_clean.prt"), clean)
        log("EXPORT FILTERED: %d objects rc=%d %s exists=%s size=%s"
            % (len(clean), rc, message(rc) if rc else "",
               os.path.exists(os.path.join(root, "dead28_clean.prt")),
               os.path.getsize(os.path.join(root, "dead28_clean.prt"))
               if os.path.exists(os.path.join(root, "dead28_clean.prt")) else "-"))
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe28.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
