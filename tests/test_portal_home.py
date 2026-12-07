import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path("app/portal/home.js").resolve()
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def summarize(state: dict[str, Any], function: str = "summarize") -> Any:
    program = (
        f"const h=require({json.dumps(str(SCRIPT))});"
        "const input=JSON.parse(require('fs').readFileSync(0,'utf8'));"
        f"console.log(JSON.stringify(h.{function}(input)));"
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


def test_home_numbers_and_todo() -> None:
    week = {"used": 40, "allowance": 50, "responses": 12}
    result = summarize(
        {
            "crm": {
                "stages": {"curious": 5, "interested": 3, "qualified": 1},
                "proposals": 1,
                "customers": 0,
                "follow_ups_due": 0,
                "suggestions": 1,
            },
            "activity": {
                "conversations": 8,
                "previous": 10,
                "luri_only": 6,
                "waiting": 2,
                "days": [],
            },
            "credits": {"week": week},
        }
    )
    kpis = {k["key"]: k for k in result["kpis"]}
    assert kpis["new"]["hint"] == "-2 vs. semana anterior"
    assert kpis["luri"]["value"] == "75%"
    assert kpis["qualified"]["value"] == 1
    assert kpis["credits"]["percent"] == 80
    assert [t["key"] for t in result["todo"]] == ["handoffs", "suggestions"]
    assert result["todo"][1]["filters"] == {"suggested": True}
    assert [f["count"] for f in result["funnel"]] == [5, 3, 1, 1, 0]


def test_home_hides_what_the_role_cannot_read() -> None:
    error = {"error": "403"}
    result = summarize(
        {
            "crm": error,
            "activity": {"conversations": 0, "previous": 0, "luri_only": 0, "days": []},
            "credits": error,
        }
    )
    assert [k["key"] for k in result["kpis"]] == ["new", "luri"]
    assert result["kpis"][1]["value"] == "—"
    assert result["todo"] == [] and result["funnel"] == []


def credits(status: str, week: int, month: int, **extra: object) -> dict[str, Any]:
    return {
        "status": status,
        "week": {"used": week, "allowance": 100},
        "month": {"used": month, "allowance": 400},
        **extra,
    }


def test_credit_alert_speaks_plainly_for_each_status() -> None:
    assert summarize(credits("ok", 10, 10), "creditAlert") is None
    assert summarize({"error": "403"}, "creditAlert") is None
    warning = summarize(credits("warning", 85, 100), "creditAlert")
    assert warning["level"] == "info"
    assert warning["title"] == "Ya usaste el 85% de tus créditos de esta semana"
    over = summarize(credits("overdraft", 50, 410), "creditAlert")
    assert over["title"] == "Se acabaron los créditos del mes"
    paused = summarize(
        credits("paused", 110, 200, resumes_at="2026-12-08T00:00:00Z"), "creditAlert"
    )
    assert paused["level"] == "danger"
    assert "8 de diciembre" in paused["text"] and "mensajes fijos" in paused["text"]


def test_home_lists_follow_ups_that_did_not_go_out() -> None:
    result = summarize(
        {
            "crm": {
                "stages": {},
                "proposals": 0,
                "customers": 0,
                "follow_ups_due": 0,
                "follow_ups_failed": 2,
                "suggestions": 0,
            },
            "activity": {"conversations": 0, "previous": 0, "luri_only": 0, "days": []},
            "credits": None,
        }
    )
    [todo] = result["todo"]
    assert todo["key"] == "failed" and todo["filters"] == {"failed": True}
