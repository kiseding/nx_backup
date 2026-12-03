"""Probe 16: isolate why a solid-only part fails to export (rc=65) while curves succeed.

Suspicion: the stage order in probe15 left the *previous* part's objects in the session,
or the blocks were built with an unusual history. This probe keeps one part per process
by exporting immediately after saving, and tests three solid shapes separately:

  one    a single block, nothing hidden
  blank  one visible block + one blanked block
  layer  one visible block + one block on a hidden layer
"""
import ctypes
import os
import traceback

import NXOpen
import NXOpen.Features
import NXOpen.GeometricUtilities

CURRENT_FILTER = (2, 3, 5, 6, 9, 70)
UF_LAYER_INACTIVE_LAYER = 4

uf = ctypes.CDLL("libufun.dll")
for name, restype, argtypes in [
    ("UF_OBJ_cycle_all", ctypes.c_uint, [ctypes.c_uint, ctypes.c_uint]),
    ("UF_OBJ_ask_type_and_subtype", ctypes.c_int,
     [ctypes.c_uint, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]),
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
    options = ExportOptions(1, 2, 0)
    return uf.UF_PART_export_with_options(out.encode("mbcs"), len(tags), array, ctypes.byref(options))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    case = os.environ.get("CASE", "one")
    lines = []

    def log(text):
        lines.append(text)

    try:
        session = NXOpen.Session.GetSession()
        src = os.path.join(root, "s_%s.prt" % case)
        out = os.path.join(root, "s_%s_bak.prt" % case)
        for path in (src, out):
            if os.path.exists(path):
                os.remove(path)
        part = session.Parts.NewDisplay(src, NXOpen.Part.Units.Millimeters)
        log("new part display=%s" % os.path.basename(session.Parts.Display.FullPath))
        block(part, 20, 0.0)
        if case == "blank":
            hidden = block(part, 20, 50.0)
            log("blank rc=%d" % uf.UF_OBJ_set_blank_status(ctypes.c_uint(hidden.Tag), 1))
        elif case == "layer":
            layered = block(part, 20, 50.0)
            log("set piece layer rc=%d" % uf.UF_OBJ_set_layer(ctypes.c_uint(layered.Tag), 20))
            log("hide layer 20 rc=%d" % uf.UF_LAYER_set_status(20, UF_LAYER_INACTIVE_LAYER))
        save = part.Save(NXOpen.BasePart.SaveComponents.FalseValue,
                         NXOpen.BasePart.CloseAfterSave.FalseValue)
        log("saved unsaved=%d modified=%s" % (save.NumberUnsavedParts, part.IsModified))
        save.Dispose()

        geo = [t for t in cycle(part) if type_of(t)[0] in CURRENT_FILTER]
        bodies = [t for t in geo if type_of(t) == (70, 0)]
        log("cycle=%d geometry=%d solid bodies=%d" % (len(cycle(part)), len(geo), len(bodies)))

        for label, tags in (("bodies-only", bodies), ("all-geometry", geo),
                            ("everything", cycle(part))):
            rc = export(out, tags)
            log("export %-12s sent=%d rc=%d %s exists=%s size=%s" % (
                label, len(tags), rc, message(rc) if rc else "", os.path.exists(out),
                os.path.getsize(out) if os.path.exists(out) else "-"))
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe16_%s.log" % case), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
