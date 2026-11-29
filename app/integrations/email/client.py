from email.message import EmailMessage
import smtplib
import ssl

from fastapi import HTTPException

from app.core.config import get_settings
from app.core.security import cipher


def validate_delivery_settings() -> None:
    settings = get_settings()
    if not settings.smtp_host or not settings.smtp_from or bool(settings.smtp_user) != bool(settings.smtp_password):
        raise HTTPException(503, detail={"code": "EMAIL_NOT_CONFIGURED"})
    cipher("mail_encryption_key")


def deliver(recipient: str, subject: str, body: str) -> None:
    settings = get_settings()
    validate_delivery_settings()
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
