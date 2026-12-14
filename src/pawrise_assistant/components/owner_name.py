"""Prénom du propriétaire : il reste sur l'appareil (minimisation des données, ADR-006).

Ni l'assistant ni le LLM ne le reçoivent. Le LLM peut écrire l'emplacement littéral `{prenom}` ;
l'app le remplace par le prénom de l'utilisateur connecté au moment de l'affichage.

Un client qui ne le remplace pas (console, appel sans `owner_name_placeholder`) ne doit jamais voir
l'emplacement : l'assistant le retire proprement (« D'accord {prenom}, … » → « D'accord, … »).
Les apps appliquent exactement les mêmes règles quand elles ne connaissent pas le prénom.
"""

from __future__ import annotations

import re

PLACEHOLDER = "{prenom}"

# Variantes qu'un LLM peut produire : casse, accent, espaces dans les accolades.
_VARIANTS = re.compile(r"\{\s*pr[eé]nom\s*\}", re.IGNORECASE)
_P = re.escape(PLACEHOLDER)
_KEPT = "\x00prenom\x00"  # première occurrence, mise à l'abri pendant le retrait des autres


def normalize(text: str) -> str:
    """Écrit l'emplacement sous sa forme canonique et ne garde que le premier (avec parcimonie)."""
    text = _VARIANTS.sub(PLACEHOLDER, text)
    if text.count(PLACEHOLDER) <= 1:
        return text
    head, _, tail = text.partition(PLACEHOLDER)
    return remove(head + _KEPT + tail).replace(_KEPT, PLACEHOLDER)


def remove(text: str) -> str:
    """Retire l'emplacement avec la virgule et l'espace qui l'entourent.

    « Merci, {prenom}. » → « Merci. » ; « D'accord {prenom}, je… » → « D'accord, je… » ;
    « {prenom}, ne vous inquiétez pas » → « Ne vous inquiétez pas ».
    """
    text = _VARIANTS.sub(PLACEHOLDER, text)
    if PLACEHOLDER not in text:
        return text
    # « …, {prenom}. » ou « …, {prenom}, … » : la virgule qui l'annonce part avec lui.
    text = re.sub(rf"\s*,\s*{_P}(?=\s*(?:[,.!?;:…)]|$))", "", text)
    # En tête de phrase : « {prenom}, ne vous… » → « Ne vous… ».
    text = re.sub(
        rf"(^|[.!?…]\s+){_P}\s*,?\s*(\S)",
        lambda m: m.group(1) + m.group(2).upper(),
        text,
    )
    text = re.sub(rf"[ \t]*{_P}", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+([,.])", r"\1", text)
    text = re.sub(r",[ \t]*,", ",", text)
    return text.strip()


def finalize(text: str, *, client_substitutes: bool) -> str:
    """Texte émis par l'assistant : l'emplacement canonique (au plus une fois) si le client le
    remplace, sinon aucune trace de l'emplacement."""
    return normalize(text) if client_substitutes else remove(text)
