"""Helpers for the /issue-update skill: the GitHub issue rules in CLAUDE.md ("GitHub issues") as code.
It reads GitHub and prints; it never edits an issue. The skill posts with `gh issue edit` after
reading what this printed.

    .venv/bin/python tools/issue_check.py check [N ...]     # labels, Status sections, the tracking list
    .venv/bin/python tools/issue_check.py scan FILE ...     # server details or chat in a draft
    .venv/bin/python tools/issue_check.py status N FILE     # issue N's body, its Status replaced by FILE
    .venv/bin/python tools/issue_check.py track N FILE [N FILE ...] [--section Low]
                                                            # the tracking issue's body, each N's line from its FILE

The tracking issue is the repository's pinned issue. Exit 0 = nothing to look at, 1 = something to
look at (check, scan) or the change could not be made (status, track).
"""
import json
import os
import re
import subprocess
import sys

import pre_push

AREA_LABELS = ("nhl", "liiga", "pesis", "imdb")
STATUS_RE = re.compile(r"^## Status[ \t]*\n.*?(?=^## |\Z)", re.S | re.M)
LINE_RE = r"^- \[[ x]\] #{n}\b.*$"

# What a quoted journal line must lose before it goes on GitHub. A journalctl prefix names the host
# and the process; an IRC prefix names a person and their address.
CHAT_PATTERNS = (
    (re.compile(r"\b[A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d \S+ \S+\[\d+\]:"), "a journal host prefix"),
    # A real host has a dot (or is an IPv6 address); the placeholder `nick!user@host` has none.
    (re.compile(r"[\w\[\]`^{}|-]+![\w~.-]+@[\w-]+[.:][\w.:-]+"), "an IRC nick!user@host"),
    (re.compile(r"/(?:home|Users)/[\w.-]+"), "a home directory path"),
)


def label_problems(labels):
    """What is wrong with an open issue's labels: CLAUDE.md asks for exactly one priority label and
    at most one area label."""
    priorities = [name for name in labels if name.startswith("priority:")]
    areas = [name for name in labels if name in AREA_LABELS]
    problems = []
    if len(priorities) != 1:
        problems.append("%d priority labels" % len(priorities))
    if len(areas) > 1:
        problems.append("%d area labels (%s)" % (len(areas), ", ".join(areas)))
    return problems


def has_status(body):
    return bool(STATUS_RE.search(body or ""))


def status_problems(body):
    """What is wrong with an open issue's `## Status`: there must be exactly one. A second one is
    left behind by an edit by hand or a status pasted with its heading, and reads as current."""
    count = len(STATUS_RE.findall(body or ""))
    if count == 0:
        return ["no '## Status' section"]
    if count > 1:
        return ["%d '## Status' sections" % count]
    return []


def tracking_line(tracking_body, number):
    """The tracking list's line for an issue, or None."""
    match = re.search(LINE_RE.format(n=number), tracking_body or "", re.M)
    return match.group(0) if match else None


def tracking_problems(issues, tracking_body, tracking_number):
    """[(number, problem)] for issues missing from the tracking list or ticked the wrong way."""
    problems = []
    for issue in issues:
        number = issue["number"]
        if number == tracking_number:
            continue
        line = tracking_line(tracking_body, number)
        is_open = issue["state"] == "OPEN"
        if line is None:
            if is_open:
                problems.append((number, "no line in the tracking issue"))
        elif is_open and line.startswith("- [x]"):
            problems.append((number, "open, but ticked in the tracking issue"))
        elif not is_open and line.startswith("- [ ]"):
            problems.append((number, "closed, but not ticked in the tracking issue"))
    return problems


def replace_status(body, status_text):
    """The body with its `## Status` section replaced (or added at the end) by status_text. Any
    further `## Status` sections are stale and removed, so one current status remains."""
    section = "## Status\n" + status_text.strip() + "\n"
    if has_status(body):
        sections = iter([section + "\n"])
        new = STATUS_RE.sub(lambda _: next(sections, ""), body)
        return new.rstrip() + "\n"
    return (body or "").rstrip() + "\n\n" + section


def replace_tracking_line(tracking_body, number, line, section=None):
    """The tracking body with issue `number`'s line replaced by `line`. An issue with no line yet is
    added at the end of the list under `## <section>`. Raises ValueError when that cannot be done."""
    line = line.strip()
    if not re.match(LINE_RE.format(n=number), line):
        raise ValueError("the line must start with '- [ ] #%d ' or '- [x] #%d '" % (number, number))
    pattern = re.compile(LINE_RE.format(n=number), re.M)
    if pattern.search(tracking_body):
        return pattern.sub(lambda _: line, tracking_body, count=1)
    if not section:
        raise ValueError("#%d has no line yet: give --section (High, Medium or Low)" % number)
    heading = re.search(r"^## %s[ \t]*$" % re.escape(section), tracking_body, re.M)
    if not heading:
        raise ValueError("no '## %s' section in the tracking issue" % section)
    rest = tracking_body[heading.end():]
    items = list(re.finditer(r"^- \[[ x]\] .*$", rest.split("\n## ", 1)[0], re.M))
    at = heading.end() + (items[-1].end() if items else 0)
    return tracking_body[:at] + "\n" + line + tracking_body[at:]


