import unittest
from datetime import datetime, timedelta

from svitlo_notifier.api import ApiError
from svitlo_notifier.bot import Bot, BotState, Subscription, house_numbers, match, normalize
from svitlo_notifier.planner import State
from svitlo_notifier.schedule import KYIV
from svitlo_notifier.telegram import TelegramError
from tests.test_planner import TODAY


class FakeDirectory:
    def __init__(self):
        self.schedule_calls = []

    def rems(self):
        return [{"id": "16", "name": "Звягельський"}, {"id": "7", "name": "Житомирський"}]

    def cities(self, rem_id):
        return [{"id": "16823", "name": "м. Звягель", "rem_id": rem_id},
                {"id": "17012", "name": "с. Сусли", "rem_id": rem_id},
                {"id": "16951", "name": "с. Мокляки", "rem_id": rem_id},
                {"id": "17028", "name": "с. Хутір-Мокляки", "rem_id": rem_id}]

    def streets(self, city_id):
        if city_id == "16823":  # a big town: more streets than fit as buttons
            return [{"id": str(i), "name": f"вул. Вулиця {i}"} for i in range(40)] + [
                {"id": "500", "name": "вул. Центральна"}]
        return [{"id": "179892", "name": "вул. Центральна"}, {"id": "179889", "name": "вул. Садова"}]

    def addresses(self, street_id):
        if street_id == "179889":  # whole street in one queue
            return [{"id": "1", "name": "1 - побутові споживачі, 3 - побутові споживачі",
                     "cherga": 2, "pidcherga": 2}]
        return [{"id": "1", "name": "10 - побутові споживачі, 12А - побутові споживачі", "cherga": 3, "pidcherga": 1},
                {"id": "2", "name": "14 - побутові споживачі", "cherga": 5, "pidcherga": 2}]

    def schedule(self, queue, subqueue):
        self.schedule_calls.append((queue, subqueue))
        return TODAY


class BotTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.state = BotState()
        self.dir = FakeDirectory()
        self.bot = Bot(self.dir, lambda chat, text, buttons: self.sent.append((chat, text, buttons)), self.state)

    def last(self):
        return self.sent[-1]

    def updates(self, *items):
        out = []
        for i, item in enumerate(items, start=100 + len(self.sent)):
            if item.startswith("btn:"):
                out.append({"update_id": i, "callback_query": {
                    "id": f"q{i}", "data": item[4:], "message": {"chat": {"id": 42}}}})
            else:
                out.append({"update_id": i, "message": {"chat": {"id": 42}, "text": item}})
        return out

    def test_full_quiz_with_typed_village_street_and_house(self):
        self.bot.process_updates(self.updates("/start"))
        chat, text, buttons = self.last()
        self.assertEqual(chat, 42)
        self.assertIn("1/4", text)
        self.assertIn(("Звягельський", "r:16"), [b for row in buttons for b in row])

        self.bot.process_updates(self.updates("btn:r:16"))
        _, text, buttons = self.last()
        self.assertIn("2/4", text)
        labels = [b[0] for row in buttons for b in row]
        self.assertEqual(labels, ["м. Звягель"], "only towns are offered as buttons, villages are typed")

        self.bot.process_updates(self.updates("сусли"))
        _, text, buttons = self.last()
        self.assertIn("3/4. с. Сусли", text)
        self.assertEqual(len(buttons), 1)

        self.bot.process_updates(self.updates("btn:s:179892"))
        self.assertIn("4/4", self.last()[1])

        last_update = self.updates("12а")
        self.bot.process_updates(last_update)
        _, text, _ = self.last()
        self.assertIn("✅", text)
        self.assertIn("черга 3.1", text)
        sub = self.state.subs["42"]
        # data minimisation (16.10): the house number decides the queue but is not shown in the label
        self.assertEqual((sub.queue, sub.subqueue, sub.label), (3, 1, "с. Сусли, вул. Центральна"))
        self.assertEqual(sub.house, "12а", "kept (encrypted) only for the 2-hourly queue re-check")
        self.assertNotIn("12а", text.lower())
        self.assertNotIn("42", self.state.sessions)
        self.assertEqual(self.state.offset, last_update[-1]["update_id"] + 1, "offset confirms handled updates")

    def test_house_is_asked_even_when_the_whole_street_is_one_queue(self):
        # Owner, 01.12: the house is mandatory (emergency alerts name only the person's house).
        self.bot.process_updates(self.updates("/start", "btn:r:16", "Сусли", "btn:s:179889"))
        self.assertIn("4/4", self.last()[1])
        self.assertNotIn("42", self.state.subs, "not subscribed without a house")
        self.bot.process_updates(self.updates("1"))
        self.assertIn("черга 2.2", self.last()[1])
        self.assertEqual(self.state.subs["42"].house, "1")

    def test_big_town_asks_to_type_street(self):
        self.bot.process_updates(self.updates("/start", "btn:r:16", "btn:c:16823"))
        self.assertIn("напиши назву вулиці", self.last()[1])
        self.bot.process_updates(self.updates("Центральна"))
        self.assertIn("4/4", self.last()[1])

    def test_ambiguous_and_unknown_answers(self):
        self.bot.process_updates(self.updates("/start", "btn:r:16", "мокл"))
        _, text, buttons = self.last()
        self.assertIn("кілька варіантів", text)
        self.assertEqual([b[1] for row in buttons for b in row], ["c:16951", "c:17028"])
        self.bot.process_updates(self.updates("btn:c:17028"))
        self.assertIn("3/4. с. Хутір-Мокляки", self.last()[1], "name remembered for the tapped option")
        self.bot.process_updates(self.updates("/start", "btn:r:16", "Атлантида"))
        self.assertIn("Не знайшла", self.last()[1])

    def test_exact_name_beats_partial(self):
        found = match(FakeDirectory().cities("16"), "Мокляки")
        self.assertEqual([c["id"] for c in found], ["16951"])

    def test_unknown_house_and_stop(self):
        self.bot.process_updates(self.updates("/start", "btn:r:16", "Сусли", "btn:s:179892", "99"))
        self.assertIn("Не знайшла будинок", self.last()[1])
        self.bot.process_updates(self.updates("10"))
        self.assertIn("42", self.state.subs)
        self.bot.process_updates(self.updates("/stop"))
        self.assertNotIn("42", self.state.subs)

    def test_api_failure_tells_user_and_continues(self):
        def broken(_rem):
            raise ApiError("down")
        self.dir.cities = broken
        self.bot.process_updates(self.updates("/start", "btn:r:16"))
        self.assertIn("щось пішло не так", self.last()[1])
        self.assertIsNotNone(self.state.offset)

    def test_ztoe_down_on_schedule_or_status_says_so_with_the_official_link(self):
        # Owner, 28.11: «щось пішло не так під час пошуку… /start» confused subscribers: not a search.
        self.state.subs["42"] = Subscription(3, 1, "с. Сусли, вул. Центральна")
        def down(*_a):
            raise ApiError("timeout")
        self.dir.schedule = down
        for command in ("/schedule", "/status"):
            self.bot.process_updates(self.updates(command))
            self.assertIn("Не вдалося отримати графік від Житомиробленерго", self.last()[1])
            self.assertIn("ztoe.com.ua", self.last()[1])
            self.assertNotIn("/start", self.last()[1])

    def test_street_found_without_the_apostrophe(self):
        streets = [{"id": "1", "name": "вул. Левка Лук'яненка"}, {"id": "2", "name": "вул. Лесі Українки"}]
        for typed in ("Левка Лукяненка", "Лукяненка", "Лук’яненка", "Лук'яненка"):
            self.assertEqual([o["id"] for o in match(streets, typed)], ["1"], typed)

    def test_alerts_fetch_each_queue_once_and_drop_blocked_chats(self):
        self.state.subs = {"1": Subscription(3, 1, "A"), "2": Subscription(3, 1, "B"),
                           "3": Subscription(3, 1, "C")}
        sends = []

        def send(chat, text, _buttons):
            if chat == 3:
                raise TelegramError("sendMessage rejected: Forbidden: bot was blocked by the user")
            sends.append((chat, text))

        bot = Bot(self.dir, send, self.state)
        now = datetime(2026, 10, 13, 7, 40, tzinfo=KYIV)
        sent = bot.send_alerts(now, is_gone=lambda e: "blocked" in str(e))
        self.assertEqual(sent, 2)
        self.assertEqual(self.dir.schedule_calls, [(3, 1)])
        self.assertEqual([c for c, _ in sends], [1, 2])
        self.assertTrue(sends[0][1].startswith("[A] 🔴"))
        self.assertNotIn("3", self.state.subs)
        self.assertEqual(bot.send_alerts(now), 0, "no duplicates on the next tick")

    def test_state_round_trip(self):
        self.bot.process_updates(self.updates("/start", "btn:r:16", "Сусли", "btn:s:179889", "1"))
        restored = BotState.from_dict(self.state.to_dict())
        self.assertEqual(restored.subs["42"].queue, 2)
        self.assertEqual(restored.offset, self.state.offset)


