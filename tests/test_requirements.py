"""The two pip-compile locks: CI installs requirements-dev.txt and the server requirements.txt, so CI tests
what production runs only while every package they share is pinned to the same version and the same files
in both. Dependabot regenerates each lock on its own, so a drift would otherwise go unnoticed until a deploy."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LOCKS = ("requirements.txt", "requirements-dev.txt")
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)")
HASH = re.compile(r"--hash=(sha256:[0-9a-f]{64})")


def locked(text: str) -> dict:
    """{normalised name: (version, frozenset of hashes)} for each pinned block of a lock."""
    found = {}
    for block in re.split(r"\n(?=[A-Za-z0-9])", text):
        match = PIN.match(block)
        if match:
            name = re.sub(r"[-_.]+", "-", match.group(1)).lower()
            found[name] = (match.group(2), frozenset(HASH.findall(block)))
    return found


def option_lines(text: str) -> list:
    """Lines that are options rather than a pin or one of its hashes. pip reads options inside a requirements
    file (--no-require-hashes turns hash checking off, -r/-c/-e and index options change what is installed),
    and pip-compile writes none into these locks."""
    found = []
    for line in text.splitlines():
        stripped = line.strip().rstrip("\\").strip()
        if stripped.startswith("-") and not HASH.fullmatch(stripped):
            found.append(stripped)
    return found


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
    runtime = locked((ROOT / "requirements.txt").read_text())
    dev = locked((ROOT / "requirements-dev.txt").read_text())
    assert runtime and lock_differences(runtime, dev) == []


@pytest.mark.parametrize("lock", LOCKS)
def test_every_package_in_a_lock_is_hashed(lock):
    packages = locked((ROOT / lock).read_text())
    assert packages and [name for name, (_, hashes) in packages.items() if not hashes] == []


@pytest.mark.parametrize("lock", LOCKS)
def test_a_lock_holds_no_option_lines(lock):
    assert option_lines((ROOT / lock).read_text()) == []


def test_a_differing_or_missing_pin_is_reported():
    a, b = frozenset({"sha256:" + "a" * 64}), frozenset({"sha256:" + "b" * 64})
    runtime = {"numpy": ("2.5.5", a), "pytz": ("2026.6", a), "idna": ("3.20", a)}
    assert lock_differences(runtime, {"numpy": ("2.5.4", a), "idna": ("3.20", b)}) == [
        "idna: other files hashed", "numpy: 2.5.5 vs 2.5.4", "pytz: missing from the dev lock"]
    text = f"Foo_Bar==1.0 \\\n    --hash=sha256:{'c' * 64}\n# x==2\n"
    assert locked(text) == {"foo-bar": ("1.0", frozenset({"sha256:" + "c" * 64}))}


def test_option_lines_are_found_and_hash_lines_are_not():
    text = (f"requests==2.34.2 \\\n    --hash=sha256:{'d' * 64} \\\n    --hash=sha256:{'e' * 64}\n"
            "--no-require-hashes\n  --index-url https://example.invalid/simple\n-r other.txt\n# -c comment\n")
    assert option_lines(text) == ["--no-require-hashes", "--index-url https://example.invalid/simple", "-r other.txt"]
