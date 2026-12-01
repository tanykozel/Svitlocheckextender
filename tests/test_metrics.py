import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from svitlo_notifier.api import ApiError
from svitlo_notifier.bot import WATCH_QUEUES, Bot, BotState, Subscription
from svitlo_notifier.cli import metrics_record
from svitlo_notifier.metrics import merge_run
from svitlo_notifier.schedule import KYIV
from svitlo_notifier.telegram import TelegramError
from tests.test_bot import FakeDirectory
from tests.test_planner import TODAY, TOMORROW, block, day_slots


def msg(update_id, chat, text):
    return {"update_id": update_id, "message": {"chat": {"id": chat}, "text": text}}


class DashboardCounterTests(unittest.TestCase):
    """US-16: the owner sees requests, outcomes and failures without any personal data."""

    def setUp(self):
        self.state = BotState()
        self.dir = FakeDirectory()
        self.bot = Bot(self.dir, lambda *_a: None, self.state)

    def test_requests_and_outcomes_are_counted_by_kind(self):
        self.bot.process_updates([msg(1, 5, "/start"), msg(2, 5, "/start")])  # the first is superseded
        self.bot.process_updates([{"update_id": 3, "callback_query": {
            "id": "q", "data": "r:16", "message": {"chat": {"id": 5}}}}])
        self.bot.process_updates([msg(4, 5, "Нівідкіля")])  # quiz answer, not found
        self.bot.process_updates([msg(5, 5, "сусли")])
        self.bot.process_updates([{"update_id": 6, "callback_query": {
            "id": "q", "data": "s:179889", "message": {"chat": {"id": 5}}}}])
        self.bot.process_updates([msg(11, 5, "1")])  # the house (owner, 01.12: always asked)
        self.bot.process_updates([msg(7, 6, "привіт"), msg(8, 7, "/foo"),
                                  {"update_id": 9, "message": {"chat": {"id": 8}, "sticker": {}}}])
        self.bot.process_updates([msg(10, 5, "/stop")])
        stats = self.bot.stats
        self.assertEqual(stats["request:/start"], 1)
        self.assertEqual(stats["request:superseded"], 1)
        self.assertEqual(stats["request:button"], 2)
        self.assertEqual(stats["request:quiz_answer"], 3, "town, the not-found answer, and the house")
        self.assertEqual(stats["request:unknown_text"], 1)
        self.assertEqual(stats["request:unknown_command"], 1)
        self.assertEqual(stats["request:media"], 1)
        self.assertEqual(stats["outcome:not_found"], 1)
        self.assertEqual(stats["outcome:subscribed"], 1)
        self.assertEqual(stats["outcome:unsubscribed"], 1)

    def test_failures_are_counted(self):
        def down(*_a):
            raise ApiError("down")
        self.dir.cities = down
        self.bot.process_updates([msg(1, 5, "/start")])
        self.bot.process_updates([{"update_id": 2, "callback_query": {
            "id": "q", "data": "r:16", "message": {"chat": {"id": 5}}}}])
        self.assertEqual(self.bot.stats["failure:ztoe"], 1)

        self.state.subs = {"1": Subscription(3, 1, "A"), "2": Subscription(4, 1, "B")}

        def send(chat, *_a):
            raise TelegramError("blocked" if chat == 1 else "timeout")
        bot = Bot(self.dir, send, self.state)
        bot.send_alerts(datetime(2026, 10, 13, 7, 40, tzinfo=KYIV), is_gone=lambda e: "blocked" in str(e))
        self.assertEqual((bot.stats["failure:chat_gone"], bot.stats["failure:telegram_send"]), (1, 1))

    def test_record_has_no_chat_ids_or_addresses(self):
        self.state.subs = {"123456789": Subscription(1, 2, "с. Сусли, вул. Центральна 5", lead_minutes=60)}
        self.state.sessions = {"987654321": {"step": "city"}}
        record = metrics_record(self.bot, {"username": "svitlo_lyusia_zt_bot"}, 3, 1.5)
        self.assertEqual((record["subscribers"], record["quizzes"]), (1, 1))
        self.assertEqual(record["by_queue"], {"1.2": 1})
        self.assertEqual(record["by_lead"], {"60": 1})
        text = json.dumps(record, ensure_ascii=False)
        for secret in ("123456789", "987654321", "Сусли", "Центральна 5"):
            self.assertNotIn(secret, text)


    def test_free_text_topics_are_counted_but_the_text_is_not_published(self):
        self.bot.note_free_text("Коли завтра буде світло на вул. Центральна 5?", today="2026-11-11")
        record = metrics_record(self.bot, {}, 1, 0)
        self.assertEqual(record["freetext"], {"address": 1, "power": 1, "schedule": 1})
        text = json.dumps(record, ensure_ascii=False)
        for secret in ("Коли", "Центральна", "5?"):
            self.assertNotIn(secret, text)


