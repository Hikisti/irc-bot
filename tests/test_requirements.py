"""The two pip-compile locks: CI installs requirements-dev.txt and the server requirements.txt, so CI tests
what production runs only while every package they share is pinned to the same version and the same files
in both. Dependabot regenerates each lock on its own, so a drift would otherwise go unnoticed until a deploy.

The locks are read the way pip reads a requirements file (str.splitlines, backslash continuations joined,
comments dropped), and every logical line must be one pin with its hashes. Anything else, an option line
included, is something pip would act on that these checks could not see. pip-compile writes nothing else."""
import os
import sys
from pathlib import Path

import pytest

TOOLS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

from lock_check import read_lock  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOCKS = ("requirements.txt", "requirements-dev.txt")


def lock_differences(runtime: dict, dev: dict) -> list:
    """Each runtime package the dev lock lacks or pins to another version or another set of files."""
    differences = []
    for name, (version, hashes) in sorted(runtime.items()):
        if name not in dev:
            differences.append(f"{name}: missing from the dev lock")
        elif dev[name][0] != version:
            differences.append(f"{name}: {version} vs {dev[name][0]}")
        elif dev[name][1] != hashes:
            differences.append(f"{name}: other files hashed")
    return differences


def test_the_dev_lock_pins_every_runtime_package_to_the_same_version_and_files():
    runtime, _ = read_lock((ROOT / "requirements.txt").read_text())
    dev, _ = read_lock((ROOT / "requirements-dev.txt").read_text())
    assert runtime and lock_differences(runtime, dev) == []


@pytest.mark.parametrize("lock", LOCKS)
def test_every_line_of_a_lock_is_a_hashed_pin(lock):
    packages, other = read_lock((ROOT / lock).read_text())
    assert packages and other == []


def test_a_differing_or_missing_pin_is_reported():
    a, b = frozenset({"sha256:" + "a" * 64}), frozenset({"sha256:" + "b" * 64})
    runtime = {"numpy": ("2.5.5", a), "pytz": ("2026.6", a), "idna": ("3.20", a)}
    assert lock_differences(runtime, {"numpy": ("2.5.4", a), "idna": ("3.20", b)}) == [
        "idna: other files hashed", "numpy: 2.5.5 vs 2.5.4", "pytz: missing from the dev lock"]


def test_a_pip_compile_block_reads_as_one_hashed_pin():
    text = (f"#\n# header\n#\nFoo_Bar==1.0 \\\n    --hash=sha256:{'c' * 64} \\\n    --hash=sha256:{'d' * 64}\n"
            "    # via\n    #   -r requirements.in\n")
    assert read_lock(text) == ({"foo-bar": ("1.0", frozenset({"sha256:" + "c" * 64, "sha256:" + "d" * 64}))}, [])


@pytest.mark.parametrize("line", [
    "--no-require-hashes",
    "  --index-url https://example.invalid/simple",
    "-r other.txt",
    f"foo @ https://example.invalid/foo.whl --hash=sha256:{'e' * 64}",
    f"foo == 1.0 --hash=sha256:{'e' * 64}",
    "foo==1.0",
    f"foo==1.0 --hash=sha256:{'e' * 64} --no-binary=:all:",
])
def test_anything_but_a_hashed_pin_is_reported(line):
    _, other = read_lock(f"requests==2.34.2 \\\n    --hash=sha256:{'d' * 64}\n{line}\n")
    assert other == [line.strip()]


def test_a_pin_behind_a_line_separator_pip_honours_is_not_folded_into_the_previous_block():
    text = f"requests==2.34.2 --hash=sha256:{'d' * 64}\x0bfoo==1.0 --hash=sha256:{'e' * 64}\n"
    packages, other = read_lock(text)
    assert set(packages) == {"requests", "foo"} and other == []
