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

from lock_check import compile_differences, read_lock  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOCKS = ("requirements.txt", "requirements-dev.txt", "requirements-tools.txt")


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


# -- tools/lock_check.py: a lock against pip-compile's output -------------------------------------------------

def _lock(*pins):
    return "".join(f"{pin} \\\n" + " \\\n".join(f"    --hash=sha256:{h * 64}" for h in hashes) + "\n"
                   for pin, hashes in pins)


def test_a_lock_as_pip_compile_writes_it_has_no_difference():
    assert compile_differences(_lock(("foo==1.0", "ab")), _lock(("foo==1.0", "ab"))) == []


def test_a_hash_pypi_added_since_is_not_a_difference():
    # maintainers upload wheels for a release after it is out (2026-11-30: an lxml wheel)
    assert compile_differences(_lock(("foo==1.0", "a")), _lock(("foo==1.0", "ab"))) == []


def test_a_hash_pypi_does_not_list_is_reported():
    assert compile_differences(_lock(("foo==1.0", "ac")), _lock(("foo==1.0", "ab"))) == [
        f"foo==1.0: 1 hash(es) PyPI does not list: sha256:{'c' * 64}"]


def test_an_added_missing_or_repinned_package_is_reported():
    committed = _lock(("bar==2.0", "a"), ("extra==1.0", "a"), ("foo==1.1", "a"))
    compiled = _lock(("bar==2.0", "a"), ("foo==1.0", "a"), ("gone==3.0", "a"))
    assert compile_differences(committed, compiled) == [
        "extra: in the lock, but pip-compile does not write it", "foo: 1.1 in the lock, 1.0 from pip-compile",
        "gone: missing from the lock"]


def test_a_line_other_than_a_hashed_pin_is_reported():
    assert compile_differences(_lock(("foo==1.0", "a")) + "--index-url https://example.invalid/simple\n",
                               _lock(("foo==1.0", "a"))) == [
        "not a hashed pin: --index-url https://example.invalid/simple"]


def test_every_lock_the_check_compiles_is_one_the_tests_read():
    import lock_check
    assert tuple(lock for lock, _, _ in lock_check.LOCKS) == LOCKS


def test_the_exit_status_says_match_difference_or_failure(monkeypatch, capsys):
    import subprocess

    import lock_check
    monkeypatch.setattr(lock_check, "compile_lock", lambda lock, *_: (ROOT / lock).read_text())
    assert lock_check.main() == 0
    monkeypatch.setattr(lock_check, "compile_lock", lambda *_: _lock(("foo==1.0", "a")))
    assert lock_check.main() == 1 and "foo: missing from the lock" in capsys.readouterr().out

    def unreachable(*_):
        raise subprocess.CalledProcessError(1, "pip-compile", stderr="no route to PyPI")
    monkeypatch.setattr(lock_check, "compile_lock", unreachable)
    assert lock_check.main() == 2 and "no route to PyPI" in capsys.readouterr().out


# -- the bytes pip decodes: a lock must be the same text to pip and to the check -------------------------------

def test_the_committed_locks_are_plain_ascii_with_no_encoding_declaration():
    from lock_check import encoding_problems
    for lock in LOCKS:
        assert encoding_problems((ROOT / lock).read_bytes()) == [], lock


def test_a_coding_declaration_is_reported_since_pip_would_decode_by_it():
    # Under utf-7, "+AAo-" is a newline to pip: the comment line holds a pin the check would not see.
    from lock_check import encoding_problems
    data = (f"#\n# coding: utf-7\n#    via x+AAo-hidden==1.0 --hash=sha256:{'a' * 64}\n"
            + _lock(("foo==1.0", "a"))).encode("ascii")
    assert set(read_lock(data.decode("ascii"))[0]) == {"foo"}
    assert "hidden" in data.decode("utf-7")
    assert encoding_problems(data) == ["declares an encoding, which pip would decode it by"]


def test_a_bom_or_other_non_ascii_byte_is_reported():
    from lock_check import encoding_problems
    assert encoding_problems(b"\xef\xbb\xbf" + _lock(("foo==1.0", "a")).encode()) == [
        "not plain ASCII (pip may decode it differently)"]
    assert encoding_problems("# via fö\n".encode()) == ["not plain ASCII (pip may decode it differently)"]


def test_the_word_coding_after_the_first_two_lines_is_not_a_declaration():
    # pip reads a declaration only in the first two lines, as Python does
    from lock_check import encoding_problems
    assert encoding_problems(b"#\n#\n#    via coding: utf-7\n") == []


def test_main_reports_an_encoding_problem(monkeypatch, tmp_path, capsys):
    import lock_check
    for lock in LOCKS:
        (tmp_path / lock).write_bytes((ROOT / lock).read_bytes())
    (tmp_path / "requirements.txt").write_bytes(b"# -*- coding: utf-7 -*-\n" + (ROOT / "requirements.txt").read_bytes())
    monkeypatch.setattr(lock_check, "ROOT", tmp_path)
    monkeypatch.setattr(lock_check, "compile_lock", lambda lock, *_: (ROOT / lock).read_text())
    assert lock_check.main() == 1
    assert "requirements.txt: differs" in capsys.readouterr().out
