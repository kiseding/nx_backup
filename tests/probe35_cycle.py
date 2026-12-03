"""Probe 35: which step makes UF_OBJ_cycle_all return nothing?

probe34 cycled 107 objects on tag 37957 without touching the display part. probe33 opens a second
part, calls SetDisplay, and then cycles zero. This narrows it to the exact call, so the timing
probe can gather the same object list the real plug-in does.
"""
import ctypes
import os
import shutil

import NXOpen

uf = ctypes.CDLL("libufun.dll")
uf.UF_initialize.restype = ctypes.c_int
uf.UF_OBJ_cycle_all.restype = ctypes.c_uint
uf.UF_OBJ_cycle_all.argtypes = [ctypes.c_uint, ctypes.c_uint]
uf.UF_OBJ_ask_type_and_subtype.restype = ctypes.c_int
uf.UF_OBJ_ask_type_and_subtype.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_int),
                                           ctypes.POINTER(ctypes.c_int)]
uf.UF_OBJ_ask_status.restype = ctypes.c_int
uf.UF_OBJ_ask_status.argtypes = [ctypes.c_uint]
uf.UF_PART_ask_display_part.restype = ctypes.c_uint
uf.UF_PART_set_display_part.restype = ctypes.c_int
uf.UF_PART_set_display_part.argtypes = [ctypes.c_uint]


def cycle(part_tag):
    raw = []
    obj = 0
    while True:
        obj = uf.UF_OBJ_cycle_all(part_tag, obj)
        if not obj:
            break
        kind = ctypes.c_int(0)
        subtype = ctypes.c_int(0)
        rc = uf.UF_OBJ_ask_type_and_subtype(obj, ctypes.byref(kind), ctypes.byref(subtype))
        raw.append((obj, rc, kind.value, subtype.value, uf.UF_OBJ_ask_status(obj)))
    return raw


def main():
    root = os.environ["NXPARTBACKUP_FIXTURES"]
    work = os.path.join(root, "perf35")
    if os.path.isdir(work):
        shutil.rmtree(work)
    os.makedirs(work)
    out = []
    session = NXOpen.Session.GetSession()
    try:
        parts = []
        for name in ("plate.prt", "other.prt"):
            dst = os.path.join(work, name)
            shutil.copyfile(os.path.join(root, name), dst)
            opened = session.Parts.OpenBaseDisplay(dst)
            parts.append(opened[0] if isinstance(opened, tuple) else opened)

        out.append("UF_initialize rc = %d" % uf.UF_initialize())

        # 1. second part is the display part right now; cycle it with no SetDisplay at all.
        out.append("display now = %r" % uf.UF_PART_ask_display_part())
        for index, part in enumerate(parts):
            raw = cycle(part.Tag)
            out.append("no SetDisplay, part %d tag=%r: cycled %d" % (index, part.Tag, len(raw)))
            out.append("    first 3 = %r" % (raw[:3],))

        # 2. now switch the display part the way the add-on does, then cycle both again.
        session.Parts.SetDisplay(parts[0], False, True)
        out.append("after SetDisplay(0): display = %r" % uf.UF_PART_ask_display_part())
        for index, part in enumerate(parts):
            raw = cycle(part.Tag)
            out.append("with SetDisplay, part %d tag=%r: cycled %d" % (index, part.Tag, len(raw)))
            out.append("    first 3 = %r" % (raw[:3],))

        # 3. UF_PART_set_display_part instead of the NXOpen call.
        uf.UF_PART_set_display_part(parts[1].Tag)
        out.append("after UF set_display(1): display = %r" % uf.UF_PART_ask_display_part())
        raw = cycle(parts[1].Tag)
        out.append("UF set_display, part 1: cycled %d, first 3 = %r" % (len(raw), raw[:3]))

        # 4. Status histogram. probe35 showed every object reporting 2, which the header calls
        #    CONDEMNED - either the probe reads it wrong or run_journal really reports it that way.
        histogram = {}
        for entry in raw:
            histogram[entry[4]] = histogram.get(entry[4], 0) + 1
        out.append("status histogram (raw cycle) = %r" % (histogram,))

        # 5. Can the cycled tags be exported at all, with and without the status filter?
        class ExportOptions(ctypes.Structure):
            _fields_ = [("new_part", ctypes.c_int), ("params_mode", ctypes.c_int),
                        ("expression_mode", ctypes.c_int)]

        uf.UF_PART_export_with_options.restype = ctypes.c_int
        uf.UF_PART_export_with_options.argtypes = [ctypes.c_char_p, ctypes.c_int,
                                                   ctypes.POINTER(ctypes.c_uint), ctypes.c_void_p]
        uf.UF_get_fail_message.restype = ctypes.c_int
        uf.UF_get_fail_message.argtypes = [ctypes.c_int, ctypes.c_char_p]

        def fail_text(code):
            buf = ctypes.create_string_buffer(133)
            uf.UF_get_fail_message(code, buf)
            return buf.value.decode("mbcs", "replace")

        def try_export(tags, label):
            target = os.path.join(work, "t_%s.prt" % label)
            if os.path.exists(target):
                os.remove(target)
            array = (ctypes.c_uint * len(tags))(*tags)
            options = ExportOptions(1, 2, 0)
            rc = uf.UF_PART_export_with_options(target.encode("mbcs"), len(tags), array,
                                                ctypes.byref(options))
            size = os.path.getsize(target) if os.path.exists(target) else 0
            out.append("export %-12s n=%-4d rc=%d size=%d %s"
                       % (label, len(tags), rc, size, fail_text(rc) if rc else ""))

        alive_only = [e[0] for e in raw if e[4] == 3]
        not_deleted = [e[0] for e in raw if e[4] != 0]
        try_export(alive_only, "alive3")
        try_export(not_deleted, "nondeleted")

        session.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
    except Exception:
        import traceback
        out.append(traceback.format_exc())
    finally:
        with open(os.path.join(root, "perf35.log"), "w", encoding="utf-8") as handle:
            handle.write("\n".join(out) + "\n")


main()