class AddressAndSettingsTests(BotTests.__base__):
    """US-8 one address / change it, US-9 warning time, US-10 schedule view."""

    def setUp(self):
        self.sent = []
        self.state = BotState()
        self.dir = FakeDirectory()
        self.bot = Bot(self.dir, lambda chat, text, buttons: self.sent.append((chat, text, buttons)), self.state)
        self.n = 0

    def say(self, *items):
        out = []
        for item in items:
            self.n += 1
            if item.startswith("btn:"):
                out.append({"update_id": self.n, "callback_query": {
                    "id": str(self.n), "data": item[4:], "message": {"chat": {"id": 7}}}})
            else:
                out.append({"update_id": self.n, "message": {"chat": {"id": 7}, "text": item}})
        self.bot.process_updates(out)
        return self.sent[-1]

    def subscribe_sadova(self):
        return self.say("/start", "btn:r:16", "Сусли", "btn:s:179889", "3")

    def test_start_when_subscribed_just_shows_the_address_without_asking(self):
        self.subscribe_sadova()
        _, text, buttons = self.say("/start")
        self.assertIn("Я вже стежу за твоєю адресою: с. Сусли, вул. Садова (черга 2.2)", text)
        self.assertIn("«Змінити адресу» в меню", text)
        self.assertIsNone(buttons, "no Змінити/Залишити question - the user decides via the menu")
        self.assertEqual(self.state.subs["7"].queue, 2)
        self.assertIn("залишаю", self.say("btn:a:keep")[1], "old buttons from earlier messages still answer politely")

    def test_change_address_replaces_old_one_and_keeps_lead(self):
        self.subscribe_sadova()
        self.say("/setting", "btn:l:60")
        self.state.subs["7"].alerts.sent["off@x"] = "2026-10-13T08:00:00+03:00"
        self.say("/change", "btn:r:16", "Сусли", "btn:s:179892")
        _, text, _ = self.say("14")
        self.assertIn("✅ Адресу змінено", text)
        self.assertEqual(len(self.state.subs), 1)
        sub = self.state.subs["7"]
        self.assertEqual((sub.queue, sub.subqueue, sub.lead_minutes), (5, 2, 60))
        self.assertEqual(sub.alerts.sent, {}, "alert history restarts for the new queue")

    def test_settings_lead_time_changes_when_alerts_fire(self):
        self.subscribe_sadova()
        _, text, buttons = self.say("/setting")
        self.assertIn("Зараз: 30 хв", text)
        self.assertEqual([b[1] for b in buttons[0]], ["l:15", "l:30", "l:60"])
        self.assertTrue(buttons[0][1][0].startswith("✓"))
        self.assertIn("за 60 хв", self.say("btn:l:60")[1])

        sent = []
        bot = Bot(self.dir, lambda chat, text, _b: sent.append(text), self.state)
        bot.send_alerts(datetime(2026, 10, 13, 7, 10, tzinfo=KYIV))  # 50 min before the 08:00 outage
        self.assertEqual(len(sent), 1)
        self.assertIn("За ~50 хв", sent[0])

    def test_unknown_lead_value_is_ignored(self):
        self.subscribe_sadova()
        self.say("btn:l:999")
        self.assertEqual(self.state.subs["7"].lead_minutes, 30)

    def test_schedule_command(self):
        self.assertIn("Спершу обери адресу", self.say("/schedule")[1])
        self.subscribe_sadova()
        _, text, _ = self.say("/schedule")
        self.assertIn("черга 2.2", text)
        self.assertIn("https://www.ztoe.com.ua/unhooking-search.php", text)


class HelperTests(unittest.TestCase):
    def test_normalize_and_house_numbers(self):
        self.assertEqual(normalize("  вул.  Кам’яна "), "кам'яна")
        self.assertEqual(normalize("с. Сусли"), "сусли")
        self.assertEqual(house_numbers("25 - побутові споживачі, 27А - побутові споживачі"), ["25", "27а"])
        self.assertEqual(house_numbers("5/1"), ["5/1"])




class BroadcastTests(unittest.TestCase):
    """Owner, 28.11: one announcement to every subscriber, e.g. when the schedule is unavailable."""

    def setUp(self):
        self.sent = []
        self.state = BotState()
        self.state.subs = {"1": Subscription(1, 2, "A"), "2": Subscription(4, 2, "B"), "3": Subscription(1, 1, "C")}

        def send(chat, text, buttons):
            if chat == 2:
                raise TelegramError("timeout")
            self.sent.append((chat, text))
            return 500 + chat

        self.bot = Bot(FakeDirectory(), send, self.state)

    def test_every_subscriber_gets_it_once_and_it_is_cleaned_later(self):
        self.assertEqual(self.bot.broadcast("Графік тимчасово недоступний"), 2)
        self.assertEqual(sorted(c for c, _t in self.sent), [1, 3])
        self.assertIn("1", self.state.history, "remembered, so it disappears after ~2 days")
        self.assertIn("2", self.state.subs, "an unreachable chat is skipped, never unsubscribed")
        self.assertEqual(self.bot.stats["failure:telegram_send"], 1)

    def test_the_file_is_sent_once_and_removed(self):
        import tempfile
        from pathlib import Path
        from svitlo_notifier.cli import _send_broadcast
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "broadcast.txt"
            file.write_text("  Привіт від Люсі 💡\n", encoding="utf-8")
            self.assertEqual(_send_broadcast(self.bot, file), 2)
            self.assertFalse(file.exists())
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.assertEqual(_send_broadcast(self.bot, file), 0, "nothing left to send")
        self.assertEqual(self.sent[0][1], "Привіт від Люсі 💡")

