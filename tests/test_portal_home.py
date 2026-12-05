import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path("app/portal/home.js").resolve()
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def summarize(state: dict[str, Any]) -> dict[str, Any]:
    program = (
        f"const h=require({json.dumps(str(SCRIPT))});"
        "const input=JSON.parse(require('fs').readFileSync(0,'utf8'));"
        "console.log(JSON.stringify(h.summarize(input)));"
    )
    done = subprocess.run(
        [NODE or "node", "-e", program],
        input=json.dumps(state),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def test_home_numbers_and_todo() -> None:
    week = {"used": 40, "allowance": 50, "responses": 12}
    result = summarize(
        {
            "dashboard": {"handoffs": {"pending": 2}},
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
    assert [f["count"] for f in result["funnel"]] == [5, 3, 1, 1, 0]


def test_home_hides_what_the_role_cannot_read() -> None:
    error = {"error": "403"}
    result = summarize(
        {
            "dashboard": error,
            "crm": error,
            "activity": {"conversations": 0, "previous": 0, "luri_only": 0, "days": []},
            "credits": error,
        }
    )
    assert [k["key"] for k in result["kpis"]] == ["new", "luri"]
    assert result["kpis"][1]["value"] == "—"
    assert result["todo"] == [] and result["funnel"] == []
