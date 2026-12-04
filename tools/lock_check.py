"""The pip-compile locks, checked against what pip-compile produces from the .in files (tools/README.md), so a
hand-edited lock stands out however long a grouped Dependabot diff is. Also how pip reads a lock: the parser
the lock tests use.

Each lock is compiled again in a scratch folder from its .in file and a copy of itself, as its header's
command does but with every hash read fresh from PyPI. pip-compile keeps the lock's pins, so the packages and
versions must come out the same, and every hash in the lock must be one PyPI lists for that version. A hash
PyPI added since is not a difference: maintainers upload wheels for a release after it is out (2026-11-30, an
lxml wheel the day after the lock was compiled), and an exact comparison would fail with nothing changed. A lock
must also be plain ASCII with no coding declaration, so that pip reads the same text as this check.

    python -m pip install --require-hashes --only-binary=:all: -r requirements-tools.txt   # its own venv
    python tools/lock_check.py

Exit 0 = every lock matches, 1 = a difference (listed), 2 = pip-compile itself failed (PyPI unreachable)."""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

COMMENT = re.compile(r"(^|\s+)#.*$")
# pip decodes a requirements file by a coding declaration in a comment among its first two lines (PEP 263, as
# pip's req_file does), so under one a comment here can hold a pin pip installs.
CODING = re.compile(rb"coding[:=]")
HASHED_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)((?:\s+--hash=sha256:[0-9a-f]{64})+)")
HASH = re.compile(r"--hash=(sha256:[0-9a-f]{64})")


def logical_lines(text: str) -> list:
    """pip's preprocessing: a line ending in a backslash continues on the next one (a comment line does
    not), comments are dropped, blank lines skipped."""
    joined, pending = [], ""
    for line in text.splitlines():
        if line.endswith("\\") and not COMMENT.match(line):
            pending += line[:-1] + " "
            continue
        joined.append(pending + line)
        pending = ""
    if pending:
        joined.append(pending)
    stripped = (COMMENT.sub("", line).strip() for line in joined)
    return [line for line in stripped if line]


def encoding_problems(data: bytes) -> list:
    """Why pip might read these bytes as other text than this check does: a byte outside ASCII (a BOM included)
    or a coding declaration in a comment among the first two lines. pip-compile writes plain ASCII with
    neither."""
    problems = []
    if any(byte > 0x7F for byte in data):
        problems.append("not plain ASCII (pip may decode it differently)")
    if any(line.startswith(b"#") and CODING.search(line) for line in data.split(b"\n")[:2]):
        problems.append("declares an encoding, which pip would decode it by")
    return problems


def read_lock(text: str) -> tuple:
    """({normalised name: (version, frozenset of hashes)}, [logical lines that are not a hashed pin])."""
    packages, other = {}, []
    for line in logical_lines(text):
        match = HASHED_PIN.fullmatch(line)
        if match:
            name = re.sub(r"[-_.]+", "-", match.group(1)).lower()
            packages[name] = (match.group(2), frozenset(HASH.findall(match.group(3))))
        else:
            other.append(line)
    return packages, other


ROOT = Path(__file__).resolve().parent.parent
# (lock, the .in file it is compiled from, pip-compile's options besides those every lock has): as in each
# lock's header. The tools lock pins pip and setuptools too, so it installs with --require-hashes.
LOCKS = (
    ("requirements.txt", "requirements.in", ()),
    ("requirements-dev.txt", "requirements-dev.in", ()),
    ("requirements-tools.txt", "requirements-tools.in", ("--allow-unsafe",)),
)


def compile_differences(committed_text: str, compiled_text: str) -> list:
    """What a committed lock has that pip-compile would not write: a line other than a hashed pin, a package
    added or missing, another version, or a hash that PyPI does not list for the version."""
    committed, other = read_lock(committed_text)
    compiled, _ = read_lock(compiled_text)
    differences = [f"not a hashed pin: {line}" for line in other]
    for name in sorted(committed.keys() | compiled.keys()):
        if name not in compiled:
            differences.append(f"{name}: in the lock, but pip-compile does not write it")
        elif name not in committed:
            differences.append(f"{name}: missing from the lock")
        elif committed[name][0] != compiled[name][0]:
            differences.append(f"{name}: {committed[name][0]} in the lock, {compiled[name][0]} from pip-compile")
        else:
            unknown = committed[name][1] - compiled[name][1]
            if unknown:
                differences.append(f"{name}=={committed[name][0]}: {len(unknown)} hash(es) PyPI does not list: "
                                   + ", ".join(sorted(unknown)))
    return differences


def compile_lock(lock: str, source: str, options: tuple, scratch: Path) -> str:
    """The lock as pip-compile writes it from fresh copies of the .in files and the locks (the dev lock is
    constrained by the runtime one), every hash read from PyPI. Raises CalledProcessError when it fails."""
    for path in [*ROOT.glob("requirements*.in"), *(ROOT / name for name, _, _ in LOCKS)]:
        shutil.copy(path, scratch / path.name)
    subprocess.run([sys.executable, "-m", "piptools", "compile", "--quiet", "--generate-hashes", "--no-reuse-hashes",
                    *options, f"--output-file={lock}", "--strip-extras", source],
                   cwd=scratch, check=True, capture_output=True, text=True)
    return (scratch / lock).read_text()


def main() -> int:
    status = 0
    for lock, source, options in LOCKS:
        with tempfile.TemporaryDirectory() as scratch:
            try:
                compiled = compile_lock(lock, source, options, Path(scratch))
            except subprocess.CalledProcessError as error:
                print(f"{lock}: pip-compile failed (exit {error.returncode}):\n{error.stderr.strip()}")
                status = 2
                continue
        data = (ROOT / lock).read_bytes()
        differences = encoding_problems(data) + compile_differences(data.decode("utf-8", "replace"), compiled)
        if differences:
            print(f"{lock}: differs from pip-compile's output from {source}:")
            print("\n".join(f"  {line}" for line in differences))
            status = max(status, 1)
        else:
            print(f"{lock}: as pip-compile writes it from {source}")
    return status


if __name__ == "__main__":
    sys.exit(main())