if __name__ == "__main__":
    unittest.main()


class QueueChangeTests(unittest.TestCase):
    """US-11: ZTOE moves an address to another queue -> the bot follows and tells the user."""

    def setUp(self):
        self.sent = []
        self.state = BotState()
        self.dir = FakeDirectory()
        self.calls = []
        original = self.dir.addresses
        self.rows = {"179892": original("179892"), "179889": original("179889")}
        self.dir.addresses = lambda street: (self.calls.append(street), self.rows[street])[1]
        self.bot = Bot(self.dir, lambda chat, text, buttons: self.sent.append((chat, text)), self.state)
        self.t0 = datetime(2026, 10, 13, 9, 0, tzinfo=KYIV)

    def sub(self, chat, street, house, queue=(3, 1)):
        s = Subscription(*queue, f"Сусли {chat}", street_id=street, house=house,
                         checked_at=self.t0.isoformat())
        s.alerts.sent["off@x"] = "2026-10-13T08:00:00+03:00"
        self.state.subs[str(chat)] = s
        return s

    def test_after_a_move_the_server_reads_the_new_queue_and_drops_the_old(self):
        from svitlo_notifier.cache import ScheduleCache
        from svitlo_notifier.cli import active_queues
        self.bot.dir = cache = ScheduleCache(self.dir)
        self.sub(1, "179892", "12а")                      # moves 3.1 -> 4.2
        self.sub(2, "999", "1", queue=(1, 2))             # someone else, not moving
        self.rows["999"] = [{"id": "9", "name": "1 - побутові споживачі", "cherga": 1, "pidcherga": 2}]
        self.rows["179892"] = [{"id": "1", "name": "10 - побутові споживачі, 12А - побутові споживачі",
                                "cherga": 4, "pidcherga": 2}]
        self.assertEqual(active_queues(self.state), {(3, 1), (1, 2)})
        self.bot.refresh_queues(self.t0 + timedelta(hours=7))    # the 2-hourly address re-check, via the cache
        self.assertEqual(active_queues(self.state), {(4, 2), (1, 2)}, "new queue read, old one dropped")
        self.dir.schedule_calls.clear()
        self.bot.send_alerts(self.t0 + timedelta(hours=7))
        self.assertIn((4, 2), self.dir.schedule_calls, "first check after the move reads the new queue at once")
        self.dir.schedule_calls.clear()
        self.bot.send_alerts(self.t0 + timedelta(hours=7, minutes=1))
        self.assertNotIn((4, 2), self.dir.schedule_calls, "then from memory")

    def test_queue_moved_is_followed_and_reported_once(self):
        sub = self.sub(1, "179892", "12а")
        self.rows["179892"] = [{"id": "1", "name": "10 - побутові споживачі, 12А - побутові споживачі",
                                "cherga": 4, "pidcherga": 2}]
        self.assertEqual(self.bot.refresh_queues(self.t0 + timedelta(hours=7)), 1)
        self.assertEqual((sub.queue, sub.subqueue), (4, 2))
        self.assertEqual(sub.alerts.sent, {})
        self.assertIn("було 3.1, тепер 4.2", self.sent[-1][1])
        self.assertEqual(self.bot.refresh_queues(self.t0 + timedelta(hours=14)), 0)
        self.assertEqual(len(self.sent), 1, "no repeat message when nothing changed")

    def test_checked_at_most_every_2_hours_and_once_per_street(self):
        self.sub(1, "179892", "12а")
        self.sub(2, "179892", "14", queue=(5, 2))
        self.bot.refresh_queues(self.t0 + timedelta(hours=1))
        self.assertEqual(self.calls, [], "too soon to re-check")
        self.bot.refresh_queues(self.t0 + timedelta(hours=2))
        self.assertEqual(self.calls, ["179892"], "one request serves both subscribers")
        self.assertEqual(self.sent, [])

    def test_the_interval_is_a_setting(self):
        # Owner, 01.12: SVITLO_RECHECK_HOURS; 6 h cuts these requests to a third.
        self.bot.recheck_every = timedelta(hours=6)
        self.sub(1, "179892", "12а")
        self.bot.refresh_queues(self.t0 + timedelta(hours=5))
        self.assertEqual(self.calls, [], "not before 6 hours")
        self.bot.refresh_queues(self.t0 + timedelta(hours=6))
        self.assertEqual(self.calls, ["179892"])

    def test_quiet_street_is_checked_less_often_and_a_change_starts_over(self):
        # Owner, 01.12: adaptive re-check, 2 h -> 6 h -> 12 h -> 24 h while the queue stays the same.
        sub = self.sub(1, "179892", "12а")  # stays 3.1
        h = lambda hours: self.t0 + timedelta(hours=hours)
        for at, expected in ((2, 1), (7, 1), (8, 2), (19, 2), (20, 3), (43, 3), (44, 4), (67, 4), (68, 5), (92, 6)):
            self.bot.refresh_queues(h(at))
            self.assertEqual(len(self.calls), expected, f"at +{at} h")
        self.assertEqual(sub.recheck_level, 3, "capped at 24 h")
        self.rows["179892"] = [{"id": "1", "name": "12А - побутові споживачі", "cherga": 4, "pidcherga": 2}]
        self.bot.refresh_queues(h(116))  # 92 h + 24 h
        self.assertEqual((sub.queue, sub.subqueue, sub.recheck_level), (4, 2, 0), "moved: back to every 2 h")
        self.bot.refresh_queues(h(118))
        self.assertEqual(len(self.calls), 8)

    def test_address_without_a_queue_keeps_the_base_interval(self):
        sub = self.sub(1, "179892", "12а", queue=(0, 0))
        self.rows["179892"] = [{"id": "1", "name": "12А - побутові споживачі", "cherga": 0, "pidcherga": 0}]
        for at in (2, 4, 6):
            self.bot.refresh_queues(self.t0 + timedelta(hours=at))
        self.assertEqual((len(self.calls), sub.recheck_level), (3, 0), "D10: «перевіряю кожні 2 години»")

    def test_a_street_is_read_once_for_all_its_subscribers_when_one_is_due(self):
        quiet = self.sub(1, "179892", "12а")
        quiet.recheck_level = 3  # next check only after 24 h
        self.sub(2, "179892", "14", queue=(5, 2))  # due at +2 h
        self.bot.refresh_queues(self.t0 + timedelta(hours=2))
        self.assertEqual(self.calls, ["179892"])
        self.assertEqual(quiet.checked_at, (self.t0 + timedelta(hours=2)).isoformat(), "served by the same request")

    def test_a_street_the_quiz_just_loaded_is_not_requested_again(self):
        # Owner, 01.12: the quiz's lookup counts as a re-check for everyone on that street.
        self.sub(1, "179892", "12а")
        self.bot._addresses("179892")  # what the address quiz does
        self.calls.clear()
        self.bot.refresh_queues(datetime.now(KYIV) + timedelta(minutes=1))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.bot.stats["outcome:recheck_reused"], 1)

    def test_missing_house_and_split_street_warn_once_and_keep_old_queue(self):
        house_sub = self.sub(1, "179892", "12а")
        street_sub = self.sub(2, "179889", "", queue=(2, 2))
        self.rows["179892"] = [{"id": "1", "name": "10 - побутові споживачі", "cherga": 3, "pidcherga": 1}]
        self.rows["179889"] = [{"id": "1", "name": "1", "cherga": 2, "pidcherga": 2},
                               {"id": "2", "name": "3", "cherga": 6, "pidcherga": 1}]
        self.bot.refresh_queues(self.t0 + timedelta(hours=7))
        texts = dict(self.sent)
        self.assertIn("Не можу знайти твою адресу", texts[1])
        self.assertIn("розділило твою вулицю (Сусли 2) на кілька черг: 2.2, 6.1", texts[2])
        self.assertEqual((house_sub.queue, street_sub.queue), (3, 2), "keep alerting on the last known queue")
        self.bot.refresh_queues(self.t0 + timedelta(hours=14))
        self.assertEqual(len(self.sent), 2, "each problem is reported only once")

    def split_street(self):
        """Owner's use case 16.10: subscribed to a whole street, later ZTOE splits it into several queues."""
        street_sub = self.sub(2, "179889", "", queue=(2, 2))
        self.rows["179889"] = [{"id": "1", "name": "1 - побутові споживачі", "cherga": 2, "pidcherga": 2},
                               {"id": "2", "name": "3 - побутові споживачі", "cherga": 6, "pidcherga": 1}]
        self.bot.refresh_queues(self.t0 + timedelta(hours=7))
        return street_sub

    def test_after_a_split_the_house_number_is_answered_in_the_chat(self):
        self.split_street()
        self.assertIn("Напиши номер свого будинку", self.sent[-1][1])
        self.bot.handle_text(2, "3")  # no /change, no 4 steps
        sub = self.state.subs["2"]
        self.assertEqual((sub.queue, sub.subqueue, sub.house, sub.label, sub.problem), (6, 1, "3", "Сусли 2", ""))
        self.assertIn("черга 6.1", self.sent[-1][1])

    def test_after_a_split_other_text_is_not_taken_as_a_house(self):
        self.split_street()
        self.bot.handle_text(2, "привіт")
        self.assertIn("не розумію", self.sent[-1][1])
        self.assertEqual(self.state.subs["2"].problem, "ambiguous")

    def test_unknown_house_after_a_split_can_be_typed_again(self):
        self.split_street()
        self.bot.handle_text(2, "99")
        self.assertIn("Не знайшла будинок «99»", self.sent[-1][1])
        self.bot.handle_text(2, "1")
        self.assertEqual(self.state.subs["2"].house, "1")

    def test_alerts_remind_until_the_house_is_given(self):
        sub = self.split_street()
        sub.alerts = State()
        self.bot.send_alerts(datetime(2026, 10, 13, 7, 40, tzinfo=KYIV))  # 20 min before the 08:00 outage
        self.assertIn("Черга може бути неточною", self.sent[-1][1])
        self.bot.handle_text(2, "1")
        self.state.subs["2"].alerts = State()
        self.bot.send_alerts(datetime(2026, 10, 13, 7, 40, tzinfo=KYIV))
        self.assertNotIn("Черга може бути неточною", self.sent[-1][1], "no reminder once the house is known")

    def test_owner_subscription_without_street_is_not_rechecked(self):
        self.state.subs["9"] = Subscription(3, 1, "owner")
        self.bot.refresh_queues(self.t0 + timedelta(days=1))
        self.assertEqual(self.calls, [])

    def test_api_error_retries_next_tick(self):
        sub = self.sub(1, "179892", "12а")

        def down(_street):
            raise ApiError("down")
        self.dir.addresses = down
        self.bot.refresh_queues(self.t0 + timedelta(hours=7))
        self.assertEqual(sub.checked_at, self.t0.isoformat())

    def test_quiz_stores_where_the_queue_came_from(self):
        bot = Bot(FakeDirectory(), lambda *_: None, self.state)
        bot.process_updates([{"update_id": 1, "message": {"chat": {"id": 5}, "text": "/start"}},
                             {"update_id": 2, "callback_query": {"id": "a", "data": "r:16",
                                                                 "message": {"chat": {"id": 5}}}},
                             {"update_id": 3, "message": {"chat": {"id": 5}, "text": "Сусли"}},
                             {"update_id": 4, "callback_query": {"id": "b", "data": "s:179892",
                                                                 "message": {"chat": {"id": 5}}}},
                             {"update_id": 5, "message": {"chat": {"id": 5}, "text": "12 А"}},
                             # «12 А» is not how ZTOE writes it: «12А» is offered and tapped
                             {"update_id": 6, "callback_query": {"id": "c", "data": "h:0",
                                                                 "message": {"chat": {"id": 5}}}}])
        sub = self.state.subs["5"]
        self.assertEqual((sub.street_id, sub.house, sub.queue), ("179892", "12а", 3))
        restored = BotState.from_dict(self.state.to_dict()).subs["5"]
        self.assertEqual((restored.street_id, restored.house), ("179892", "12а"))


