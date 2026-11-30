import json
import math
import os
import subprocess
from datetime import datetime
from pathlib import Path


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=reject_constant)


def reject_constant(value):
    raise ValueError(f"Invalid JSON number: {value}")


def resolved(base, value):
    return base / Path(os.path.expandvars(value)).expanduser()


def news_paths(common, news_dir):
    source = news_dir / "config.json"
    config = read_json(source) if source.exists() else {}
    outputs = [common, *(resolved(news_dir, output) for output in config.get("output_dirs", []))]
    calendars = []
    for output in dict.fromkeys(Path(os.path.abspath(output)) for output in outputs):
        calendar = output / "News" / "calendar.csv"
        legacy_calendar = output / "calendar.csv"
        calendars.append(legacy_calendar if not calendar.exists() and legacy_calendar.is_file() else calendar)
        calendars.append(calendar.with_name("calendar-gbp-usd.csv"))
    return resolved(news_dir, config.get("state_dir", ".state")), calendars


def version_one(record):
    if not isinstance(record, dict) or type(record.get("schema_version")) is not int or record["schema_version"] != 1:
        raise ValueError("Unsupported MT5 schema")
    if not isinstance(record.get("server"), str) or not record["server"]:
        raise ValueError("Missing broker server")
    if not isinstance(record.get("login"), str) or not record["login"].isascii() or not record["login"].isdecimal():
        raise ValueError("Invalid login")
    return record


def snapshot(path):
    data = version_one(read_json(path))
    for key in ("connected", "entries_paused"):
        if type(data.get(key)) is not bool:
            raise ValueError(f"Invalid {key}")
    if type(data.get("heartbeat_utc")) is not int or not 0 < data["heartbeat_utc"] < 10**11:
        raise ValueError("Invalid heartbeat")
    for key in ("positions", "pending_orders"):
        if not isinstance(data.get(key), list) or not all(isinstance(row, dict) for row in data[key]):
            raise ValueError(f"Invalid {key}")
        for row in data[key]:
            for field in ("price", "volume"):
                check_number(row, field)
    for key in ("balance", "equity"):
        check_number(data, key)
    if "settings" in data:
        settings = data["settings"]
        data["settings"] = {
            label: value for label, value in settings.items()
            if label.strip() and (type(value) in (str, bool, int) or
                                  (type(value) is float and math.isfinite(value)))
        } if isinstance(settings, dict) else None
    return data


def check_number(data, key):
    value = data[key]
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
        raise ValueError(f"Invalid {key}")


def trade_event(path):
    data = version_one(read_json(path))
    kind = data.get("type")
    if not isinstance(data.get("order_ticket"), str) or not data["order_ticket"].isdecimal():
        raise ValueError("Invalid order ticket")
    ticket = data.get("deal_ticket") if kind == "position_opened" else data.get("order_ticket")
    if kind not in ("pending_placed", "position_opened") or not isinstance(ticket, str) or not ticket.isdecimal():
        raise ValueError("Invalid trade event")
    suffix = f"{kind}-{ticket}"
    if path.stem != suffix or data.get("event_id") != f"{path.parent.parent.name}/{suffix}":
        raise ValueError("Event ID does not match its filename")
    event_time = data.get("event_utc_msc")
    if event_time is not None and (type(event_time) is not int or not 0 < event_time < 10**14):
        raise ValueError("Invalid trade timestamp")
    if type(data.get("observed_utc")) is not int or not 0 < data["observed_utc"] < 10**11:
        raise ValueError("Invalid observed timestamp")
    for key in ("price", "volume"):
        check_number(data, key)
    return data


def inspect_calendar(path, now):
    result = {"path": str(path), "status": "unreadable"}
    try:
        with path.open(encoding="utf-8") as source:
            marker, start, end, checked, valid = source.readline(512).strip().split(";")
        start, end, checked, valid = map(int, (start, end, checked, valid))
        if marker != "ICT_NEWS_MONITOR_1" or not 0 < start < end < 10**11 or not 0 < checked <= valid < 10**11:
            raise ValueError("Invalid calendar header")
    except FileNotFoundError:
        result["status"] = "missing"
    except (OSError, ValueError):
        pass
    else:
        until = min(end, valid)
        status = "future" if now < start else "expired" if now >= until else "usable"
        result.update(status=status, starts_utc=start, checked_utc=checked, until_utc=until)
    return result


