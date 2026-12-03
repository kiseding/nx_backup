"""Probe 24: an unparameterised sheet body.

"无参的东西" in the user's words: geometry that no feature owns. The important case is a
sheet (surface) body, which is a solid-type body with subtype 0 on layer whatever -
NX treats it as UF_solid_type, so it should already be inside the whitelist.

This probe builds a sheet by extruding an open line, saves, exports, reopens and reports
whether the sheet body is in the export and whether it is still a sheet.
"""
import ctypes
import os
import traceback

import NXOpen
import NXOpen.Features

GEOMETRY = (2, 3, 5, 6, 9, 70)

uf = ctypes.CDLL("libufun.dll")
for name, restype, argtypes in [
    ("UF_OBJ_cycle_all", ctypes.c_uint, [ctypes.c_uint, ctypes.c_uint]),
    ("UF_OBJ_ask_type_and_subtype", ctypes.c_int,
     [ctypes.c_uint, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]),
    ("UF_MODL_ask_body_type", ctypes.c_int, [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)]),
    ("UF_PART_export_with_options", ctypes.c_int,
     [ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.c_void_p]),
    ("UF_get_fail_message", ctypes.c_int, [ctypes.c_int, ctypes.c_char_p]),
]:
    getattr(uf, name).restype = restype
    getattr(uf, name).argtypes = argtypes


class ExportOptions(ctypes.Structure):
    _fields_ = [("new_part", ctypes.c_int), ("params_mode", ctypes.c_int),
                ("expression_mode", ctypes.c_int)]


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


def body_kind(tag):
    kind = ctypes.c_int()
    rc = uf.UF_MODL_ask_body_type(ctypes.c_uint(tag), ctypes.byref(kind))
    return rc, kind.value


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
        src = os.path.join(root, "sheet.prt")
        out = os.path.join(root, "sheet_bak.prt")
        for path in (src, out):
            if os.path.exists(path):
                os.remove(path)
        part = session.Parts.NewDisplay(src, NXOpen.Part.Units.Millimeters)

        # An open line, then extrude it into a sheet: the classic "no parameters" surface.
        part.Curves.CreateLine(NXOpen.Point3d(0.0, 0.0, 0.0), NXOpen.Point3d(60.0, 0.0, 0.0))
        curve = [c for c in part.Curves][0]
        builder = part.Features.CreateExtrudeBuilder(NXOpen.Features.Feature.Null)
        try:
            section = part.Sections.CreateSection(0.0095, 0.01, 0.5)
            rules = [NXOpen.SelectionIntentRule() for _ in range(1)]
            sc = section.AddToSection(
                [NXOpen.SelectionIntentRule(NXOpen.NXObject.Null)] if False else
                [NXOpen.CurveDumbRule(curve)],
                None, None, None, NXOpen.Point3d(0.0, 0.0, 0.0),
                NXOpen.Section.Mode.Create, False)
            builder.Section = section
            builder.Direction = part.Directions.CreateDirection(
                NXOpen.Point3d(0.0, 0.0, 0.0), NXOpen.Vector3d(0.0, 1.0, 0.0),
                NXOpen.SmartObject.UpdateOption.WithinModeling)
            builder.Limits.StartExtend.Value.SetFormula("0")
            builder.Limits.EndExtend.Value.SetFormula("40")
            builder.Commit()
            log("extrude committed")
        except Exception as error:
            log("extrude failed: %s" % error)
        finally:
            builder.Destroy()

        save = part.Save(NXOpen.BasePart.SaveComponents.FalseValue,
                         NXOpen.BasePart.CloseAfterSave.FalseValue)
        log("saved unsaved=%d modified=%s bodies=%d" % (
            save.NumberUnsavedParts, part.IsModified, len([b for b in part.Bodies])))
        save.Dispose()

        for body in part.Bodies:
            log("source body tag=%s kind=%s" % (body.Tag, body_kind(body.Tag)))

        hist = {}
        for tag in cycle(part):
            hist[type_of(tag)] = hist.get(type_of(tag), 0) + 1
        log("histogram=%s" % dict(sorted(hist.items())))

        tags = [t for t in cycle(part) if type_of(t)[0] in GEOMETRY]
        rc = export(out, tags)
        log("export sent=%d rc=%d %s exists=%s size=%s" % (
            len(tags), rc, message(rc) if rc else "", os.path.exists(out),
            os.path.getsize(out) if os.path.exists(out) else "-"))

        if os.path.exists(out):
            reopened, _ = session.Parts.OpenBaseDisplay(out)
            bodies = [b.Tag for b in reopened.Bodies]
            log("reopened bodies=%d curves=%d" % (len(bodies), len([c for c in reopened.Curves])))
            for tag in bodies:
                log("  out body tag=%s type=%s kind=%s" % (tag, type_of(tag), body_kind(tag)))
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe24.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
