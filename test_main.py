import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main


EVENT = {
    "id": 4732, "title": " Три богатыря ", "available": True, "status": 5,
    "showsPresent": True,
    "shows": [{"cityId": 1, "endSaleTime": "2099-12-17T18:50:00.000Z"}],
}


class MonitorTests(unittest.TestCase):
    @patch("main.requests.post")
    def test_mooon_selection(self, post):
        event = EVENT
        post.return_value.json.return_value = [
            {"id": 2, "events": [{"id": 55, "title": "Другой фильм"}]},
            {"id": 1, "events": [event, event, None, {}]},
        ]
        self.assertEqual(main.fetch_mooon_movies(), {
            "https://mooon.by/afisha/events/4732": "Три богатыря",
        })
        filters = post.call_args.kwargs["json"]["filters"]
        self.assertEqual(filters["cityId"], 1)
        self.assertEqual(filters["premiere"], 1)
        self.assertEqual(filters["dateAfter"], filters["date"])
        post.return_value.json.return_value = {"error": "unavailable"}
        with self.assertRaises(ValueError):
            main.fetch_mooon_movies()

    def test_sales_deadline_and_status(self):
        now = main.datetime(2026, 12, 17, 18, 50, tzinfo=main.MINSK)
        expired = {"cityId": 1, "endSaleTime": "2026-12-17T18:50:00.000Z"}
        for change in (
            {"shows": []}, {"showsPresent": False}, {"available": False},
            {"status": 7}, {"status": 8}, {"shows": [expired]},
            {"shows": [{"cityId": 1, "endSaleTime": "invalid"}]},
            {"shows": [dict(EVENT["shows"][0], cityId=2)]},
        ):
            with self.subTest(change=change):
                self.assertFalse(main.mooon_sales_open(EVENT | change, now))
        self.assertTrue(main.mooon_sales_open(EVENT | {"shows": [expired, *EVENT["shows"]]}, now))

    @patch("main.load_watchlist", return_value={"Три богатыря": ["три богатыря"]})
    @patch("main.fetch_skyline_movies", return_value={"sky": "Другой фильм"})
    @patch("main.notify")
    @patch("main.requests.post")
    def test_sale_after_announcement(self, post, notify, skyline, watchlist):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "state.json"
            href = "https://mooon.by/afisha/events/4732"
            state.write_text(json.dumps({"notified": [href]}))
            with patch.object(main, "STATE_FILE", state):
                selection = {"id": 1, "events": [dict(EVENT, shows=[], showsPresent=False)]}
                post.return_value.json.return_value = [selection]
                self.assertEqual(main.main(), 0)
                notify.assert_not_called()
                selection["events"] = [EVENT]
                self.assertEqual(main.main(), 0)
                self.assertEqual(main.main(), 0)
                notify.assert_called_once()
                self.assertIn("купить билеты", notify.call_args.args[0])
                self.assertIn(href, notify.call_args.args[0])

    @patch("main.load_watchlist", return_value={"Ёлки": ["елки"]})
    @patch("main.notify")
    @patch("main.fetch_mooon_movies")
    @patch("main.fetch_skyline_movies")
    def test_independent_notifications(self, skyline, mooon, notify, watchlist):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "state.json"
            state.write_text(json.dumps({"notified": ["old"], "empty_alert_sent": False}))
            with patch.object(main, "STATE_FILE", state):
                skyline.return_value = {"old": "Ёлки", "sky": "Ёлки 13"}
                mooon.side_effect = [main.requests.Timeout(), ValueError(), {"moon": "Ёлки 13"},
                                     {"moon": "Ёлки 13"}, ValueError()]
                self.assertEqual([main.main() for _ in range(5)], [1, 1, 0, 0, 1])
                messages = [call.args[0] for call in notify.call_args_list]
                self.assertEqual(len(messages), 4)
                self.assertIn("SKYLINE", messages[0])
                self.assertIn("⚠️", messages[1])
                self.assertIn("mooon", messages[2])
                self.assertEqual(messages[1], messages[3])
                self.assertEqual(json.loads(state.read_text())["notified"], ["old", "sale:moon", "sky"])
