"""Probe 2: find an object set that UF_PART_export_with_options accepts, and check
whether the exported part carries unsaved edits without touching the source file."""
import ctypes
import hashlib
import os
import traceback

import NXOpen
import NXOpen.Features
import NXOpen.GeometricUtilities

UF_PART_MAINTAIN_ALL_PARAMS = 2
UF_PART_COPY_EXP_DEEPLY = 0

uf = ctypes.CDLL("libufun.dll")
uf.UF_OBJ_cycle_all.restype = ctypes.c_uint
uf.UF_OBJ_cycle_all.argtypes = [ctypes.c_uint, ctypes.c_uint]
uf.UF_PART_export_with_options.restype = ctypes.c_int
uf.UF_PART_export_with_options.argtypes = [ctypes.c_char_p, ctypes.c_int,
                                           ctypes.POINTER(ctypes.c_uint), ctypes.c_void_p]
uf.UF_get_fail_message.restype = ctypes.c_int
uf.UF_get_fail_message.argtypes = [ctypes.c_int, ctypes.c_char_p]


class ExportOptions(ctypes.Structure):
    _fields_ = [("new_part", ctypes.c_int),
                ("params_mode", ctypes.c_int),
                ("expression_mode", ctypes.c_int)]


def message(code):
    buf = ctypes.create_string_buffer(133)
    uf.UF_get_fail_message(code, buf)
    return buf.value.decode("mbcs", "replace")


def digest(path):
    if not os.path.exists(path):
        return "missing"
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    st = os.stat(path)
    return "%s size=%d mtime=%d" % (h.hexdigest()[:16], st.st_size, int(st.st_mtime))


def block(part, size):
    b = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
    try:
        b.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        b.SetOriginAndLengths(NXOpen.Point3d(0.0, 0.0, 0.0), str(size), "20", "10")
        b.CommitFeature()
    finally:
        b.Destroy()


def cylinder(part):
    c = part.Features.CreateCylinderBuilder(NXOpen.Features.Feature.Null)
    try:
        c.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        c.Diameter.SetFormula("12")
        c.Height.SetFormula("40")
        c.Origin = NXOpen.Point3d(60.0, 0.0, 0.0)
        c.Direction = NXOpen.Vector3d(0.0, 0.0, 1.0)
        c.CommitFeature()
    finally:
        c.Destroy()


def cycle_all(part):
    tags, obj = [], 0
    while True:
        obj = uf.UF_OBJ_cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
        if obj == 0:
            return tags
        tags.append(obj)


def export(out_path, tags):
    if os.path.exists(out_path):
        os.remove(out_path)
    array = (ctypes.c_uint * len(tags))(*tags)
    options = ExportOptions(1, UF_PART_MAINTAIN_ALL_PARAMS, UF_PART_COPY_EXP_DEEPLY)
    return uf.UF_PART_export_with_options(out_path.encode("mbcs"), len(tags), array,
                                          ctypes.byref(options))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    os.makedirs(root, exist_ok=True)
    lines = []

    def log(text):
        lines.append(text)

    try:
        session = NXOpen.Session.GetSession()
        a_path = os.path.join(root, "a.prt")
        b_path = os.path.join(root, "b.prt")
        for p in (a_path, b_path):
            if os.path.exists(p):
                os.remove(p)

        a = session.Parts.NewDisplay(a_path, NXOpen.Part.Units.Millimeters)
        block(a, 25)
        a.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()

        b = session.Parts.NewDisplay(b_path, NXOpen.Part.Units.Millimeters)
        block(b, 50)
        b.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()

        cylinder(a)
        cylinder(b)
        log("display=%s work=%s parts=%d modified a=%s b=%s" % (
            os.path.basename(session.Parts.Display.FullPath),
            os.path.basename(session.Parts.Work.FullPath),
            len([x for x in session.Parts]), a.IsModified, b.IsModified))

        a_before, b_before = digest(a_path), digest(b_path)
        a_bodies = [x.Tag for x in a.Bodies]
        b_bodies = [x.Tag for x in b.Bodies]
        log("a bodies=%d all=%d ; b bodies=%d all=%d" % (
            len(a_bodies), len(cycle_all(a)), len(b_bodies), len(cycle_all(b))))

        out = os.path.join(root, "a_bodies.prt")
        rc = export(out, a_bodies)
        log("export a/bodies rc=%d %s exists=%s" % (rc, message(rc) if rc else "", os.path.exists(out)))

        out2 = os.path.join(root, "b_bodies.prt")
        rc2 = export(out2, b_bodies)
        log("export b/bodies(not display) rc=%d %s exists=%s" % (
            rc2, message(rc2) if rc2 else "", os.path.exists(out2)))

        out3 = os.path.join(root, "a_all.prt")
        rc3 = export(out3, cycle_all(a))
        log("export a/all rc=%d %s exists=%s" % (rc3, message(rc3) if rc3 else "", os.path.exists(out3)))

        log("a source unchanged=%s b source unchanged=%s modified a=%s b=%s" % (
            a_before == digest(a_path), b_before == digest(b_path), a.IsModified, b.IsModified))
        log("session parts after export=%d display=%s work=%s" % (
            len([x for x in session.Parts]), os.path.basename(session.Parts.Display.FullPath),
            os.path.basename(session.Parts.Work.FullPath)))
    except Exception:
        lines.append(traceback.format_exc())
    with open(os.path.join(root, "probe2.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
