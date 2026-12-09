#!/usr/bin/env python3
"""Write the agent's SetupComplete.cmd to a path, from the ONE definition in strip-anykey.py.

    emit-setup-complete.py <out.cmd>

WHY THIS EXISTS: the client media carry `sources/$OEM$/$$/Setup/Scripts/SetupComplete.cmd` (written by
strip-anykey). A disk built with `dism /Apply-Image` has no Setup to copy `$OEM$`, so the SAME bytes are
placed at `C:\\Windows\\Setup\\Scripts\\SetupComplete.cmd` and fired by a first-boot RunOnce (see
build-disk.ps1). One definition, so a change to the agent installer cannot drift between the two paths.
"""
import importlib.util
import pathlib
import sys

spec = importlib.util.spec_from_file_location(
    "strip_anykey", str(pathlib.Path(__file__).resolve().parent / "strip-anykey.py"))
sa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sa)

if len(sys.argv) != 2:
    sys.exit("usage: emit-setup-complete.py <out.cmd>")
out = pathlib.Path(sys.argv[1])
out.write_bytes(sa.SETUP_COMPLETE.replace("\n", "\r\n").encode("ascii"))
print("wrote %s (%d bytes)" % (out, out.stat().st_size))
