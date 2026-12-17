import httpx

from app.core.config import Settings


def deliver_with_brevo(settings: Settings, recipient: str, subject: str, body: str) -> None:
    response = httpx.post(
        "https://api.brevo.com/v3/smtp/email",
        headers={"api-key": settings.brevo_api_key.get_secret_value()},
        json={
            "sender": {"email": settings.brevo_sender_email, "name": settings.brevo_sender_name},
            "to": [{"email": recipient}],
            "subject": subject,
            "textContent": body,
        },
        timeout=10,
    )
    response.raise_for_status()
