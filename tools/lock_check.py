"""How pip reads a pip-compile lock (tools/README.md): the parser the lock tests use."""
import re

COMMENT = re.compile(r"(^|\s+)#.*$")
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
