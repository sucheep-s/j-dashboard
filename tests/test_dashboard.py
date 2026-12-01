import json
import io
import hashlib
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs
from unittest.mock import patch

from app import Dashboard, Store, Telegram
from feeds import news_health


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def trade(account, kind, ticket, event_time, login="42"):
    return {"schema_version": 1, "server": "Example", "login": login, "event_id": f"{account}/{kind}-{ticket}",
            "symbol": "XAUUSD", "type": kind, "order_ticket": "9007199254740993",
            "deal_ticket": ticket if kind == "position_opened" else None,
            "observed_utc": int(time.time()), "event_utc_msc": event_time, "volume": 0.1, "price": 3000}


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        app_root = patch("app.ROOT", self.root)
        app_root.start()
        self.addCleanup(app_root.stop)

    def test_ingestion_preserves_partial_fills_and_deduplicates_notifications(self):
        for mode, expected in (("order", 2), ("fill", 3)):
            with self.subTest(mode=mode):
                db_path = self.root / f"{mode}.db"
                store = Store(db_path)
                telegram = SimpleNamespace(enabled=True, mode=mode)
                historical = trade("account", "position_opened", "99", store.started - 1000)
                rows = [historical, trade("account", "position_opened", "100", store.started + 1000),
                        trade("account", "position_opened", "101", store.started + 2000),
                        trade("account", "pending_placed", "9007199254740993", store.started + 500),
                        trade("account", "position_opened", "102", None)]
                store.ingest(rows, telegram)
                store = Store(db_path)
                store.ingest(rows, telegram)
                events, updates, cursor, delivery = store.feed(0)
                self.assertEqual(len(events), 5)
                self.assertEqual([row["event_id"] for row in updates], [row["event_id"] for row in rows[1:4]])
                self.assertEqual(store.feed(cursor)[1], [])
                self.assertEqual(store.feed(None)[1], [])
                self.assertEqual(delivery, {"pending": expected})
                first = store.due()
                store.delivery_result(first, "sent", None)
                self.assertEqual(store.feed(0)[3], {"pending": expected - 1, "sent": 1})

    def test_scan_groups_accounts_keeps_previous_snapshot_and_marks_stale(self):
        args = SimpleNamespace(common_files=self.root, database=self.root / "state.db", telegram_mode="order", stale_seconds=20)
        with patch.dict("os.environ", {"ICT_TELEGRAM_BOT_TOKEN": "", "ICT_TELEGRAM_CHAT_ID": ""}):
            dashboard = Dashboard(args)
        now = int(time.time())
        feed = self.root / "Dashboard" / "v1"
        first = feed / "one" / "snapshot-chart-a.json"
        data = {"schema_version": 1, "server": "Example", "login": "42", "connected": True, "entries_paused": False,
                "heartbeat_utc": now, "balance": 12345, "equity": 12404.9, "positions": [], "pending_orders": []}
        write_json(first, data)
        write_json(first.with_name("snapshot-chart-b.json"), {**data, "heartbeat_utc": now - 100, "balance": 100})
        write_json(feed / "two" / "snapshot-chart-a.json", {**data, "login": "43", "entries_paused": True, "connected": False})
        event = trade("one", "position_opened", "101", dashboard.store.started + 500)
        write_json(feed / "one" / "events" / "position_opened-101.json", event)
        write_json(feed / "one" / "events" / "position_opened-102.json.tmp", event)
        dashboard.scan()
        one, two = dashboard.state["accounts"]
        self.assertEqual(one["balance"], 12345)
        self.assertEqual(len(one["writers"]), 2)
        self.assertTrue(one["fresh"])
        self.assertFalse(two["connected"])
        self.assertTrue(two["entries_paused"])
        self.assertEqual(len(dashboard.store.feed(0)[0]), 1)
        first.write_text("{", encoding="utf-8")
        with patch("app.time.time", return_value=now + 21):
            dashboard.scan()
        self.assertEqual(dashboard.state["read_errors"], 1)
        self.assertFalse(dashboard.state["accounts"][0]["fresh"])
        self.assertEqual(dashboard.state["accounts"][0]["balance"], 12345)

    def test_scan_keeps_reported_settings_per_account_and_writer(self):
        args = SimpleNamespace(common_files=self.root, database=self.root / "state.db", telegram_mode="order", stale_seconds=20)
        with patch.dict("os.environ", {"ICT_TELEGRAM_BOT_TOKEN": "", "ICT_TELEGRAM_CHAT_ID": ""}):
            dashboard = Dashboard(args)
        now = int(time.time())
        data = {"schema_version": 1, "server": "Example", "login": "42", "connected": True,
                "entries_paused": False, "heartbeat_utc": now, "balance": 100, "equity": 100,
                "positions": [], "pending_orders": [], "ea": "ICT_Operator", "chart_symbol": "GBPUSD"}
        feed = self.root / "Dashboard/v1"
        write_json(feed / "a/snapshot-a.json", {**data, "settings": {"Risk per Trade (%)": 1.0, "Live Trading": False}})
        write_json(feed / "a/snapshot-b.json", {**data, "chart_symbol": "EURUSD", "heartbeat_utc": now - 100,
                   "settings": {"Risk per Trade (%)": 0, "Invalid": ["nested data"]}})
        write_json(feed / "b/snapshot-a.json", {**data, "login": "43", "settings": {"Risk per Trade (%)": 0.5}})
        write_json(feed / "c/snapshot-a.json", {**data, "login": "44", "ea": "OssRiverPullbackLive"})

        dashboard.scan()

        a, b, c = dashboard.state["accounts"]
        self.assertEqual(a["writers"][0]["settings"], {"Risk per Trade (%)": 1.0, "Live Trading": False})
        self.assertEqual(a["writers"][1]["settings"], {"Risk per Trade (%)": 0})
        self.assertFalse(a["writers"][1]["fresh"])
        self.assertEqual(b["writers"][0]["settings"], {"Risk per Trade (%)": 0.5})
        self.assertIsNone(c["writers"][0]["settings"])
        self.assertEqual(dashboard.state["read_errors"], 0)

    def test_nicknames_are_persisted_outside_sqlite_and_scoped_by_broker(self):
        args = SimpleNamespace(common_files=self.root, database=self.root / "state.db", telegram_mode="order", stale_seconds=20)
        dashboard = Dashboard(args)
        first = {"server": "Broker A", "login": "42"}
        second = {"server": "Broker B", "login": "42"}
        dashboard.nicknames.save(**first, nickname="Tokyo ICT")
        dashboard.nicknames.save(**second, nickname="London Pullback")
        self.assertTrue((self.root / "account-nicknames.json").is_file())

        restored = Dashboard(args)
        self.assertEqual(restored.nicknames.get(first), "Tokyo ICT")
        self.assertEqual(restored.nicknames.get(second), "London Pullback")
        restored.nicknames.save(**first, nickname="")
        restored = Dashboard(args)
        self.assertEqual(restored.nicknames.get(first), "")
        self.assertEqual(restored.nicknames.get(second), "London Pullback")

    def test_entry_pause_is_per_account_and_waits_for_ea_acknowledgement(self):
        args = SimpleNamespace(common_files=self.root, database=self.root / "state.db", telegram_mode="order", stale_seconds=20)
        app = Dashboard(args)
        now = int(time.time())
        root = self.root / "Dashboard/v1"
        account_dir = root / (hashlib.sha256(b"Broker & Co").hexdigest().upper() + "-42")
        snapshot = account_dir / "snapshot-chart.json"
        data = {"schema_version": 1, "server": "Broker & Co", "login": "42", "connected": True,
                "entries_paused": False, "heartbeat_utc": now, "balance": 100, "equity": 100,
                "positions": [], "pending_orders": [], "dashboard_entries_paused": False}
        write_json(snapshot, data)
        write_json(root / "legacy/snapshot-chart.json", {**data, "login": "43", "dashboard_entries_paused": None})
        app.scan()
        account, legacy = app.state["accounts"]
        self.assertEqual(app.entry_control(account), {"available": True, "paused": False, "applied": True})
        self.assertIsNone(app.entry_control(legacy))
        with self.assertRaises(LookupError):
            app.set_entry_pause("Broker & Co", "43", True)

        app.set_entry_pause("Broker & Co", "42", True)
        self.assertEqual((account_dir / "entry-control.txt").read_text().strip(), "pause")
        self.assertEqual(app.entry_control(account), {"available": True, "paused": True, "applied": False})
        write_json(snapshot, {**data, "dashboard_entries_paused": True})
        restored = Dashboard(args)
        restored.scan()
        self.assertEqual(restored.entry_control(restored.state["accounts"][0]), {"available": True, "paused": True, "applied": True})
        restored.set_entry_pause("Broker & Co", "42", False)
        self.assertEqual((account_dir / "entry-control.txt").read_text().strip(), "resume")

    def test_scan_ignores_legacy_snapshots_and_events(self):
        args = SimpleNamespace(common_files=self.root, database=self.root / "state.db", telegram_mode="order", stale_seconds=20)
        with patch.dict("os.environ", {"ICT_TELEGRAM_BOT_TOKEN": "", "ICT_TELEGRAM_CHAT_ID": ""}):
            dashboard = Dashboard(args)
        now = int(time.time())
        data = {"schema_version": 1, "server": "Example", "login": "42", "connected": True,
                "entries_paused": False, "heartbeat_utc": now, "balance": 100, "equity": 100,
                "positions": [], "pending_orders": [], "ea": "OssRiverPullbackLive", "chart_symbol": "GBPUSD", "magic": "42"}
        old = self.root / "ICT_Dashboard/v1/account"
        shared = self.root / "Dashboard/v1/account"
        write_json(old / "snapshot-ict.json", {**data, "ea": "ICT_Operator", "login": "43"})
        write_json(old / "events/position_opened-102.json", trade("account", "position_opened", "102", now * 1000, login="43"))
        dashboard.scan()
        self.assertFalse(dashboard.state["feed_present"])
        self.assertEqual(dashboard.state["accounts"], [])

        write_json(shared / "snapshot-oss-current.json", {**data, "balance": 200})
        event = trade("account", "position_opened", "101", now * 1000)
        write_json(shared / "events/position_opened-101.json", event)

        dashboard.scan()

        self.assertTrue(dashboard.state["feed_present"])
        account, = dashboard.state["accounts"]
        self.assertEqual(account["balance"], 200)
        self.assertEqual([writer["ea"] for writer in account["writers"]], ["OssRiverPullbackLive"])
        self.assertEqual([row["event_id"] for row in dashboard.store.feed(None)[0]], [event["event_id"]])

    def test_account_log_filters_broker_and_login_before_limiting_recent_events(self):
        store = Store(self.root / "state.db")
        matching = trade("one", "position_opened", "1", 1000)
        other_broker = {**trade("two", "position_opened", "2", 2000), "server": "Other"}
        other_logins = [trade("three", "position_opened", str(i), 3000 + i, login="43")
                        for i in range(100)]
        store.ingest([matching, other_broker, *other_logins], SimpleNamespace(enabled=False))
        self.assertNotIn(matching["event_id"], [event["event_id"] for event in store.feed(None)[0]])
        self.assertEqual([event["event_id"] for event in store.account_events("Example", "42")],
                         [matching["event_id"]])

    def test_telegram_loads_dotenv_instead_of_mixing_it_with_windows_settings(self):
        config = self.root / ".env"
        config.write_text('# Telegram settings\nICT_TELEGRAM_BOT_TOKEN = "123:file" # Bot token\n'
                          "ICT_TELEGRAM_CHAT_ID='-456'\n", encoding="utf-8-sig")
        with patch.dict("os.environ", {"ICT_TELEGRAM_BOT_TOKEN": "321:windows", "ICT_TELEGRAM_CHAT_ID": "654"}):
            from_file = Telegram("order")
            config.write_text("ICT_TELEGRAM_BOT_TOKEN=123:file\n", encoding="utf-8")
            incomplete = Telegram("order")
            config.write_bytes(b"\xff")
            unreadable = Telegram("order")

        self.assertEqual((from_file.status, from_file.token, from_file.chat), ("enabled", "123:file", "-456"))
        self.assertEqual((incomplete.status, incomplete.chat), ("incomplete", ""))
        self.assertEqual(unreadable.status, "incomplete")

    def test_telegram_formats_fill_and_handles_rate_limit_without_external_send(self):
        with patch.dict("os.environ", {"ICT_TELEGRAM_BOT_TOKEN": "123:fixture", "ICT_TELEGRAM_CHAT_ID": "456"}):
            telegram = Telegram("order")
        event = trade("one", "position_opened", "101", int(time.time() * 1000))
        with patch("app.urlopen", return_value=io.BytesIO(b'{"ok": true}')) as send:
            self.assertEqual(telegram.send(event), ("sent", None, 0))
            request = send.call_args.args[0]
            body = parse_qs(request.data.decode())
            self.assertEqual(request.full_url, "https://api.telegram.org/bot123:fixture/sendMessage")
            self.assertEqual(body["chat_id"], ["456"])
            self.assertIn("มี fill", body["text"][0])
        response = io.BytesIO(b'{"parameters":{"retry_after":42}}')
        with patch("app.urlopen", side_effect=HTTPError("", 429, "limited", {}, response)):
            self.assertEqual(telegram.send(event), ("pending", "rate_limit", 42))

    def test_news_reports_both_current_calendars_and_their_publish_results(self):
        common = self.root / "common"
        news = self.root / "generator"
        now = int(time.time())
        calendar = common / "News" / "calendar.csv"
        shared_calendar = calendar.with_name("calendar-gbp-usd.csv")
        calendar.parent.mkdir(parents=True)
        calendar.write_text(f"ICT_NEWS_MONITOR_1;{now - 50};{now + 45};{now - 10};{now + 120}\n", encoding="utf-8")
        shared_calendar.write_text(f"ICT_NEWS_MONITOR_1;{now - 50};{now + 25};{now - 10};{now + 120}\n", encoding="utf-8")
        (common / "calendar.csv").write_text("stale legacy calendar", encoding="utf-8")
        write_json(news / "config.json", {"output_dirs": ["../common"]})
        log = news / ".state" / "sync.jsonl"
        log.parent.mkdir()
        timestamp = datetime.now(timezone.utc).isoformat()
        entries = [{"event": "snapshot_ready"},
                   {"event": "publish_ok", "path": str(calendar)},
                   {"event": "publish_ok", "path": str(shared_calendar)}]
        log.write_text("\n".join(json.dumps({"ts_utc": timestamp, **entry}) for entry in entries), encoding="utf-8")

        task = {"state": "ready", "result": 0}
        result = news_health(common, news, now, task)
        self.assertEqual(result["status"], "ok")
        self.assertEqual([Path(target["path"]) for target in result["calendars"]], [calendar, shared_calendar])
        self.assertEqual([target["status"] for target in result["calendars"]], ["usable", "usable"])
        self.assertEqual([target["publish"]["event"] for target in result["calendars"]], ["publish_ok", "publish_ok"])

        expired = news_health(common, news, now + 25, task)
        self.assertEqual(expired["status"], "warning")
        self.assertEqual([target["status"] for target in expired["calendars"]], ["usable", "expired"])

        shared_calendar.unlink()
        missing = news_health(common, news, now, task)
        self.assertEqual(missing["status"], "warning")
        self.assertEqual([target["status"] for target in missing["calendars"]], ["usable", "missing"])

    def test_news_reports_publish_failure_even_with_usable_calendar(self):
        common = self.root / "common"
        news = self.root / "news"
        now = int(time.time())
        calendar = common / "calendar.csv"
        shared_calendar = common / "News" / "calendar-gbp-usd.csv"
        shared_calendar.parent.mkdir(parents=True)
        payload = f"ICT_NEWS_MONITOR_1;{now - 50};{now + 45};{now - 10};{now + 120}\n"
        calendar.write_text(payload, encoding="utf-8")
        shared_calendar.write_text(payload, encoding="utf-8")
        write_json(news / "config.json", {"output_dirs": ["../common"], "state_dir": "runtime"})
        log = news / "runtime" / "sync.jsonl"
        log.parent.mkdir()
        task = {"state": "ready", "result": 0}
        for expected, publication in (("ok", "publish_ok"), ("warning", "publish_failed")):
            with self.subTest(publication=publication):
                log.write_text("\n".join(json.dumps({"ts_utc": datetime.now(timezone.utc).isoformat(),
                                                   "event": kind, "path": str(calendar)})
                                         for kind in ("source_verified", "snapshot_ready", publication)), encoding="utf-8")
                result = news_health(common, news, now, task)
                self.assertEqual(result["status"], expected)
                legacy, shared = result["calendars"]
                self.assertEqual(Path(legacy["path"]), calendar)
                self.assertEqual(legacy["until_utc"], now + 45)
                self.assertEqual(shared["status"], "usable")
        self.assertEqual(news_health(common, news, now + 45, task)["status"], "down")
