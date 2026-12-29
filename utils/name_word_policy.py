"""Count words only for explicit short-name rules; never rewrite the target."""
from __future__ import annotations

import re

from utils.structured_text_template import display_texts
from utils.ui_fit_risk import _VALUE, _visible
from utils.ui_length_checker import strip_tags_and_vars

_PREPOSITIONS = {
    "DE": "an auf aus bei durch für gegen hinter in mit nach neben ohne seit über um unter von vor während zwischen zu",
    "FR": "à avec chez dans de depuis en entre par parmi pour sans selon sous sur vers",
    "ES": "a ante bajo con contra de desde durante en entre hacia hasta mediante para por según sin sobre tras",
    "PT": "ante após até com contra de desde durante em entre para perante por sem sob sobre",
}
LEXICONS = frozenset(_PREPOSITIONS)
_SKIP = {k: frozenset(v.split()) for k, v in _PREPOSITIONS.items()}
_LEXICAL = {
    "DE": {"t-shirt", "t-shirts", "e-bike", "e-bikes", "u-boot", "u-boote"},
    "FR": {"t-shirt", "t-shirts", "arc-en-ciel", "après-midi", "week-end", "porte-clés",
           "porte-clefs", "porte-monnaie", "grille-pain", "micro-ondes", "casse-tête"},
    "ES": {"t-shirt", "t-shirts", "ping-pong"},
    "PT": {"t-shirt", "t-shirts", "arco-íris", "porta-chaves", "guarda-chuva", "guarda-sol", "couve-flor", "beija-flor"},
}
_WORD = r"[^\W_]+(?:['’][^\W_]+)*"
_COMPOUND = re.compile(_WORD + r"(?:[-‐‑]" + _WORD + r")*")


def name_word_count(row: dict, value: str, language: str) -> int:
    source = str(row.get("translation_source") or row.get("cn") or row.get("source") or row.get("original") or "")
    return max((len(name_tokens(v, language)) for v in display_texts(source, value)), default=0)


def name_tokens(value: str, language: str) -> list[str]:
    """Standalone prepositions only. Count articles, contractions, numbers and invented compounds."""
    text = strip_tags_and_vars(_VALUE.sub(" ", " ".join(_visible(value)))).casefold()
    lang = language.upper()
    words = _COMPOUND.findall(text)
    counted = []
    for i, word in enumerate(words):
        spelling = word.replace("‐", "-").replace("‑", "-")
        if lang == "FR" and word in {"devant", "après"} and i + 1 < len(words):
            if ((words[i + 1] in {"le", "la", "les", "un", "une"} or words[i + 1].startswith(("l'", "l’")))
                    and not (i and words[i - 1] in {"le", "la", "un", "une"})):
                continue
        if "-" in spelling and spelling not in _LEXICAL[lang]:
            counted.extend(spelling.split("-"))
        elif spelling not in _SKIP[lang]:
            counted.append(spelling)
    return counted
