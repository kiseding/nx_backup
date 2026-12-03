"""Probe 3: one clean scenario per NX process.

CASE=export   build a part, save it, add an unsaved second body, export all bodies.
CASE=verify   reopen the exported part and count bodies.
"""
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
    options = ExportOptions(1, UF_PART_MAINTAIN_ALL_PARAMS, UF_PART_COPY_EXP_DEEPLY)
    return uf.UF_PART_export_with_options(out_path.encode("mbcs"), len(tags), array,
                                          ctypes.byref(options))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    case = os.environ.get("CASE", "export")
    os.makedirs(root, exist_ok=True)
    lines = []

    def log(text):
        lines.append(text)

    try:
        session = NXOpen.Session.GetSession()
        src = os.path.join(root, "one.prt")
        out = os.path.join(root, "one_export.prt")
        if case == "verify":
            part, status = session.Parts.OpenBaseDisplay(out)
            bodies = [x for x in part.Bodies]
            log("output bodies=%d" % len(bodies))
            for body in bodies:
                log("  body %s owner=%s features_in_part=%d" % (
                    body.JournalIdentifier, body.OwningPart.FullPath.split("\\")[-1],
                    len([f for f in part.Features])))
            log("  feature names=%s" % ",".join(f.Name for f in part.Features))
            log("output features=%d expressions=%d" % (
                len([f for f in part.Features]), len([e for e in part.Expressions])))
        else:
            if os.path.exists(src):
                os.remove(src)
            part = session.Parts.NewDisplay(src, NXOpen.Part.Units.Millimeters)
            block(part, 25, 0.0)
            part.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
            log("after save: modified=%s bodies=%d" % (part.IsModified, len([x for x in part.Bodies])))
            block(part, 40, 100.0)                      # unsaved edit: second body
            bodies = [x.Tag for x in part.Bodies]
            log("unsaved: modified=%s bodies=%d parts_in_session=%d" % (
                part.IsModified, len(bodies), len([x for x in session.Parts])))
            before = digest(src)
            rc = export(out, bodies)
            log("export bodies=%d rc=%d msg=%s exists=%s size=%s" % (
                len(bodies), rc, message(rc) if rc else "", os.path.exists(out),
                os.path.getsize(out) if os.path.exists(out) else 0))
            log("source unchanged=%s modified=%s parts_in_session=%d display=%s work=%s" % (
                before == digest(src), part.IsModified, len([x for x in session.Parts]),
                os.path.basename(session.Parts.Display.FullPath),
                os.path.basename(session.Parts.Work.FullPath)))
    except Exception:
        lines.append(traceback.format_exc())

    with open(os.path.join(root, "probe3_%s.log" % case), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
