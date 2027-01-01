import json
import smtplib
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from email_automation import (
    Config,
    EmailAutomationError,
    EmailSender,
    Recipient,
    SendResult,
    TemplateSet,
    append_log,
    build_message,
    load_recipients,
    load_sent_addresses,
    main,
    parse_send_at,
    parse_variables,
    validate_email,
    wait_until,
)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class FakeSMTP:
    def __init__(self, failures=0):
        self.failures = failures
        self.sent = []
        self.started_tls = False
        self.login_args = None
        self.quit_called = False

    def starttls(self):
        self.started_tls = True

    def login(self, username, password):
        self.login_args = (username, password)

    def send_message(self, message):
        if self.failures > 0:
            self.failures -= 1
            raise smtplib.SMTPException("temporary failure")
        self.sent.append(message)

    def quit(self):
        self.quit_called = True


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def make_templates(self, html=True):
        directory = self.root / "templates"
        write(directory / "subject.txt", "Hi {{ name }}, {{ event }} update\n")
        write(directory / "body.txt", "Hi {{ name }},\nSee you at {{ event }}.\n")
        if html:
            write(directory / "body.html", "<p>Hi {{ name }}</p>\n")
        return TemplateSet(directory)

    def recipient(self):
        return Recipient("asha@example.com", "Asha", {"event": "Python Workshop"})


class ValidateEmailTests(unittest.TestCase):
    def test_valid_addresses(self):
        for address in ("a@b.co", "first.last+tag@example.com", " x@y.io "):
            self.assertTrue(validate_email(address), address)

    def test_invalid_addresses(self):
        for address in ("", "no-at-sign", "a@b", "a b@c.com", "@c.com"):
            self.assertFalse(validate_email(address), address)


class LoadRecipientsTests(TempDirTest):
    def test_loads_rows_and_variables(self):
        path = write(self.root / "r.csv",
                     "email,name,event\nasha@example.com,Asha,Workshop\n")
        recipients, errors = load_recipients(path)
        self.assertEqual(errors, [])
        self.assertEqual(recipients[0].email, "asha@example.com")
        self.assertEqual(recipients[0].variables, {"event": "Workshop"})

    def test_bad_rows_reported_and_skipped(self):
        path = write(self.root / "r.csv",
                     "email,name\nnot-an-email,Bad\n,Empty\nok@example.com,Ok\n")
        recipients, errors = load_recipients(path)
        self.assertEqual([r.email for r in recipients], ["ok@example.com"])
        self.assertEqual(len(errors), 2)

    def test_duplicates_dropped_case_insensitive(self):
        path = write(self.root / "r.csv",
                     "email\nasha@example.com\nASHA@example.com\n")
        recipients, errors = load_recipients(path)
        self.assertEqual(len(recipients), 1)
        self.assertIn("duplicate", errors[0])

    def test_missing_email_column_raises(self):
        path = write(self.root / "r.csv", "name\nAsha\n")
        with self.assertRaises(EmailAutomationError):
            load_recipients(path)

    def test_missing_file_raises(self):
        with self.assertRaises(EmailAutomationError):
            load_recipients(self.root / "nope.csv")

    def test_name_falls_back_to_address_prefix(self):
        recipient = Recipient("asha@example.com")
        self.assertEqual(recipient.context()["name"], "asha")


