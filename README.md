# Trading calendar bot

Posts the economic calendar into one Discord channel through a webhook. It runs for free on GitHub Actions; there is no bot to invite and nothing to host.

What it posts:

- **Week ahead**, with the first post of each week (Monday).
- **Today's events**, every weekday at 04:00 New York time. "Today" is the New York calendar day, so one list covers the whole New York session.
- **A reminder** 10 to 30 minutes before each high-impact release.

Times in the posts are Discord timestamps, so each reader sees them in their own timezone. The data is Forex Factory's public weekly calendar export. It has forecast and previous values but no actual results, so the bot does not post the released number.

## Setup

1. **Discord webhook.** Right-click the channel, then Edit Channel (Kanal bearbeiten) > Integrations (Integrationen) > Webhooks > New Webhook (Neuer Webhook). Copy the webhook URL. Treat it like a password: anyone who has it can post in that channel.
2. **GitHub repository.** Create a repository and put these files in it, keeping the `.github/workflows/calendar.yml` path.
3. **Secret.** In the repository: Settings > Secrets and variables > Actions > New repository secret. Name it `DISCORD_WEBHOOK_URL` and paste the webhook URL as the value.
4. **First run.** Actions tab > Economic calendar > Run workflow. The first run posts the week ahead and today's list. After that the schedule takes over.

A public repository gets unlimited free run time. A private one uses about 1,500 of the 2,000 free minutes a month with the default schedule. The repository holds no secrets either way; the webhook URL lives only in the secret.

## Settings

Change these in `.github/workflows/calendar.yml`, under `env`.

| Setting | Set to | Meaning |
|---|---|---|
| `CURRENCIES` | `USD` | Which currencies to show, for example `USD,EUR` |
| `DIGEST_IMPACTS` | `High,Medium` | What the daily and weekly lists include |
| `ALERT_IMPACTS` | `High` | What gets a reminder before release |
| `ALERT_MINUTES` | `30` | How long before a release the reminder may go out; `0` turns reminders off |
| `TIMEZONE` | `America/New_York` | Decides what counts as "today" |
| `DIGEST_TIME` | `04:00` | Earliest time for the daily list, in `TIMEZONE` |

The schedule line (`cron`) is in UTC and covers 00:00 to 16:59 New York time in winter (01:00 to 17:59 in summer). If you change `TIMEZONE` or `DIGEST_TIME` to something outside that window, widen the hours there too.

## Good to know

- GitHub starts scheduled jobs a few minutes late at busy times, so the daily list arrives shortly after 04:00 New York time and reminders land somewhere between 30 and 10 minutes before a release.
- `state.json` and `calendar_cache.json` are written by the job itself. They stop double posts and keep reminders working if the feed is briefly unavailable.
- GitHub pauses schedules in public repositories after 60 days without activity. The job's own commits should prevent that; if it ever happens, re-enable the workflow in the Actions tab.
- To stop the bot, disable the workflow in the Actions tab or delete the webhook in Discord.

## Try it on your own computer

```bash
TIMEZONE=America/New_York python3 calendar_bot.py preview
```

This prints the week ahead and today's list without posting anything. Add `--now 2026-12-15T14:03` to see what would be posted at another time.
