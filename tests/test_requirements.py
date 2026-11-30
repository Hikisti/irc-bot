"""The two pip-compile locks: CI installs requirements-dev.txt and the server requirements.txt, so CI tests
what production runs only while every package they share is pinned to the same version in both. Dependabot
regenerates each lock on its own, so a drift would otherwise go unnoticed until a deploy."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)")


def pins(text: str) -> dict:
    found = {}
    for line in text.splitlines():
        match = PIN.match(line)
        if match:
            found[re.sub(r"[-_.]+", "-", match.group(1)).lower()] = match.group(2)
    return found


def lock_differences(runtime: dict, dev: dict) -> list:
    """Each runtime package the dev lock lacks or pins to another version."""
    return sorted(f"{name}: {version} vs {dev.get(name, 'missing')}"
                  for name, version in runtime.items() if dev.get(name) != version)


def test_the_dev_lock_pins_every_runtime_package_at_the_same_version():
    runtime = pins((ROOT / "requirements.txt").read_text())
    dev = pins((ROOT / "requirements-dev.txt").read_text())
    assert runtime and lock_differences(runtime, dev) == []


def test_every_runtime_package_is_hashed():
    text = (ROOT / "requirements.txt").read_text()
    blocks = re.split(r"\n(?=[A-Za-z0-9])", text)
    unhashed = [block.split()[0] for block in blocks if PIN.match(block) and "--hash=sha256:" not in block]
    assert unhashed == []


def test_a_differing_or_missing_pin_is_reported():
    assert lock_differences({"numpy": "2.5.5", "pytz": "2026.6"}, {"numpy": "2.5.4"}) == [
        "numpy: 2.5.5 vs 2.5.4", "pytz: 2026.6 vs missing"]
    assert pins("Foo_Bar==1.0 \\\n    --hash=sha256:ab\n# x==2\n") == {"foo-bar": "1.0"}
