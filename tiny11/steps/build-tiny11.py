#!/usr/bin/env python3
"""The `tiny11` profile: the reversible-ish build (Windows Update, Defender, WinRE and the component
store all stay; Appx, Edge, OneDrive and the sponsored/OOBE registry go).

WHY A SIX-LINE ENTRY POINT RATHER THAN A FLAG. `stage-python.yml` passes only its own four `--var`s to
a walkthrough, so a matrix row cannot hand this leg an arbitrary variable - the one channel that
reaches the script is WHICH SCRIPT RAN. Two entry points, one implementation in `build.py`, and the
profile is the name of the file. `tests/test_tiny11.py` checks that both exist and share one body.
"""

from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import build as _build  # noqa: E402


async def run(vm, work) -> None:
    await _build.build("tiny11", vm, work)