class ReachableSubscribersAndReplyTimeTests(unittest.TestCase):
    """After a bot switch, only people the new bot can reach count as active; reply waits feed the SLA."""

    def setUp(self):
        self.state = BotState(bot_id=2)  # the new bot
        self.state.subs = {"1": Subscription(1, 2, "A", bot_id=1), "2": Subscription(1, 2, "B", bot_id=1)}
        self.bot = Bot(FakeDirectory(), lambda *_a: None, self.state)

    def test_old_subscribers_wait_until_they_write_to_the_new_bot(self):
        record = metrics_record(self.bot, {}, 0, 0)
        self.assertEqual((record["subscribers"], record["subscribers_waiting"]), (0, 2))
        self.bot.process_updates([{"update_id": 1, "message": {"chat": {"id": 1}, "text": "/start", "date": 1000}}],
                                 now=1090)
        record = metrics_record(self.bot, {}, 1, 0)
        self.assertEqual((record["subscribers"], record["subscribers_waiting"]), (1, 1))
        self.assertEqual(record["reply_waits"], [90], "the message waited 90 s for a run")

    def test_waiting_requests_are_counted_by_type(self):
        msg = lambda uid, text, date: {"update_id": uid, "message": {"chat": {"id": 1}, "text": text, "date": date}}
        updates = [msg(1, "/start", 1000), msg(2, "/status", 1030), msg(3, "/status", 1060)]
        self.bot.note_queue(updates)
        self.bot.note_queue([msg(4, "/help", 1100)])  # later reads in the same run do not count as "waiting"
        self.bot.process_updates(updates, now=1090)
        record = metrics_record(self.bot, {}, 3, 0)
        self.assertEqual(record["queued_at_start"], 3)
        self.assertEqual(record["queued_by_kind"], {"/start": 1, "/status": 2})
        self.assertEqual(record["waits_by_kind"], {"/start": [90], "/status": [30, 60]})

    def test_a_delivered_alert_also_counts_as_reachable(self):
        self.bot.send_alerts(datetime(2026, 10, 13, 7, 40, tzinfo=KYIV))
        self.assertEqual({s.bot_id for s in self.state.subs.values()}, {2})

    def test_funnel_started_the_bot_versus_chose_an_address(self):
        msg = lambda uid, chat, text: {"update_id": uid, "message": {"chat": {"id": chat}, "text": text, "date": 1}}
        self.bot.process_updates([msg(1, 1, "/status"), msg(2, 50, "/help"), msg(3, 51, "/start")], now=2)
        record = metrics_record(self.bot, {}, 3, 0)
        self.assertEqual(record["started"], 4, "three wrote to the new bot, and subscriber 2 started it earlier")
        self.assertEqual(record["started_no_address"], 2, "50 and 51 have not chosen an address yet")
        self.assertTrue(all(k.startswith("chat#") for k in self.state.seen), "stored as keyed tags, not chat ids")
        self.assertFalse({"1", "50", "51"} & set(self.state.seen))
        self.state.switch_bot(3)
        self.assertEqual(self.state.seen, {}, "counted again for a new bot")

    def test_new_subscription_belongs_to_the_current_bot(self):
        self.bot.subscribe(3, 1, 2, "C")
        self.assertEqual(self.state.subs["3"].bot_id, 2)
        self.assertEqual(BotState.from_dict(self.state.to_dict()).subs["3"].bot_id, 2)


