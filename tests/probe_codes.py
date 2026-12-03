"""Decode NX status codes returned by UF_PART_export_with_options."""
import ctypes
import os

uf = ctypes.CDLL("libufun.dll")
uf.UF_get_fail_message.restype = ctypes.c_int
uf.UF_get_fail_message.argtypes = [ctypes.c_int, ctypes.c_char_p]

root = os.environ["NXPARTBACKUP_PROBE"]
lines = []
for code in (580079, 580100, 0, 670001, 670002, 1050001):
    buf = ctypes.create_string_buffer(133)
    rc = uf.UF_get_fail_message(code, buf)
    lines.append("%d rc=%d msg=%r" % (code, rc, buf.value.decode("mbcs", "replace")))
with open(os.path.join(root, "codes.log"), "w", encoding="utf-8") as f:
    f.write("\n".join(lines))
