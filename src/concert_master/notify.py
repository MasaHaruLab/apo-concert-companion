"""Reminders in the orchestra's local time, deduplicated via status.json.

Kinds per concert:
  prep    N days before (default 21): start preparing / discussing; playlist + research should already exist
  review  morning after the concert at review_hour: post-concert review
Channels:
  macos_calendar      creates the event (with alarm) ahead of time in Calendar.app; recreated if the date moves
  smtp                sends an email when due (needs SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASSWORD)
  macos_notification  banner when due (only if the Mac is awake when `cm daily` runs)
  stdout              print when due (testing)
"""
from __future__ import annotations

import datetime as dt
import os
import smtplib
import subprocess
from email.message import EmailMessage

from .archive import Archive, Concert, now_iso
from .config import Config, secret


def reminder_plan(cfg: Config, c: Concert) -> list[dict]:
    r, tz = cfg.section("reminders"), cfg.tz
    d = c.date
    pl = c.path("playlist.json")
    prep_at = dt.datetime.combine(d - dt.timedelta(days=int(r.get("prep_days_before", 21))), dt.time(9, 0), tz)
    review_at = dt.datetime.combine(d + dt.timedelta(days=1), dt.time(int(r.get("review_hour", 9)), 0), tz)
    rel = c.dir.relative_to(cfg.root).as_posix()
    return [
        {"kind": "prep", "at": prep_at,
         "title": f"🎻 Start preparing: {c.title} ({d.isoformat()})",
         "body": f"About {int(r.get('prep_days_before', 21))} days to go. The playlist and reading are in {rel}/ . "
                 f"To talk it over, open your {cfg.orchestra['short_name']} project in ChatGPT and say: let's talk about the {d.day} {d:%B} concert."},
        {"kind": "review", "at": review_at,
         "title": f"📝 Look back: {c.title}",
         "body": f"The concert was last night. Open your {cfg.orchestra['short_name']} project in ChatGPT and say: let's look back at the {d.day} {d:%B} concert."},
    ]


def _key(c: Concert, item: dict) -> str:
    return f"{item['kind']}@{item['at'].isoformat()}"


class ReminderError(RuntimeError):
    pass


def _osascript(script: str) -> str:
    p = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if p.returncode != 0:
        err = p.stderr.strip()
        hint = ""
        if "-1743" in err or "Not authorized" in err:
            hint = " (allow Terminal/launchd to control Calendar: System Settings > Privacy & Security > Automation)"
        elif "-1728" in err or "Can’t get calendar" in err or "Can't get calendar" in err:
            hint = " (calendar name not found: run `cm remind --calendars` and set reminders.macos_calendar_name)"
        raise ReminderError(f"osascript: {err[-300:]}{hint}")
    return p.stdout.strip()


def list_calendars() -> list[str]:
    out = _osascript('tell application "Calendar" to get name of calendars')
    return [x.strip() for x in out.split(",") if x.strip()]


def _as_date_lines(var: str, when: dt.datetime) -> str:
    local = when.astimezone()  # Mac system time zone
    return (f"set {var} to current date\nset day of {var} to 1\nset year of {var} to {local.year}\n"
            f"set month of {var} to {local.month}\nset day of {var} to {local.day}\n"
            f"set hours of {var} to {local.hour}\nset minutes of {var} to {local.minute}\nset seconds of {var} to 0")


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def calendar_create(cal: str, item: dict) -> str:
    end = item["at"] + dt.timedelta(minutes=30)
    script = f"""{_as_date_lines('s', item['at'])}
{_as_date_lines('e', end)}
tell application "Calendar"
  tell calendar "{_esc(cal)}"
    set ev to make new event with properties {{summary:"{_esc(item['title'])}", start date:s, end date:e, description:"{_esc(item['body'])}"}}
    tell ev to make new display alarm at end with properties {{trigger interval:0}}
    return uid of ev
  end tell
end tell"""
    return _osascript(script)


def calendar_delete(cal: str, uid: str) -> None:
    try:
        _osascript(f'tell application "Calendar" to delete (every event of calendar "{_esc(cal)}" whose uid is "{_esc(uid)}")')
    except subprocess.CalledProcessError:
        pass


