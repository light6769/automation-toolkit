"""Send templated email to a list of recipients over SMTP.

Templates are Jinja2 files. Recipients come from a CSV file where each
extra column becomes a template variable. Sending is a dry run unless
the caller passes --live, and every attempt is written to a JSON lines
log so a later run can skip addresses that already received the mail.

Credentials are read from environment variables, optionally loaded from
a .env file with python-dotenv. They are never read from the CSV or
the templates.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import mimetypes
import os
import re
import smtplib
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional, Sequence

from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateError

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv is optional at runtime
    load_dotenv = None  # type: ignore[assignment]

logger = logging.getLogger("email_automation")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class EmailAutomationError(Exception):
    """Raised for bad input, bad config, or a failed send."""


def validate_email(address: str) -> bool:
    return bool(EMAIL_RE.match(address.strip()))


@dataclass
class Recipient:
    email: str
    name: str = ""
    variables: dict = field(default_factory=dict)

    def context(self, extra: Optional[Mapping] = None) -> dict:
        ctx = dict(self.variables)
        ctx["email"] = self.email
        ctx["name"] = self.name or self.email.split("@")[0]
        if extra:
            ctx.update(extra)
        return ctx


def load_recipients(path: Path) -> tuple[list[Recipient], list[str]]:
    """Read a recipients CSV. Returns (recipients, row errors).

    The CSV needs an ``email`` column. ``name`` is optional. Every other
    column is passed to the templates as a variable. Duplicate addresses
    are dropped after the first occurrence.
    """
    if not path.is_file():
        raise EmailAutomationError(f"Recipients file not found: {path}")
    recipients: list[Recipient] = []
    errors: list[str] = []
    seen: set[str] = set()
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or "email" not in reader.fieldnames:
            raise EmailAutomationError("Recipients CSV needs an 'email' column")
        for line_no, row in enumerate(reader, start=2):
            address = (row.get("email") or "").strip()
            if not address:
                errors.append(f"line {line_no}: empty email")
                continue
            if not validate_email(address):
                errors.append(f"line {line_no}: invalid email {address!r}")
                continue
            key = address.lower()
            if key in seen:
                errors.append(f"line {line_no}: duplicate email {address!r} skipped")
                continue
            seen.add(key)
            variables = {
                k: (v or "").strip()
                for k, v in row.items()
                if k not in ("email", "name") and k is not None
            }
            recipients.append(
                Recipient(
                    email=address,
                    name=(row.get("name") or "").strip(),
                    variables=variables,
                )
            )
    return recipients, errors


@dataclass
class RenderedEmail:
    subject: str
    text: str
    html: Optional[str] = None


class TemplateSet:
    """Jinja2 templates from one directory.

    Required: ``subject.txt`` and ``body.txt``. Optional: ``body.html``.
    Undefined variables raise instead of rendering as empty text, so a
    missing CSV column fails before anything is sent.
    """

    def __init__(self, directory: Path):
        if not directory.is_dir():
            raise EmailAutomationError(f"Template directory not found: {directory}")
        for required in ("subject.txt", "body.txt"):
            if not (directory / required).is_file():
                raise EmailAutomationError(f"Missing template file: {directory / required}")
        self.directory = directory
        self.env = Environment(
            loader=FileSystemLoader(str(directory)),
            undefined=StrictUndefined,
            autoescape=False,
            keep_trailing_newline=True,
        )
        self.has_html = (directory / "body.html").is_file()

    def render(self, recipient: Recipient, extra: Optional[Mapping] = None) -> RenderedEmail:
        ctx = recipient.context(extra)
        try:
            subject = self.env.get_template("subject.txt").render(ctx).strip()
            text = self.env.get_template("body.txt").render(ctx)
            html = self.env.get_template("body.html").render(ctx) if self.has_html else None
        except TemplateError as exc:
            raise EmailAutomationError(
                f"Template error for {recipient.email}: {exc}"
            ) from exc
        if not subject:
            raise EmailAutomationError(f"Empty subject for {recipient.email}")
        if "\n" in subject or "\r" in subject:
            raise EmailAutomationError("Subject template must render to one line")
        return RenderedEmail(subject=subject, text=text, html=html)


@dataclass
class Config:
    smtp_host: str = "localhost"
    smtp_port: int = 587
    username: str = ""
    password: str = ""
    sender: str = ""
    use_tls: bool = True
    use_ssl: bool = False
    timeout: float = 30.0
    max_retries: int = 3
    retry_delay: float = 2.0
    rate_limit_seconds: float = 0.0

    @classmethod
    def from_env(cls, env: Optional[Mapping] = None) -> "Config":
        env = os.environ if env is None else env

        def as_bool(name: str, default: bool) -> bool:
            raw = env.get(name)
            if raw is None or raw == "":
                return default
            return raw.strip().lower() in ("1", "true", "yes", "on")

        def as_number(name: str, default, cast):
            raw = env.get(name)
            if raw is None or raw == "":
                return default
            try:
                return cast(raw)
            except ValueError as exc:
                raise EmailAutomationError(f"{name} must be a number, got {raw!r}") from exc

        config = cls(
            smtp_host=env.get("SMTP_HOST", "localhost"),
            smtp_port=as_number("SMTP_PORT", 587, int),
            username=env.get("SMTP_USERNAME", ""),
            password=env.get("SMTP_PASSWORD", ""),
            sender=env.get("EMAIL_FROM", ""),
            use_tls=as_bool("SMTP_USE_TLS", True),
            use_ssl=as_bool("SMTP_USE_SSL", False),
            timeout=as_number("SMTP_TIMEOUT", 30.0, float),
            max_retries=as_number("SMTP_MAX_RETRIES", 3, int),
            retry_delay=as_number("SMTP_RETRY_DELAY", 2.0, float),
            rate_limit_seconds=as_number("EMAIL_RATE_LIMIT_SECONDS", 0.0, float),
        )
        config.validate()
        return config

    def validate(self) -> None:
        if not 1 <= self.smtp_port <= 65535:
            raise EmailAutomationError(f"SMTP_PORT out of range: {self.smtp_port}")
        if self.max_retries < 0:
            raise EmailAutomationError("SMTP_MAX_RETRIES cannot be negative")
        if self.use_tls and self.use_ssl:
            raise EmailAutomationError("Set only one of SMTP_USE_TLS and SMTP_USE_SSL")
        if self.sender and not validate_email(self.sender):
            raise EmailAutomationError(f"EMAIL_FROM is not a valid address: {self.sender!r}")

    def require_for_live_send(self) -> None:
        missing = []
        if not self.sender:
            missing.append("EMAIL_FROM")
        if not self.smtp_host:
            missing.append("SMTP_HOST")
        if missing:
            raise EmailAutomationError(
                "Missing config for live send: " + ", ".join(missing)
            )


def build_message(
    rendered: RenderedEmail,
    recipient: Recipient,
    sender: str,
    attachments: Sequence[Path] = (),
) -> EmailMessage:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient.email
    message["Subject"] = rendered.subject
    message.set_content(rendered.text)
    if rendered.html:
        message.add_alternative(rendered.html, subtype="html")
    for path in attachments:
        if not path.is_file():
            raise EmailAutomationError(f"Attachment not found: {path}")
        mime, _ = mimetypes.guess_type(path.name)
        maintype, _, subtype = (mime or "application/octet-stream").partition("/")
        message.add_attachment(
            path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name
        )
    return message


@dataclass
class SendResult:
    email: str
    status: str  # sent, dry-run, skipped, failed
    detail: str = ""
    attempts: int = 0


def load_sent_addresses(log_path: Path) -> set[str]:
    """Addresses with a 'sent' entry in a previous run's JSON lines log."""
    sent: set[str] = set()
    if not log_path.is_file():
        return sent
    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if entry.get("status") == "sent" and entry.get("email"):
            sent.add(str(entry["email"]).lower())
    return sent


