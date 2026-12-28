"""Live Activities de iPhone por APNs. Un canal de difusión por tarjeta evita depender de que la app despierte.

https://developer.apple.com/documentation/activitykit/starting-and-updating-live-activities-with-activitykit-push-notifications
https://developer.apple.com/documentation/usernotifications/sending-channel-management-requests-to-apns
"""

from datetime import datetime, timedelta

import httpx
import jwt

from app.core.config import get_settings
from app.core.security import now

# Apple rejects tokens older than an hour and frequent renewals.
TOKEN_TTL = timedelta(minutes=45)
CREDENTIAL_ERRORS = {"BadDeviceToken", "Unregistered", "ExpiredToken", "DeviceTokenNotForTopic"}


def apns_ready() -> bool:
    settings = get_settings()
    return all((settings.apns_bundle_id, settings.apns_team_id, settings.apns_key_id, settings.apns_private_key))


class ApnsError(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(f"{status} {reason}")
        self.invalid_token = status == 410 or reason in CREDENTIAL_ERRORS
        self.missing_channel = "Channel" in reason or (status == 404 and not self.invalid_token)


class Apns:
    def __init__(self, client: httpx.AsyncClient) -> None:
        settings = get_settings()
        self.client = client
        self.bundle = settings.apns_bundle_id
        stage = ".sandbox" if settings.apns_sandbox else ""
        self.device_url = f"https://api{stage}.push.apple.com/3/device/"
        self.broadcast_url = f"https://api-broadcast{stage}.push.apple.com/4/broadcasts/apps/{self.bundle}"
        port = 2195 if settings.apns_sandbox else 2196
        self.channel_url = f"https://api-manage-broadcast{stage}.push.apple.com:{port}/1/apps/{self.bundle}/channels"
        self.issued: datetime | None = None
        self.token = ""

    def authorization(self) -> dict[str, str]:
        timestamp = now()
        if self.issued is None or timestamp - self.issued >= TOKEN_TTL:
            settings = get_settings()
            self.token = jwt.encode(
                {"iss": settings.apns_team_id, "iat": timestamp},
                settings.apns_private_key.get_secret_value().replace("\\n", "\n"),
                algorithm="ES256", headers={"kid": settings.apns_key_id},
            )
            self.issued = timestamp
        return {"authorization": "bearer " + self.token}

    async def request(self, method: str, url: str, headers: dict[str, str], body: dict | None = None) -> httpx.Response:
        response = await self.client.request(method, url, headers={**self.authorization(), **headers}, json=body)
        if response.is_success:
            return response
        try:
            reason = str(response.json().get("reason", ""))
        except (ValueError, AttributeError):
            reason = ""
        raise ApnsError(response.status_code, reason)

    async def create_channel(self) -> str:
        # Apple keeps the latest message, so an iPhone without connection catches up later.
        response = await self.request("POST", self.channel_url, {}, {"message-storage-policy": 1, "push-type": "LiveActivity"})
        return response.headers["apns-channel-id"]

    async def delete_channel(self, channel: str) -> None:
        await self.request("DELETE", self.channel_url, {"apns-channel-id": channel})

    async def start(self, token: str, aps: dict, expires_at: datetime) -> None:
        await self.request("POST", self.device_url + token, {
            "apns-topic": f"{self.bundle}.push-type.liveactivity", "apns-push-type": "liveactivity", "apns-priority": "10",
            "apns-expiration": str(int(expires_at.timestamp())),
        }, {"aps": aps})

    async def broadcast(self, channel: str, aps: dict, expires_at: datetime, *, urgent: bool) -> None:
        await self.request("POST", self.broadcast_url, {
            "apns-channel-id": channel, "apns-push-type": "liveactivity", "apns-priority": "10" if urgent else "5",
            "apns-expiration": str(int(expires_at.timestamp())),
        }, {"aps": aps})
