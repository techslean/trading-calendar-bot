#!/usr/bin/env python3
"""Economic calendar for a Discord channel.

Reads Forex Factory's public weekly calendar export and posts through a
Discord webhook:

  * the week ahead, with the first post of each week
  * a list of today's events every morning
  * a reminder shortly before each high-impact release

Standard library only. It is meant to be started every 15 minutes (see
.github/workflows/calendar.yml); each start works out what, if anything, is due.

  python3 calendar_bot.py run       post whatever is due right now
  python3 calendar_bot.py digest    post today's list now
  python3 calendar_bot.py week      post the rest of this week now
  python3 calendar_bot.py preview   print today's list and the week, post nothing
"""

import argparse
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

FEED_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
USER_AGENT = "econ-calendar-webhook/1.0"
HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "state.json"
CACHE_FILE = HERE / "calendar_cache.json"

IMPACT_ORDER = ["High", "Medium", "Low"]
MARK = {"High": "🔴", "Medium": "🟠", "Low": "🟡", "Holiday": "⚪"}
COLOR = {"High": 0xE03131, "Medium": 0xF08C00, "Low": 0xFAB005, None: 0x868E96}
DISCORD_HOSTS = {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}


# --- Settings (environment variables; the workflow file sets them) ---------

def setting(name, default):
    return os.environ.get(name, "").strip() or default


def impact_list(name, default):
    wanted = {part.strip().capitalize() for part in setting(name, default).split(",")}
    return [impact for impact in IMPACT_ORDER if impact in wanted]


WEBHOOK_URL = setting("DISCORD_WEBHOOK_URL", "")
CURRENCIES = sorted({c.strip().upper() for c in setting("CURRENCIES", "USD").split(",") if c.strip()})
DIGEST_IMPACTS = impact_list("DIGEST_IMPACTS", "High,Medium")
ALERT_IMPACTS = impact_list("ALERT_IMPACTS", "High")
ALERT_MINUTES = int(setting("ALERT_MINUTES", "30"))  # 0 turns reminders off
TZ = ZoneInfo(setting("TIMEZONE", "Europe/Berlin"))
DIGEST_TIME = tuple(int(part) for part in setting("DIGEST_TIME", "07:00").split(":"))


# --- Small helpers ----------------------------------------------------------

def log(message):
    print(message, flush=True)


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, data):
    path.write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def clean(value, limit=120):
    """Feed text is outside data: flatten it and switch off Discord markup."""
    text = " ".join(str(value or "").split())[:limit]
    return re.sub(r"([\\*_~`|\[\]()<>])", r"\\\1", text)


# --- Calendar ---------------------------------------------------------------

