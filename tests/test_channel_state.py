import pytest

from channel_state import ChannelState, mode_changes

ME = "KukistiBot"


@pytest.fixture
def state():
    s = ChannelState()
    s.observe(f":{ME}!~bot@host JOIN #chan", ME)
    return s


class TestModeChanges:
    def test_arguments_go_to_the_modes_that_take_one(self):
        assert mode_changes("+lo-v", ["50", "a", "b"]) == [(True, "l", "50"), (True, "o", "a"), (False, "v", "b")]

    def test_a_removed_limit_takes_no_argument(self):
        assert mode_changes("-l+o", ["a"]) == [(False, "l", None), (True, "o", "a")]

    def test_modes_without_arguments(self):
        assert mode_changes("+nt", []) == [(True, "n", None), (True, "t", None)]

    def test_missing_arguments_do_not_raise(self):
        assert mode_changes("+oo", ["a"]) == [(True, "o", "a"), (True, "o", None)]


class TestOp:
    def test_not_op_until_the_server_says(self, state):
        assert state.is_op("#chan") is False

    def test_op_from_the_names_list_on_join(self, state):
        state.observe(f":server 353 {ME} = #chan :someone +voiced @{ME}", ME)
        assert state.is_op("#chan") is True

    def test_voice_only_is_not_op(self, state):
        state.observe(f":server 353 {ME} = #chan :@someone +{ME}", ME)
        assert state.is_op("#chan") is False

    def test_another_nick_with_op_is_not_the_bot(self, state):
        state.observe(f":server 353 {ME} = #chan :@{ME}2 {ME}", ME)
        assert state.is_op("#chan") is False

    def test_opped_and_deopped_by_mode(self, state):
        state.observe(f":Q!TheQBot@CServe.quakenet.org MODE #chan +o {ME}", ME)
        assert state.is_op("#chan") is True
        state.observe(f":someone!u@h MODE #chan -o {ME}", ME)
        assert state.is_op("#chan") is False

    def test_a_mode_with_other_arguments_first(self, state):
        state.observe(f":someone!u@h MODE #chan +lvo 50 other {ME}", ME)
        assert state.is_op("#chan") is True

    def test_another_nick_opped_is_not_the_bot(self, state):
        state.observe(":someone!u@h MODE #chan +o other", ME)
        assert state.is_op("#chan") is False

    def test_the_channel_name_and_nick_ignore_case(self, state):
        state.observe(f":Q!TheQBot@CServe.quakenet.org MODE #CHAN +o {ME.lower()}", ME)
        assert state.is_op("#Chan") is True

    def test_a_user_mode_on_the_bot_itself_is_not_a_channel(self, state):
        state.observe(f":{ME} MODE {ME} +i", ME)
        assert state.is_op("#chan") is False

    def test_a_kick_takes_it_away(self, state):
        state.observe(f":server 353 {ME} = #chan :@{ME}", ME)
        state.observe(f":someone!u@h KICK #chan {ME} :bye", ME)
        assert state.is_op("#chan") is False

    def test_someone_else_kicked_changes_nothing(self, state):
        state.observe(f":server 353 {ME} = #chan :@{ME}", ME)
        state.observe(f":{ME}!u@h KICK #chan other :bye", ME)
        assert state.is_op("#chan") is True

    def test_a_rejoin_starts_over(self, state):
        state.observe(f":server 353 {ME} = #chan :@{ME}", ME)
        state.observe(f":{ME}!~bot@host PART #chan", ME)
        state.observe(f":{ME}!~bot@host JOIN :#chan", ME)
        assert state.is_op("#chan") is False


class TestTopic:
    def test_unknown_before_the_join(self):
        assert ChannelState().topic("#chan") is None

    def test_none_after_a_join_without_one(self, state):
        assert state.topic("#chan") == ""

    def test_the_topic_sent_on_join(self, state):
        state.observe(f":server 332 {ME} #chan :Tervetuloa: kanava | linkki", ME)
        assert state.topic("#CHAN") == "Tervetuloa: kanava | linkki"

    def test_a_topic_change(self, state):
        state.observe(f":server 332 {ME} #chan :old", ME)
        state.observe(":someone!u@h TOPIC #chan :new : with colons", ME)
        assert state.topic("#chan") == "new : with colons"

    def test_a_cleared_topic(self, state):
        state.observe(f":server 332 {ME} #chan :old", ME)
        state.observe(":someone!u@h TOPIC #chan :", ME)
        assert state.topic("#chan") == ""

    def test_no_topic_numeric(self, state):
        state.observe(f":server 331 {ME} #chan :No topic is set", ME)
        assert state.topic("#chan") == ""

    @pytest.mark.parametrize("line", ["", ":", ":only.prefix", "PING :x", ":s 353", ":s 332 me", ":x TOPIC", ":x MODE"])
    def test_odd_lines_are_ignored(self, state, line):
        state.observe(line, ME)
        assert state.topic("#chan") == ""