def append_log(log_path: Path, result: SendResult, subject: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "email": result.email,
        "status": result.status,
        "subject": subject,
        "attempts": result.attempts,
        "detail": result.detail,
    }
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


class EmailSender:
    def __init__(
        self,
        config: Config,
        smtp_factory: Optional[Callable] = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.config = config
        self.smtp_factory = smtp_factory
        self.sleep = sleep

    def _connect(self):
        cfg = self.config
        if self.smtp_factory is not None:
            server = self.smtp_factory(cfg.smtp_host, cfg.smtp_port, timeout=cfg.timeout)
        elif cfg.use_ssl:
            server = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=cfg.timeout)
        else:
            server = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=cfg.timeout)
        if cfg.use_tls and not cfg.use_ssl:
            server.starttls()
        if cfg.username:
            server.login(cfg.username, cfg.password)
        return server

    def send_batch(
        self,
        recipients: Iterable[Recipient],
        templates: TemplateSet,
        *,
        dry_run: bool = True,
        attachments: Sequence[Path] = (),
        log_path: Optional[Path] = None,
        skip_sent: bool = False,
        extra_context: Optional[Mapping] = None,
    ) -> list[SendResult]:
        recipients = list(recipients)
        already_sent = (
            load_sent_addresses(log_path) if (skip_sent and log_path) else set()
        )
        results: list[SendResult] = []
        server = None
        try:
            for index, recipient in enumerate(recipients):
                if recipient.email.lower() in already_sent:
                    result = SendResult(recipient.email, "skipped", "already in send log")
                    logger.info("Skipping %s, already sent", recipient.email)
                    results.append(result)
                    continue
                rendered = templates.render(recipient, extra_context)
                if dry_run:
                    result = SendResult(recipient.email, "dry-run", rendered.subject)
                    logger.info("[dry-run] %s: %s", recipient.email, rendered.subject)
                else:
                    if server is None:
                        server = self._connect()
                    result, server = self._send_one(
                        server, recipient, rendered, attachments
                    )
                results.append(result)
                if log_path is not None and not dry_run:
                    append_log(log_path, result, rendered.subject)
                if (
                    self.config.rate_limit_seconds > 0
                    and index < len(recipients) - 1
                    and not dry_run
                ):
                    self.sleep(self.config.rate_limit_seconds)
        finally:
            if server is not None:
                try:
                    server.quit()
                except Exception:
                    pass
        return results

    def _send_one(self, server, recipient, rendered, attachments):
        message = build_message(rendered, recipient, self.config.sender, attachments)
        last_error: Optional[Exception] = None
        for attempt in range(1, self.config.max_retries + 2):
            try:
                server.send_message(message)
                logger.info("Sent to %s", recipient.email)
                return SendResult(recipient.email, "sent", attempts=attempt), server
            except (smtplib.SMTPException, OSError) as exc:
                last_error = exc
                logger.warning(
                    "Send to %s failed (attempt %d): %s",
                    recipient.email, attempt, exc,
                )
                if attempt <= self.config.max_retries:
                    self.sleep(self.config.retry_delay * attempt)
                    try:
                        server = self._connect()
                    except (smtplib.SMTPException, OSError) as reconnect_exc:
                        last_error = reconnect_exc
        return (
            SendResult(
                recipient.email,
                "failed",
                detail=str(last_error),
                attempts=self.config.max_retries + 1,
            ),
            server,
        )


