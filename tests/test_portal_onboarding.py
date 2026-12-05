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
