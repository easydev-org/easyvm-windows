#!/usr/bin/env python3
"""The invariants a Windows leg must keep, checked against the file and its pictures.

= WHY EACH ASSERTION IS HERE ==========================================================

    Each one is a fault the Linux legs paid for, restated for a Windows guest. The Windows leg is a
    new file, so these run BEFORE it has a run's worth of history behind it - which is the point:
    a rule that is only written in prose is a rule the third leg forgets.

Run:  python3 tests/test_windows_legs.py
"""

from __future__ import annotations

import ast
import importlib.util
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent

# EVERY LEG WITH A PYTHON INSTALL. A new one is added here when it is written, so a test that says
# "all legs" cannot silently mean "the ones I remembered".
# LEGS with a page-by-page picture walkthrough (a desktop). The arrival test is pictures of the
# LOGIN tile and the DESKTOP, so a headless leg has none.
PICTURE_LEGS = ("11", "10", "ltsc")
# EVERY Windows leg, including the headless Server Core one: the non-picture invariants (a defined
# async run(), no swallowed StepTimeout, the bounded key helper, a raw disk, no undefined names)
# apply to it too, and it must not lose them by being left out.
LEGS = PICTURE_LEGS + ("server2025",)


def _module(leg: str):
    path = HERE / leg / "steps/install.py"
    spec = importlib.util.spec_from_file_location("_leg_" + leg, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_every_leg_has_an_install_py_that_imports() -> None:
    """EACH LEG'S install.py LOADS AND DEFINES `run` - the async runner refuses anything else.

    MEASURED on the Linux legs: `easyvm-run-async` requires `run()` to be a coroutine function, and
    a synchronous one gets a sentence instead of a leg. This catches a syntax error before a runner
    spends an ISO pull on it.
    """
    missing = []
    for leg in LEGS:
        path = HERE / leg / "steps/install.py"
        if not path.exists():
            missing.append("%s: no steps/install.py" % leg)
            continue
        mod = _module(leg)
        run = getattr(mod, "run", None)
        if run is None:
            missing.append("%s: install.py has no run()" % leg)
        elif not __import__("inspect").iscoroutinefunction(run):
            missing.append("%s: run() is not `async def`" % leg)
    assert not missing, "; ".join(missing)


def test_no_leg_swallows_a_step_timeout() -> None:
    """A WAIT THAT RUNS OUT MUST STOP THE LEG, NOT BE CAUGHT AND WALKED PAST.

    = MEASURED, AND IT IS THE FAILURE THAT MADE THIS RULE ==============================

    The walk this replaces retries: `except StepTimeout: log and try again`, three times, and then
    carries on to the next step. MEASURED on windows 11's own recording: the firmware's
    `Press any key` line is still on screen at t=658 - a leg that gave up after three presses and
    walked on would go on to wait ninety seconds for a page that cannot appear, and report a
    timeout that names the wrong page.

    The rule is static: `except StepTimeout` anywhere in a leg is a failure of this test, unless the
    handler re-raises. There is no legitimate use in these legs - a bounded retry is written as a
    loop with its own deadline, not as a caught timeout.
    """
    offenders = []
    for leg in LEGS:
        path = HERE / leg / "steps/install.py"
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            names = []
            if node.type is None:
                names.append("<bare except>")
            elif isinstance(node.type, ast.Name):
                names.append(node.type.id)
            elif isinstance(node.type, ast.Tuple):
                names.extend(e.id for e in node.type.elts if isinstance(e, ast.Name))
            if any(n in ("StepTimeout", "<bare except>") for n in names):
                # allowed only if the handler raises
                raises = any(isinstance(x, ast.Raise) for x in ast.walk(node))
                if not raises:
                    offenders.append("%s:%d catches %s and does not re-raise"
                                     % (leg, node.lineno, ",".join(names)))
    assert not offenders, "\\n    ".join(["a timeout is swallowed instead of stopping the leg:"]
                                         + offenders)


def test_every_leg_has_a_reference_directory_with_pictures() -> None:
    """A PICTURE TEST NEEDS A PICTURE, AND IT MUST BE BESIDE THE SCRIPT."""
    missing = []
    for leg in PICTURE_LEGS:
        ref = HERE / leg / "steps/reference"
        if not ref.is_dir():
            missing.append("%s: no steps/reference/" % leg)
            continue
        if not list(ref.glob("page-*.png")):
            missing.append("%s: steps/reference/ has no page-*.png" % leg)
    assert not missing, "; ".join(missing)


def test_no_page_picture_is_confusable_with_another() -> None:
    """EVERY PAGE PICTURE MUST BE CLOSEST TO ITS OWN NAME.

    = MEASURED ON THE LINUX LEGS, TWICE =================================================

    kubuntu's `SUMMARY_RECT` was the left 200 pixels of the screen and a confirmation frame scored
    0.0000 as `summary`; pearos' rectangle cut off the wizard's body and `welcome`/`complete` were
    0.0082 apart. Both were only found because this question was asked of every picture.

    Here it is asked of the pictures a Windows leg ships. The Windows OOBE's three stages are
    deliberately NOT pictures (they are 0.003 apart and are decided by their words), so they are
    absent from this directory - if one is ever added, this test will say it collides.
    """
    from easyvm import Frame

    problems = []
    for leg in PICTURE_LEGS:
        ref = HERE / leg / "steps/reference"
        pics = {}
        for p in sorted(ref.glob("page-*.png")):
            pics[p.stem.replace("page-", "")] = Frame(png=p.read_bytes(), width=1920, height=1080)
        if len(pics) < 2:
            continue
        mod = _module(leg)
        for name, frame in pics.items():
            scores = sorted((mod.diff_from(frame, other), other) for other in pics)
            own = dict((o, v) for v, o in scores)[name]
            other_v, other_n = [(v, o) for v, o in scores if o != name][0]
            if own > 0.01:
                problems.append("%s: page-%s does not match ITSELF (%.4f)" % (leg, name, own))
            elif other_v <= 0.012:
                problems.append("%s: page-%s reads %.4f as `%s`" % (leg, name, other_v, other_n))
    assert not problems, "\\n    ".join(["a page cannot be told from another:"] + problems)


def test_no_leg_boots_a_qcow2() -> None:
    """EVERY DISK IS A SPARSE RAW FILE, BY INSTRUCTION.

    A qcow2 on top of a guest's own copy-on-write is a second layer of indirection, and the publish
    step measures `du` on a sparse raw file. A leg that declared `format=qcow2` would publish a disk
    the reader cannot check with `truncate`-style semantics, and the instruction is explicit.
    """
    offenders = []
    for leg in LEGS:
        path = HERE / leg / "steps/install.py"
        if not path.exists():
            continue
        text = path.read_text()
        for i, line in enumerate(text.splitlines(), 1):
            s = line.strip()
            if s.startswith("#"):
                continue
            if "qcow2" in s and "not" not in s.lower():
                offenders.append("%s:%d %s" % (leg, i, s[:80]))
    assert not offenders, "\\n    ".join(["a leg still names qcow2:"] + offenders)


def test_every_name_a_leg_uses_is_defined_in_it() -> None:
    """A LEG MUST NOT NAME A CONSTANT IT NEVER DEFINES.

    = MEASURED ON RUN 46629665122, AND IT COST A WHOLE RUN IN SIXTEEN SECONDS ===========

        File ".../11/steps/install.py", line 345, in run
            page_budget = {"login": OOBE_BUDGET, ...}
        NameError: name 'OOBE_BUDGET' is not defined

    `OOBE_BUDGET` was introduced by 9e03b78 to give the account tile its own budget, used in `run`,
    and never defined at module level. Python only notices when that line executes, which is after
    the boot and after the progress page - so the leg fails at the LAST POSSIBLE MOMENT, on a name
    rather than on a page, and the log above it says the install is proceeding normally.

    A `NameError` is the one fault a static check catches for free. This binds every name the module
    binds ANYWHERE - imports at any depth, assignments, loop and comprehension targets, function and
    lambda arguments, `with ... as`, `except ... as` - and then asks whether anything it READS was
    never bound. It is deliberately generous about where a binding lives: the point is not scoping,
    it is a name that appears exactly once in the file, always as a read.
    """
    import builtins

    bound = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__"}
    offenders = []
    for leg in LEGS:
        path = HERE / leg / "steps" / "install.py"
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for n in ast.walk(tree):
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    bound.add((a.asname or a.name).split(".")[0])
            elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                bound.add(n.id)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                a = n.args
                for arg in a.posonlyargs + a.args + a.kwonlyargs:
                    bound.add(arg.arg)
                for arg in (a.vararg, a.kwarg):
                    if arg is not None:
                        bound.add(arg.arg)
                if not isinstance(n, ast.Lambda):
                    bound.add(n.name)
            elif isinstance(n, ast.ClassDef):
                bound.add(n.name)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                bound.add(n.name)
            elif isinstance(n, (ast.Global, ast.Nonlocal)):
                bound.update(n.names)
        for n in ast.walk(tree):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in bound:
                offenders.append("%s:%d reads `%s`, which this leg never binds"
                                 % (leg, n.lineno, n.id))
    assert not offenders, "\n    ".join(["a leg names something it never defines:"] + offenders)


def test_the_keyboard_helper_is_capped() -> None:
    """A FIRMWARE KEY HELPER MUST HAVE A CEILING, AND IT MUST NOT USE OCR.

    = MEASURED ON RUN 46612869570 =====================================================

    An uncapped `answer_the_firmware` pressed Return **316 times in thirteen minutes** on windows 11
    while the install made no progress, because the same firmware screen matched every 2 s. A leg
    needs one Return per boot and has two or three boots, so a cap is what turns "an imperfect test"
    into "at most six keystrokes" instead of a storm.

    And the test it consults must be a SHAPE, not words: MEASURED with the shipped tesseract, the
    same prompt reads as `Trom` instead of `from`, as `DUD` instead of `DVD`, as `BdsDxe: ...` on a
    whole frame, and as an EMPTY string on a crop of two frames that really do hold it.
    """
    problems = []
    for leg in LEGS:
        path = HERE / leg / "steps/install.py"
        if not path.exists():
            continue
        mod = _module(leg)
        cap = getattr(mod, "ANSWER_MAX_RETURNS", None)
        if not isinstance(cap, int) or not (1 <= cap <= 12):
            problems.append("%s: ANSWER_MAX_RETURNS is %r, not a small positive int" % (leg, cap))
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "answer_the_firmware":
                body = ast.dump(node)
                if "ANSWER_MAX_RETURNS" not in body:
                    problems.append("%s: answer_the_firmware has no cap" % leg)
                if "read_text" in body:
                    problems.append("%s: answer_the_firmware uses OCR to decide" % leg)
    assert not problems, "\n    ".join(["a key helper is not bounded:"] + problems)


def test_the_prompt_is_matched_by_similarity_with_room_around_the_threshold() -> None:
    """`Press any key to boot from CD or DVD` MUST MATCH AS A WHOLE SENTENCE, WITH TOLERANCE.

    = MEASURED, AND IT IS WHY A SUBSTRING TEST WOULD NOT DO ===========================

    Whole-frame OCR over the prompt frames this repository has, ratio to the sentence:

        w11  `press any key to boot from cd or dvd..`      0.973 / 0.960 / 0.947
        ltsc `press any key to boot from cd or dvd..`      0.973 / 0.960
        w10  `press any key to boot from cd or DUD...`      0.933   <- the OCR reads DUD for DVD

        w10  `BdsDxe: ... enter the Boot Manager Menu.`     0.365   <- ALSO says "press any key"
        OOBE `getting things ready for you.`                0.277
        `Installing 42% ...`                                0.182
        desktop                                              0.291
        TianoCore logo (no words)                            0.000

    A SUBSTRING test for `boot from cd` happens to pass on all of these, but it cannot absorb the
    `DUD` if the engine ever misreads the other word, and it has no margin to report. A ratio can:
    the nearest prompt is 0.933 and the nearest non-prompt 0.365, so the threshold must sit between
    them with room on BOTH sides.
    """
    problems = []
    for leg in LEGS:
        mod = _module(leg)
        ratio = getattr(mod, "BOOT_PROMPT_RATIO", None)
        looks = getattr(mod, "looks_like", None)
        if not callable(looks):
            problems.append("%s: no `looks_like`" % leg)
            continue
        if not isinstance(ratio, float) or not (0.5 < ratio < 0.9):
            problems.append("%s: BOOT_PROMPT_RATIO is %r, not in the gap" % (leg, ratio))
            continue
        # the sentence itself, with the tails OCR really produces
        for text, want in (("Press any key to boot from CD or DVD..", True),
                           ("Press any key to boot from CD or DVD......", True),
                           ("Press any key to boot from CD or DUD...", True),
                           ("BdsDxe: No bootable option or device was found. "
                            "BdsDxe: Press any key to enter the Boot Manager Menu.", False),
                           ("Getting things ready for you.", False),
                           ("Almost there.", False),
                           ("", False)):
            got = looks(text) >= ratio
            if got != want:
                problems.append("%s: %r -> %s, wanted %s (%.3f)"
                                % (leg, text[:40], got, want, looks(text)))
    assert not problems, "\n    ".join(["the prompt matcher has no margin:"] + problems)


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print("  ok   %s" % t.__name__.replace("test_", "").replace("_", " "))
        except AssertionError as e:
            failed += 1
            print("  FAIL %s: %s" % (t.__name__, e))
        except Exception as e:
            failed += 1
            print("  ERROR %s: %s: %s" % (t.__name__, type(e).__name__, e))
    print("\n%d passed, %d failed" % (len(tests) - failed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