class TemplateTests(TempDirTest):
    def test_render_subject_text_and_html(self):
        rendered = self.make_templates().render(self.recipient())
        self.assertEqual(rendered.subject, "Hi Asha, Python Workshop update")
        self.assertIn("See you at Python Workshop.", rendered.text)
        self.assertIn("<p>Hi Asha</p>", rendered.html)

    def test_html_optional(self):
        rendered = self.make_templates(html=False).render(self.recipient())
        self.assertIsNone(rendered.html)

    def test_missing_variable_raises(self):
        templates = self.make_templates()
        with self.assertRaises(EmailAutomationError):
            templates.render(Recipient("a@example.com", "A", {}))

    def test_extra_context_fills_variable(self):
        templates = self.make_templates()
        rendered = templates.render(
            Recipient("a@example.com", "A", {}), {"event": "Meetup"})
        self.assertIn("Meetup", rendered.subject)

    def test_missing_template_file_raises(self):
        directory = self.root / "templates"
        write(directory / "subject.txt", "Hi\n")
        with self.assertRaises(EmailAutomationError):
            TemplateSet(directory)

    def test_multiline_subject_raises(self):
        directory = self.root / "templates"
        write(directory / "subject.txt", "Line one\nLine two\n")
        write(directory / "body.txt", "Body\n")
        with self.assertRaises(EmailAutomationError):
            TemplateSet(directory).render(self.recipient())


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        config = Config.from_env({})
        self.assertEqual(config.smtp_port, 587)
        self.assertTrue(config.use_tls)

    def test_env_values_parsed(self):
        config = Config.from_env({
            "SMTP_HOST": "mail.example.com", "SMTP_PORT": "465",
            "SMTP_USE_TLS": "false", "SMTP_USE_SSL": "true",
            "EMAIL_FROM": "me@example.com", "SMTP_MAX_RETRIES": "5",
            "EMAIL_RATE_LIMIT_SECONDS": "0.5",
        })
        self.assertEqual(config.smtp_host, "mail.example.com")
        self.assertTrue(config.use_ssl)
        self.assertEqual(config.max_retries, 5)
        self.assertEqual(config.rate_limit_seconds, 0.5)

    def test_bad_port_raises(self):
        with self.assertRaises(EmailAutomationError):
            Config.from_env({"SMTP_PORT": "not-a-number"})

    def test_tls_and_ssl_together_raises(self):
        with self.assertRaises(EmailAutomationError):
            Config.from_env({"SMTP_USE_TLS": "true", "SMTP_USE_SSL": "true"})

    def test_bad_sender_raises(self):
        with self.assertRaises(EmailAutomationError):
            Config.from_env({"EMAIL_FROM": "not-an-address"})

    def test_live_send_requires_sender(self):
        with self.assertRaises(EmailAutomationError):
            Config.from_env({}).require_for_live_send()


class MessageTests(TempDirTest):
    def test_headers_and_html_alternative(self):
        rendered = self.make_templates().render(self.recipient())
        message = build_message(rendered, self.recipient(), "me@example.com")
        self.assertEqual(message["To"], "asha@example.com")
        self.assertEqual(message["From"], "me@example.com")
        self.assertTrue(message.is_multipart())

    def test_attachment_added(self):
        rendered = self.make_templates(html=False).render(self.recipient())
        attachment = write(self.root / "notes.txt", "hello")
        message = build_message(rendered, self.recipient(), "me@example.com",
                                [attachment])
        filenames = [part.get_filename() for part in message.iter_attachments()]
        self.assertEqual(filenames, ["notes.txt"])

    def test_missing_attachment_raises(self):
        rendered = self.make_templates(html=False).render(self.recipient())
        with self.assertRaises(EmailAutomationError):
            build_message(rendered, self.recipient(), "me@example.com",
                          [self.root / "missing.pdf"])


