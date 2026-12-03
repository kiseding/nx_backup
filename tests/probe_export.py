"""Probe: does UF_PART_export_with_options carry unsaved edits, and does it touch the source?

Runs inside NX via run_journal.exe. Uses ctypes against libufun.dll so the call is
byte-for-byte the same as the add-on will make.
"""
import ctypes
import hashlib
import os
import traceback

import NXOpen
import NXOpen.Features
import NXOpen.GeometricUtilities

UF_PART_MAINTAIN_ALL_PARAMS = 2   # 保留所有参数
UF_PART_COPY_EXP_DEEPLY = 0       # 复制被引用项

uf = ctypes.CDLL("libufun.dll")
uf.UF_OBJ_cycle_all.restype = ctypes.c_uint
uf.UF_OBJ_cycle_all.argtypes = [ctypes.c_uint, ctypes.c_uint]
uf.UF_PART_export_with_options.restype = ctypes.c_int
uf.UF_PART_export_with_options.argtypes = [ctypes.c_char_p, ctypes.c_int,
                                           ctypes.POINTER(ctypes.c_uint), ctypes.c_void_p]


class ExportOptions(ctypes.Structure):
    _fields_ = [("new_part", ctypes.c_int),
                ("params_mode", ctypes.c_int),
                ("expression_mode", ctypes.c_int)]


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


def all_tags(part):
    tags = []
    obj = 0
    while True:
        obj = uf.UF_OBJ_cycle_all(ctypes.c_uint(part.Tag), ctypes.c_uint(obj))
        if obj == 0:
            break
        tags.append(obj)
    return tags


def export(part, out_path, log):
    tags = all_tags(part)
    array = (ctypes.c_uint * len(tags))(*tags)
    options = ExportOptions(1, UF_PART_MAINTAIN_ALL_PARAMS, UF_PART_COPY_EXP_DEEPLY)
    rc = uf.UF_PART_export_with_options(out_path.encode("mbcs"), len(tags), array,
                                        ctypes.byref(options))
    log("  objects=%d rc=%d exists=%s" % (len(tags), rc, os.path.exists(out_path)))
    return rc


def bodies(path):
    session = NXOpen.Session.GetSession()
    part, status = session.Parts.OpenBaseDisplay(path)
    count = len([x for x in part.Bodies])
    session.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
    return count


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
        a_out = os.path.join(root, "a_export.prt")
        b_out = os.path.join(root, "b_export.prt")
        for p in (a_path, b_path, a_out, b_out):
            if os.path.exists(p):
                os.remove(p)

        a = session.Parts.NewDisplay(a_path, NXOpen.Part.Units.Millimeters)
        block(a, 25)
        save = a.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue)
        save.Dispose()

        b = session.Parts.NewDisplay(b_path, NXOpen.Part.Units.Millimeters)
        block(b, 50)
        save = b.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue)
        save.Dispose()

        # Both parts now hold unsaved edits.
        cylinder(a)
        cylinder(b)
        log("case A: display=A modified_a=%s modified_b=%s" % (a.IsModified, b.IsModified))
        log("  display=%s work=%s parts=%d" % (session.Parts.Display.FullPath, session.Parts.Work.FullPath,
                                               len([x for x in session.Parts])))
        before_a = digest(a_path)
        before_b = digest(b_path)

        log("case A export (display part):")
        rc_a = export(a, a_out, log)
        after_a = digest(a_path)
        log("  source file unchanged=%s" % (before_a == after_a))
        log("  modified_a_after_export=%s display=%s work=%s parts=%d" % (
            a.IsModified, session.Parts.Display.FullPath, session.Parts.Work.FullPath,
            len([x for x in session.Parts])))

        log("case B export (loaded but NOT display part):")
        rc_b = export(b, b_out, log)
        after_b = digest(b_path)
        log("  source file unchanged=%s modified_b_after_export=%s" % (before_b == after_b, b.IsModified))

        # Undo still possible? Record the mark count before/after export by asking the session.

        log("case A output bodies=%d (expect 2: block + unsaved cylinder)" % bodies(a_out))
        log("case B output bodies=%d (expect 2)" % bodies(b_out))
        log("RESULT rc_a=%d rc_b=%d" % (rc_a, rc_b))
    except Exception:
        lines.append(traceback.format_exc())
        with open(os.path.join(root, "probe.log"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        raise

    with open(os.path.join(root, "probe.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
