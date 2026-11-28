"""Emergency outages (owner, 20.10): ZTOE's «Чому немає світла?» service, real record shapes from 20.10."""

import unittest
from datetime import datetime, timedelta

from svitlo_notifier.api import ApiError
from svitlo_notifier.bot import Bot, BotState, Subscription
from svitlo_notifier.emergency import emergencies, link_address, plain
from svitlo_notifier.schedule import KYIV
from tests.test_bot import FakeDirectory


def record(rid, houses, start="2026-10-20T09:48:32+00:00", until="2026-10-21T06:00:00+00:00",
           type_off=1, sub_reason=0, koment=""):
    """Shaped like api-ztoe-poweron /api/pw_accidents members (public data)."""
    return {"@type": "PwAccident", "id": rid, "code_otg": "16",
            "city": {"id": 390, "name": "Улянівка"},
            "street": {"id": 17323, "name": "вул. Молодіжна"},
            "dateEvent": start, "datePlanIn": until, "koment": koment, "switchSubReason": sub_reason,
            "otg": {"id": 16, "code": "16", "name": "Романівський РЕМ"},
            "buildingNames": houses, "typeOff": type_off}


class FakePowerOn:
    def __init__(self):
        self.records = []
        self.calls = []
        self.down = False

    def otgs(self):
        return [{"id": 16, "name": "Романівський РЕМ"}, {"id": 1, "name": "Андрушівський РЕМ"}]

    def cities(self, otg_id=""):
        cities = {16: [{"id": 390, "name": "Улянівка"}], 1: [{"id": 1, "name": "Андрушівка"}]}
        if otg_id == "":
            return cities[16] + cities[1] + [{"id": 999, "name": "Андрушівка"}]  # a twin name elsewhere
        return cities[int(otg_id)]

    def streets(self, city_id):
        return [{"id": 17323, "name": "вул. Молодіжна"}, {"id": 17327, "name": "вул. Хутірська"},
                {"id": 5, "name": "вул. Левка Лук'яненка"}]

    def accidents(self, otg_id, city_id, street_id):
        self.calls.append(street_id)
        if self.down:
            raise ApiError("down")
        return self.records


