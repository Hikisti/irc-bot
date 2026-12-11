import datetime
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from live_tracker_command import LiveTrackerCommand


class RunTracker(LiveTrackerCommand):
    """Unlike MinimalTracker below, this one keeps the real _run() (needed
    to exercise the early-start guard, which lives inside it) - so tests
    using this call _run() directly rather than through _start()'s real
    background thread, the same way TestRunNext calls _run_next()
    directly."""

    DISPLAY_NAME = "Test"
    COMMAND_NAME = "!test"
    CACHE_SLUG = "test"
    TRACKED_NOUN = "items"
    TRACKED_NOUN_COUNTED = "item(s)"
    PERIOD_NOUN = "round"
    STATE_KEY = "items"
    START_TIME_KEY = "start"
    ENDED_STATE_KEY = "ended"

    def _fetch_today_items(self, context):
        raise NotImplementedError

    def _build_initial_state(self, items) -> dict:
        return {k: {"seen": True, "ended": v.get("ended", False)} for k, v in items.items()}

    def _format_period_summary(self, items):
        return ", ".join(str(i) for i in items)

    def _poll_once(self, irc_bot, channel, *context_args) -> bool:
        return True


@pytest.fixture
def run_tracker():
    return RunTracker()


class MinimalTracker(LiveTrackerCommand):
    """Smallest possible concrete subclass, to exercise the shared
    lifecycle directly rather than only indirectly via LiigaCommand/
    PesisCommand's own test suites."""

    DISPLAY_NAME = "Test"
    COMMAND_NAME = "!test"
    CACHE_SLUG = "test"
    TRACKED_NOUN = "items"
    PERIOD_NOUN = "round"
    STATE_KEY = "items"

    def _run(self, irc_bot, channel, stop_event, automatic=False):
        # Tests drive _poll_loop/_poll_once directly rather than through
        # _start's real background thread, so this just has to not blow up
        # if that thread happens to run before a test finishes with it.
        pass

    def _fetch_next_period(self, context):
        raise NotImplementedError

    def _format_period_summary(self, items):
        return ", ".join(str(i) for i in items)


@pytest.fixture
def tracker():
    return MinimalTracker()


class TestUsage:
    """execute()'s own dispatch, including its usage-string fallback and
    what happens when "start"/"next" are called without channel context -
    lives only on LiveTrackerCommand, previously tested identically in
    both LiigaCommand's and PesisCommand's own test files."""

    def test_no_args_shows_usage(self, tracker):
        assert "Usage:" in tracker.execute("", irc_bot=MagicMock(), channel="#chan")

    def test_unknown_arg_shows_usage(self, tracker):
        assert "Usage:" in tracker.execute("bogus", irc_bot=MagicMock(), channel="#chan")

    def test_start_without_context_errors(self, tracker):
        assert "Error" in tracker.execute("start")

    def test_next_without_context_errors(self, tracker):
        assert "Error" in tracker.execute("next")


class TestLifecycle:
    def test_start_without_context_errors(self, tracker):
        assert "Error" in tracker._start(None, None)

    def test_start_reserves_slot_and_reports_checking(self, tracker):
        bot = MagicMock()
        result = tracker._start(bot, "#chan")
        assert result == "Checking today's Test items..."
        assert "#chan" in tracker._channels
        assert tracker._channels["#chan"]["items"] == {}

    def test_start_twice_reports_already_tracking(self, tracker):
        bot = MagicMock()
        tracker._start(bot, "#chan")
        result = tracker._start(bot, "#chan")
        assert result == "Already tracking live Test items in this channel."

    def test_stop_without_tracking_reports_not_tracking(self, tracker):
        assert tracker._stop("#chan") == "Not currently tracking Test items in this channel."

    def test_stop_after_start_sets_stop_event(self, tracker):
        bot = MagicMock()
        tracker._start(bot, "#chan")
        stop_event = tracker._channels["#chan"]["stop_event"]
        result = tracker._stop("#chan")
        assert result == "Stopped live Test tracking."
        assert stop_event.is_set()
        assert "#chan" not in tracker._channels

    def test_next_without_context_errors(self, tracker):
        assert "Error" in tracker._next(None, None)

    def test_next_reports_checking(self, tracker):
        assert tracker._next(MagicMock(), "#chan") == "Checking the next Test round..."