def calendar_event(cal: str, uid: str) -> dict | None:
    """Read one event back by uid: its title and local start time (YYYY-MM-DD HH:MM)."""
    script = f"""tell application "Calendar"
  tell calendar "{_esc(cal)}"
    set evs to (every event whose uid is "{_esc(uid)}")
    if (count of evs) is 0 then return ""
    set ev to item 1 of evs
    set d to start date of ev
    return (summary of ev) & linefeed & (year of d) & "-" & text -2 thru -1 of ("0" & ((month of d) as integer)) & "-" & text -2 thru -1 of ("0" & (day of d)) & " " & text -2 thru -1 of ("0" & (hours of d)) & ":" & text -2 thru -1 of ("0" & (minutes of d))
  end tell
end tell"""
    out = _osascript(script)
    if not out:
        return None
    title, _, start = out.rpartition("\n")
    return {"title": title, "start": start}


def verify(cfg: Config, concerts, reader=calendar_event) -> list[dict]:
    """Every planned calendar reminder exists with the planned title and local start time."""
    r = cfg.section("reminders")
    if "macos_calendar" not in r.get("channels", ["stdout"]):
        return []
    cal = r.get("macos_calendar_name", "Calendar")
    problems = []
    for c in concerts:
        sent = c.status.get("notifications") or {}
        for item in reminder_plan(cfg, c):
            entry = sent.get(f"{_key(c, item)}#macos_calendar") or {}
            want = {"title": item["title"], "start": item["at"].strftime("%Y-%m-%d %H:%M")}
            got = reader(cal, entry["uid"]) if entry.get("uid") else None
            if got != want:
                problems.append({"concert": c.id, "kind": item["kind"], "expected": want, "found": got})
    return problems


def send_email(to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, secret("SMTP_USER"), to
    msg.set_content(body)
    with smtplib.SMTP_SSL(secret("SMTP_HOST"), int(os.environ.get("SMTP_PORT", "465")), timeout=30) as s:
        s.login(secret("SMTP_USER"), secret("SMTP_PASSWORD"))
        s.send_message(msg)


def process(cfg: Config, archive: Archive, now: dt.datetime, dry_run: bool = False, log=print) -> list[str]:
    r = cfg.section("reminders")
    channels = r.get("channels", ["stdout"])
    cal = r.get("macos_calendar_name", "Calendar")
    done = []
    for c in archive.concerts():
        if c.date < (now.astimezone(cfg.tz).date() - dt.timedelta(days=3)):
            continue
        plan = reminder_plan(cfg, c)
        st = c.status
        sent = st.setdefault("notifications", {})
        wanted = {f"{_key(c, i)}#{ch}" for i in plan for ch in channels}
        # Date moved: remove calendar events whose key no longer matches the plan.
        for k, v in list(sent.items()):
            if k not in wanted and v.get("channel") == "macos_calendar" and v.get("uid") and not dry_run:
                calendar_delete(cal, v["uid"])
                sent.pop(k)
        for item in plan:
            for ch in channels:
                k = f"{_key(c, item)}#{ch}"
                if k in sent:
                    continue
                due = now >= item["at"]
                if ch != "macos_calendar" and not due:
                    continue
                if ch == "macos_calendar" and item["at"] < now:
                    continue  # never create events in the past
                if ch != "macos_calendar" and now - item["at"] > dt.timedelta(days=2):
                    sent[k] = {"channel": ch, "skipped": "missed window", "at": now_iso()}
                    continue
                line = f"{ch}: {item['title']} @ {item['at'].isoformat()}"
                if dry_run:
                    done.append("[dry-run] " + line)
                    continue
                entry = {"channel": ch, "at": now_iso()}
                try:
                    if ch == "macos_calendar":
                        entry["uid"] = calendar_create(cal, item)
                    elif ch == "smtp":
                        send_email(r["smtp_to"], item["title"], item["body"])
                    elif ch == "macos_notification":
                        _osascript(f'display notification "{_esc(item["body"])}" with title "{_esc(item["title"])}"')
                    else:
                        log(f"REMINDER {item['title']}: {item['body']}")
                except Exception as e:  # noqa: BLE001 - one failed reminder must not stop the others; retried next run
                    done.append(f"FAILED {line}: {e}")
                    continue
                sent[k] = entry
                done.append(line)
        if not dry_run:
            c.save_status(st)
    return done
