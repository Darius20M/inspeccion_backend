from email.message import EmailMessage
import smtplib
import ssl

from fastapi import HTTPException

from app.core.config import get_settings
from app.core.security import cipher
from app.integrations.email.brevo import deliver_with_brevo


def validate_delivery_settings() -> None:
    settings = get_settings()
    if settings.email_transport == "brevo":
        configured = bool(settings.brevo_sender_email and settings.brevo_api_key)
    else:
        configured = bool(settings.smtp_host and settings.smtp_from) and (
            bool(settings.smtp_user) == bool(settings.smtp_password)
        )
    if not configured:
        raise HTTPException(503, detail={"code": "EMAIL_NOT_CONFIGURED"})
    cipher("mail_encryption_key")


def deliver(recipient: str, subject: str, body: str) -> None:
    settings = get_settings()
    validate_delivery_settings()
    if settings.email_transport == "brevo":
        deliver_with_brevo(settings, recipient, subject, body)
        return

    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    tls = ssl.create_default_context()
    arguments = (settings.smtp_host, settings.smtp_port)
    if settings.smtp_security == "ssl":
        smtp = smtplib.SMTP_SSL(*arguments, timeout=settings.smtp_timeout, context=tls)
    else:
        smtp = smtplib.SMTP(*arguments, timeout=settings.smtp_timeout)
    with smtp:
        if settings.smtp_security == "starttls":
            smtp.starttls(context=tls)
        if settings.smtp_user and settings.smtp_password:
            smtp.login(settings.smtp_user, settings.smtp_password.get_secret_value())
        smtp.send_message(message)
