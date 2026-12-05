import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path("app/portal/setup.js").resolve()
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def steps(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    program = (
        f"const s=require({json.dumps(str(SCRIPT))});"
        "const input=JSON.parse(require('fs').readFileSync(0,'utf8'));"
        "console.log(JSON.stringify(s.steps(input)));"
    )
    done = subprocess.run(
        [NODE or "node", "-e", program],
        input=json.dumps(state),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return {step["key"]: step for step in json.loads(done.stdout)}


def test_new_client_has_everything_pending_and_luri_steps_marked() -> None:
    result = steps({"onboarding": {"steps": []}, "bot": None, "credits": {}})
    assert list(result) == [
        "profile",
        "catalog",
        "messages",
        "questions",
        "team",
        "whatsapp",
        "credits",
        "ai",
    ]
    assert not any(step["done"] for step in result.values())
    assert {k for k, s in result.items() if s["owner"] == "luri"} == {
        "whatsapp",
        "credits",
        "ai",
    }


def test_configured_client_and_hidden_credits_without_billing_access() -> None:
    ready = [
        {"code": code, "status": "ready"}
        for code in ["business_configuration", "knowledge", "owner_ready"]
    ] + [{"code": "whatsapp", "status": "not_applicable"}]
    ai = {"enabled": True, "opening_reply": "Hola", "needs": [{"required": True}]}
    result = steps(
        {
            "onboarding": {"steps": ready},
            "bot": {"settings": {"generative_ai": ai}},
            "credits": {"error": "403"},
        }
    )
    assert "credits" not in result
    assert all(step["done"] for step in result.values())
