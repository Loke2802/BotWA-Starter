import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path("app/portal/setup.js").resolve()
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def run(state: dict[str, Any], expression: str = "s.steps(input)") -> Any:
    program = (
        f"const s=require({json.dumps(str(SCRIPT))});"
        "const input=JSON.parse(require('fs').readFileSync(0,'utf8'));"
        f"console.log(JSON.stringify({expression}));"
    )
    done = subprocess.run(
        [NODE or "node", "-e", program],
        input=json.dumps(state),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(done.stdout)


def steps(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {step["key"]: step for step in run(state)}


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


def test_progress_counts_steps_and_points_to_the_business_own_step_first() -> None:
    ai = {"opening_reply": "Hola"}
    state = {
        "onboarding": {
            "steps": [{"code": "business_configuration", "status": "ready"}]
        },
        "bot": {"settings": {"generative_ai": ai}},
        "credits": {},
    }
    progress = run(state, "s.progress(s.steps(input))")
    assert (progress["done"], progress["total"], progress["left"]) == (2, 8, 6)
    assert progress["percent"] == 25
    assert progress["next"]["key"] == "catalog"
    done = run({}, "s.progress([{done:true,owner:'you'},{done:false,owner:'luri'}])")
    assert done["percent"] == 50 and done["next"]["owner"] == "luri"