class TestRunNext:
    def test_fetch_returning_none_reports_api_unreachable(self, tracker):
        bot = MagicMock()
        tracker._fetch_next_period = lambda context: (None, None)
        tracker._run_next(bot, "#chan")
        bot.send_message.assert_called_once_with("#chan", "Error: could not reach the Test API.")

    def test_fetch_returning_empty_uses_not_found_message(self, tracker):
        bot = MagicMock()
        tracker._fetch_next_period = lambda context: (None, {})
        tracker._run_next(bot, "#chan")
        bot.send_message.assert_called_once_with("#chan", "No upcoming Test items found.")

    def test_fetch_returning_items_formats_summary(self, tracker):
        bot = MagicMock()
        tracker._fetch_next_period = lambda context: ("2026-01-01", {1: "a", 2: "b"})
        tracker._run_next(bot, "#chan")
        args = bot.send_message.call_args[0]
        assert args[0] == "#chan"
        assert "Next Test round" in args[1]
        assert "a, b" in args[1]

    def test_requires_context_blocks_when_unresolved(self, tracker):
        tracker.REQUIRES_CONTEXT = True
        tracker._resolve_context = lambda: None
        bot = MagicMock()
        tracker._run_next(bot, "#chan")
        bot.send_message.assert_called_once_with("#chan", "Error: could not reach the Test API.")

    def test_fetch_exception_does_not_propagate(self, tracker):
        bot = MagicMock()
        def boom(context):
            raise RuntimeError("boom")
        tracker._fetch_next_period = boom
        tracker._run_next(bot, "#chan")
        bot.send_message.assert_called_once_with("#chan", "Error: could not reach the Test API.")


class TestPollLoop:
    def test_poll_loop_stops_and_announces_when_all_ended(self, tracker):
        bot = MagicMock()
        tracker._start(bot, "#chan")
        stop_event = tracker._channels["#chan"]["stop_event"]
        tracker._poll_once = lambda irc_bot, channel, *ctx: True
        tracker._poll_loop(bot, "#chan", stop_event)
        assert "#chan" not in tracker._channels
        bot.send_message.assert_called_with(
            "#chan", "All of today's Test items have finished. Live tracking stopped."
        )

    def test_poll_loop_passes_through_context_args(self, tracker):
        bot = MagicMock()
        tracker._start(bot, "#chan")
        stop_event = tracker._channels["#chan"]["stop_event"]
        seen = []

        def fake_poll_once(irc_bot, channel, *ctx):
            seen.append(ctx)
            return True

        tracker._poll_once = fake_poll_once
        tracker._poll_loop(bot, "#chan", stop_event, "extra-context")
        assert seen == [("extra-context",)]

    def test_poll_loop_survives_exception_logs_traceback_and_keeps_polling(self, tracker):
        bot = MagicMock()
        tracker._start(bot, "#chan")
        stop_event = tracker._channels["#chan"]["stop_event"]
        calls = {"count": 0}

        def flaky_poll_once(irc_bot, channel, *ctx):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("boom")
            stop_event.set()
            return False

        tracker._poll_once = flaky_poll_once
        tracker.POLL_INTERVAL_SECONDS = 0
        with patch("live_tracker_command.traceback.print_exc") as mock_print_exc:
            tracker._poll_loop(bot, "#chan", stop_event)

        assert calls["count"] == 2
        mock_print_exc.assert_called_once()


class TestSafeSend:
    def test_safe_send_swallows_exceptions(self, tracker):
        bot = MagicMock()
        bot.send_message.side_effect = RuntimeError("disconnected")
        tracker._safe_send(bot, "#chan", "hi")  # must not raise