def wait_until(when: datetime, *, now: Callable[[], datetime] = datetime.now,
               sleep: Callable[[float], None] = time.sleep) -> float:
    """Sleep until a scheduled send time. Returns seconds waited."""
    seconds = (when - now()).total_seconds()
    if seconds <= 0:
        return 0.0
    logger.info("Waiting %.0f seconds until %s", seconds, when.isoformat())
    sleep(seconds)
    return seconds


def parse_send_at(raw: str) -> datetime:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    raise EmailAutomationError(
        f"Cannot parse --send-at {raw!r}, use 'YYYY-MM-DD HH:MM'"
    )


def parse_variables(pairs: Sequence[str]) -> dict:
    variables = {}
    for pair in pairs:
        if "=" not in pair:
            raise EmailAutomationError(f"--var expects key=value, got {pair!r}")
        key, value = pair.split("=", 1)
        variables[key.strip()] = value
    return variables


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Send templated email from a CSV recipient list."
    )
    parser.add_argument("--env-file", default=".env", help="dotenv file (default .env)")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--recipients", default="recipients.csv")
        p.add_argument("--templates", default="templates")
        p.add_argument("--var", action="append", default=[],
                       help="extra template variable, key=value, repeatable")

    preview = sub.add_parser("preview", help="print rendered mail, send nothing")
    common(preview)
    preview.add_argument("--limit", type=int, default=3)

    validate = sub.add_parser("validate", help="check CSV and templates only")
    common(validate)

    send = sub.add_parser("send", help="dry run unless --live is given")
    common(send)
    send.add_argument("--live", action="store_true",
                      help="connect to SMTP and send; without this it is a dry run")
    send.add_argument("--self-test", action="store_true",
                      help="send only to EMAIL_FROM, ignoring the CSV addresses")
    send.add_argument("--attach", action="append", default=[], help="file to attach")
    send.add_argument("--log", default="send-log.jsonl")
    send.add_argument("--skip-sent", action="store_true",
                      help="skip addresses already marked sent in the log")
    send.add_argument("--send-at", default="",
                      help="wait until 'YYYY-MM-DD HH:MM' before sending")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=args.log_level, format="%(levelname)s %(message)s")
    if load_dotenv is not None and Path(args.env_file).is_file():
        load_dotenv(args.env_file)
    try:
        config = Config.from_env()
        recipients, errors = load_recipients(Path(args.recipients))
        for error in errors:
            logger.warning("Recipients: %s", error)
        if not recipients:
            raise EmailAutomationError("No usable recipients in the CSV")
        templates = TemplateSet(Path(args.templates))
        extra = parse_variables(args.var)

        if args.command == "validate":
            for recipient in recipients:
                templates.render(recipient, extra)
            print(f"OK: {len(recipients)} recipients, templates render for all of them")
            return 0

        if args.command == "preview":
            for recipient in recipients[: args.limit]:
                rendered = templates.render(recipient, extra)
                print(f"To: {recipient.email}")
                print(f"Subject: {rendered.subject}")
                print(rendered.text.rstrip())
                print("-" * 60)
            return 0

        # send
        if args.self_test:
            if not config.sender:
                raise EmailAutomationError("--self-test needs EMAIL_FROM set")
            first = recipients[0]
            recipients = [Recipient(email=config.sender, name=first.name,
                                    variables=first.variables)]
        if args.live:
            config.require_for_live_send()
        if args.send_at:
            wait_until(parse_send_at(args.send_at))
        sender = EmailSender(config)
        results = sender.send_batch(
            recipients,
            templates,
            dry_run=not args.live,
            attachments=[Path(p) for p in args.attach],
            log_path=Path(args.log),
            skip_sent=args.skip_sent,
            extra_context=extra,
        )
        counts: dict[str, int] = {}
        for result in results:
            counts[result.status] = counts.get(result.status, 0) + 1
        summary = ", ".join(f"{status}: {n}" for status, n in sorted(counts.items()))
        print(f"Done ({'live' if args.live else 'dry run'}). {summary}")
        return 1 if counts.get("failed") else 0
    except EmailAutomationError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