class AlertTimelinessTests(unittest.TestCase):
    """Spec §6: >= 95% of schedule changes alerted at least 15 minutes ahead."""

    def setUp(self):
        self.state = BotState(bot_id=2)
        self.state.subs = {"1": Subscription(1, 2, "A", lead_minutes=30, bot_id=2)}
        self.bot = Bot(FakeDirectory(), lambda *_a: None, self.state)

    def test_notice_of_each_alert_is_recorded(self):
        self.bot.send_alerts(datetime(2026, 10, 13, 7, 40, tzinfo=KYIV))  # 08:00 off, 20 min ahead
        self.bot.send_alerts(datetime(2026, 10, 13, 12, 10, tzinfo=KYIV))  # 12:00 on, sent 10 min late
        self.assertEqual(self.bot.alert_notices, [[20, 30], [-10, 30]])
        self.assertEqual(metrics_record(self.bot, {}, 0, 0)["alert_notices"], [[20, 30], [-10, 30]])
        self.assertNotIn("outcome:alert_missed", self.bot.stats)

    def test_event_that_passed_with_no_alert_is_missed(self):
        self.bot.send_alerts(datetime(2026, 10, 13, 7, 40, tzinfo=KYIV))
        self.bot.send_alerts(datetime(2026, 10, 13, 13, 0, tzinfo=KYIV))  # run gap: 12:00 is too old to catch up
        self.assertEqual(self.bot.stats["outcome:alert_missed"], 1)
        self.bot.send_alerts(datetime(2026, 10, 13, 13, 10, tzinfo=KYIV))
        self.assertEqual(self.bot.stats["outcome:alert_missed"], 1, "counted once")

    def test_first_check_is_only_a_baseline(self):
        self.bot.send_alerts(datetime(2026, 10, 13, 13, 0, tzinfo=KYIV))
        self.assertNotIn("outcome:alert_missed", self.bot.stats)


class ScheduleChangeTrackingTests(unittest.TestCase):
    """Context for the dashboard: how often ZTOE publishes or changes a day's schedule."""

    def setUp(self):
        self.state = BotState()
        self.bot = Bot(FakeDirectory(), lambda *_a: None, self.state)
        self.now = datetime(2026, 10, 13, 15, 0, tzinfo=KYIV)

    def test_first_look_is_a_baseline_then_publish_and_change_are_counted(self):
        self.bot.track_schedule((1, 2), TODAY, self.now)
        self.assertEqual(self.bot.schedule_events, [])
        self.bot.track_schedule((1, 2), TODAY + TOMORROW, self.now)
        self.bot.track_schedule((1, 2), TODAY + TOMORROW, self.now)  # unchanged: nothing new
        self.bot.track_schedule((1, 2), TODAY + day_slots("14.10.2026", block(0, 4)), self.now)
        self.assertEqual([(e["queue"], e["day"], e["kind"]) for e in self.bot.schedule_events],
                         [("1.2", "2026-10-14", "published"), ("1.2", "2026-10-14", "changed")])
        self.assertEqual(self.bot.stats["schedule:changed"], 1)
        published, changed = self.bot.schedule_events
        self.assertEqual(published["notice_min"], 9 * 60, "tomorrow published 9 h before midnight")
        self.assertEqual(changed["notice_min"], 11 * 60, "first edited half-hour is 02:00 tomorrow")
        self.assertEqual(changed["more_off_min"], 120, "two more hours without power")
        restored = BotState.from_dict(self.state.to_dict())
        self.assertEqual(restored.watch, self.state.watch)

    def test_older_storage_format_is_a_baseline_not_a_change(self):
        self.state.watch = {"1.2": {"2026-10-13": "0123456789abcdef"}}  # fingerprint from the first version
        self.bot.track_schedule((1, 2), TODAY, self.now)
        self.assertEqual(self.bot.schedule_events, [], "a format upgrade is not ZTOE changing the schedule")
        self.assertEqual(len(self.state.watch["1.2"]["2026-10-13"]), 48)

    def test_last_minute_and_after_the_fact_changes(self):
        self.bot.track_schedule((1, 2), TODAY, self.now)
        extra = day_slots("13.10.2026", {**block(8, 12), **block(16, 17), **block(18, 20, "yellow")})
        self.bot.track_schedule((1, 2), extra, self.now)  # at 15:00, 16:00-17:00 becomes an outage
        self.assertEqual(self.bot.schedule_events[-1]["notice_min"], 60)
        self.assertEqual(self.bot.schedule_events[-1]["more_off_min"], 60)
        earlier = day_slots("13.10.2026", {**block(8, 11), **block(16, 17), **block(18, 20, "yellow")})
        self.bot.track_schedule((1, 2), earlier, self.now)  # the morning outage edited afterwards
        self.assertEqual(self.bot.schedule_events[-1]["notice_min"], -240)
        self.assertEqual(self.bot.schedule_events[-1]["more_off_min"], -60)

    def test_all_queues_are_watched_every_30_minutes(self):
        directory = FakeDirectory()
        bot = Bot(directory, lambda *_a: None, self.state)
        bot.watch_all_queues(self.now)
        bot.watch_all_queues(self.now.replace(minute=20))
        self.assertEqual(len(directory.schedule_calls), len(WATCH_QUEUES))
        bot.watch_all_queues(self.now.replace(minute=31))
        self.assertEqual(len(directory.schedule_calls), 2 * len(WATCH_QUEUES))

    def test_server_does_not_watch_other_queues(self):
        directory = FakeDirectory()
        bot = Bot(directory, lambda *_a: None, self.state)
        bot.watch_all = False  # D5 on the always-on server
        bot.watch_all_queues(self.now)
        self.assertEqual(directory.schedule_calls, [], "no extra ZTOE requests")


