"""Suggested qualification questions by business type, and keys for the owner's own.

Keys match `setup.js` (salon, services, store). The service/product question uses
the catalog attribute `servicio` (see `catalog.js`) so recommendations keep matching.
"""

import re
import unicodedata


def _q(key: str, question: str, attribute: str | None = None) -> dict[str, object]:
    return {
        "key": key,
        "question": question,
        "kind": "text",
        "required": False,
        "attribute": attribute or key,
        "comparison": "contains",
    }


QUESTION_TEMPLATES: dict[str, dict[str, object]] = {
    "salon": {
        "label": "Salón, spa o barbería",
        "questions": [
            _q("servicio", "¿Qué servicio quieres?"),
            _q("dia", "¿Qué día te acomoda?"),
            _q("turno", "¿Prefieres mañana o tarde?"),
            _q("primera_vez", "¿Es tu primera vez con nosotros?"),
            _q("profesional", "¿Con quién te gustaría atenderte?"),
        ],
    },
    "services": {
        "label": "Agencia o servicios profesionales",
        "questions": [
            _q("servicio", "¿Qué servicio te interesa?"),
            _q("negocio", "¿A qué se dedica tu negocio?"),
            _q("objetivo", "¿Qué te gustaría lograr?"),
            _q("presupuesto", "¿Con qué presupuesto aproximado cuentas?"),
            _q("plazo", "¿Para cuándo lo necesitas?"),
        ],
    },
    "store": {
        "label": "Tienda o productos",
        "questions": [
            _q("producto", "¿Qué producto buscas?", "servicio"),
            _q("variante", "¿Qué talla, color o modelo prefieres?"),
            _q("cantidad", "¿Cuántas unidades necesitas?"),
            _q("distrito", "¿A qué distrito te lo enviamos?"),
        ],
    },
}


def template_needs() -> dict[str, dict[str, object]]:
    """Every template question by key (a key means the same in every business type)."""
    return {
        str(q["key"]): q
        for template in QUESTION_TEMPLATES.values()
        for q in template["questions"]  # type: ignore[attr-defined]
    }


def question_key(text: str, taken: set[str]) -> str:
    """Key for an owner's own question: "¿Tienes alergias?" -> tienes_alergias."""
    ascii_text = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore")
    base = re.sub(r"[^a-z0-9]+", "_", ascii_text.decode()).strip("_")[:34] or "pregunta"
    if not base[0].isalpha():
        base = f"p_{base}"[:34]
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    return key
