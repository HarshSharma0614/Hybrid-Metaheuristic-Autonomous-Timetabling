"""
mailer.py - the one place that actually talks to an SMTP server.

Used by reminders.py ("your next class starts soon") and routes/auth.py
(forgotten-password links). If MAIL_SERVER is not configured, send_email()
logs and returns False rather than raising, so a deployment that hasn't set
up SMTP still runs fine - callers decide what that means for their feature
(reminders.py just skips silently; routes/auth.py still shows the person the
same "check your email" message either way, so the login page can never be
used to find out whether email sending is turned on).
"""
import smtplib
from email.message import EmailMessage


def send_email(app, to_addr, subject, body):
    """Send one plain-text email. Returns True on success, False if email
    is disabled/unconfigured or the send failed (both are logged, never raised)."""
    if app.config.get("DISABLE_SMTP"):
        app.logger.info("mailer: outbound SMTP disabled in this hosting mode (skipping email to %s)", to_addr)
        return False
    if not app.config.get("MAIL_SERVER"):
        app.logger.info("mailer: MAIL_SERVER not configured, skipping email to %s", to_addr)
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = app.config.get("MAIL_FROM") or "no-reply@timetable-ai.local"
    msg["To"] = to_addr
    msg.set_content(body)
    try:
        with smtplib.SMTP(app.config["MAIL_SERVER"], app.config["MAIL_PORT"], timeout=10) as server:
            if app.config.get("MAIL_USE_TLS"):
                server.starttls()
            if app.config.get("MAIL_USERNAME"):
                server.login(app.config["MAIL_USERNAME"], app.config["MAIL_PASSWORD"])
            server.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError) as exc:
        app.logger.warning("mailer: could not email %s (%s)", to_addr, exc)
        return False
