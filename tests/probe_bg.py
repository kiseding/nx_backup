"""Probe 4: export a background part (loaded but neither display nor work part).

NX is driven by two parts: x gets the unsaved edit, then y is made the display/work part.
The export call must still pull x's in-memory state without touching x on disk.
"""
import ctypes
import hashlib
import os
import traceback

import NXOpen
import NXOpen.Features
import NXOpen.GeometricUtilities

uf = ctypes.CDLL("libufun.dll")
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


def digest(path):
    if not os.path.exists(path):
        return "missing"
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    st = os.stat(path)
    return "%s size=%d mtime=%d" % (h.hexdigest()[:16], st.st_size, int(st.st_mtime))


def block(part, size, x):
    b = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
    try:
        b.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        b.SetOriginAndLengths(NXOpen.Point3d(x, 0.0, 0.0), str(size), "20", "10")
        b.CommitFeature()
    finally:
        b.Destroy()


def export(out_path, tags):
    if os.path.exists(out_path):
        os.remove(out_path)
    array = (ctypes.c_uint * len(tags))(*tags)
    options = ExportOptions(1, 2, 0)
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
        x_path = os.path.join(root, "bg_x.prt")
        y_path = os.path.join(root, "bg_y.prt")
        out = os.path.join(root, "bg_x_export.prt")
        for p in (x_path, y_path):
            if os.path.exists(p):
                os.remove(p)

        x = session.Parts.NewDisplay(x_path, NXOpen.Part.Units.Millimeters)
        block(x, 25, 0.0)
        x.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
        block(x, 40, 100.0)
        bodies = [b.Tag for b in x.Bodies]
        log("x modified=%s bodies=%d" % (x.IsModified, len(bodies)))
        before = digest(x_path)

        session.Parts.NewDisplay(y_path, NXOpen.Part.Units.Millimeters)
        log("now display=%s work=%s parts=%d" % (
            os.path.basename(session.Parts.Display.FullPath),
            os.path.basename(session.Parts.Work.FullPath), len([p for p in session.Parts])))

        rc = export(out, bodies)
        log("export background rc=%d msg=%s exists=%s size=%s" % (
            rc, message(rc) if rc else "", os.path.exists(out),
            os.path.getsize(out) if os.path.exists(out) else 0))
        log("x unchanged=%s x modified=%s parts=%d display=%s work=%s" % (
            before == digest(x_path), x.IsModified, len([p for p in session.Parts]),
            os.path.basename(session.Parts.Display.FullPath),
            os.path.basename(session.Parts.Work.FullPath)))
    except Exception:
        lines.append(traceback.format_exc())

    with open(os.path.join(root, "probe4.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
