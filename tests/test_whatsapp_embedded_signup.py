import json
from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Annotated
from uuid import UUID

import httpx
import pytest
from app.api.whatsapp_configuration_dependencies import (
    get_whatsapp_configuration_service,
    get_whatsapp_embedded_signup_service,
)
from app.application.whatsapp_configuration.embedded_signup import (
    MetaOnboardingError,
    MetaPhoneNumber,
    WhatsAppEmbeddedSignupService,
)
from app.application.whatsapp_configuration.service import (
    WhatsAppConfigurationService,
)
from app.infrastructure.models.whatsapp_channel_configuration import (
    WhatsAppChannelConfigurationModel,
)
from app.infrastructure.whatsapp.meta_onboarding_client import MetaOnboardingClient
from fastapi import Depends

from tests.test_whatsapp_configuration_endpoints import (  # noqa: F401
    Runtime,
    auth,
    create_bot,
    create_org,
    create_user,
    login,
    runtime,
)

BASE_URL = "https://api.example.test"


@dataclass
class FakeMeta:
    phones: list[MetaPhoneNumber] = field(
        default_factory=lambda: [MetaPhoneNumber("111", "+51 900 000 000", "Spa Demo")]
    )
    fail_on: str | None = None
    calls: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)

    def _record(self, step: str, *args: str) -> None:
        self.calls.append((step, args))
        if self.fail_on == step:
            raise MetaOnboardingError(step)

    def exchange_code(self, code: str) -> str:
        self._record("exchange_code", code)
        return "business-token"

    def phone_numbers(self, waba_id: str, token: str) -> list[MetaPhoneNumber]:
        self._record("phone_numbers", waba_id, token)
        return self.phones

    def phone_number(self, phone_number_id: str, token: str) -> MetaPhoneNumber:
        self._record("phone_number", phone_number_id, token)
        return MetaPhoneNumber(phone_number_id, "+51 911 111 111", "")

    def register(self, phone_number_id: str, token: str, pin: str) -> None:
        self._record("register", phone_number_id, token, pin)

    def subscribe(
        self, waba_id: str, token: str, callback_uri: str, verify_token: str
    ) -> None:
        self._record("subscribe", waba_id, token, callback_uri, verify_token)

    def steps(self) -> list[str]:
        return [step for step, _ in self.calls]


@pytest.fixture
def meta(runtime: Runtime) -> Generator[FakeMeta]:  # noqa: F811
    fake = FakeMeta()

    def service(
        configurations: Annotated[
            WhatsAppConfigurationService, Depends(get_whatsapp_configuration_service)
        ],
    ) -> WhatsAppEmbeddedSignupService:
        return WhatsAppEmbeddedSignupService(
            configurations,
            fake,
            app_secret="luri-app-secret",
            public_api_base_url=BASE_URL + "/",
        )

    app = runtime.client.app
    app.dependency_overrides[get_whatsapp_embedded_signup_service] = service  # type: ignore[attr-defined]
    yield fake


def setup(runtime: Runtime, slug: str) -> tuple[str, str]:  # noqa: F811
    client = runtime.client
    organization_id = create_org(client, slug)
    create_user(client, organization_id, f"owner@{slug}.example.com")
    token = login(client, f"owner@{slug}.example.com")
    bot = create_bot(client, token, "luri")
    base = f"/organizations/{organization_id}/bots/{bot['id']}/whatsapp-configurations"
    return base, token


def test_coexistence_connects_number_and_points_webhooks_to_luri(
    runtime: Runtime, meta: FakeMeta  # noqa: F811
) -> None:
    base, token = setup(runtime, "es-coex")
    response = runtime.client.post(
        f"{base}/embedded-signup",
        json={
            "code": "abc",
            "whatsapp_business_account_id": "222",
            "coexistence": True,
        },
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    configuration = response.json()["configuration"]
    assert configuration["status"] == "active"
    assert configuration["display_name"] == "Spa Demo"
    assert configuration["phone_number_id"] == "111"
    assert "business-token" not in response.text
    # Coexistence numbers are already registered by the WhatsApp Business app.
    assert meta.steps() == ["exchange_code", "phone_numbers", "subscribe"]

    _, (waba, _, callback, verify_token) = meta.calls[-1]
    assert waba == "222"
    assert (
        callback == f"{BASE_URL}/webhooks/whatsapp/{configuration['public_webhook_id']}"
    )
    model = runtime.session.get(
        WhatsAppChannelConfigurationModel, UUID(configuration["id"])
    )
    assert model is not None
    runtime.session.refresh(model)
    assert model.access_token_ciphertext is not None
    assert runtime.cipher.decrypt(model.access_token_ciphertext) == "business-token"
    assert (
        runtime.cipher.decrypt(model.app_secret_ciphertext or "") == "luri-app-secret"
    )
    # Meta's GET check on the override URL passes with the stored token.
    challenge = runtime.client.get(
        f"/webhooks/whatsapp/{configuration['public_webhook_id']}",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": verify_token,
            "hub.challenge": "42",
        },
    )
    assert challenge.status_code == 200 and challenge.text == "42"


