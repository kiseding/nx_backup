"""Probe 13: end-to-end shape of the add-on, driven the way the DLL drives NX.

For each part in the session: gather the same geometry tags the add-on gathers,
export to <stem>_bak.prt in a dated batch folder, then report for every part
whether the source file changed, whether it stayed modified, and whether the
display/work part moved. The add-on's own assumptions are checked here before
the same sequence runs inside the DLL.
"""
import ctypes
import hashlib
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
uf.UF_PART_ask_display_part.restype = ctypes.c_uint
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
    return "%s|%d|%d" % (h.hexdigest()[:16], st.st_size, int(st.st_mtime))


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


def export(out, tags):
    array = (ctypes.c_uint * len(tags))(*tags)
    options = ExportOptions(1, 2, 0)
    return uf.UF_PART_export_with_options(out.encode("mbcs"), len(tags), array, ctypes.byref(options))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(str(text))

    try:
        session = NXOpen.Session.GetSession()
        batch = os.path.join(root, "batch", "2026-12-03", "0215-300")
        os.makedirs(batch, exist_ok=True)
        for f in os.listdir(batch):
            os.remove(os.path.join(batch, f))

        # Two parts: one clean on disk, one with unsaved edits. Both stay loaded.
        parts = []
        for name, extra in (("asm_a", False), ("asm_b", True)):
            path = os.path.join(root, name + ".prt")
            if os.path.exists(path):
                os.remove(path)
            p = session.Parts.NewDisplay(path, NXOpen.Part.Units.Millimeters)
            b = p.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
            b.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
            b.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
            b.SetOriginAndLengths(NXOpen.Point3d(0.0, 0.0, 0.0), "30", "30", "30")
            b.Commit()
            b.Destroy()
            p.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
            if extra:
                b = p.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
                b.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
                b.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
                b.SetOriginAndLengths(NXOpen.Point3d(100.0, 0.0, 0.0), "20", "20", "20")
                b.Commit()
                b.Destroy()
            parts.append(p)

        session.Parts.SetDisplay(parts[1], False, True)
        display_tag = uf.UF_PART_ask_display_part()
        log("display=%s work=%s parts=%d" % (
            session.Parts.Display.FullPath.split("\\")[-1],
            session.Parts.Work.FullPath.split("\\")[-1], len(list(session.Parts))))

        before = {p.FullPath: (digest(p.FullPath), p.IsModified) for p in parts}
        for p in parts:
            log("before %s modified=%s digest=%s" % (
                os.path.basename(p.FullPath), p.IsModified, before[p.FullPath][0]))

        # The add-on's loop: one part per pass, destination deleted first.
        # Export everything first: opening an export to inspect it would move the display part,
        # which is the very thing this probe is checking stays put.
        results = []
        for p in parts:
            tags = geometry(p)
            target = os.path.join(batch, os.path.basename(p.FullPath)[:-4] + "_bak.prt")
            if os.path.exists(target):
                os.remove(target)
            rc = export(target, tags)
            exists = os.path.exists(target)
            results.append((os.path.basename(p.FullPath), len(tags), rc, exists,
                            os.path.getsize(target) if exists else 0))
            log("export %s objects=%d rc=%d %s exists=%s size=%d display_after=%s" % (
                results[-1][0], len(tags), rc, message(rc) if rc else "", exists,
                results[-1][4],
                session.Parts.Display.FullPath.split("\\")[-1] if session.Parts.Display else "NONE"))

        for name, tags, rc, exists, size in results:
            if not exists:
                continue
            opened, _ = session.Parts.OpenBaseDisplay(os.path.join(batch, name[:-4] + "_bak.prt"))
            log("verify %s bodies=%d" % (name, len(list(opened.Bodies))))
            opened.Close(NXOpen.BasePart.CloseWholeTree.TrueValue,
                         NXOpen.BasePart.CloseModified.CloseModified, None)

        for p in parts:
            was_digest, was_modified = before[p.FullPath]
            log("after %s unchanged=%s modified=%s->%s now=%s" % (
                os.path.basename(p.FullPath), digest(p.FullPath) == was_digest,
                was_modified, p.IsModified, p.IsModified))
        log("display now=%s display_stable=%s" % (
            session.Parts.Display.FullPath.split("\\")[-1] if session.Parts.Display else "NONE",
            uf.UF_PART_ask_display_part() == display_tag))
        log("batch files=%s" % ",".join(sorted(os.listdir(batch))))
    except Exception:
        lines.append(traceback.format_exc())

    with open(os.path.join(root, "probe13.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
