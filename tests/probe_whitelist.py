"""Probe 23: which extra geometry types can join the whitelist without breaking the export?

The add-on forwards only 2,3,5,6,9,70. Everything else is dropped *before* the export,
which is the only way a backup can really lose content (probe19 proved blank/layer survive).

Candidates, one per case, always exported into a brand-new file name so a loaded
destination can never produce a misleading 640004:

  facet   a faceted (JT/STL style) body, type 139/0
  facetf  a facet face, type 139/4     -> expected to be "referenced", must stay out
  face    a solid face, type 70/2      -> expected to be "referenced", must stay out
  edge    a solid edge, type 70/3      -> expected to be "referenced", must stay out
  bsrf    a b-surface face, type 43    -> legacy free surface
  all     everything at once, to see the combined effect
"""
import ctypes
import os
import traceback

import NXOpen
import NXOpen.Features
import NXOpen.GeometricUtilities

BASE = (2, 3, 5, 6, 9, 70)

uf = ctypes.CDLL("libufun.dll")
for name, restype, argtypes in [
    ("UF_OBJ_cycle_all", ctypes.c_uint, [ctypes.c_uint, ctypes.c_uint]),
    ("UF_OBJ_ask_type_and_subtype", ctypes.c_int,
     [ctypes.c_uint, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]),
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
        b.CommitFeature()
    finally:
        b.Destroy()


def export(out, tags):
    if os.path.exists(out):
        os.remove(out)
    array = (ctypes.c_uint * len(tags))(*tags) if tags else None
    options = ExportOptions(1, 2, 0)
    rc = uf.UF_PART_export_with_options(out.encode("mbcs"), len(tags), array, ctypes.byref(options))
    return rc


def main():
    root = os.environ["NXPARTBACKUP_PROBE"]
    case = os.environ.get("CASE", "face")
    lines = []

    def log(text):
        lines.append(text)

    try:
        session = NXOpen.Session.GetSession()
        src = os.path.join(root, "w_%s.prt" % case)
        for path in [src] + [os.path.join(root, "w_%s_%d.prt" % (case, i)) for i in range(4)]:
            if os.path.exists(path):
                os.remove(path)
        part = session.Parts.NewDisplay(src, NXOpen.Part.Units.Millimeters)
        block(part, 20, 0.0)

        if case == "facet":
            # A faceted body is what an imported STL/JT collapses to. NXOpen has no
            # portable builder for it, so reuse the block's own tessellation if possible.
            log("facet bodies in part=%d" % len([b for b in part.Bodies]))
            try:
                body = part.Bodies[0]
                facet = body.CreateFacetedBody() if hasattr(body, "CreateFacetedBody") else None
                log("CreateFacetedBody -> %s" % facet)
            except Exception as error:
                log("no facet body builder: %s" % error)
        elif case == "bsrf":
            # Legacy b-surface: an unparameterised sheet built from four boundary curves.
            curves = [
                part.Curves.CreateLine(NXOpen.Point3d(0.0, 100.0, 0.0), NXOpen.Point3d(40.0, 100.0, 0.0)),
                part.Curves.CreateLine(NXOpen.Point3d(40.0, 100.0, 0.0), NXOpen.Point3d(40.0, 140.0, 0.0)),
                part.Curves.CreateLine(NXOpen.Point3d(40.0, 140.0, 0.0), NXOpen.Point3d(0.0, 140.0, 0.0)),
                part.Curves.CreateLine(NXOpen.Point3d(0.0, 140.0, 0.0), NXOpen.Point3d(0.0, 100.0, 0.0)),
            ]
            log("boundary curves=%s" % [c.Tag for c in curves])

        save = part.Save(NXOpen.BasePart.SaveComponents.FalseValue,
                         NXOpen.BasePart.CloseAfterSave.FalseValue)
        log("saved unsaved=%d" % save.NumberUnsavedParts)
        save.Dispose()

        hist = {}
        for tag in cycle(part):
            hist[type_of(tag)] = hist.get(type_of(tag), 0) + 1
        hist = dict(sorted(hist.items()))
        log("histogram=%s" % hist)

        # Try each candidate group in its own output file.
        groups = [("base", set(BASE))]
        if case == "facet":
            groups.append(("facet-body", set(BASE) | {(139, 0) and 139}))
            groups.append(("facet-all", set(BASE) | {139}))
        if case == "face":
            groups.append(("with-face", set(BASE) | {70}))
        if case in ("face", "edge"):
            groups.append(("with-edge", set(BASE) | {70}))
        if case in ("face", "edge", "bsrf", "all"):
            groups.append(("with-43", set(BASE) | {43}))
            groups.append(("with-139", set(BASE) | {139}))

        for index, (label, types) in enumerate(groups):
            tags = []
            for tag in cycle(part):
                t, s = type_of(tag)
                if t not in types:
                    continue
                if t == 70 and s != 0:
                    # keep faces/edges only when the label explicitly asks for them
                    if label not in ("with-face", "with-edge"):
                        continue
                if t == 139 and s > 3:
                    continue
                tags.append(tag)
            out = os.path.join(root, "w_%s_%d.prt" % (case, index))
            rc = export(out, tags)
            log("%-12s types=%s sent=%d rc=%d %s exists=%s" % (
                label, sorted(types), len(tags), rc, message(rc) if rc else "",
                os.path.exists(out)))
    except Exception:
        log(traceback.format_exc())

    with open(os.path.join(root, "probe23_%s.log" % case), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
