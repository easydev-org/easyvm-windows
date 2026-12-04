#!/usr/bin/env python3
"""Install FROM a tiny11 / tiny11core medium, using windows 11's own page walkthrough.

= THIS IS A WRAPPER, AND THAT IS THE WHOLE POINT =====================================

tiny11 is a WINDOWS 11 MEDIUM whose `install.wim` has been serviced down. It installs with the same
Setup, the same pages, the same account tile and the same desktop as the vendor medium - so the
page-by-page walkthrough (the rectangles, the three OOBE stage words, the `Press any key` handling,
the brightness test for `Installing N%`) is NOT copied here. `11/steps/install.py` already owns all of
it, measured against recordings of this exact guest.

What differs is only which files this leg boots, and that is a fact of the STAGE (`assets` and `out`
in the workflow), not of the walkthrough:

    windows.iso    the rebuilt tiny11 medium          <- iso-tiny11 / iso-tiny11core
    answer.iso     the single-image answer CD         <- answer-tiny11 / answer-tiny11core
    virtio-win.iso the driver CD (unchanged)          <- iso-virtio-win
    out            windows-tiny11.raw / windows-tiny11core.raw

SO A DRIFT BETWEEN THE TWO IS IMPOSSIBLE: there is one page walkthrough, and this file is eleven lines
of it. `tests/test_tiny11.py` refuses a wrapper that grows its own copy of the page logic.

= WHY NOT PUT tiny11 IN `11/steps/install.py` DIRECTLY ================================

Because a leg is an artifact: `windows-11` is published from the vendor medium and `windows-tiny11`
from a serviced one, and a reader of the package must be able to tell which bytes were installed
without opening the disk. Two tags, one code path.
"""

from __future__ import annotations

import importlib.util
import pathlib

# THE WINDOWS 11 LEG'S OWN MODULE, LOADED BY PATH. It is not importable as `install` - there is one of
# those per family and they would collide - and loading it by path keeps `__file__`-relative work (the
# reference pictures under `11/steps/reference/`) pointing at the pictures that were measured.
_PARENT = pathlib.Path(__file__).resolve().parents[2] / "11" / "steps" / "install.py"
_spec = importlib.util.spec_from_file_location("_windows11_install", str(_PARENT))
_w11 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_w11)

# RE-EXPORT THE NAMES A LEG IS CHECKED FOR, so a reader (and a static test) sees one walkthrough and
# not an empty module. `run` is the contract `easyvm-run-async` requires.
ANSWER_MAX_RETURNS = _w11.ANSWER_MAX_RETURNS
BOOT_PROMPT_RATIO = _w11.BOOT_PROMPT_RATIO
looks_like = _w11.looks_like
diff_from = _w11.diff_from


async def run(vm, work) -> None:
    """The windows 11 install, on whatever medium this stage attached.

    `11/steps/install.py` names its inputs `windows.iso`, `answer.iso`, `virtio-win.iso` and writes
    `$out` - and the stage's `assets` map is what puts the right bytes at those names. So there is
    nothing to translate: the same coroutine installs a vendor medium and a serviced one.
    """
    await _w11.run(vm, work)