class LatestRequestWinsTests(unittest.TestCase):
    """US-12: repeated taps between runs -> only the most recent request is answered."""

    def setUp(self):
        self.sent = []
        self.removed = []
        self.state = BotState()
        self.ids = iter(range(1000, 2000))

        def send(chat, text, buttons):
            self.sent.append((chat, text, buttons))
            return next(self.ids)

        self.bot = Bot(FakeDirectory(), send, self.state, unbutton=lambda c, m: self.removed.append((c, m)))
        self.n = 0

    def batch(self, *items, chat=42):
        out = []
        for item in items:
            self.n += 1
            if item.startswith("btn:"):
                out.append({"update_id": self.n, "callback_query": {
                    "id": str(self.n), "data": item[4:], "message": {"chat": {"id": chat}}}})
            else:
                out.append({"update_id": self.n, "message": {"chat": {"id": chat}, "text": item}})
        return out

    def test_three_starts_and_a_tap_give_one_answer_per_step(self):
        answered = []
        self.bot.process_updates(self.batch("/start", "/start", "/start", "btn:r:16"), answer=answered.append)
        texts = [t for _, t, _ in self.sent]
        self.assertEqual(sum("1/4" in t for t in texts), 1, "one district list, not three")
        self.assertIn("2/4", texts[-1])
        self.assertEqual(answered, ["4"], "the tap's spinner is stopped")
        self.assertEqual(self.state.offset, 5)

    def test_two_district_taps_follow_the_last_one(self):
        self.bot.process_updates(self.batch("/start"))
        self.bot.process_updates(self.batch("btn:r:7", "btn:r:16"))
        self.assertEqual(sum("2/4" in t for _, t, _ in self.sent), 1)
        self.assertEqual(self.state.sessions["42"]["rem"], "16")

    def test_start_over_drops_everything_before_it(self):
        self.bot.process_updates(self.batch("/start", "btn:r:16", "сусли", "/start"))
        texts = [t for _, t, _ in self.sent]
        self.assertEqual(len(texts), 2, "greeting + one district list only")
        self.assertIn("1/4", texts[-1])
        self.assertEqual(self.state.sessions["42"], {"step": "rem"})

    def test_typed_answers_are_not_merged(self):
        self.bot.process_updates(self.batch("/start", "btn:r:16", "атлантида", "сусли"))
        self.assertIn("3/4. с. Сусли", self.sent[-1][1])

    def test_other_chats_are_not_affected(self):
        updates = self.batch("/start", chat=1) + self.batch("/start", chat=2)
        self.bot.process_updates(updates)
        self.assertEqual({c for c, t, _ in self.sent if "1/4" in t}, {1, 2})

    def test_old_buttons_are_removed_when_new_ones_arrive(self):
        self.bot.process_updates(self.batch("/start"))
        first_keyboard = self.state.keyboards["42"]
        self.bot.process_updates(self.batch("btn:r:16"))
        self.assertEqual(self.removed, [(42, first_keyboard)])
        self.assertNotEqual(self.state.keyboards["42"], first_keyboard)
        restored = BotState.from_dict(self.state.to_dict())
        self.assertEqual(restored.keyboards, self.state.keyboards)


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.state = BotState()
        self.bot = Bot(FakeDirectory(), lambda chat, text, buttons: self.sent.append(text), self.state)

    def test_test_command_sends_every_alert_type_marked_as_test(self):
        self.state.subs["1"] = Subscription(3, 1, "с. Сусли, вул. Садова", lead_minutes=60)
        self.bot.handle_text(1, "/test")
        intro, *samples = self.sent
        self.assertIn("4 приклади", intro)
        self.assertIn("за 60 хв", intro)
        self.assertEqual(len(samples), 4)
        self.assertTrue(all(t.startswith("🧪 ТЕСТ") for t in samples))
        self.assertIn("🔴 За ~60 хв", samples[0])
        self.assertIn("Без світла ~", samples[0])
        self.assertIn("🟢 Я повертаюся! За ~60 хв", samples[1])
        self.assertIn("📅 Графік на", samples[2])
        self.assertIn("було 3.1, тепер X.Y", samples[3])
        self.assertEqual(self.state.subs["1"].alerts.sent, {}, "a test never marks real alerts as sent")

    def test_test_command_needs_an_address(self):
        self.bot.handle_text(1, "/test")
        self.assertIn("Спершу обери адресу", self.sent[-1])