class TestDateLabel:
    """_format_date_label() lives only on LiveTrackerCommand - neither
    LiigaCommand nor PesisCommand overrides it (previously tested
    identically in both subclasses' own test files)."""

    def test_none_and_malformed_input_falls_back_to_raw_string(self, tracker):
        assert tracker._format_date_label(None) == "unknown date"
        assert tracker._format_date_label("not-a-date") == "not-a-date"

    def test_today(self, tracker):
        today = datetime.datetime.now(tracker.HELSINKI_TZ).strftime("%Y-%m-%d")
        assert tracker._format_date_label(today) == "today"

    def test_tomorrow(self, tracker):
        tomorrow = (datetime.datetime.now(tracker.HELSINKI_TZ) + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        assert tracker._format_date_label(tomorrow) == "tomorrow"

    def test_other_date_shows_weekday_and_date(self, tracker):
        far_future = datetime.datetime.now(tracker.HELSINKI_TZ) + datetime.timedelta(days=10)
        label = tracker._format_date_label(far_future.strftime("%Y-%m-%d"))
        assert far_future.strftime("%d/%m") in label


class TestStartTimeLabel:
    def test_missing_timestamp_returns_none(self, tracker):
        assert tracker._start_time_label(None) is None
        assert tracker._start_time_label("") is None

    def test_malformed_timestamp_returns_none(self, tracker):
        assert tracker._start_time_label("not-a-timestamp") is None


class TestStartTimeSummary:
    """Groups come out in the order of the real start times (the NHL slate of 2026-10-04 started at
    20:00 Helsinki time and went on to 01:00-04:00 the next morning)."""

    def _games(self, *starts_and_names):
        return [{"start": start, "name": name} for start, name in starts_and_names]

    def _summary(self, tracker, *games):
        return tracker._format_start_time_summary(self._games(*games), "start", lambda g: g["name"])

    def test_a_slate_crossing_midnight_starts_with_the_earliest_game(self, tracker):
        text = self._summary(
            tracker,
            ("2026-10-04T22:00:00Z", "NYR-UTA"),   # 01:00 Helsinki, Monday
            ("2026-10-04T17:00:00Z", "DET-WPG"),   # 20:00 Helsinki, Sunday
            ("2026-10-05T00:00:00Z", "ANA-FLA"),   # 03:00
            ("2026-10-05T00:00:00Z", "SEA-CGY"),
            ("2026-10-05T01:00:00Z", "VAN-VGK"),   # 04:00
        )
        assert text == "20:00 DET-WPG | 01:00 NYR-UTA | 03:00 ANA-FLA, SEA-CGY | 04:00 VAN-VGK"

    def test_the_same_clock_time_on_two_days_is_two_groups_in_date_order(self, tracker):
        text = self._summary(tracker, ("2026-10-05T23:00:00Z", "B"), ("2026-10-04T23:00:00Z", "A"))
        assert text == "02:00 A | 02:00 B"

    def test_games_starting_together_share_a_group_in_input_order(self, tracker):
        text = self._summary(tracker, ("2026-10-04T17:00:00Z", "A"), ("2026-10-04T17:00:30Z", "B"))
        assert text == "20:00 A, B"

    def test_a_game_with_no_usable_time_goes_last(self, tracker):
        text = self._summary(tracker, ("", "NONE"), ("2026-10-04T17:00:00Z", "A"), ("junk", "JUNK"))
        assert text == "20:00 A | ??:?? NONE, JUNK"

    def test_nothing_to_group(self, tracker):
        assert self._summary(tracker) == ""


class TestEarlyStartGuard:
    """_run()'s guard against starting to poll long before anything's
    actually happening - confirmed live (Liiga, 2026-09-26): users start
    tracking well over an hour before the first game, burning API calls/
    poll cycles for nothing."""

    def _run_with_items(self, tracker, items):
        bot = MagicMock()
        stop_event = threading.Event()
        tracker._channels["#chan"] = {"stop_event": stop_event, "thread": None, tracker.STATE_KEY: {}}
        tracker._fetch_today_items = lambda context: items
        tracker._run(bot, "#chan", stop_event)
        return bot

    def test_refuses_when_more_than_guard_minutes_before_first_start(self, run_tracker):
        now = datetime.datetime.now(run_tracker.HELSINKI_TZ)
        first_start = now + datetime.timedelta(minutes=30)
        bot = self._run_with_items(run_tracker, {1: {"start": first_start.isoformat()}})

        message = bot.send_message.call_args[0][1]
        guard_until = first_start - datetime.timedelta(minutes=15)
        assert message == (
            f"Too early to track — Test play starts at {first_start.strftime('%H:%M')}. "
            f"You can run !test start again from {guard_until.strftime('%H:%M')} onward."
        )
        # The channel slot _start() would have reserved must be released,
        # so a later retry isn't blocked by a phantom "already tracking".
        assert "#chan" not in run_tracker._channels

    def test_uses_the_earliest_of_several_items(self, run_tracker):
        now = datetime.datetime.now(run_tracker.HELSINKI_TZ)
        earlier = now + datetime.timedelta(minutes=45)
        later = now + datetime.timedelta(minutes=90)
        bot = self._run_with_items(run_tracker, {
            1: {"start": later.isoformat()},
            2: {"start": earlier.isoformat()},
        })

        assert earlier.strftime("%H:%M") in bot.send_message.call_args[0][1]

    def test_proceeds_at_exactly_the_guard_boundary(self, run_tracker):
        now = datetime.datetime.now(run_tracker.HELSINKI_TZ)
        first_start = now + datetime.timedelta(minutes=15)
        bot = self._run_with_items(run_tracker, {1: {"start": first_start.isoformat()}})

        first_message = bot.send_message.call_args_list[0][0][1]
        assert "Too early" not in first_message
        assert "Tracking 1 Test item(s) today" in first_message

    def test_proceeds_once_within_the_guard_window(self, run_tracker):
        now = datetime.datetime.now(run_tracker.HELSINKI_TZ)
        first_start = now + datetime.timedelta(minutes=5)
        bot = self._run_with_items(run_tracker, {1: {"start": first_start.isoformat()}})

        assert "Tracking 1 Test item(s) today" in bot.send_message.call_args_list[0][0][1]

    def test_proceeds_once_the_game_has_already_started(self, run_tracker):
        now = datetime.datetime.now(run_tracker.HELSINKI_TZ)
        past_start = now - datetime.timedelta(minutes=10)
        bot = self._run_with_items(run_tracker, {1: {"start": past_start.isoformat()}})

        assert "Tracking 1 Test item(s) today" in bot.send_message.call_args_list[0][0][1]

    def test_fails_open_when_every_start_field_is_missing(self, run_tracker):
        bot = self._run_with_items(run_tracker, {1: {}, 2: {"start": None}})
        assert "Tracking 2 Test item(s) today" in bot.send_message.call_args_list[0][0][1]

    def test_fails_open_when_start_field_is_unparseable(self, run_tracker):
        bot = self._run_with_items(run_tracker, {1: {"start": "not-a-timestamp"}})
        assert "Tracking 1 Test item(s) today" in bot.send_message.call_args_list[0][0][1]

    def test_uses_only_the_valid_start_among_a_mix(self, run_tracker):
        # One item's start can't be parsed - the guard must still work off
        # the other, valid one rather than failing open entirely.
        now = datetime.datetime.now(run_tracker.HELSINKI_TZ)
        far_future = now + datetime.timedelta(minutes=30)
        bot = self._run_with_items(run_tracker, {
            1: {"start": "not-a-timestamp"},
            2: {"start": far_future.isoformat()},
        })

        assert "Too early to track" in bot.send_message.call_args_list[0][0][1]


class TestAlreadyFinishedGuard:
    """_run()'s bail-out when today's slate exists but every item on it
    is already over - confirmed live (Liiga, 2026-09-26, late evening
    Helsinki time): without this, !liiga start announced "Tracking N
    games today" and then, a fraction of a second later, "all finished,
    stopped" - confusing noise rather than a single clear message."""

    def _run_with_items(self, tracker, items):
        bot = MagicMock()
        stop_event = threading.Event()
        tracker._channels["#chan"] = {"stop_event": stop_event, "thread": None, tracker.STATE_KEY: {}}
        tracker._fetch_today_items = lambda context: items
        tracker._run(bot, "#chan", stop_event)
        return bot

    def test_all_already_ended_sends_one_clear_message_not_tracking_then_stopped(self, run_tracker):
        bot = self._run_with_items(run_tracker, {1: {"ended": True}, 2: {"ended": True}})

        bot.send_message.assert_called_once_with(
            "#chan", "All of today's Test items have already finished.",
        )
        assert "#chan" not in run_tracker._channels

    def test_some_still_active_proceeds_normally(self, run_tracker):
        bot = self._run_with_items(run_tracker, {1: {"ended": True}, 2: {"ended": False}})

        first_message = bot.send_message.call_args_list[0][0][1]
        assert "Tracking 2 Test item(s) today" in first_message

    def test_none_ended_proceeds_normally(self, run_tracker):
        bot = self._run_with_items(run_tracker, {1: {"ended": False}})

        first_message = bot.send_message.call_args_list[0][0][1]
        assert "Tracking 1 Test item(s) today" in first_message


class TestFetchConcurrently:
    def test_returns_a_result_per_item(self, tracker):
        results = tracker._fetch_concurrently([1, 2, 3], lambda item: item * 10)
        assert results == {1: 10, 2: 20, 3: 30}

    def test_empty_items_returns_empty_dict(self, tracker):
        assert tracker._fetch_concurrently([], lambda item: item) == {}

    def test_one_items_exception_does_not_prevent_collecting_the_others(self, tracker):
        # The actual bug this exists to prevent: a bare
        # concurrent.futures.Executor.map() would instead raise the
        # first failing future's exception as soon as its result is
        # reached, aborting collection for every other item too.
        def flaky(item):
            if item == 2:
                raise RuntimeError("boom")
            return item * 10

        results = tracker._fetch_concurrently([1, 2, 3], flaky)
        assert results == {1: 10, 2: None, 3: 30}

    def test_fetches_run_concurrently_not_sequentially(self, tracker):
        def slow(item):
            time.sleep(0.1)
            return item

        start = time.time()
        tracker._fetch_concurrently([1, 2, 3], slow)
        elapsed = time.time() - start

        assert elapsed < 0.25  # sequentially this would take >= 0.3s


class TestAbstractHooks:
    """Every subclass must override these - a base-class instance raising
    NotImplementedError (rather than silently doing nothing wrong) is the
    contract itself, same reasoning as BaseCommand.execute()'s own
    default."""

    def test_fetch_today_items_is_not_implemented(self, tracker):
        with pytest.raises(NotImplementedError):
            tracker._fetch_today_items(None)

    def test_build_initial_state_is_not_implemented(self, tracker):
        with pytest.raises(NotImplementedError):
            tracker._build_initial_state({})

    def test_poll_once_is_not_implemented(self, tracker):
        with pytest.raises(NotImplementedError):
            tracker._poll_once(MagicMock(), "#chan")


class TestTrackingSummaryHook:
    def test_defaults_to_the_same_list_next_uses(self, run_tracker):
        assert run_tracker._format_tracking_summary([1, 2]) == run_tracker._format_period_summary([1, 2])

    def test_start_message_uses_the_tracking_summary_and_next_does_not(self, run_tracker):
        run_tracker._format_tracking_summary = lambda items: "TRACKING-LIST"
        bot = MagicMock()
        stop_event = threading.Event()
        run_tracker._channels["#chan"] = {"stop_event": stop_event, "thread": None, run_tracker.STATE_KEY: {}}
        run_tracker._fetch_today_items = lambda context: {1: {"start": "2020-01-01T00:00:00Z"}}
        run_tracker._run(bot, "#chan", stop_event)
        assert "Tracking 1 Test item(s) today: TRACKING-LIST" in bot.send_message.call_args_list[0][0][1]

        next_bot = MagicMock()
        run_tracker._fetch_next_period = lambda context: ("2026-01-01", {1: "a"})
        run_tracker._run_next(next_bot, "#chan")
        assert "TRACKING-LIST" not in next_bot.send_message.call_args[0][1]


class TestAutomaticStart:
    """What AutoStarter (auto_start.py) relies on: the same start path, but a start that comes to nothing
    goes to the journal, since nobody in the channel asked for it."""

    def _run(self, tracker, items, automatic=True):
        bot = MagicMock()
        stop_event = threading.Event()
        tracker._channels["#chan"] = {"stop_event": stop_event, "thread": None, tracker.STATE_KEY: {}}
        tracker._fetch_today_items = lambda context: items
        tracker._run(bot, "#chan", stop_event, automatic=automatic)
        return bot

    @pytest.mark.parametrize("items, journal", [
        (None, "Error: could not reach the Test API."),
        ({}, "No Test items scheduled today."),
        ({1: {"ended": True}}, "All of today's Test items have already finished."),
    ])
    def test_a_start_that_comes_to_nothing_goes_to_the_journal(self, run_tracker, capsys, items, journal):
        bot = self._run(run_tracker, items)
        bot.send_message.assert_not_called()
        assert f"Test: #chan: automatic start: {journal}" in capsys.readouterr().out
        assert "#chan" not in run_tracker._channels

    def test_a_start_that_tracks_says_so_in_the_channel(self, run_tracker):
        bot = self._run(run_tracker, {1: {"ended": False}})
        assert "Tracking 1 Test item(s) today" in bot.send_message.call_args_list[0][0][1]

    def test_a_manual_start_still_answers_in_the_channel(self, run_tracker):
        bot = self._run(run_tracker, {}, automatic=False)
        bot.send_message.assert_called_once_with("#chan", "No Test items scheduled today.")

    def test_start_automatically_goes_through_start(self, tracker, capsys):
        tracker.start_automatically(MagicMock(), "#chan")
        assert tracker.is_tracking("#chan")
        assert "Test: #chan: Checking today's Test items..." in capsys.readouterr().out

    def test_start_automatically_does_not_start_a_second_tracker(self, tracker):
        tracker._start(MagicMock(), "#chan")
        entry = tracker._channels["#chan"]
        tracker.start_automatically(MagicMock(), "#chan")
        assert tracker._channels["#chan"] is entry

    def test_a_stop_is_remembered(self, tracker):
        assert tracker.last_stopped("#chan") is None
        tracker._start(MagicMock(), "#chan")
        before = datetime.datetime.now(tracker.HELSINKI_TZ)
        tracker._stop("#chan")
        assert tracker.last_stopped("#chan") >= before
        assert not tracker.is_tracking("#chan")

    def test_a_stop_with_nothing_running_is_not(self, tracker):
        tracker._stop("#chan")
        assert tracker.last_stopped("#chan") is None

    def test_a_stop_is_remembered_after_a_restart(self, tracker):
        tracker._start(MagicMock(), "#chan")
        tracker._stop("#chan")
        stopped_at = tracker.last_stopped("#chan")
        assert MinimalTracker().last_stopped("#chan") == stopped_at  # a new process reads it back

    def test_a_stop_with_nothing_running_is_not_saved_either(self, tracker):
        tracker._stop("#chan")
        assert MinimalTracker().last_stopped("#chan") is None

    def test_a_stop_is_still_made_when_it_cannot_be_saved(self, tracker, monkeypatch, tmp_path, capsys):
        import database
        monkeypatch.setattr(database, "DB_FILE", str(tmp_path / "missing-dir" / "db.sqlite3"))
        tracker._start(MagicMock(), "#chan")
        assert tracker._stop("#chan") == "Stopped live Test tracking."
        assert tracker.last_stopped("#chan") is not None
        assert "Tracker memory: failed to record a stop" in capsys.readouterr().out

    def test_first_start_is_the_earliest_usable_one(self, tracker):
        tracker.START_TIME_KEY = "start"
        items = {1: {"start": "2026-11-14T17:00:00Z"}, 2: {"start": "2026-11-14T15:00:00Z"}, 3: {"start": "x"}}
        assert tracker.first_start(items) == datetime.datetime(2026, 11, 14, 15, 0, tzinfo=datetime.timezone.utc)
        assert tracker.first_start({1: {}}) is None
