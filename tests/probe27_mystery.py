"""Probe 27: identify the mystery 4th body in sheet25_bak.prt.

probe26 showed the backup has one more sheet-type body than the source. It has a single face,
a single edge, body kind 0 and a zero-sized bounding box, so it is probably an empty leftover
rather than a duplicate of a real sheet. This probe asks NX directly what it is.
"""
import ctypes
import os
import traceback

import NXOpen

uf = ctypes.CDLL("libufun.dll")


class DispProps(ctypes.Structure):
    _fields_ = [("layer", ctypes.c_int), ("color", ctypes.c_int), ("blank_status", ctypes.c_int),
                ("line_width", ctypes.c_int), ("font", ctypes.c_int), ("highlight", ctypes.c_int)]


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
ask_body_type = decl("UF_MODL_ask_body_type", ctypes.c_int,
                     [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)])
ask_body_faces = decl("UF_MODL_ask_body_faces", ctypes.c_int,
                      [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)])
ask_body_edges = decl("UF_MODL_ask_body_edges", ctypes.c_int,
                      [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)])
ask_face_type = decl("UF_MODL_ask_face_type", ctypes.c_int,
                     [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)])
ask_face_data = decl("UF_MODL_ask_face_data", ctypes.c_int,
                     [ctypes.c_uint, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_double * 3),
                      ctypes.POINTER(ctypes.c_double * 3), ctypes.POINTER(ctypes.c_double * 3),
                      ctypes.POINTER(ctypes.c_double * 3), ctypes.POINTER(ctypes.c_double),
                      ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_int),
                      ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_double * 3),
                      ctypes.POINTER(ctypes.c_int)])
ask_body_feats = decl("UF_MODL_ask_body_feats", ctypes.c_int,
                      [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)])
fail_message = decl("UF_get_fail_message", ctypes.c_int, [ctypes.c_int, ctypes.c_char_p])
is_sheet = decl("UF_MODL_ask_body_type", ctypes.c_int,
                [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)])


def message(code):
    buf = ctypes.create_string_buffer(133)
    fail_message(ctypes.c_int(code), buf)
    return buf.value.decode("mbcs", "replace")


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(str(text))

    try:
        session = NXOpen.Session.GetSession()
        path = os.path.join(root, "sheet25_bak.prt")
        part, _ = session.Parts.OpenBaseDisplay(path)
        log("part=%s" % path)

        obj = 0
        while True:
            obj = cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
            if obj == 0:
                break
            t, s = ctypes.c_int(), ctypes.c_int()
            ask_type(ctypes.c_uint(obj), ctypes.byref(t), ctypes.byref(s))
            if not (t.value == 70 and s.value == 0):
                continue
            p = DispProps()
            ask_disp(ctypes.c_uint(obj), ctypes.byref(p))
            kind = ctypes.c_int(-1)
            kr = ask_body_type(ctypes.c_uint(obj), ctypes.byref(kind))

            faces = ctypes.c_void_p()
            er = ask_body_faces(ctypes.c_uint(obj), ctypes.byref(faces))
            edges = ctypes.c_void_p()
            rr = ask_body_edges(ctypes.c_uint(obj), ctypes.byref(edges))
            feats = ctypes.c_void_p()
            fr = ask_body_feats(ctypes.c_uint(obj), ctypes.byref(feats))

            log("body %-7s layer=%-4d blank=%d kind_rc=%d kind=%d(%s) faces_rc=%d edges_rc=%d feats_rc=%d"
                % (obj, p.layer, p.blank_status, kr, kind.value,
                   "solid" if kind.value == 5601 else ("sheet" if kind.value == 5602 else "?"),
                   er, rr, fr))
            if kr:
                log("    kind error: %s" % message(kr))
            if er:
                log("    faces error: %s" % message(er))
            if rr:
                log("    edges error: %s" % message(rr))
        part.Close(NXOpen.BasePart.CloseWholeTree.FalseValue,
                   NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe27.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
