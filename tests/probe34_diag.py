"""Small diagnostic: why did the walk return nothing for a part opened from disk?"""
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
uf.UF_PART_ask_display_part.restype = ctypes.c_uint
uf.UF_PART_is_loaded.restype = ctypes.c_int
uf.UF_PART_is_loaded.argtypes = [ctypes.c_char_p]


class ExportOptions(ctypes.Structure):
    _fields_ = [("new_part", ctypes.c_int), ("params_mode", ctypes.c_int),
                ("expression_mode", ctypes.c_int)]


uf.UF_PART_export_with_options.restype = ctypes.c_int
uf.UF_PART_export_with_options.argtypes = [ctypes.c_char_p, ctypes.c_int,
                                           ctypes.POINTER(ctypes.c_uint), ctypes.c_void_p]
uf.UF_get_fail_message.restype = ctypes.c_int
uf.UF_get_fail_message.argtypes = [ctypes.c_int, ctypes.c_char_p]


def message(code):
    buf = ctypes.create_string_buffer(133)
    uf.UF_get_fail_message(code, buf)
    return buf.value.decode("mbcs", "replace")


root = os.environ["NXPARTBACKUP_FIXTURES"]
session = NXOpen.Session.GetSession()
out = []

src = os.path.join(root, "plate.prt")
dst = os.path.join(root, "diag_plate.prt")
if os.path.exists(dst):
    os.remove(dst)
shutil.copyfile(src, dst)

opened = session.Parts.OpenBaseDisplay(dst)
part = opened[0] if isinstance(opened, tuple) else opened
out.append("opened tag=%r is_loaded=%d" % (part.Tag, uf.UF_PART_is_loaded(dst.encode("mbcs"))))
out.append("bodies via NXOpen = %d" % len(list(part.Bodies)))
out.append("curves via NXOpen = %d" % len(list(part.Curves)))

# Tags straight from NXOpen for a reliable comparison against the cycle.
body_tags = [b.Tag for b in part.Bodies]
out.append("body tags = %r" % (body_tags,))

out.append("UF_initialize rc = %d" % uf.UF_initialize())
out.append("display part = %r" % uf.UF_PART_ask_display_part())

cycled = []
obj = 0
while True:
    obj = uf.UF_OBJ_cycle_all(part.Tag, obj)
    if not obj:
        break
    kind = ctypes.c_int(0)
    subtype = ctypes.c_int(0)
    uf.UF_OBJ_ask_type_and_subtype(obj, ctypes.byref(kind), ctypes.byref(subtype))
    cycled.append((obj, kind.value, subtype.value))
out.append("cycled %d objects, first 5: %r" % (len(cycled), cycled[:5]))

# Try the export with the NXOpen-provided body tags rather than the cycle.
target = os.path.join(root, "diag_export.prt")
if os.path.exists(target):
    os.remove(target)
if body_tags:
    arr = (ctypes.c_uint * len(body_tags))(*body_tags)
    opts = ExportOptions(1, 2, 0)
    rc = uf.UF_PART_export_with_options(target.encode("mbcs"), len(body_tags), arr,
                                        ctypes.byref(opts))
    out.append("export with %d body tags rc=%d %s" % (len(body_tags), rc, message(rc) if rc else ""))
    out.append("target exists = %s size=%s" % (os.path.exists(target),
                                               os.path.getsize(target) if os.path.exists(target) else 0))

with open(os.path.join(root, "diag.log"), "w", encoding="utf-8") as handle:
    handle.write("\n".join(out) + "\n")
