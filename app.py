import argparse
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from feeds import news_health, scheduled_task, snapshot, trade_event


ROOT = Path(__file__).resolve().parent
FEED_ERRORS = (OSError, ValueError, TypeError, KeyError, OverflowError)
TRADE_LABELS = {"pending_placed": "วาง Pending Order", "position_opened": "มี fill"}


class Store:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL,
                    event_time INTEGER NOT NULL, live INTEGER NOT NULL, payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS event_time ON events(event_time DESC, seq DESC);
                CREATE INDEX IF NOT EXISTS account_event_time ON events(
                    json_extract(payload, '$.server'), json_extract(payload, '$.login'), event_time DESC, seq DESC
                );
                CREATE TABLE IF NOT EXISTS telegram (
                    delivery_key TEXT PRIMARY KEY, event_seq INTEGER NOT NULL REFERENCES events(seq),
                    state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt INTEGER NOT NULL DEFAULT 0, detail TEXT
                );
                CREATE INDEX IF NOT EXISTS telegram_due ON telegram(state, next_attempt);
            """)
            db.execute("INSERT OR IGNORE INTO meta VALUES ('started_msc', ?)", (time.time_ns() // 1_000_000,))
            self.started = db.execute("SELECT value FROM meta WHERE key='started_msc'").fetchone()[0]

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def ingest(self, events, telegram):
        if not events:
            return
        with closing(self.connect()) as db, db:
            for event in events:
                event_time = event.get("event_utc_msc")
                live = event_time is not None and event_time >= self.started
                inserted = db.execute("""
                    INSERT OR IGNORE INTO events(event_id, event_time, live, payload) VALUES (?, ?, ?, ?)
                """, (event["event_id"], event_time or event["observed_utc"] * 1000, live,
                      json.dumps(event, ensure_ascii=False)))
                if inserted.rowcount and live and telegram.enabled:
                    key = event["event_id"]
                    if telegram.mode == "order" and event["type"] == "position_opened" and event.get("order_ticket"):
                        account = key.rsplit("/", 1)[0]
                        key = f"{account}/filled-order-{event['order_ticket']}"
                    db.execute("INSERT OR IGNORE INTO telegram(delivery_key, event_seq) VALUES (?, ?)",
                               (key, inserted.lastrowid))

    @staticmethod
    def event_rows(rows):
        return [{**json.loads(row["payload"]), "seq": row["seq"]} for row in rows]

    def feed(self, after):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            latest = db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
            events = self.event_rows(db.execute("SELECT seq, payload FROM events ORDER BY event_time DESC, seq DESC LIMIT 100"))
            updates = [] if after is None else self.event_rows(db.execute(
                "SELECT seq, payload FROM events WHERE live=1 AND seq>? ORDER BY seq LIMIT 100", (after,)))
            cursor = updates[-1]["seq"] if len(updates) == 100 else latest
            delivery = {row["state"]: row["total"] for row in db.execute(
                "SELECT state, COUNT(*) AS total FROM telegram GROUP BY state")}
            return events, updates, cursor, delivery

    def account_events(self, server, login):
        with closing(self.connect()) as db:
            return self.event_rows(db.execute("""
                SELECT seq, payload FROM events
                WHERE json_extract(payload, '$.server') = ? AND json_extract(payload, '$.login') = ?
                ORDER BY event_time DESC, seq DESC LIMIT 100
            """, (server, login)))

    def due(self):
        with closing(self.connect()) as db:
            row = db.execute("""
                SELECT delivery_key, payload, attempts FROM telegram JOIN events ON events.seq = event_seq
                WHERE state='pending' AND next_attempt<=? ORDER BY event_seq LIMIT 1
            """, (int(time.time()),)).fetchone()
            return row

    def delivery_result(self, row, state, detail, delay=0):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE telegram SET state=?, detail=?, attempts=attempts+1, next_attempt=? WHERE delivery_key=?",
                       (state, detail, int(time.time()) + delay, row["delivery_key"]))


class Telegram:
    def __init__(self, mode):
        self.mode = mode
        try:
            settings = self.read_settings(ROOT / ".env")
        except (OSError, UnicodeError):
            self.token = self.chat = ""
            self.enabled = False
            self.status = "incomplete"
            return
        self.token = settings.get("ICT_TELEGRAM_BOT_TOKEN", "").strip()
        self.chat = settings.get("ICT_TELEGRAM_CHAT_ID", "").strip()
        self.enabled = bool(re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", self.token) and self.chat)
        self.status = "enabled" if self.enabled else "incomplete" if self.token or self.chat else "disabled"

    @staticmethod
    def read_settings(path):
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            return os.environ
        settings = {}
        for line in lines:
            key, separator, value = line.partition("#")[0].partition("=")
            key = key.strip()
            if separator and key in ("ICT_TELEGRAM_BOT_TOKEN", "ICT_TELEGRAM_CHAT_ID"):
                value = value.strip()
                if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
                    value = value[1:-1]
                settings[key] = value
        return settings

    def send(self, event):
        instant = datetime.fromtimestamp(event["event_utc_msc"] / 1000, timezone(timedelta(hours=7)))
        content = (f"{TRADE_LABELS[event['type']]} · {event.get('symbol', '—')} {str(event.get('side', '')).upper()}\n"
                   f"บัญชี {event['login']} · {event['server']}\n"
                   f"{event.get('volume')} lot @ {event.get('price')} · Order #{event.get('order_ticket')}\n"
                   f"{instant:%d/%m/%Y %H:%M:%S} (กรุงเทพฯ)")
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        request = Request(url, data=urlencode({"chat_id": self.chat, "text": content}).encode())
        try:
            with urlopen(request, timeout=8) as response:
                if json.load(response).get("ok"):
                    return "sent", None, 0
                return "pending", "unexpected_response", 0
        except HTTPError as error:
            with error:
                if error.code == 429:
                    try:
                        delay = int(json.load(error).get("parameters", {}).get("retry_after", 60))
                    except (ValueError, TypeError, AttributeError, OSError):
                        delay = 60
                    return "pending", "rate_limit", max(1, min(delay, 86400))
                if 400 <= error.code < 500:
                    return "failed", f"http_{error.code}", 0
                return "pending", f"http_{error.code}", 0
        except (URLError, OSError, ValueError, AttributeError):
            return "pending", "network_or_response_error", 0


class AccountNicknames:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.names = {}
        self.unreadable = False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not all(isinstance(name, str) for name in data.values()):
                raise ValueError("Invalid account nicknames")
            self.names = data
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as error:
            self.unreadable = True
            print(f"Account nicknames unavailable: {error}", flush=True)

    def get(self, account):
        return self.names.get(json.dumps([account["server"], account["login"]]), "")

    def save(self, server, login, nickname):
        if not isinstance(server, str) or not server or not isinstance(login, str) or not re.fullmatch(r"[0-9]+", login):
            raise ValueError("Invalid account")
        if not isinstance(nickname, str):
            raise ValueError("Invalid nickname")
        nickname = nickname.strip()
        if len(nickname) > 48 or re.search(r"[\x00-\x1f\x7f]", nickname):
            raise ValueError("Invalid nickname")
        nickname.encode("utf-8")
        key = json.dumps([server, login])
        with self.lock:
            if self.unreadable:
                raise OSError("Existing nickname file is unreadable")
            names = self.names.copy()
            if nickname:
                names[key] = nickname
            else:
                names.pop(key, None)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(names, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(self.path)
            self.names = names
        return nickname


class Dashboard:
    def __init__(self, args):
        self.feed_path = args.common_files / "Dashboard" / "v1"
        self.args = args
        self.store = Store(args.database)
        self.nicknames = AccountNicknames(args.database.with_name("account-nicknames.json"))
        self.entry_control_lock = threading.Lock()
        self.telegram = Telegram(args.telegram_mode)
        self.snapshots = {}
        self.read_events = set()
        self.news = {"status": "unknown", "reason": "checking", "calendars": [], "task": {"state": "unavailable"}}
        self.state = {"accounts": [], "feed_present": False, "read_errors": 0}
        self.stop = threading.Event()

    def entry_control_path(self, server, login):
        broker = hashlib.sha256(server.encode("utf-8")).hexdigest().upper()
        return self.feed_path / f"{broker}-{login}" / "entry-control.txt"

    def entry_control(self, account):
        writers = account["writers"]
        if not any(type(writer["dashboard_entries_paused"]) is bool for writer in writers):
            return None
        now = time.time()
        recent = [writer for writer in writers if writer["fresh"] and
                  -20 <= now - writer["heartbeat_utc"] <= self.args.stale_seconds]
        available = bool(recent) and all(type(writer["dashboard_entries_paused"]) is bool for writer in recent)
        path = self.entry_control_path(account["server"], account["login"])
        try:
            paused = path.read_bytes() != b"resume"
        except FileNotFoundError:
            paused = False
        except OSError:
            return {"available": False, "paused": True, "applied": False}
        return {"available": available, "paused": paused,
                "applied": available and all(writer["dashboard_entries_paused"] == paused for writer in recent)}

    def set_entry_pause(self, server, login, paused):
        if type(paused) is not bool:
            raise ValueError("Expected a boolean pause state")
        with self.entry_control_lock:
            account = next((item for item in self.state["accounts"] if
                            item["server"] == server and item["login"] == login), None)
            control = self.entry_control(account) if account else None
            if not control or not control["available"]:
                raise LookupError("No compatible recent heartbeats")
            path = self.entry_control_path(server, login)
            temporary = path.with_suffix(".tmp")
            temporary.write_bytes(b"pause" if paused else b"resume")
            temporary.replace(path)

    def scan(self):
        now = time.time()
        errors = 0
        try:
            paths = sorted(self.feed_path.iterdir())
            present = True
        except OSError as error:
            paths, present = [], False
            errors = int(not isinstance(error, FileNotFoundError))
        seen = set()
        events = []
        for account in paths:
            if not account.is_dir():
                continue
            for path in account.glob("snapshot-*.json"):
                seen.add(path)
                try:
                    self.snapshots[path] = snapshot(path)
                except FEED_ERRORS:
                    errors += 1
            for path in (account / "events").glob("*.json"):
                if path in self.read_events:
                    continue
                try:
                    events.append((path, trade_event(path)))
                except FEED_ERRORS:
                    errors += 1
        events.sort(key=lambda item: (item[1].get("event_utc_msc") or item[1]["observed_utc"] * 1000, item[0]))
        self.store.ingest([event for _, event in events], self.telegram)
        self.read_events.update(path for path, _ in events)
        groups = {}
        for path, data in self.snapshots.items():
            fresh = path in seen and -20 <= now - data["heartbeat_utc"] <= self.args.stale_seconds
            writer = {key: data.get(key) for key in ("ea", "chart_symbol", "magic", "heartbeat_utc", "connected",
                                                    "entries_paused", "pause_reason", "news_status", "settings",
                                                    "dashboard_entries_paused")}
            writer["fresh"] = fresh
            groups.setdefault((data["server"], data["login"]), []).append((data, writer))
        accounts = []
        for _, records in sorted(groups.items()):
            records.sort(key=lambda item: (item[1]["fresh"], item[0]["heartbeat_utc"]), reverse=True)
            data, writer = records[0]
            accounts.append({**data, "fresh": writer["fresh"], "writers": [item[1] for item in records]})
        self.state = {"accounts": accounts, "feed_present": present, "read_errors": errors}

    def watch(self):
        while not self.stop.is_set():
            try:
                self.scan()
            except (OSError, sqlite3.Error) as error:
                print(f"MT5 scan failed: {error}", flush=True)
            self.stop.wait(2)

    def watch_news(self):
        while not self.stop.is_set():
            task = scheduled_task(self.args.task_name)
            for _ in range(6):
                self.news = news_health(self.args.common_files, self.args.news_dir, time.time(), task)
                if self.stop.wait(5):
                    return

    def send_telegram(self):
        while not self.stop.is_set():
            try:
                row = self.store.due()
                if row is not None:
                    state, detail, delay = self.telegram.send(json.loads(row["payload"]))
                    if state == "pending" and not delay:
                        delay = min(900, 5 * 2 ** min(row["attempts"], 8))
                    self.store.delivery_result(row, state, detail, delay)
                    continue
            except sqlite3.Error as error:
                print(f"Telegram queue failed: {error}", flush=True)
            self.stop.wait(2)


class DashboardHandler(BaseHTTPRequestHandler):
    def check_host(self):
        host = self.headers.get("Host")
        if host not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"):
            self.send_error(421)
            return False
        return True

    def do_POST(self):
        if not self.check_host():
            return
        path = urlsplit(self.path).path
        if path not in ("/api/account-nickname", "/api/account-entry-control"):
            self.send_error(404)
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{self.headers.get('Host')}":
            self.send_error(403)
            return
        if self.headers.get_content_type() != "application/json":
            self.send_error(415)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 4096:
                raise ValueError("Invalid request length")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Invalid request")
            app = self.server.dashboard
            if path == "/api/account-nickname":
                result = {"nickname": app.nicknames.save(data["server"], data["login"], data["nickname"])}
            else:
                app.set_entry_pause(data["server"], data["login"], data["paused"])
                result = {"paused": data["paused"]}
        except (KeyError, ValueError, RecursionError):
            self.send_error(400)
            return
        except LookupError:
            self.send_error(409)
            return
        except OSError as error:
            print(f"Could not save account control: {error}", flush=True)
            self.send_error(500)
            return
        self.respond("application/json; charset=utf-8", json.dumps(result).encode())

    def do_GET(self):
        if not self.check_host():
            return
        url = urlsplit(self.path)
        if url.path == "/api/overview":
            try:
                query = parse_qs(url.query)
                raw = query.get("after")
                after = int(raw[0]) if raw else None
                if after is not None and not 0 <= after < 2**63:
                    raise ValueError
            except ValueError:
                self.send_error(400)
                return
            app = self.server.dashboard
            events, updates, cursor, delivery = app.store.feed(after)
            state = app.state
            accounts = [{**account, "nickname": app.nicknames.get(account),
                         "entry_control": app.entry_control(account)} for account in state["accounts"]]
            events = [{**event, "nickname": app.nicknames.get(event)} for event in events]
            payload = {**state, "accounts": accounts, "news": app.news, "events": events, "updates": updates, "cursor": cursor,
                       "now_utc": int(time.time()), "telegram": {"status": app.telegram.status,
                                                                 "mode": app.telegram.mode, **delivery}}
            if "server" in query and "login" in query:
                payload["account_events"] = app.store.account_events(query["server"][0], query["login"][0])
            self.respond("application/json; charset=utf-8", json.dumps(payload, ensure_ascii=False).encode())
            return
        page = ("index.html", "text/html; charset=utf-8")
        files = {"/": page, "/account": page, "/news": page, "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                 "/style.css": ("style.css", "text/css; charset=utf-8"), "/j-investech.png": ("j-investech.png", "image/png")}
        if url.path not in files:
            self.send_error(404)
            return
        name, media = files[url.path]
        self.respond(media, (ROOT / "dist" / name).read_bytes())

    def respond(self, content_type, body):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        if len(args) > 1 and args[1] == "200":
            return
        super().log_message(format, *args)


def main():
    parser = argparse.ArgumentParser(description="Local ICT Operator and News dashboard")
    default_common = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "MetaQuotes/Terminal/Common/Files"
    parser.add_argument("--common-files", type=Path, default=default_common)
    parser.add_argument("--news-dir", type=Path, default=ROOT.parent / "ea-news-generator")
    parser.add_argument("--task-name", default="ICT-News-Calendar")
    parser.add_argument("--database", type=Path, default=ROOT / ".state" / "dashboard.sqlite3")
    parser.add_argument("--stale-seconds", type=int, default=20)
    parser.add_argument("--telegram-mode", choices=("order", "fill"), default="order")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.stale_seconds < 5:
        parser.error("--stale-seconds must be at least 5")
    with ThreadingHTTPServer(("127.0.0.1", args.port), DashboardHandler) as server:
        app = Dashboard(args)
        server.dashboard = app
        workers = [threading.Thread(target=target, daemon=True) for target in (app.watch, app.watch_news)]
        if app.telegram.enabled:
            workers.append(threading.Thread(target=app.send_telegram, daemon=True))
        for worker in workers:
            worker.start()
        print(f"Local: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            app.stop.set()
            for worker in workers:
                worker.join()


if __name__ == "__main__":
    main()