def replace_tracking_lines(tracking_body, lines, section=None):
    """The tracking body with each (number, line) of `lines` applied in turn, so several issues'
    lines change in one body instead of each starting again from the live one."""
    for number, line in lines:
        tracking_body = replace_tracking_line(tracking_body, number, line, section)
    return tracking_body


def track_args(args):
    """([(number, path)], section) from `track`'s arguments: `N FILE [N FILE ...] [--section S]`."""
    args, section = list(args), None
    if "--section" in args:
        at = args.index("--section")
        if at + 1 >= len(args):
            raise ValueError("--section needs a name (High, Medium or Low)")
        section = args.pop(at + 1)
        args.pop(at)
    if not args or len(args) % 2:
        raise ValueError("track needs N FILE pairs")
    return [(int(n.lstrip("#")), path) for n, path in zip(args[::2], args[1::2])], section


def scan_hits(text, values):
    """[(line_number, what)] for lines of a draft that carry a server detail or chat. The value
    itself is not repeated."""
    lines = [("draft", n, t) for n, t in enumerate(text.splitlines(), 1)]
    hits = [(n, what) for _, n, what in pre_push.server_hits(lines, values)]
    for n, t in enumerate(text.splitlines(), 1):
        hits += [(n, what) for pattern, what in CHAT_PATTERNS if pattern.search(t)]
    return sorted(set(hits))


def gh(*args):
    return subprocess.run(("gh",) + args, capture_output=True, text=True, check=True).stdout


def tracking_issue():
    out = gh("api", "graphql", "-F", "owner={owner}", "-F", "name={repo}", "-f",
             "query=query($owner:String!,$name:String!){repository(owner:$owner,name:$name)"
             "{pinnedIssues(first:5){nodes{issue{number}}}}}")
    nodes = json.loads(out)["data"]["repository"]["pinnedIssues"]["nodes"]
    if not nodes:
        sys.exit("no pinned issue: the tracking issue is the pinned one")
    return nodes[0]["issue"]["number"]


def body_of(number):
    return json.loads(gh("issue", "view", str(number), "--json", "body"))["body"]


def check(numbers):
    tracking = tracking_issue()
    issues = json.loads(gh("issue", "list", "--state", "all", "--limit", "500", "--json",
                           "number,state,labels,body,title"))
    if numbers:
        issues = [i for i in issues if i["number"] in numbers]
    found = []
    for issue in issues:
        if issue["state"] != "OPEN" or issue["number"] == tracking:
            continue
        for problem in label_problems([label["name"] for label in issue["labels"]]):
            found.append((issue["number"], problem))
        for problem in status_problems(issue["body"]):
            found.append((issue["number"], problem))
    found += tracking_problems(issues, body_of(tracking), tracking)
    print("Tracking issue: #%d. Checked %d issue(s)." % (tracking, len(issues)))
    for number, problem in sorted(found):
        print("  #%d: %s" % (number, problem))
    if not found:
        print("  Nothing to look at.")
    return 1 if found else 0


def scan(paths):
    conf = open(pre_push.CONF_PATH, encoding="utf-8").read() if os.path.exists(pre_push.CONF_PATH) else ""
    values = pre_push.server_values(conf)
    status = 0
    for path in paths:
        hits = scan_hits(open(path, encoding="utf-8").read(), values)
        for n, what in hits:
            print("%s:%d: %s" % (path, n, what))
        status = status or (1 if hits else 0)
    if not conf:
        print("(tools/fetch_night.conf missing: only IP addresses, journal prefixes, nicks and paths were looked for)")
    if status == 0:
        print("No server details or chat found.")
    return status


def main(argv):
    if "-h" in argv[1:] or "--help" in argv[1:]:
        print(__doc__)
        return 0
    if len(argv) < 2 or argv[1] not in ("check", "scan", "status", "track"):
        print(__doc__)
        return 2
    command, args = argv[1], argv[2:]
    if command == "check":
        return check([int(a.lstrip("#")) for a in args])
    if command == "scan":
        return scan(args)
    try:
        if command == "status":
            number, path = int(args[0].lstrip("#")), args[1]
            sys.stdout.write(replace_status(body_of(number), open(path, encoding="utf-8").read()))
        else:
            pairs, section = track_args(args)
            lines = [(number, open(path, encoding="utf-8").read()) for number, path in pairs]
            sys.stdout.write(replace_tracking_lines(body_of(tracking_issue()), lines, section).rstrip() + "\n")
    except (IndexError, ValueError) as error:
        print("issue_check: %s" % error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
