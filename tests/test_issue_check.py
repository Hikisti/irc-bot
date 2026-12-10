"""tools/issue_check.py: the GitHub issue rules of CLAUDE.md as pure functions (the gh calls are
verified by running the tool, see tools/README.md)."""
import os
import sys

import pytest

TOOLS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import issue_check  # noqa: E402

TRACKING = """Intro.

## High
- [ ] #101 Liiga: placeholder attendance.
- [x] #92 NHL: closed one.

## Low
- [ ] #102 Dependency locks.
- [ ] #97 Morning fetch.

## Suggested order
1. **#20 first.**
"""


class TestLabels:
    def test_one_priority_and_one_area_is_right(self):
        assert issue_check.label_problems(["bug", "priority: high", "nhl"]) == []

    def test_no_area_is_fine(self):
        assert issue_check.label_problems(["enhancement", "priority: low"]) == []

    @pytest.mark.parametrize("labels", [["bug"], ["priority: high", "priority: low"]])
    def test_priority_must_be_exactly_one(self, labels):
        assert "priority labels" in issue_check.label_problems(labels)[0]

    def test_two_areas_are_one_too_many(self):
        assert "area labels (nhl, liiga)" in issue_check.label_problems(["priority: low", "nhl", "liiga"])[0]


class TestStatus:
    BODY = "Intro.\n\n## Status\nOld state.\nMore old.\n\n## Notes\nKept.\n"

    def test_the_section_is_replaced_and_what_follows_is_kept(self):
        new = issue_check.replace_status(self.BODY, "New state.\n")
        assert "Old state" not in new and "More old" not in new
        assert "## Status\nNew state.\n\n## Notes\nKept.\n" in new

    def test_a_last_section_is_replaced_to_the_end(self):
        new = issue_check.replace_status("Intro.\n\n## Status\nOld.\n", "New.")
        assert new == "Intro.\n\n## Status\nNew.\n"

    def test_a_body_without_one_gets_it_at_the_end(self):
        assert issue_check.replace_status("Just text.\n", "Proposed.") == "Just text.\n\n## Status\nProposed.\n"

    def test_has_status(self):
        assert issue_check.has_status(self.BODY) and not issue_check.has_status("## Statuses\nx")

    def test_stacked_sections_become_one(self):
        # The shape #119 had: an empty heading directly followed by older statuses.
        body = "Intro.\n\n## Status\n## Status\nPushed.\n\n## Status\nCommitted.\n\n## Notes\nKept.\n"
        new = issue_check.replace_status(body, "Closed.")
        assert new == "Intro.\n\n## Status\nClosed.\n\n## Notes\nKept.\n"

    def test_a_stale_section_after_other_headings_is_removed(self):
        body = "## Status\nNew-ish.\n\n## Notes\nKept.\n\n## Status\nOld.\n"
        new = issue_check.replace_status(body, "Now.")
        assert new == "## Status\nNow.\n\n## Notes\nKept.\n"

    @pytest.mark.parametrize("body, problems", [
        ("Intro.\n\n## Status\nOne.\n", []),
        ("Intro only.\n", ["no '## Status' section"]),
        ("## Status\n## Status\nTwo.\n", ["2 '## Status' sections"]),
    ])
    def test_exactly_one_status_is_expected(self, body, problems):
        assert issue_check.status_problems(body) == problems