class MergeTests(unittest.TestCase):
    def test_runs_daily_totals_and_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            record = {"ts": "2026-10-13T19:00:00+03:00", "subscribers": 2, "requests": {"/start": 2, "superseded": 4},
                      "outcomes": {"alert_sent": 1}, "failures": {"ztoe": 1},
                      "schedule_events": [{"queue": "1.2", "day": "2026-10-14", "kind": "published"}]}
            merge_run(folder, record, {"run_id": "1", "event": "schedule", "outcome": "success",
                                       "sha": "4be2657", "ref": "main"})
            crashed = merge_run(folder, None, {"run_id": "2", "event": "schedule", "outcome": "failure"})
            self.assertEqual(crashed["failures"], {"run_crashed": 1})
            history = json.loads((folder / "history.json").read_text())
            self.assertEqual([h["run_id"] for h in history], ["1", "2"])
            self.assertNotIn("schedule_events", history[0])
            self.assertEqual((history[0]["sha"], history[0]["ref"]), ("4be2657", "main"), "which version ran, for deploys")
            self.assertEqual(len(json.loads((folder / "events.json").read_text())), 1)
            day = json.loads((folder / "daily.json").read_text())["2026-10-13"]
            self.assertEqual((day["requests"], day["alerts"], day["subscribers_max"]), (2, 1, 2))
            self.assertEqual(day["failures"]["ztoe"], 1)
            all_days = json.loads((folder / "daily.json").read_text()).values()
            self.assertEqual(sum(d["failed_runs"] for d in all_days), 1, "the crashed run is counted on its own day")

    def test_workflow_command_records_the_version_from_github(self):
        import io, os
        from contextlib import redirect_stdout
        from unittest import mock
        from svitlo_notifier import cli
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), \
             mock.patch.dict(os.environ, {"GITHUB_SHA": "4be2657a8f7d4bb0", "GITHUB_REF_NAME": "main",
                                          "GITHUB_RUN_ID": "9", "GITHUB_EVENT_NAME": "schedule"}):
            self.assertEqual(cli.main(["metrics-merge", "--record", str(Path(tmp) / "none.json"), "--into", tmp]), 0)
            entry = json.loads((Path(tmp) / "history.json").read_text())[0]
        self.assertEqual((entry["sha"], entry["ref"], entry["run_id"]), ("4be2657", "main", "9"))


if __name__ == "__main__":
    unittest.main()