def test_new_number_needs_pin_and_is_registered(
    runtime: Runtime, meta: FakeMeta  # noqa: F811
) -> None:
    base, token = setup(runtime, "es-new")
    body = {
        "code": "abc",
        "whatsapp_business_account_id": "222",
        "phone_number_id": "333",
        "coexistence": False,
    }
    missing = runtime.client.post(
        f"{base}/embedded-signup", json=body, headers=auth(token)
    )
    assert missing.status_code == 422
    assert meta.calls == []

    response = runtime.client.post(
        f"{base}/embedded-signup", json={**body, "pin": "123456"}, headers=auth(token)
    )
    assert response.status_code == 201, response.text
    assert response.json()["configuration"]["display_name"] == "+51 911 111 111"
    assert meta.steps() == ["exchange_code", "phone_number", "register", "subscribe"]
    assert meta.calls[2][1] == ("333", "business-token", "123456")


def test_failed_subscription_leaves_nothing_half_connected(
    runtime: Runtime, meta: FakeMeta  # noqa: F811
) -> None:
    base, token = setup(runtime, "es-fail")
    meta.fail_on = "subscribe"
    response = runtime.client.post(
        f"{base}/embedded-signup",
        json={
            "code": "abc",
            "whatsapp_business_account_id": "222",
            "coexistence": True,
        },
        headers=auth(token),
    )
    assert response.status_code == 502
    assert "no pudimos recibir sus mensajes" in response.json()["detail"]
    assert runtime.client.get(base, headers=auth(token)).json()["total"] == 0


def test_operator_and_ambiguous_accounts_are_refused(
    runtime: Runtime, meta: FakeMeta  # noqa: F811
) -> None:
    base, token = setup(runtime, "es-rbac")
    organization_id = base.split("/")[2]
    operator = create_user(
        runtime.client,
        organization_id,
        "operator@es-rbac.example.com",
        token=token,
        role="operator",
    )
    operator_token = login(runtime.client, str(operator["email"]))
    body = {"code": "abc", "whatsapp_business_account_id": "222", "coexistence": True}
    forbidden = runtime.client.post(
        f"{base}/embedded-signup", json=body, headers=auth(operator_token)
    )
    assert forbidden.status_code == 403
    assert meta.calls == []  # the one-time code is not spent

    meta.phones = [MetaPhoneNumber("1", "a", ""), MetaPhoneNumber("2", "b", "")]
    ambiguous = runtime.client.post(
        f"{base}/embedded-signup", json=body, headers=auth(token)
    )
    assert ambiguous.status_code == 409
    assert runtime.client.get(base, headers=auth(token)).json()["total"] == 0


def test_disabled_until_configured(runtime: Runtime) -> None:  # noqa: F811
    base, token = setup(runtime, "es-off")
    settings = runtime.client.get(
        "/whatsapp/embedded-signup/settings", headers=auth(token)
    )
    assert settings.status_code == 200
    assert settings.json()["enabled"] is False
    assert settings.json()["app_id"] is None
    response = runtime.client.post(
        f"{base}/embedded-signup",
        json={
            "code": "abc",
            "whatsapp_business_account_id": "222",
            "coexistence": True,
        },
        headers=auth(token),
    )
    assert response.status_code == 503


def test_meta_client_calls_and_never_leaks_secrets() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/oauth/access_token"):
            return httpx.Response(
                200, json={"access_token": "tok", "token_type": "bearer"}
            )
        if request.url.path.endswith("/subscribed_apps"):
            return httpx.Response(400, json={"error": {"code": 100, "message": "tok"}})
        raise httpx.ConnectError("boom app-secret", request=request)

    client = MetaOnboardingClient(
        app_id="app",
        app_secret="app-secret",
        api_version="v22.0",
        timeout_seconds=5,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert client.exchange_code("the-code") == "tok"
    assert seen[0].url.params["client_secret"] == "app-secret"
    assert seen[0].url.params["code"] == "the-code"

    with pytest.raises(MetaOnboardingError) as rejected:
        client.subscribe("222", "tok", "https://x/webhooks/whatsapp/1", "verify")
    assert rejected.value.meta_code == 100
    assert json.loads(seen[1].content) == {
        "override_callback_uri": "https://x/webhooks/whatsapp/1",
        "verify_token": "verify",
    }
    assert seen[1].headers["authorization"] == "Bearer tok"

    with pytest.raises(MetaOnboardingError) as failed:
        client.phone_number("333", "tok")
    assert failed.value.__cause__ is None and failed.value.__suppress_context__
    assert "secret" not in str(failed.value)

    with pytest.raises(MetaOnboardingError):
        client.register("../me", "tok", "123456")
    assert len(seen) == 3  # an invalid id never reaches Meta