class ParsingTests(unittest.TestCase):
    def test_only_emergencies_are_kept(self):
        found = emergencies([record(1, "1, 2"), record(2, "3", sub_reason=2, koment="3.1"),
                             record(3, "4", type_off=2, sub_reason=None)])
        self.assertEqual([e.id for e in found], ["1", "3"], "«by queue» outages are the regular schedule")
        self.assertEqual(found[0].start.strftime("%d.%m %H:%M"), "20.10 12:48", "shown in Kyiv time")
        self.assertEqual(found[0].houses, ("1", "2"))

    def test_names_compare_without_prefixes_and_apostrophe_kinds(self):
        self.assertEqual(plain("місто Житомир"), plain("Житомир"))
        self.assertEqual(plain("вул. Левка Лукʼяненка"), plain("вул. Левка Лук'яненка"))

    def test_link_is_exact_or_nothing(self):
        client = FakePowerOn()
        self.assertEqual(link_address(client, "Романівський", "с. Улянівка", "вул. Молодіжна"), "16|390|17323")
        self.assertEqual(link_address(client, "", "Улянівка", "вул. Молодіжна"), "|390|17323")
        self.assertEqual(link_address(client, "", "Андрушівка", "вул. Молодіжна"), "", "twin town: never guess")
        self.assertEqual(link_address(client, "Романівський", "Улянівка", "вул. Невідома"), "")

    def test_twin_town_entry_and_twin_street_entries_from_real_data(self):
        # 20.10: «Звягель» twice (458 streets / 1 street), «Лук`яненка» and «Лук'яненка» as two entries
        client = FakePowerOn()
        client.otgs = lambda: [{"id": 9, "name": "Звягельський РЕМ"}]
        client.cities = lambda otg_id="": [{"id": 100, "name": "Звягель"}, {"id": 101, "name": "Звягель"}]
        client.streets = lambda city_id: ([{"id": 7, "name": "вул. Левка Лук`яненка"},
                                           {"id": 8, "name": "вул. Левка Лук'яненка"},
                                           {"id": 9, "name": "вул. Гранітна"}] if city_id == 100 else
                                          [{"id": 50, "name": "вул. Інша"}])
        self.assertEqual(link_address(client, "Звягельський", "м. Звягель", "вул. Левка Лук'яненка"), "9|100|7,8")

    def test_street_kind_must_match_when_two_kinds_share_a_name(self):
        client = FakePowerOn()
        client.streets = lambda city_id: [{"id": 1, "name": "вул. Сергія Остапенка"},
                                          {"id": 2, "name": "пров. Сергія Остапенка"}]
        self.assertEqual(link_address(client, "Романівський", "Улянівка", "пров Сергія Остапенка"), "16|390|2")
        self.assertEqual(link_address(client, "Романівський", "Улянівка", "вул. Сергія Остапенка"), "16|390|1")


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.power = FakePowerOn()
        self.state = BotState()
        self.bot = Bot(FakeDirectory(), lambda chat, text, buttons: self.sent.append((chat, text)), self.state,
                       emergency=self.power)
        self.now = datetime(2026, 10, 20, 13, 0, tzinfo=KYIV)
        self.state.subs["7"] = Subscription(3, 1, "с. Улянівка, вул. Молодіжна", street_id="1", house="12",
                                            rem="Романівський")
        # These tests follow ZTOE's data on a 10-minute timeline; the default interval is checked separately.
        self.bot.emergency_every = timedelta(minutes=10)

    def check(self, minutes=0):
        return self.bot.check_emergencies(self.now + timedelta(minutes=minutes))

    def test_new_emergency_is_announced_once_with_its_interval(self):
        self.power.records = [record(317818499, "1, 11, 12, 13")]
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.sent[-1][1], "⚡🔴 Нове аварійне відключення на адресі (с. Улянівка, вул. Молодіжна): "
                                            "з 20.10 12:48 до 21.10 09:00.")
        self.assertEqual(self.check(10), 0, "the same emergency is not repeated")

    def test_changed_interval_shows_the_whole_new_interval(self):
        self.power.records = [record(317818499, "12")]
        self.check()
        self.power.records = [record(317818499, "12", until="2026-10-21T08:00:00+00:00")]
        self.check(10)
        self.assertIn("змінено: з 20.10 12:48 до 21.10 11:00.", self.sent[-1][1])

    def test_end_is_not_announced(self):
        self.power.records = [record(317818499, "12")]
        self.check()
        self.power.records = []
        self.check(10)
        self.assertEqual(len(self.sent), 1, "no «завершено» message (owner, 20.10)")
        self.check(36 * 60)  # unlisted and 12 h past its end (21.10 09:00): forgotten
        self.assertEqual(self.state.subs["7"].em_sent, {})

    def test_same_emergency_under_a_new_id_is_not_new_again(self):
        # Owner's report 20.10 (с. Дубрівка, whole street): «Нове…» at 22:47, 22:58 and 23:08 for one emergency
        for minutes, rid in ((0, 1), (10, 2), (20, 3)):
            self.power.records = [record(rid, "12")]
            self.check(minutes)
        self.assertEqual(len(self.sent), 1)

    def test_emergency_still_listed_after_its_end_is_not_new_again(self):
        # Owner's report 21.10: «… з 20.10 12:52 до 21.10 04:00» came as «Нове» at 05:08, 05:19, 05:30 … 06:02
        self.power.records = [record(1, "12", start="2026-10-20T09:52:00+00:00", until="2026-10-21T01:00:00+00:00")]
        self.check()
        for minutes in range(16 * 60, 18 * 60, 10):  # 21.10 05:00-07:00, ZTOE still lists it
            self.check(minutes)
        self.assertEqual(len(self.sent), 1)

    def test_unlisted_emergency_is_remembered_for_a_while_after_its_end(self):
        self.power.records = [record(1, "12", until="2026-10-21T01:00:00+00:00")]  # until 04:00
        self.check()
        self.power.records = []
        self.check(16 * 60)  # 05:00: not listed for a moment
        self.power.records = [record(1, "12", until="2026-10-21T01:00:00+00:00")]
        self.check(16 * 60 + 10)
        self.assertEqual(len(self.sent), 1)

    def test_emergency_missing_from_one_reply_is_not_new_again(self):
        self.power.records = [record(1, "12")]
        self.check()
        self.power.records = []
        self.check(10)
        self.power.records = [record(1, "12")]
        self.check(20)
        self.assertEqual(len(self.sent), 1)

    def test_new_id_with_a_new_end_is_a_change(self):
        self.power.records = [record(1, "12")]
        self.check()
        self.power.records = [record(2, "12", until="2026-10-21T08:00:00+00:00")]
        self.check(10)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("змінено: з 20.10 12:48 до 21.10 11:00.", self.sent[-1][1])
        self.check(20)
        self.assertEqual(len(self.sent), 2)

    def test_whole_street_hears_once_about_identical_records(self):
        self.state.subs["7"].house = ""
        self.power.records = [record(1, "1, 3"), record(2, "5, 7")]  # same interval, other houses
        self.check()
        self.check(10)
        self.assertEqual(len(self.sent), 1)

    def test_the_whole_night_of_20_10_gives_two_messages(self):
        # Owner, 21.10: «Нове» at 22:47, «змінено» at 23:18 (until 04:00) and nothing after that
        self.now = datetime(2026, 10, 20, 22, 47, tzinfo=KYIV)
        start = "2026-10-20T09:52:00+00:00"
        self.power.records = [record(1, "12", start=start, until="2026-10-20T23:00:00+00:00")]
        self.check()
        for minutes, rid in ((11, 2), (21, 3)):  # new ids, same data
            self.power.records = [record(rid, "12", start=start, until="2026-10-20T23:00:00+00:00")]
            self.check(minutes)
        self.power.records = [record(4, "12", start=start, until="2026-10-21T01:00:00+00:00")]
        self.check(31)
        for minutes in range(41, 8 * 60, 10):  # still listed long after 04:00, sometimes missing
            self.power.records = [] if minutes % 70 == 1 else [record(minutes, "12", start=start,
                                                                     until="2026-10-21T01:00:00+00:00")]
            self.check(minutes)
        self.assertEqual([t.split(" на адресі")[0] for _, t in self.sent],
                         ["⚡🔴 Нове аварійне відключення", "⚡🔴 Аварійне відключення"])
        self.assertIn("змінено: з 20.10 12:52 до 21.10 04:00.", self.sent[-1][1])

    def test_end_time_going_back_is_not_announced_again(self):
        self.power.records = [record(1, "12")]
        self.check()
        self.power.records = [record(1, "12", until="2026-10-21T08:00:00+00:00")]
        self.check(10)
        self.power.records = [record(1, "12")]  # back to the end already told
        self.check(20)
        self.assertEqual(len(self.sent), 2)

    def test_two_records_with_one_start_do_not_take_turns(self):
        self.state.subs["7"].house = ""
        self.power.records = [record(1, "1"), record(2, "5", until="2026-10-21T08:00:00+00:00")]
        self.check()
        self.check(10)
        self.power.records.reverse()
        self.check(20)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("до 21.10 11:00", self.sent[0][1], "the later end time is shown")

    def test_a_new_start_time_is_a_new_emergency(self):
        # Owner, 21.10: ZTOE does not move an emergency's start, it publishes a new emergency
        self.power.records = [record(1, "12")]
        self.check()
        self.power.records = [record(1, "12", start="2026-10-20T09:50:00+00:00")]
        self.check(10)
        self.assertIn("Нове", self.sent[-1][1])

    def test_memory_from_the_previous_version_is_kept(self):
        self.state.subs["7"].em_sent = {"317818499": "2026-10-20T12:48:32+03:00|2026-10-21T09:00:00+03:00"}
        self.power.records = [record(5, "12")]
        self.check()
        self.assertEqual(self.sent, [], "nobody hears again on deploy day")

    def test_a_really_new_emergency_is_still_announced(self):
        self.power.records = [record(1, "12")]
        self.check()
        self.power.records = [record(1, "12"), record(2, "12", start="2026-10-20T11:00:00+00:00")]
        self.check(10)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("Нове", self.sent[-1][1])

    def test_other_houses_and_queue_outages_are_ignored(self):
        self.power.records = [record(1, "1, 13"), record(2, "12", sub_reason=2, koment="3.1")]
        self.check()
        self.assertEqual(self.sent, [])

    def test_whole_street_subscription_hears_about_any_house(self):
        self.state.subs["7"].house = ""
        self.power.records = [record(1, "1, 13")]
        self.check()
        self.assertEqual(len(self.sent), 1)

    def test_every_10_minutes_and_one_request_per_street(self):
        self.state.subs["8"] = Subscription(3, 1, "с. Улянівка, вул. Молодіжна", street_id="1", house="1",
                                            rem="Романівський")
        self.check()
        self.check(5)
        self.assertEqual(self.power.calls, ["17323"], "two people, one street, one request; 5 min later: none")
        self.check(10)
        self.assertEqual(len(self.power.calls), 2)

    def test_default_is_every_15_minutes(self):
        # Owner, 28.11: 15 minutes instead of 10, to keep the load on ZTOE as low as possible.
        self.bot.emergency_every = Bot(FakeDirectory(), lambda *_a: None, BotState()).emergency_every
        self.assertEqual(self.bot.emergency_every, timedelta(minutes=15))
        self.check()
        self.check(14)
        self.assertEqual(len(self.power.calls), 1, "not again within 15 minutes")
        self.check(15)
        self.assertEqual(len(self.power.calls), 2)

    def test_unmatched_address_is_skipped_and_retried_daily(self):
        self.state.subs["7"].label = "с. Улянівка, вул. Невідома"
        self.check()
        self.assertEqual((self.state.subs["7"].em_link, self.power.calls), ("-", []))
        self.check(10)
        self.assertEqual(self.power.calls, [], "not retried before a day passes")

    def test_service_down_is_counted_and_nothing_is_lost(self):
        self.power.down = True
        self.check()
        self.assertEqual(self.bot.stats["failure:ztoe_emergency"], 1)
        self.power.down, self.power.records = False, [record(1, "12")]
        self.check(10)
        self.assertEqual(len(self.sent), 1)

    def test_kept_across_restarts(self):
        self.power.records = [record(1, "12")]
        self.check()
        restored = BotState.from_dict(self.state.to_dict())
        self.assertEqual(restored.subs["7"].em_sent, self.state.subs["7"].em_sent)
        self.assertEqual(restored.subs["7"].em_link, "16|390|17323")
        self.assertEqual(restored.emergency_at, self.state.emergency_at)

    def test_disabled_without_the_service(self):
        bot = Bot(FakeDirectory(), lambda *_: None, self.state)
        self.assertEqual(bot.check_emergencies(self.now), 0)


