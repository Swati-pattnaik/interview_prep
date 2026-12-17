"""Send email via Gmail SMTP. The App Password is read from the macOS Keychain."""
import logging
import smtplib
import ssl
import subprocess
from email.message import EmailMessage

from . import config, db

log = logging.getLogger("prep.mail")


class MailError(RuntimeError):
    pass


def _password(account: str) -> str:
    proc = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", config.KEYCHAIN_SERVICE, "-a", account, "-w"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise MailError("Gmail app password not found in Keychain. Run `make email`.")
    return proc.stdout.strip()


def send(subject: str, text: str, html: str | None = None) -> None:
    sender = db.get_setting("email_from")
    to = db.get_setting("email_to") or sender
    if not sender:
        raise MailError("No email configured. Run `make email` or use the Settings page.")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"Interview Prep <{sender}>"
    msg["To"] = to
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")

    if config.SMTP_DEBUG:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as s:
            s.send_message(msg)
    else:
        with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, context=ssl.create_default_context(), timeout=30) as s:
            s.login(sender, _password(sender))
            s.send_message(msg)
    log.info("sent email: %s", subject)


def _wrap(body: str) -> str:
    return (
        '<div style="font-family:-apple-system,Segoe UI,sans-serif;max-width:560px;line-height:1.5">'
        f"{body}<p><a href=\"{config.APP_URL}\" style=\"display:inline-block;padding:10px 18px;"
        'background:#1f4fd1;color:#fff;border-radius:6px;text-decoration:none">Open Interview Prep</a></p></div>'
    )


def send_ready(day_iso: str, titles: list[str], n_mcq: int = 0) -> None:
    lines = "\n".join(f"{i}. {t}" for i, t in enumerate(titles, 1))
    items = "".join(f"<li>{t}</li>" for t in titles)
    extra = f"Plus {n_mcq} quick multiple-choice revision questions." if n_mcq else ""
    send(
        f"Today's {len(titles) + n_mcq} interview questions are ready ({day_iso})",
        f"Your questions for {day_iso}:\n\n{lines}\n\n{extra}\n\nAnswer here: {config.APP_URL}",
        _wrap(f"<h2>Today's questions ({day_iso})</h2><ol>{items}</ol>" + (f"<p>{extra}</p>" if extra else "")),
    )


def send_reminder(day_iso: str, answered: int, next_at: str | None = None) -> None:
    left = config.SET_SIZE - answered
    state = "not started" if answered == 0 else f"partially answered ({answered}/{config.SET_SIZE} drafted)"
    nxt = f"Next reminder at {next_at} if still not submitted." if next_at else "This is the last reminder today."
    send(
        f"Reminder: {left} interview question{'s' if left != 1 else ''} left, not submitted yet",
        f"Today's set ({day_iso}) is {state} and not submitted. Unsubmitted questions expire "
        f"tomorrow and count as 0.\n{nxt}\n\n{config.APP_URL}",
        _wrap(
            f"<h2>Still waiting on today's questions</h2><p>Today's set (<b>{day_iso}</b>) is "
            f"<b>{state}</b> and not submitted. Unsubmitted questions expire tomorrow and count as 0.</p>"
            f'<p style="color:#667085">{nxt}</p>'
        ),
    )


def send_report(day_iso: str, avg: float, wrong: int, mcq_right: int = 0, mcq_total: int = 0) -> None:
    url = f"{config.APP_URL}/report/{day_iso}"
    rev = f"Quick revision: {mcq_right} of {mcq_total} right." if mcq_total else ""
    send(
        f"Report card {day_iso}: avg {avg:.1f}/10, {wrong} to review",
        f"Average {avg:.1f}/10. {wrong} questions below the pass mark, with reading material. {rev}\n\n{url}",
        _wrap(f"<h2>Report card: {day_iso}</h2><p>Average <b>{avg:.1f}/10</b>. "
              f"<b>{wrong}</b> below the pass mark, each with reading material.</p>"
              + (f"<p>{rev}</p>" if rev else "")
              + f'<p><a href="{url}">View report</a></p>'),
    )
