import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path("app/portal/onboarding.js").resolve()
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def call(function: str, *args: Any) -> Any:
    program = (
        f"const o=require({json.dumps(str(SCRIPT))});"
        "const a=JSON.parse(require('fs').readFileSync(0,'utf8'));"
        f"console.log(JSON.stringify(o.{function}(...a)));"
    )
    done = subprocess.run(
        [NODE or "node", "-e", program],
        input=json.dumps(args),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(done.stdout)


def test_style_block_round_trip_keeps_other_instructions() -> None:
    answers = {
        "formal": True,
        "emojis": False,
        "examples": "Hola, con gusto\nTe esperamos",
        "never": "Descuentos",
    }
    text = call("mergeStyle", "Atiende con calma.", answers)
    assert text.startswith("Atiende con calma.\n\n[Forma de hablar]")
    assert call("parseStyle", text) == answers
    assert call("stripStyle", text) == "Atiende con calma."
    # Saving again replaces the block instead of adding a second one.
    again = call("mergeStyle", text, {**answers, "formal": False, "never": ""})
    assert again.count("[Forma de hablar]") == 1
    assert call("parseStyle", again)["formal"] is False
    assert call("parseStyle", again)["never"] == ""
    assert call("parseStyle", "Sin bloque") is None


def test_question_rows_and_snapshots() -> None:
    ai = {
        "needs": [{"key": "servicio", "question": "¿Qué servicio?", "required": True}],
        "handoff_adviser_name": "Ana",
    }
    template = {
        "questions": [
            {"key": "servicio", "question": "otra"},
            {"key": "dia", "question": "¿Qué día?"},
        ]
    }
    rows = call("questionRows", ai, template)
    pairs = [(r["key"], r["checked"]) for r in rows]
    assert pairs == [("servicio", True), ("dia", False)]
    assert rows[0]["question"] == "¿Qué servicio?"
    own = {"key": "servicio", "question": "¿Qué servicio?", "required": True}
    assert call("questionsSnapshot", ai) == {
        "questions": [own],
        "adviser_name": "Ana",
    }
    assert call("messagesSnapshot", ai)["required_needs"] == ["servicio"]


def test_steps_done() -> None:
    profile = {
        "address": "Av. 1",
        "business_hours": {"monday": {"enabled": True}},
        "handoff_enabled": True,
    }
    done = call("stepsDone", {"profile": profile, "ai": {"needs": []}, "knowledge": 2})
    assert done == {
        "business": True,
        "catalog": True,
        "style": False,
        "questions": False,
        "handoff": True,
        "messages": False,
        "whatsapp": False,
    }


def test_steps_done_whatsapp_needs_an_active_channel() -> None:
    state: dict[str, object] = {"profile": None, "ai": {"needs": []}, "knowledge": 0}
    draft = call("stepsDone", {**state, "channels": [{"status": "draft"}]})
    active = call("stepsDone", {**state, "channels": [{"status": "active"}]})
    assert draft["whatsapp"] is False and active["whatsapp"] is True


def test_embedded_signup_messages_v4_and_v5() -> None:
    assert call("isMetaOrigin", "https://www.facebook.com") is True
    assert call("isMetaOrigin", "https://web.facebook.com") is True
    assert call("isMetaOrigin", "https://evilfacebook.com") is False
    assert call("isMetaOrigin", "http://www.facebook.com") is False
    v4 = {
        "type": "WA_EMBEDDED_SIGNUP",
        "event": "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING",
        "data": {"waba_id": "222"},
    }
    session = call("signupSession", json.dumps(v4))
    assert session["waba_id"] == "222" and session["coexistence"] is True
    assert call("signupPayload", "code", session, "") == {
        "code": "code",
        "whatsapp_business_account_id": "222",
        "coexistence": True,
    }
    v5 = {
        "type": "WA_EMBEDDED_SIGNUP",
        "event": "FINISH",
        "data": {
            "phone_number_id": "333",
            "messaging_account_ids": ["444"],
            "is_on_biz_app": False,
        },
    }
    session = call("signupSession", v5)
    assert session["waba_id"] == "444" and session["coexistence"] is False
    assert call("signupPayload", "c", session, "123456")["pin"] == "123456"
    assert call("signupSession", "not json") is None
    assert call("signupSession", {"type": "OTHER"}) is None


def test_embedded_signup_payload_errors_are_plain_spanish() -> None:
    program = (
        f"const o=require({json.dumps(str(SCRIPT))});"
        "const out=[];"
        "for (const [code, s, pin] of ["
        "['c', {event:'CANCEL'}, ''],"
        "['c', {event:'ERROR', error:'x'}, ''],"
        "[null, {event:'FINISH', waba_id:'1', coexistence:true}, ''],"
        "['c', {event:'FINISH', waba_id:'1', coexistence:false}, '12']]) {"
        "try { o.signupPayload(code, s, pin); out.push('ok'); }"
        "catch (e) { out.push(e.message); } }"
        "console.log(JSON.stringify(out));"
    )
    done = subprocess.run(
        [NODE or "node", "-e", program],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    messages = json.loads(done.stdout)
    assert "Cerraste la ventana" in messages[0]
    assert messages[1].startswith("Meta mostró un error: x")
    assert "no terminó" in messages[2]
    assert "PIN de 6 dígitos" in messages[3]
