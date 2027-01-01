# Email Automation System

Sends templated email to a list of recipients over SMTP. Templates are
Jinja2 files, recipients come from a CSV file, and sending is a dry run
unless you pass `--live`.

## What it does

- Renders `subject.txt`, `body.txt` and an optional `body.html` from a
  templates folder with Jinja2. A missing variable stops the run with an
  error instead of sending a half-filled mail.
- Reads recipients from CSV. The `email` column is required, `name` is
  optional, and every other column becomes a template variable.
  Invalid rows are reported and skipped, duplicates are dropped.
- Sends through SMTP with STARTTLS or SSL, login, a per-send timeout,
  retries with a growing delay, and an optional pause between sends.
- Writes each live attempt to a JSON lines log. A later run with
  `--skip-sent` skips addresses already marked sent in that log, so an
  interrupted batch can be resumed without mailing people twice.
- Supports attachments, extra `--var key=value` template variables, a
  `--self-test` mode that mails only your own address, and `--send-at`
  to wait until a set time before sending.
- Reads SMTP settings from environment variables or a `.env` file with
  python-dotenv. Credentials never come from the CSV or templates.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env   # then fill in your SMTP settings
```

`.env` values: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`,
`SMTP_PASSWORD`, `EMAIL_FROM`, `SMTP_USE_TLS`, `SMTP_USE_SSL`,
`SMTP_MAX_RETRIES`, `EMAIL_RATE_LIMIT_SECONDS`. Most providers need an
app password instead of your account password.

## Usage

Check the CSV and templates without sending:

```bash
python email_automation.py validate
```

Print the first rendered mails:

```bash
python email_automation.py preview --limit 2
```

Dry run a send (prints what would go out, connects to nothing):

```bash
python email_automation.py send
```

Send to yourself first, using the first CSV row for the variables:

```bash
python email_automation.py send --live --self-test
```

Send to the full list, with an attachment, skipping anyone already in
the log:

```bash
python email_automation.py send --live --attach notes.pdf --skip-sent
```

Wait until a set time, then send:

```bash
python email_automation.py send --live --send-at "2027-01-02 09:00"
```

Custom files and variables:

```bash
python email_automation.py send --recipients guests.csv --templates invite --var event=Meetup
```

## Files

- `email_automation.py` - the tool and its command line interface
- `templates/` - sample subject, text body and HTML body
- `recipients.csv` - sample recipient list matching the templates
- `.env.example` - SMTP settings to copy into `.env`
- `test_email_automation.py` - 40 unit tests, SMTP is mocked

## Tests

```bash
python -m unittest
```

40 tests cover CSV loading and validation, template rendering and
missing-variable errors, config parsing, message building with
attachments, dry runs, retries, rate limiting, the send log with
`--skip-sent`, scheduled waiting, and the CLI commands.

## Limits

- One SMTP account and one connection at a time. It is built for small
  lists, not bulk marketing mail, and has no unsubscribe handling.
- The email check is a simple pattern, not full address verification.
- `--send-at` waits in the running process. Close the terminal and the
  send does not happen. Use your system scheduler for unattended runs.
- The send log is a local file. Two runs at the same time can mail the
  same address twice.

## License

MIT. See the LICENSE file in the repository root.
