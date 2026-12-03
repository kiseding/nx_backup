"""Probe 11: with 部件规格 = 新的 (new_part = TRUE), confirm the export keeps the
feature tree (保留所有参数), and check what happens when the destination folder
does not exist yet - i.e. whether the tool has to create the folder first.
"""
import ctypes
import os
import shutil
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


def export(out, tags):
    array = (ctypes.c_uint * len(tags))(*tags)
    options = ExportOptions(1, 2, 0)   # 新的 / 保留所有参数 / 复制被引用项
    return uf.UF_PART_export_with_options(out.encode("mbcs"), len(tags), array, ctypes.byref(options))


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    lines = []

    def log(text):
        lines.append(str(text))

    try:
        session = NXOpen.Session.GetSession()

        source = os.path.join(root, "param.prt")
        if os.path.exists(source):
            os.remove(source)
        part = session.Parts.NewDisplay(source, NXOpen.Part.Units.Millimeters)
        builder = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
        builder.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
        builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
        builder.SetOriginAndLengths(NXOpen.Point3d(0.0, 0.0, 0.0), "40.5", "30.25", "20")
        builder.Commit()
        builder.Destroy()
        builder = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
        builder.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
        builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Unite
        builder.SetOriginAndLengths(NXOpen.Point3d(0.0, 0.0, 20.0), "40.5", "30.25", "10")
        builder.Commit()
        builder.Destroy()
        part.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue).Dispose()
        log("source features=%s exprs=%d" % (
            ",".join(f.Name for f in list(part.Features)), len(list(part.Expressions))))
        tags = geometry(part)

        # 1) destination folder missing entirely
        deep = os.path.join(root, "made", "2026-12-03")
        if os.path.isdir(os.path.join(root, "made")):
            shutil.rmtree(os.path.join(root, "made"))
        target = os.path.join(deep, "param_bak.prt")
        rc = export(target, tags)
        log("missing folder rc=%d %s exists=%s" % (
            rc, message(rc) if rc else "", os.path.exists(target)))

        # 2) destination folder present, file absent
        os.makedirs(deep, exist_ok=True)
        rc = export(target, tags)
        log("folder present rc=%d %s exists=%s size=%d" % (
            rc, message(rc) if rc else "", os.path.exists(target),
            os.path.getsize(target) if os.path.exists(target) else 0))

        if os.path.exists(target):
            reopened, _ = session.Parts.OpenBaseDisplay(target)
            log("reopened features=%s exprs=%d bodies=%d" % (
                ",".join(f.Name for f in list(reopened.Features)),
                len(list(reopened.Expressions)), len(list(reopened.Bodies))))
    except Exception:
        lines.append(traceback.format_exc())

    with open(os.path.join(root, "probe11.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