class SenderTests(TempDirTest):
    def config(self, **overrides):
        values = {"sender": "me@example.com", "username": "me@example.com",
                  "password": "secret", "retry_delay": 0.0}
        values.update(overrides)
        return Config(**values)

    def test_dry_run_sends_nothing(self):
        calls = []
        sender = EmailSender(self.config(),
                             smtp_factory=lambda *a, **k: calls.append(1))
        results = sender.send_batch([self.recipient()], self.make_templates(),
                                    dry_run=True)
        self.assertEqual(results[0].status, "dry-run")
        self.assertEqual(calls, [])

    def test_live_send_uses_tls_and_login(self):
        server = FakeSMTP()
        sender = EmailSender(self.config(), smtp_factory=lambda *a, **k: server)
        results = sender.send_batch([self.recipient()], self.make_templates(),
                                    dry_run=False)
        self.assertEqual(results[0].status, "sent")
        self.assertTrue(server.started_tls)
        self.assertEqual(server.login_args, ("me@example.com", "secret"))
        self.assertEqual(len(server.sent), 1)
        self.assertTrue(server.quit_called)

    def test_retry_then_success(self):
        servers = [FakeSMTP(failures=1), FakeSMTP()]
        sender = EmailSender(self.config(max_retries=2),
                             smtp_factory=lambda *a, **k: servers.pop(0),
                             sleep=lambda seconds: None)
        results = sender.send_batch([self.recipient()], self.make_templates(),
                                    dry_run=False)
        self.assertEqual(results[0].status, "sent")
        self.assertEqual(results[0].attempts, 2)

    def test_retries_exhausted_marks_failed(self):
        sender = EmailSender(self.config(max_retries=1),
                             smtp_factory=lambda *a, **k: FakeSMTP(failures=99),
                             sleep=lambda seconds: None)
        results = sender.send_batch([self.recipient()], self.make_templates(),
                                    dry_run=False)
        self.assertEqual(results[0].status, "failed")
        self.assertEqual(results[0].attempts, 2)
        self.assertIn("temporary failure", results[0].detail)

    def test_rate_limit_sleeps_between_sends(self):
        sleeps = []
        server = FakeSMTP()
        sender = EmailSender(self.config(rate_limit_seconds=2.0),
                             smtp_factory=lambda *a, **k: server,
                             sleep=sleeps.append)
        recipients = [self.recipient(),
                      Recipient("b@example.com", "B", {"event": "Workshop"})]
        sender.send_batch(recipients, self.make_templates(), dry_run=False)
        self.assertEqual(sleeps, [2.0])

    def test_log_written_and_skip_sent(self):
        log_path = self.root / "send-log.jsonl"
        append_log(log_path, SendResult("asha@example.com", "sent", attempts=1),
                   "Subject")
        self.assertEqual(load_sent_addresses(log_path), {"asha@example.com"})
        sender = EmailSender(self.config(),
                             smtp_factory=lambda *a, **k: FakeSMTP())
        results = sender.send_batch([self.recipient()], self.make_templates(),
                                    dry_run=False, log_path=log_path,
                                    skip_sent=True)
        self.assertEqual(results[0].status, "skipped")

    def test_log_ignores_bad_lines(self):
        log_path = write(self.root / "log.jsonl",
                         "not json\n" + json.dumps(
                             {"email": "a@example.com", "status": "failed"}) + "\n")
        self.assertEqual(load_sent_addresses(log_path), set())


class ScheduleAndParseTests(unittest.TestCase):
    def test_parse_send_at(self):
        self.assertEqual(parse_send_at("2027-01-02 09:30"),
                         datetime(2027, 1, 2, 9, 30))

    def test_parse_send_at_bad_value(self):
        with self.assertRaises(EmailAutomationError):
            parse_send_at("tomorrow morning")

    def test_wait_until_future_sleeps(self):
        sleeps = []
        now = datetime(2027, 1, 1, 9, 0)
        waited = wait_until(now + timedelta(minutes=5),
                            now=lambda: now, sleep=sleeps.append)
        self.assertEqual(waited, 300.0)
        self.assertEqual(sleeps, [300.0])

    def test_wait_until_past_returns_zero(self):
        now = datetime(2027, 1, 1, 9, 0)
        self.assertEqual(wait_until(now - timedelta(hours=1), now=lambda: now,
                                    sleep=lambda s: self.fail("slept")), 0.0)

    def test_parse_variables(self):
        self.assertEqual(parse_variables(["event=Meetup", "note=a=b"]),
                         {"event": "Meetup", "note": "a=b"})

    def test_parse_variables_bad_pair(self):
        with self.assertRaises(EmailAutomationError):
            parse_variables(["event"])


class CliTests(TempDirTest):
    def setUp(self):
        super().setUp()
        self.make_templates()
        write(self.root / "recipients.csv",
              "email,name,event\nasha@example.com,Asha,Workshop\n")

    def run_cli(self, *args):
        return main(["--env-file", str(self.root / "missing.env"), *args,
                     "--recipients", str(self.root / "recipients.csv"),
                     "--templates", str(self.root / "templates")])

    def test_validate_command(self):
        self.assertEqual(self.run_cli("validate"), 0)

    def test_preview_command(self):
        self.assertEqual(self.run_cli("preview"), 0)

    def test_send_defaults_to_dry_run(self):
        self.assertEqual(self.run_cli("send", "--log",
                                      str(self.root / "log.jsonl")), 0)
        self.assertFalse((self.root / "log.jsonl").exists())

    def test_missing_recipients_returns_error_code(self):
        code = main(["--env-file", str(self.root / "missing.env"), "validate",
                     "--recipients", str(self.root / "nope.csv"),
                     "--templates", str(self.root / "templates")])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