class MenuTests(unittest.TestCase):
    def test_help_names_who_to_write_to(self):
        from svitlo_notifier.bot import HELP
        self.assertIn("✉️ Питання чи ідеї? Пиши @tkkateivan", HELP)
        self.assertIn("Неофіційний бот, не пов'язаний з АТ «Житомиробленерго»", HELP)  # owner, 28.11

    def test_test_command_is_hidden_from_menu_and_help_but_still_works(self):
        from svitlo_notifier.bot import HELP, MENU
        self.assertNotIn("test", [command for command, _ in MENU])
        self.assertNotIn("/test", HELP)
        sent = []
        state = BotState(subs={"1": Subscription(3, 1, "A")})
        Bot(FakeDirectory(), lambda chat, text, buttons: sent.append(text), state).handle_text(1, "/test")
        self.assertTrue(any(t.startswith("🧪 ТЕСТ") for t in sent))

    def test_warning_time_is_setting_so_telegrams_own_settings_is_free(self):
        from svitlo_notifier.bot import HELP, MENU
        commands = [command for command, _ in MENU]
        self.assertIn("setting", commands)
        self.assertNotIn("settings", commands)
        self.assertNotIn("/settings", HELP)
        for command in ("/setting", "/settings"):  # the old name still answers, e.g. from old messages
            sent = []
            state = BotState(subs={"1": Subscription(3, 1, "A")})
            Bot(FakeDirectory(), lambda chat, text, buttons: sent.append(text), state).handle_text(1, command)
            self.assertIn("За скільки хвилин", sent[-1])


