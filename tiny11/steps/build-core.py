#!/usr/bin/env python3
"""The `core` profile: tiny11 PLUS WinSxS and WinRE removed, Windows Update and Defender disabled,
/ResetBase. The result cannot have languages, features or updates added back - that is tiny11core's
own documented trade, and the reason it is a separate tag and a separate script.
"""

from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import build as _build  # noqa: E402


async def run(vm, work) -> None:
    await _build.build("core", vm, work)
