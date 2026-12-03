"""Probe 26: what is the 4th body in sheet25_bak.prt?

probe25 exported three unparameterised sheet bodies and the backup came back with four.
Before reporting "nothing lost" it is worth knowing whether the extra body is a duplicate of a
source sheet or genuinely new geometry. Bounding boxes separate the two cases at a glance.
"""
import ctypes
import os
import traceback

import NXOpen

uf = ctypes.CDLL("libufun.dll")


class DispProps(ctypes.Structure):
    _fields_ = [("layer", ctypes.c_int), ("color", ctypes.c_int), ("blank_status", ctypes.c_int),
                ("line_width", ctypes.c_int), ("font", ctypes.c_int), ("highlight", ctypes.c_int)]


class Bbox(ctypes.Structure):
    _fields_ = [("min_x", ctypes.c_double), ("min_y", ctypes.c_double), ("min_z", ctypes.c_double),
                ("max_x", ctypes.c_double), ("max_y", ctypes.c_double), ("max_z", ctypes.c_double)]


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
ask_bbox = decl("UF_MODL_ask_bounding_box", ctypes.c_int,
                [ctypes.c_uint, ctypes.POINTER(ctypes.c_double * 6)])
ask_body_type = decl("UF_MODL_ask_body_type", ctypes.c_int,
                     [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)])
ask_area = decl("UF_MODL_ask_mass_props_3d", ctypes.c_int,
                [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.c_int, ctypes.c_int,
                 ctypes.c_double, ctypes.c_int, ctypes.c_double * 47])


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(str(text))

    try:
        session = NXOpen.Session.GetSession()
        for name, label in [("sheet25.prt", "SOURCE"), ("sheet25_bak.prt", "BACKUP")]:
            path = os.path.join(root, name)
            if not os.path.exists(path):
                log("%s missing: %s" % (label, path))
                continue
            part, _ = session.Parts.OpenBaseDisplay(path)
            log("== %s  %s" % (label, name))
            bodies = []
            obj = 0
            while True:
                obj = cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
                if obj == 0:
                    break
                t, s = ctypes.c_int(), ctypes.c_int()
                ask_type(ctypes.c_uint(obj), ctypes.byref(t), ctypes.byref(s))
                if t.value == 70 and s.value == 0:
                    bodies.append(obj)
            log("  sheet bodies=%d" % len(bodies))
            for tag in bodies:
                p = DispProps()
                ask_disp(ctypes.c_uint(tag), ctypes.byref(p))
                box = (ctypes.c_double * 6)()
                rc = ask_bbox(ctypes.c_uint(tag), ctypes.byref(box))
                kind = ctypes.c_int()
                ask_body_type(ctypes.c_uint(tag), ctypes.byref(kind))
                log("  tag=%-7s layer=%-4d blank=%d kind=%d bbox rc=%d "
                    "[%.2f,%.2f,%.2f]-[%.2f,%.2f,%.2f]"
                    % (tag, p.layer, p.blank_status, kind.value, rc,
                       box[0], box[1], box[2], box[3], box[4], box[5]))
            part.Close(NXOpen.BasePart.CloseWholeTree.FalseValue,
                       NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe26.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
