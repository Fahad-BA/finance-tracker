# Finance Tracker

[العربية](README.md)

A self-hosted personal finance tracker: one Python file, zero dependencies,
Arabic RTL mobile-first UI, PIN-protected. Bank SMS messages go from an iOS
Shortcut on your phone straight to your own instance — **no middleman, no
third-party server**, and your data never leaves your machine.

![Preview](docs/preview.svg)

## Idea

- Your financial period starts on your salary day (configurable), not the 1st.
- Monthly "basics" (salary, rent, installment, daily charity…) auto-generate
  each period from your own settings — no amounts are hardcoded.
- Custom categories, donut chart, end-of-period spending forecast, and an
  "uncategorized" queue you classify in one tap.
- Own-account transfers and card payments are never double-counted as
  spending; intermediary wallet messages (e.g. Barq) are ignored.

## Install

Requires Python 3.10+ only.

```bash
git clone <repo-url> finance-tracker
cd finance-tracker
python3 server.py --init   # asks for a PIN, generates config.json + secrets
python3 server.py          # http://127.0.0.1:8107
```

Override with `PORT=9000 HOST=127.0.0.1`. To expose it on your domain, put
it behind HTTPS (Caddy/Nginx/Cloudflare Tunnel) — never expose it raw.

## Configuration

Everything personal lives in `config.json` (created by `--init`, chmod 600,
never commit it). See [`config.example.json`](config.example.json), or edit
in the app's Settings page ⚙️: PIN, `salary_day` (1–28), `categories`,
`basics`, `sms_secret`, `ignore_patterns`, and extra `merchant_rules`.

Basics `recurring` values: `period_start`, `period_end`, `next_month_day`
(e.g. rent), `daily` (aggregated), `goal` (display only).

Your transactions live in a single `data.json` next to the code — back it up
yourself.

## iOS Shortcut: bank SMS → your instance, directly

1. Open the app → ⚙️ Settings → copy the **SMS secret**.
2. iPhone **Shortcuts** → **Automation** → **+** → **Message** →
   "Message Contains": **شراء** (or your bank's purchase keyword) →
   run immediately, no confirmation.
3. Add **Get Contents of URL**:
   - URL: `https://your-domain.example/api/sms`
   - Method: **POST**
   - Headers: `X-API-Key` = your secret, `Content-Type` = `application/json`
   - Request Body: **JSON**, field `text` = **Shortcut Input**.
4. Repeat the automation for other keywords (e.g. transfers/deposits) as
   your bank's message wording requires.

The server parses amount/merchant, auto-categorizes, parks unclear items as
uncategorized, de-duplicates re-sent messages, and ignores intermediary
wallet messages. Quick test:

```bash
curl -X POST https://your-domain.example/api/sms \
  -H "X-API-Key: YOUR_SECRET" -H "Content-Type: application/json" \
  -d '{"text":"Purchase SAR 42.50 at Tamimi"}'
```

## Importing from Buddy

Export from Buddy (CSV or JSON), then:

```bash
python3 import_buddy.py buddy-export.csv          # preview only
python3 import_buddy.py buddy-export.csv --apply  # import, de-duplicated
```

## Security

See [SECURITY.md](SECURITY.md): never commit `config.json`/`data.json`,
HTTPS is mandatory when exposed, treat the SMS secret like a password.

## License

[MIT](LICENSE)

## Total savings section
The overview shows a total-savings card: an initial balance you set in Settings (optionally with account label and last-4 digits), new savings transfers (kind=transfer, category=ادخار, or a bank SMS destined to the savings account) add to it automatically, and withdrawals (income in category ادخار) subtract. Older transfers already inside the initial balance are never double-counted.