if __name__ == "__main__":
    unittest.main()


class FakeOblast(FakePowerOn):
    """Also answers the oblast-wide emergency list (owner's tests 28.11: the service filters by type)."""
    EMERGENCY_FILTERS = ({"typeOff": 2}, {"typeOff": 1, "switchSubReason": 0})

    def __init__(self):
        super().__init__()
        self.oblast_calls = []
        self.too_big = False

    def oblast_accidents(self, max_requests):
        self.oblast_calls.append(max_requests)
        if self.down:
            raise ApiError("down")
        return None if self.too_big else self.records


class OblastWideTests(unittest.TestCase):
    """Owner, 28.11 (B): every emergency in the oblast at once when that takes fewer requests than one per street."""

    def setUp(self):
        self.sent = []
        self.power = FakeOblast()
        self.state = BotState()
        self.bot = Bot(FakeDirectory(), lambda chat, text, buttons: self.sent.append((chat, text)), self.state,
                       emergency=self.power)
        self.now = datetime(2026, 11, 28, 13, 0, tzinfo=KYIV)
        for chat, street, house in (("7", "Молодіжна", "12"), ("8", "Хутірська", "1"),
                                    ("9", "Левка Лук'яненка", "3")):
            self.state.subs[chat] = Subscription(3, 1, f"с. Улянівка, вул. {street}", street_id="1", house=house,
                                                 rem="Романівський")
        elsewhere = record(2, "12")
        elsewhere["street"] = "/api/pw_streets/999"  # an IRI instead of an object: another street, same house
        self.power.records = [record(1, "12"), elsewhere]

    def test_three_streets_use_the_oblast_list_and_pick_the_right_street(self):
        self.assertEqual(self.bot.check_emergencies(self.now), 1)
        self.assertEqual(self.power.oblast_calls, [3], "allowed as many requests as one per street would take")
        self.assertEqual(self.power.calls, [], "no request per street")
        self.assertEqual([c for c, _t in self.sent], [7], "only the house on the matching street")

    def test_too_many_pages_falls_back_to_one_request_per_street_for_an_hour(self):
        self.power.too_big = True
        self.bot.check_emergencies(self.now)
        self.assertEqual(len(self.power.calls), 3, "per street instead")
        self.assertEqual([c for c, _t in self.sent], [7])
        self.bot.check_emergencies(self.now + timedelta(minutes=30))
        self.assertEqual(self.power.oblast_calls, [3], "not tried again within the hour")
        self.bot.check_emergencies(self.now + timedelta(minutes=61))
        self.assertEqual(len(self.power.oblast_calls), 2)

    def test_service_down_is_counted_once(self):
        self.power.down = True
        self.assertEqual(self.bot.check_emergencies(self.now), 0)
        self.assertEqual(self.bot.stats["failure:ztoe_emergency"], 1)
        self.assertEqual(self.power.calls, [])

    def test_one_street_stays_per_street(self):
        for chat in ("8", "9"):
            del self.state.subs[chat]
        self.bot.check_emergencies(self.now)
        self.assertEqual((self.power.oblast_calls, len(self.power.calls)), ([], 1), "1 request beats 2")


class OblastClientTests(unittest.TestCase):
    def test_pages_are_counted_first_and_fetched_only_within_the_budget(self):
        from unittest import mock
        from svitlo_notifier.emergency import PowerOnClient
        page = lambda n, more: {"hydra:totalItems": 40, "hydra:member": [{"id": i} for i in range(n)],
                                "hydra:view": {"hydra:next": "next"} if more else {}}
        answers = {(1, 2): {"hydra:totalItems": 0, "hydra:member": []}, (1, 1): page(30, True), (2, 1): page(10, False)}
        asked = []

        def fake_get(path, page=1, typeOff=None, switchSubReason=None):
            asked.append((page, typeOff))
            return answers[(page, typeOff)]
        client = PowerOnClient()
        with mock.patch.object(client, "_get", side_effect=fake_get):
            self.assertIsNone(client.oblast_accidents(max_requests=2), "1 + 2 pages needed: over budget")
            self.assertEqual(len(asked), 2, "only the first page of each filter")
            asked.clear()
            self.assertEqual(len(client.oblast_accidents(max_requests=5)), 40)
            self.assertEqual(asked, [(1, 2), (1, 1), (2, 1)])
