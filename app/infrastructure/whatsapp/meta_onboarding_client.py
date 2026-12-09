"""Graph API calls for Embedded Signup. Tokens never appear in errors or logs."""

import re
from typing import Any

import httpx

from app.application.whatsapp_configuration.embedded_signup import (
    MetaOnboardingError,
    MetaPhoneNumber,
)

_API_VERSION = re.compile(r"v\d+\.\d+")
_META_ID = re.compile(r"[0-9]{1,30}")


class MetaOnboardingClient:
    def __init__(
        self,
        *,
        app_id: str,
        app_secret: str,
        api_version: str,
        timeout_seconds: float,
        http_client: httpx.Client | None = None,
    ) -> None:
        if _API_VERSION.fullmatch(api_version) is None:
            raise ValueError("invalid Meta API version")
        self._app_id = app_id
        self._app_secret = app_secret
        self._base = f"https://graph.facebook.com/{api_version}"
        self._timeout = httpx.Timeout(timeout_seconds)
        self._http_client = http_client

    def exchange_code(self, code: str) -> str:
        body = self._call(
            "exchange_code",
            "GET",
            "/oauth/access_token",
            params={
                "client_id": self._app_id,
                "client_secret": self._app_secret,
                "code": code,
            },
        )
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise MetaOnboardingError("exchange_code")
        return token

    def phone_numbers(self, waba_id: str, token: str) -> list[MetaPhoneNumber]:
        body = self._call(
            "phone_numbers",
            "GET",
            f"/{_id(waba_id, 'phone_numbers')}/phone_numbers",
            token=token,
            params={"fields": "id,display_phone_number,verified_name"},
        )
        data = body.get("data")
        return [_phone(item) for item in data] if isinstance(data, list) else []

    def phone_number(self, phone_number_id: str, token: str) -> MetaPhoneNumber:
        body = self._call(
            "phone_number",
            "GET",
            f"/{_id(phone_number_id, 'phone_number')}",
            token=token,
            params={"fields": "id,display_phone_number,verified_name"},
        )
        return _phone(body)

    def register(self, phone_number_id: str, token: str, pin: str) -> None:
        self._call(
            "register",
            "POST",
            f"/{_id(phone_number_id, 'register')}/register",
            token=token,
            json={"messaging_product": "whatsapp", "pin": pin},
        )

    def subscribe(
        self, waba_id: str, token: str, callback_uri: str, verify_token: str
    ) -> None:
        self._call(
            "subscribe",
            "POST",
            f"/{_id(waba_id, 'subscribe')}/subscribed_apps",
            token=token,
            json={"override_callback_uri": callback_uri, "verify_token": verify_token},
        )

    def _call(
        self,
        step: str,
        method: str,
        path: str,
        *,
        token: str | None = None,
        params: dict[str, str] | None = None,
        json: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            if self._http_client is not None:
                response = self._http_client.request(
                    method,
                    self._base + path,
                    headers=headers,
                    params=params,
                    json=json,
                    timeout=self._timeout,
                )
            else:
                with httpx.Client(timeout=self._timeout) as client:
                    response = client.request(
                        method,
                        self._base + path,
                        headers=headers,
                        params=params,
                        json=json,
                    )
        except httpx.HTTPError:
            # No chaining: httpx errors carry the URL, which holds the app secret.
            raise MetaOnboardingError(step) from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code >= 400 or not isinstance(body, dict):
            error = body.get("error") if isinstance(body, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            raise MetaOnboardingError(
                step, meta_code=code if isinstance(code, int) else None
            )
        return body


def _id(value: str, step: str) -> str:
    if _META_ID.fullmatch(value) is None:
        raise MetaOnboardingError(step)
    return value


def _phone(item: object) -> MetaPhoneNumber:
    data = item if isinstance(item, dict) else {}
    return MetaPhoneNumber(
        id=str(data.get("id") or ""),
        display_phone_number=str(data.get("display_phone_number") or ""),
        verified_name=str(data.get("verified_name") or ""),
    )
