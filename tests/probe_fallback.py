"""Probe 9: fallback path - create an empty <name>_bak.prt first, then export into it
as "existing part" (new_part = FALSE).

Probe 7 proved that pre-creating the file breaks the *new part* mode (rc=640004).
The user says choosing "new" needs a same-named _bak.prt to exist first. If that is
true for some NX builds, the workable shape is: create the empty part, then export
into it as an existing part. This probe checks whether that shape actually works
and whether the geometry lands intact.
"""
import ctypes
import os
import traceback

import NXOpen

GEOMETRY_TYPES = (2, 3, 5, 6, 9, 70)
uf = ctypes.CDLL("libufun.dll")
uf.UF_OBJ_cycle_all.restype = ctypes.c_uint
uf.UF_OBJ_cycle_all.argtypes = [ctypes.c_uint, ctypes.c_uint]
uf.UF_OBJ_ask_type_and_subtype.restype = ctypes.c_int
uf.UF_OBJ_ask_type_and_subtype.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_int),
                                           ctypes.POINTER(ctypes.c_int)]
uf.UF_PART_export_with_options.restype = ctypes.c_int
uf.UF_PART_export_with_options.argtypes = [ctypes.c_char_p, ctypes.c_int,
                                           ctypes.POINTER(ctypes.c_uint), ctypes.c_void_p]
uf.UF_get_fail_message.restype = ctypes.c_int
uf.UF_get_fail_message.argtypes = [ctypes.c_int, ctypes.c_char_p]


class ExportOptions(ctypes.Structure):
    _fields_ = [("new_part", ctypes.c_int), ("params_mode", ctypes.c_int),
                ("expression_mode", ctypes.c_int)]


def message(code):
    buf = ctypes.create_string_buffer(133)
    uf.UF_get_fail_message(code, buf)
    return buf.value.decode("mbcs", "replace")


def geometry(part):
    picked, obj = [], 0
    while True:
        obj = uf.UF_OBJ_cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
        if obj == 0:
            return picked
        t, s = ctypes.c_int(), ctypes.c_int()
        uf.UF_OBJ_ask_type_and_subtype(ctypes.c_uint(obj), ctypes.byref(t), ctypes.byref(s))
        if t.value in GEOMETRY_TYPES:
            picked.append(obj)


def export(out, tags, new_part):
    array = (ctypes.c_uint * len(tags))(*tags)
    options = ExportOptions(new_part, 2, 0)
    return uf.UF_PART_export_with_options(out.encode("mbcs"), len(tags), array, ctypes.byref(options))


def histogram(part):
    result, obj = {}, 0
    while True:
        obj = uf.UF_OBJ_cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
        if obj == 0:
            return dict(sorted(result.items()))
        t, s = ctypes.c_int(), ctypes.c_int()
        uf.UF_OBJ_ask_type_and_subtype(ctypes.c_uint(obj), ctypes.byref(t), ctypes.byref(s))
        result[(t.value, s.value)] = result.get((t.value, s.value), 0) + 1


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(str(text))

    try:
        session = NXOpen.Session.GetSession()

        source = os.path.join(root, "fallback.prt")
        if os.path.exists(source):
            os.remove(source)
        part = session.Parts.NewDisplay(source, NXOpen.Part.Units.Millimeters)
        builder = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
        builder.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
        builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        builder.SetOriginAndLengths(NXOpen.Point3d(0.0, 0.0, 0.0), "40", "40", "40")
        builder.Commit()
        builder.Destroy()
        tags = geometry(part)
        log("source objects=%d histogram=%s" % (len(tags), histogram(part)))

        destination = os.path.join(root, "fallback_bak.prt")
        if os.path.exists(destination):
            os.remove(destination)

        # Step 1: the part the user asks for - an empty _bak.prt created up front.
        blank = session.Parts.NewDisplay(destination, NXOpen.Part.Units.Millimeters)
        blank.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
        blank.Close(NXOpen.BasePart.CloseWholeTree.TrueValue, NXOpen.BasePart.CloseModified.CloseModified, None)
        log("blank created exists=%s size=%d parts_in_session=%d display=%s" % (
            os.path.exists(destination), os.path.getsize(destination),
            len(list(session.Parts)),
            session.Parts.Display.FullPath.split("\\")[-1] if session.Parts.Display else "NONE"))

        # Step 2: export into the existing part instead of a new one.
        rc = export(destination, tags, 0)
        log("export into existing rc=%d %s size=%d" % (
            rc, message(rc) if rc else "", os.path.getsize(destination) if os.path.exists(destination) else 0))

        # And what the new-part mode does when the file is already there, for the record.
        rc2 = export(destination, tags, 1)
        log("export as new onto existing rc=%d %s" % (rc2, message(rc2) if rc2 else ""))

        opened, _ = session.Parts.OpenBaseDisplay(destination)
        log("reopened histogram=%s bodies=%d" % (
            histogram(opened), len(list(opened.Bodies))))
        try:
            log("reopened features=%s" % ",".join(f.Name for f in list(opened.Features)))
        except Exception:
            log("reopened features unreadable")
    except Exception:
        lines.append(traceback.format_exc())

    with open(os.path.join(root, "probe9.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