class ZtoeRequestLogTests(unittest.TestCase):
    """Owner, 28.11: the dashboard shows requests to ZTOE by type, failures, and the last successful connection."""

    def test_counts_by_type_and_last_success(self):
        from svitlo_notifier.api import RequestLog
        log = RequestLog()
        at = datetime(2026, 11, 28, 17, 0, tzinfo=KYIV)
        log.note("api-schedule.php", ok=True, now=at)
        log.note("api-schedule.php", ok=False)
        log.note("api-address.php", ok=False)
        log.note("pw_accidents", ok=True, now=at)
        counts, last_ok = log.take()
        self.assertEqual(counts, {"schedule": [1, 1], "address": [0, 1], "emergency": [1, 0]})
        self.assertEqual(last_ok, {"schedule": "2026-11-28T17:00:00+02:00", "emergency": "2026-11-28T17:00:00+02:00"})
        self.assertEqual(log.take()[0], {}, "counts are per window")
        self.assertEqual(log.take()[1]["schedule"], "2026-11-28T17:00:00+02:00", "the last success is kept")

    def test_a_failed_request_is_counted_without_its_address(self):
        from unittest import mock
        from svitlo_notifier import api
        client = api.GpvClient()
        with mock.patch.object(api.urllib.request, "urlopen", side_effect=OSError("timed out")):
            with self.assertRaises(api.ApiError):
                client.addresses("179877")
        state = BotState()
        record = metrics_record(Bot(FakeDirectory(), lambda *_a: None, state), {}, 0, 0)
        self.assertEqual(record["ztoe_requests"].get("address"), [0, 1])
        self.assertNotIn("179877", json.dumps(record), "no street ids on the public dashboard")


class BackOffTests(unittest.TestCase):
    """Owner, 28.11 (A): after 2 failures in a row a ZTOE service is paused for 15 minutes, then tried again."""

    def setUp(self):
        from svitlo_notifier.api import RequestLog
        self.t = 1_000_000.0
        self.log = RequestLog(clock=lambda: self.t)

    def test_pause_after_two_failures_then_one_retry(self):
        from svitlo_notifier.api import ApiPaused
        self.log.note("api-schedule.php", ok=False)
        self.log.check("api-schedule.php")  # one failure: still allowed
        self.log.note("api-address.php", ok=False)  # the same site
        with self.assertRaises(ApiPaused):
            self.log.check("api-rem.php")
        self.log.check("pw_accidents")  # the emergency service is separate
        self.assertIn("site", self.log.paused())
        self.t += 15 * 60
        self.log.check("api-schedule.php")  # after 15 minutes: one try
        self.log.note("api-schedule.php", ok=False)
        with self.assertRaises(ApiPaused):
            self.log.check("api-schedule.php")  # failed again: paused again at once
        self.t += 15 * 60
        self.log.note("api-schedule.php", ok=True)
        self.log.check("api-schedule.php")
        self.assertEqual(self.log.paused(), {})

    def test_a_paused_site_makes_no_request(self):
        from unittest import mock
        from svitlo_notifier import api
        log = api.RequestLog(clock=lambda: self.t)
        log.note("api-schedule.php", ok=False)
        log.note("api-schedule.php", ok=False)
        with mock.patch.object(api, "REQUESTS", log), mock.patch.object(api.urllib.request, "urlopen") as urlopen:
            with self.assertRaises(api.ApiPaused):
                api.GpvClient().schedule(1, 2)
            urlopen.assert_not_called()


class SkippedIsNotAFailureTests(unittest.TestCase):
    """Owner, 28.11: requests skipped during a back-off pause were never sent, so they are not failures."""

    def test_paused_schedule_request_is_counted_as_skipped(self):
        from svitlo_notifier.api import ApiPaused
        state = BotState()
        state.subs["7"] = Subscription(1, 2, "A")
        directory = FakeDirectory()
        directory.schedule = lambda *_a: (_ for _ in ()).throw(ApiPaused("paused"))
        bot = Bot(directory, lambda *_a: None, state)
        bot.process_updates([{"update_id": 1, "message": {"chat": {"id": 7}, "text": "/schedule"}}])
        self.assertEqual(bot.stats["failure:ztoe"], 0)
        self.assertEqual(bot.stats["outcome:ztoe_skipped_paused"], 1)
        directory.schedule = lambda *_a: (_ for _ in ()).throw(ApiError("timed out"))
        bot.process_updates([{"update_id": 2, "message": {"chat": {"id": 7}, "text": "/schedule"}}])
        self.assertEqual(bot.stats["failure:ztoe"], 1, "a real failure still counts")

    def test_background_refresh_does_not_count_skipped_queues(self):
        from svitlo_notifier.api import ApiPaused
        from svitlo_notifier.cache import ScheduleCache

        class Paused:
            def schedule(self, *_a):
                raise ApiPaused("paused")
        cache = ScheduleCache(Paused())
        self.assertEqual(cache.refresh([(1, 2), (4, 2)]), 0)
        self.assertEqual(cache.take_errors(), 0)