class BotNameTests(unittest.TestCase):
    """Renaming the bot (@svitlo_dim_tk_bot -> @Svitlo_Lyusia_zt_bot) must not change behaviour."""

    def test_commands_work_with_any_bot_name_suffix(self):
        from svitlo_notifier.bot import latest_requests
        for text in ("/start", "/start@Svitlo_Lyusia_zt_bot", "/start@svitlo_dim_tk_bot", "/START@Svitlo_Lusia_ZT_bot"):
            sent = []
            Bot(FakeDirectory(), lambda chat, t, b: sent.append(t), BotState()).handle_text(1, text)
            self.assertTrue(any("1/4" in t for t in sent), text)
        updates = [{"update_id": 1, "message": {"chat": {"id": 1}, "text": "/start@Svitlo_Lyusia_zt_bot"}},
                   {"update_id": 2, "message": {"chat": {"id": 1}, "text": "/start"}}]
        self.assertEqual(len(latest_requests(updates)), 1, "both spellings count as the same /start")


class NotUnderstoodTests(unittest.TestCase):
    """US-13: anything that isn't a known command or a quiz answer gets one friendly hint."""

    def setUp(self):
        self.sent = []
        self.state = BotState()
        self.bot = Bot(FakeDirectory(), lambda chat, text, buttons: self.sent.append(text), self.state)

    def test_random_text_outside_the_quiz(self):
        self.bot.handle_text(1, "привіт, коли буде світло?")
        self.assertIn("Я тебе не розумію", self.sent[-1])
        self.assertIn("меню", self.sent[-1])

    def test_unknown_command_even_mid_quiz_is_not_taken_as_an_answer(self):
        self.bot.handle_text(1, "/start")
        self.bot.handle_button(1, "r:16")
        self.bot.handle_text(1, "/hello")
        self.assertIn("Я тебе не розумію", self.sent[-1])
        self.assertEqual(self.state.sessions["1"]["step"], "city", "the quiz is still waiting for the village")
        self.bot.handle_text(1, "сусли")
        self.assertIn("3/4", self.sent[-1], "a normal answer still works afterwards")

    def test_typed_quiz_answers_are_still_answers(self):
        self.bot.handle_text(1, "/start")
        self.bot.handle_button(1, "r:16")
        self.bot.handle_text(1, "сусли")
        self.assertNotIn("Я тебе не розумію", self.sent[-1])

    def test_sticker_photo_or_voice_gets_the_hint(self):
        self.bot.process_updates([{"update_id": 1, "message": {"chat": {"id": 9}, "sticker": {"file_id": "x"}}},
                                  {"update_id": 2, "message": {"chat": {"id": 8}, "voice": {"file_id": "y"}}}])
        self.assertEqual([t for t in self.sent if "не розумію" in t].__len__(), 2)