def fetch_feed():
    request = urllib.request.Request(FEED_URL, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = json.loads(response.read().decode("utf-8"))
    if not isinstance(raw, list):
        raise ValueError("the calendar feed did not return a list")
    return raw


def parse_events(raw):
    events = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            when = datetime.fromisoformat(str(item["date"]))
        except (KeyError, ValueError):
            continue
        if when.tzinfo is None:
            continue
        currency = clean(item.get("country"), 8).upper()
        title = clean(item.get("title"))
        events.append({
            "id": "|".join([when.isoformat(), currency, title]),
            "time": when,
            "currency": currency,
            "title": title,
            "impact": str(item.get("impact") or "").strip().capitalize(),
            "forecast": clean(item.get("forecast"), 30),
            "previous": clean(item.get("previous"), 30),
        })
    return sorted(events, key=lambda event: event["time"])


def load_calendar(now, max_age):
    """Return this week's events, fetching at most once per `max_age`.

    The saved copy keeps the reminders working when the feed is briefly
    unavailable or rate-limits us. A copy older than 12 hours is not trusted.
    """
    cache = read_json(CACHE_FILE, {})
    try:
        age = now - datetime.fromisoformat(cache["fetched_at"])
    except (KeyError, TypeError, ValueError):
        age = None
    if age is None or age > max_age or age < timedelta(0):
        try:
            cache = {"fetched_at": now.isoformat(timespec="seconds"), "events": fetch_feed()}
            write_json(CACHE_FILE, cache)
        except (OSError, ValueError) as error:  # network errors are OSError, bad JSON is ValueError
            if age is None or age > timedelta(hours=12):
                raise SystemExit(f"Could not load the calendar and there is no recent saved copy: {error}")
            log(f"warning: feed unavailable ({error}); using the copy from {cache['fetched_at']}")
    return parse_events(cache["events"])


def wanted(event, impacts):
    return event["impact"] in impacts and (event["currency"] in CURRENCIES or event["currency"] == "ALL")


def local_day(event):
    # A holiday is a whole day in its own country, so keep the feed's date.
    if event["impact"] == "Holiday":
        return event["time"].date()
    return event["time"].astimezone(TZ).date()


# --- Message text -----------------------------------------------------------

def event_line(event, with_time=True):
    mark = MARK.get(event["impact"], MARK["Holiday"])
    name = f'**{event["currency"]}** {event["title"]}'
    if event["impact"] == "Holiday":
        return f"{mark} {name} · all day"
    parts = [name]
    if with_time:
        parts.insert(0, f'<t:{int(event["time"].timestamp())}:t>')
    if event["forecast"]:
        parts.append(f'Forecast {event["forecast"]}')
    if event["previous"]:
        parts.append(f'Previous {event["previous"]}')
    return f"{mark} " + " · ".join(parts)


def filter_words():
    impacts = " or ".join(impact.lower() for impact in DIGEST_IMPACTS)
    return f'{impacts} impact {"/".join(CURRENCIES)}'


def embed_messages(title, lines, top_impact):
    """One embed per message, split so no description passes Discord's limit."""
    chunks, current = [], []
    for line in lines:
        if current and sum(len(item) + 1 for item in current) + len(line) > 3500:
            chunks.append(current)
            current = []
        current.append(line)
    chunks.append(current)
    messages = []
    for index, chunk in enumerate(chunks):
        embed = {"description": "\n".join(chunk).strip(), "color": COLOR[top_impact]}
        if index == 0:
            embed["title"] = title
        if index == len(chunks) - 1:
            embed["footer"] = {"text": "Source: Forex Factory · times are shown in your own timezone"}
        messages.append({"embeds": [embed]})
    return messages


def top_impact(events):
    return next((impact for impact in IMPACT_ORDER if any(e["impact"] == impact for e in events)), None)


def digest_messages(events, today):
    todays = [e for e in events if wanted(e, DIGEST_IMPACTS + ["Holiday"]) and local_day(e) == today]
    lines = [event_line(e) for e in todays] or [f"No {filter_words()} events are scheduled today."]
    title = f"Economic calendar · {today:%A}, {today.day} {today:%B}"
    return embed_messages(title, lines, top_impact(todays)), todays


def week_messages(events, today):
    # The feed runs Sunday to Saturday, so the week ends on the coming Saturday.
    last = today + timedelta(days=(5 - today.weekday()) % 7)
    lines, shown = [], []
    day = today
    while day <= last:
        rows = [e for e in events if wanted(e, DIGEST_IMPACTS + ["Holiday"]) and local_day(e) == day]
        if rows:
            lines += ["", f"**{day:%A} {day.day} {day:%b}**"] + [event_line(e) for e in rows]
            shown += rows
        day += timedelta(days=1)
    if not lines:
        lines = [f"No {filter_words()} events are scheduled for the rest of this week."]
    title = f"Week ahead · {today.day} {today:%b} to {last.day} {last:%b}"
    return embed_messages(title, lines, top_impact(shown))


def alert_message(group):
    stamp = int(group[0]["time"].timestamp())
    lines = [event_line(event, with_time=False) for event in group[:10]]
    lines.append(f"Releases <t:{stamp}:R>, at <t:{stamp}:t>.")
    return {"content": "\n".join(lines)[:2000]}


# --- Discord ----------------------------------------------------------------

def require_webhook():
    parts = urlsplit(WEBHOOK_URL)
    if not WEBHOOK_URL:
        raise SystemExit("DISCORD_WEBHOOK_URL is not set. Add it as a repository secret (see README).")
    if parts.scheme != "https" or parts.hostname not in DISCORD_HOSTS or not parts.path.startswith("/api/webhooks/"):
        raise SystemExit("DISCORD_WEBHOOK_URL does not look like a Discord webhook address.")


def readable(text, now):
    """Dry runs: show Discord's <t:...> timestamps as plain times."""
    def swap(match):
        when = datetime.fromtimestamp(int(match.group(1)), TZ)
        if match.group(2) == "R":
            minutes = round((when - now).total_seconds() / 60)
            return f"in {minutes} minutes" if minutes >= 0 else f"{-minutes} minutes ago"
        return f"{when:%H:%M}"
    return re.sub(r"<t:(\d+):([tR])>", swap, text)


def send(message, now, dry_run):
    if dry_run:
        for embed in message.get("embeds", []):
            print(readable("\n".join(filter(None, [embed.get("title"), embed["description"]])), now))
        if message.get("content"):
            print(readable(message["content"], now))
        print()
        return
    # Nothing in a post may ping anyone, whatever the feed text contains.
    payload = dict(message, username="Economic Calendar", allowed_mentions={"parse": []})
    url = WEBHOOK_URL + ("&" if "?" in WEBHOOK_URL else "?") + "wait=true"
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
    for attempt in range(4):
        request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=30):
                return
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")
            if error.code != 429 and error.code < 500:
                raise SystemExit(f"Discord rejected the post (HTTP {error.code}): {body[:300]}")
            try:
                wait = float(json.loads(body).get("retry_after", 0))
            except (ValueError, AttributeError, TypeError):
                wait = 0
            time.sleep(min(max(wait, 2 * (attempt + 1)), 30))
        except urllib.error.URLError as error:
            log(f"warning: could not reach Discord ({error.reason}); trying again")
            time.sleep(2 * (attempt + 1))
    raise SystemExit("Discord did not accept the post after four tries.")