def inspect_log(state_dir):
    sync, publications, last_sync, last_success = {}, {}, None, None
    recognized = {"source_verified", "source_failed", "coverage_unavailable", "snapshot_ready",
                  "source_cooldown", "publish_ok", "publish_failed"}
    for name in ("sync.jsonl.2", "sync.jsonl.1", "sync.jsonl"):
        try:
            with (state_dir / name).open(encoding="utf-8") as source:
                for line in source:
                    try:
                        row = json.loads(line)
                        event = row["event"]
                        if not isinstance(event, str) or event not in recognized:
                            continue
                        timestamp = datetime.fromisoformat(row["ts_utc"]).timestamp()
                    except (ValueError, TypeError, KeyError, OverflowError):
                        continue
                    item = {"event": event, "at": timestamp}
                    if event in ("publish_ok", "publish_failed"):
                        if isinstance(row.get("path"), str):
                            publications[os.path.normcase(os.path.abspath(row["path"]))] = item
                        if event == "publish_ok":
                            last_success = timestamp
                    else:
                        sync[event] = item
                        if event != "source_cooldown":
                            last_sync = item
        except (OSError, UnicodeError):
            continue
    return sync, publications, last_sync, last_success


def news_health(common, news_dir, now, task):
    try:
        state_dir, calendars = news_paths(common, news_dir)
    except (OSError, ValueError, TypeError, AttributeError):
        return {"status": "warning", "reason": "config_error", "calendars": [], "task": task}
    targets = [inspect_calendar(path, now) for path in calendars]
    sync, publications, last_sync, last_success = inspect_log(state_dir)
    snapshot_ready = sync.get("snapshot_ready", {}).get("at", 0)
    for target in targets:
        target["publish"] = publications.get(os.path.normcase(os.path.abspath(target["path"])))
    usable = sum(target["status"] == "usable" for target in targets)
    failure = (any(sync.get(name, {}).get("at", -1) >= snapshot_ready for name in ("source_failed", "coverage_unavailable"))
               or any(target["publish"] and target["publish"]["event"] == "publish_failed" for target in targets)
               or task.get("state") in ("disabled", "missing")
               or (task.get("state") == "ready" and task.get("result") not in (None, 0)))
    if not usable:
        status, reason = "down", "no_usable_calendar"
    elif usable < len(targets) or failure:
        status, reason = "warning", "some_checks_failed"
    elif last_sync is None or task["state"] == "unavailable":
        status, reason = "unknown", "calendar_only"
    else:
        status, reason = "ok", "calendar_usable"
    return {"status": status, "reason": reason, "calendars": targets, "task": task,
            "sync": last_sync, "last_publish_utc": last_success}


def scheduled_task(name):
    if os.name != "nt" or not name:
        return {"state": "unavailable"}
    script = """
try {
  $task = Get-ScheduledTask -TaskName $env:ICT_DASHBOARD_TASK_NAME -ErrorAction Stop | Select-Object -First 1
  $info = $task | Get-ScheduledTaskInfo -ErrorAction Stop
} catch {
  if ($_.CategoryInfo.Category -eq 'ObjectNotFound') { '{"state":"missing"}' }
  else { '{"state":"unavailable"}' }
  exit
}
$last = if ($info.LastRunTime.Year -ge 2000) { ([DateTimeOffset]$info.LastRunTime).ToUnixTimeSeconds() }
$next = if ($info.NextRunTime.Year -ge 2000) { ([DateTimeOffset]$info.NextRunTime).ToUnixTimeSeconds() }
@{ state = $task.State.ToString().ToLowerInvariant(); result = if ($last) { $info.LastTaskResult };
   last_run_utc = $last; next_run_utc = $next; missed_runs = $info.NumberOfMissedRuns } | ConvertTo-Json -Compress
"""
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                env={**os.environ, "ICT_DASHBOARD_TASK_NAME": name}, capture_output=True,
                                timeout=6, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"state": "unavailable"}