class TypedAddressTests(unittest.TestCase):
    """Every address step accepts typed text; a miss asks to check the spelling."""

    def setUp(self):
        self.sent = []
        self.state = BotState()
        self.bot = Bot(FakeDirectory(), lambda chat, text, buttons: self.sent.append(text), self.state)
        self.bot.handle_text(1, "/start")

    def test_district_can_be_typed(self):
        for typed in ("Звягельський", "звягельський район", "Звягельський РЕМ", "звяг"):
            self.bot.handle_text(1, "/start")
            self.bot.handle_text(1, typed)
            self.assertIn("2/4", self.sent[-1], typed)
            self.assertEqual(self.state.sessions["1"]["rem"], "16")

    def test_each_step_says_check_spelling_when_not_found(self):
        self.bot.handle_text(1, "Атлантидський")
        self.assertIn("Не знайшла такий район", self.sent[-1])
        self.assertIn("Перевір написання", self.sent[-1])
        self.bot.handle_text(1, "Звягельський")
        self.bot.handle_text(1, "Атлантида")
        self.assertIn("Не знайшла такий населений пункт", self.sent[-1])
        self.bot.handle_text(1, "Сусли")
        self.bot.handle_text(1, "Неіснуюча")
        self.assertIn("Не знайшла таку вулицю", self.sent[-1])
        self.bot.handle_text(1, "Центральна")
        self.bot.handle_text(1, "999")
        self.assertIn("Не знайшла будинок «999»", self.sent[-1])
        self.assertNotIn("не розумію", " ".join(self.sent), "address answers are never 'not understood'")


class RetireOldQuestionTests(unittest.TestCase):
    def test_old_change_or_keep_buttons_disappear_on_next_start(self):
        removed = []
        state = BotState(subs={"7": Subscription(1, 2, "с. Сусли, вул. Центральна")}, keyboards={"7": 555})
        bot = Bot(FakeDirectory(), lambda chat, text, buttons: None, state, unbutton=lambda c, m: removed.append((c, m)))
        bot.handle_text(7, "/start")
        self.assertEqual(removed, [(7, 555)], "the old Змінити/Залишити buttons are taken off")
        self.assertNotIn("7", state.keyboards)


class SubscribedUserRepliesTests(unittest.TestCase):
    """Agreed in live testing: /start -> address reminder; anything unexpected -> «Я тебе не розумію»."""

    def setUp(self):
        self.sent = []
        self.state = BotState(subs={"7": Subscription(1, 2, "с. Сусли, вул. Центральна")})
        self.bot = Bot(FakeDirectory(), lambda chat, text, buttons: self.sent.append(text), self.state)

    def test_start_shows_address_reminder(self):
        self.bot.handle_text(7, "/start")
        self.assertEqual(self.sent, ["Я вже стежу за твоєю адресою: с. Сусли, вул. Центральна (черга 1.2) 💡\n"
                                     "Щоб змінити її, обери «Змінити адресу» в меню ☰."])

    def test_unexpected_text_says_not_understood_not_the_address(self):
        for text in ("Fjdkdk", "привіт", "start", "коли світло?", "/abc"):
            self.sent.clear()
            self.bot.handle_text(7, text)
            self.assertEqual(len(self.sent), 1, text)
            self.assertIn("Я тебе не розумію", self.sent[0], text)
            self.assertNotIn("Я вже стежу", self.sent[0], text)

    def test_text_sent_together_with_start_gets_its_own_reply(self):
        self.bot.process_updates([{"update_id": 1, "message": {"chat": {"id": 7}, "text": "/start"}},
                                  {"update_id": 2, "message": {"chat": {"id": 7}, "text": "Fjdkdk"}}])
        self.assertIn("Я вже стежу", self.sent[0])
        self.assertIn("Я тебе не розумію", self.sent[1])