class TestTrackingList:
    def test_a_line_is_found_by_its_number_only(self):
        assert issue_check.tracking_line(TRACKING, 92).startswith("- [x] #92 ")
        assert issue_check.tracking_line(TRACKING, 9) is None
        assert issue_check.tracking_line(TRACKING, 20) is None  # named in prose, not a list line

    def test_an_issue_open_closed_or_missing_is_reported(self):
        issues = [{"number": 101, "state": "CLOSED"}, {"number": 92, "state": "OPEN"},
                  {"number": 103, "state": "OPEN"}, {"number": 97, "state": "OPEN"},
                  {"number": 50, "state": "CLOSED"}, {"number": 21, "state": "OPEN"}]
        assert issue_check.tracking_problems(issues, TRACKING, 21) == [
            (101, "closed, but not ticked in the tracking issue"),
            (92, "open, but ticked in the tracking issue"),
            (103, "no line in the tracking issue"),
        ]

    def test_a_line_is_replaced_in_place(self):
        new = issue_check.replace_tracking_line(TRACKING, 97, "- [x] #97 Morning fetch. Closed.")
        assert "- [ ] #97" not in new and new.index("#97 Morning fetch. Closed.") > new.index("#102")

    def test_a_new_issue_goes_at_the_end_of_its_section(self):
        new = issue_check.replace_tracking_line(TRACKING, 104, "- [ ] #104 A skill.", section="Low")
        assert "- [ ] #97 Morning fetch.\n- [ ] #104 A skill.\n\n## Suggested order" in new

    def test_a_new_issue_needs_a_section_that_exists(self):
        with pytest.raises(ValueError, match="--section"):
            issue_check.replace_tracking_line(TRACKING, 104, "- [ ] #104 A skill.")
        with pytest.raises(ValueError, match="Medium"):
            issue_check.replace_tracking_line(TRACKING, 104, "- [ ] #104 A skill.", section="Medium")

    def test_the_line_must_be_that_issues_checklist_line(self):
        with pytest.raises(ValueError, match="must start"):
            issue_check.replace_tracking_line(TRACKING, 97, "- [ ] #98 wrong number")

    def test_several_lines_change_in_one_body(self):
        # Each `track` run used to start from the live body, so chained runs kept only the last line.
        new = issue_check.replace_tracking_lines(TRACKING, [
            (101, "- [x] #101 Liiga: placeholder attendance. Closed."),
            (97, "- [ ] #97 Morning fetch. Deployed."),
            (104, "- [ ] #104 A skill."),
        ], section="Low")
        assert "#101 Liiga: placeholder attendance. Closed." in new
        assert "- [ ] #97 Morning fetch. Deployed.\n- [ ] #104 A skill.\n\n## Suggested order" in new

    @pytest.mark.parametrize("args, expected", [
        (["97", "a.md"], ([(97, "a.md")], None)),
        (["#97", "a.md", "104", "b.md", "--section", "Low"], ([(97, "a.md"), (104, "b.md")], "Low")),
        (["--section", "Low", "104", "b.md"], ([(104, "b.md")], "Low")),
    ])
    def test_track_takes_number_file_pairs(self, args, expected):
        assert issue_check.track_args(args) == expected

    @pytest.mark.parametrize("args, message", [
        ([], "pairs"), (["97"], "pairs"), (["97", "a.md", "104"], "pairs"),
        (["97", "a.md", "--section"], "--section needs"), (["x", "a.md"], "invalid literal"),
    ])
    def test_track_refuses_incomplete_arguments(self, args, message):
        with pytest.raises(ValueError, match=message):
            issue_check.track_args(args)


@pytest.mark.parametrize("argv", [["issue_check.py", "--help"], ["issue_check.py", "track", "-h"]])
def test_help_prints_the_usage(argv, capsys):
    assert issue_check.main(argv) == 0
    assert "track N FILE [N FILE ...]" in capsys.readouterr().out


class TestScan:
    def test_a_journal_prefix_a_nick_and_a_home_path_are_found(self):
        draft = ("Nov 27 23:01:02 somehost python3[1234]: GOAL: x\n"
                 "said by nick!~user@example.org\n"
                 "plain line\n"
                 "see /home/someone/bot\n")
        assert [n for n, _ in issue_check.scan_hits(draft, {})] == [1, 2, 4]

    def test_a_server_value_and_an_ip_are_found_without_repeating_them(self):
        hits = issue_check.scan_hits("ssh to bothost now\nfrom 10.1.2.3\n", {"host": "bothost"})
        assert hits == [(1, "host"), (2, "an IP address")]

    def test_naming_the_check_is_not_a_hit(self):
        """Seen on the first use: a comment describing the scan quoted `nick!user@host` and was flagged."""
        assert issue_check.scan_hits("the scan finds an IRC `nick!user@host`\n", {}) == []

    def test_a_cloaked_quakenet_host_is_a_hit(self):
        assert issue_check.scan_hits("someone!~someone@someone.users.quakenet.org\n", {}) == [(1, "an IRC nick!user@host")]

    def test_a_stripped_journal_line_passes(self):
        assert issue_check.scan_hits("23:01:02Z GOAL: Detroit 2-0 (Raymond 19:02 1st)\n", {}) == []
