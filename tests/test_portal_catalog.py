import json
import shutil
import subprocess
from pathlib import Path

import pytest
from app.domain.knowledge_management.contracts import KnowledgeEntryCreate

SCRIPT = Path("app/portal/catalog.js").resolve()
NODE = shutil.which("node")


def run(text: str) -> dict:  # type: ignore[type-arg]
    program = (
        f"const c=require({json.dumps(str(SCRIPT))});"
        "const r=c.parse(require('fs').readFileSync(0,'utf8'));"
        "console.log(JSON.stringify({...r, entries:r.rows.map(c.toEntry)}));"
    )
    done = subprocess.run(
        [NODE or "node", "-e", program],
        input=text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(done.stdout)  # type: ignore[no-any-return]


pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def test_pasted_excel_rows_become_valid_catalog_entries() -> None:
    pasted = (
        "Servicio\tDescripción\tPrecio\tDuración\tPalabras clave\n"
        "Uñas acrílicas\tIncluye diseño simple\tS/ 60\t90 min\tuñas, acrílicas\n"
        "Pedicure spa\t\tS/ 45\t\t\n"
        "\tsin nombre\tS/ 10\t\t\n"
    )
    result = run(pasted)
    assert result["errors"] == ["Fila 4: sin nombre de servicio."]
    first, second = result["entries"]
    assert first["title"] == "Uñas acrílicas"
    assert first["content"] == (
        "Servicio: Uñas acrílicas. Incluye diseño simple. "
        "Duración: 90 min. Precio: S/ 60."
    )
    assert first["metadata"]["catalog_item"]["attributes"][0]["value"] == (
        "uñas, acrílicas"
    )
    # Missing optional columns fall back to the name and are omitted.
    assert [a["key"] for a in second["metadata"]["catalog_item"]["attributes"]] == [
        "servicio",
        "precio",
    ]
    for entry in result["entries"]:
        KnowledgeEntryCreate.model_validate(entry)


def test_csv_with_semicolons_quotes_and_missing_header() -> None:
    csv = '﻿Producto;Precio\n"Corte; lavado";"S/ 30"\nTinte;S/ 80\n'
    result = run(csv)
    assert [e["title"] for e in result["entries"]] == ["Corte; lavado", "Tinte"]
    assert run("Precio,Duración\n10,20\n")["errors"] == [
        'Falta la columna "Servicio" (o "Producto") en la primera fila.'
    ]
    assert run("Servicio\n" + "x" * 151 + "\n")["errors"] == [
        "Fila 2: el nombre supera 150 caracteres."
    ]