# --- Commands ---------------------------------------------------------------

def week_start(today):
    return (today - timedelta(days=(today.weekday() + 1) % 7)).isoformat()


def post_digest(events, today, state, now, dry_run, always=True):
    messages, todays = digest_messages(events, today)
    # Weekends stay quiet unless something is actually scheduled.
    if always or todays or today.weekday() < 5:
        for message in messages:
            send(message, now, dry_run)
        log(f"daily list for {today}: {len(todays)} event(s)")
    state["digest"] = today.isoformat()


def post_week(events, today, state, now, dry_run):
    for message in week_messages(events, today):
        send(message, now, dry_run)
    log(f"week ahead from {today}")
    state["week"] = week_start(today)


def post_alerts(events, state, now, dry_run):
    alerted = state.setdefault("alerted", {})
    horizon = now + timedelta(minutes=ALERT_MINUTES)
    groups = {}
    for event in events:
        if wanted(event, ALERT_IMPACTS) and now < event["time"] <= horizon and event["id"] not in alerted:
            groups.setdefault(event["time"], []).append(event)
    for when in sorted(groups):
        send(alert_message(groups[when]), now, dry_run)
        log(f"reminder for {len(groups[when])} event(s) at {when.astimezone(TZ):%H:%M}")
        for event in groups[when]:
            alerted[event["id"]] = when.isoformat()
    # Forget reminders for events that are long over.
    for event_id, when in list(alerted.items()):
        if datetime.fromisoformat(when) < now - timedelta(days=2):
            del alerted[event_id]


def main():
    parser = argparse.ArgumentParser(description="Post the economic calendar to Discord through a webhook.")
    parser.add_argument("command", choices=["run", "digest", "week", "preview"])
    parser.add_argument("--dry-run", action="store_true", help="print instead of posting, and leave state.json alone")
    parser.add_argument("--now", help="pretend it is this time, for example 2026-12-15T07:05")
    args = parser.parse_args()

    now = datetime.fromisoformat(args.now) if args.now else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    dry_run = args.dry_run or args.command == "preview"
    if not dry_run:
        require_webhook()

    today = now.astimezone(TZ).date()
    state = read_json(STATE_FILE, {})
    before = json.dumps(state, sort_keys=True)

    if args.command == "run":
        local = now.astimezone(TZ)
        digest_due = state.get("digest") != today.isoformat() and (local.hour, local.minute) >= DIGEST_TIME
        events = load_calendar(now, timedelta(hours=1 if digest_due else 6))
        if digest_due:
            if state.get("week") != week_start(today):
                post_week(events, today, state, now, dry_run)
            post_digest(events, today, state, now, dry_run, always=False)
        if ALERT_MINUTES > 0:
            post_alerts(events, state, now, dry_run)
    else:
        events = load_calendar(now, timedelta(hours=1))
        if args.command in ("week", "preview"):
            post_week(events, today, state, now, dry_run)
        if args.command in ("digest", "preview"):
            post_digest(events, today, state, now, dry_run)

    if not dry_run and json.dumps(state, sort_keys=True) != before:
        write_json(STATE_FILE, state)
    if json.dumps(state, sort_keys=True) == before:
        log("nothing due")


if __name__ == "__main__":
    main()
