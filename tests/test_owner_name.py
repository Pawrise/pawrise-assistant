"""Prénom du propriétaire : l'emplacement `{prenom}`, jamais le prénom (minimisation, ADR-006)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from pawrise_assistant.api.app import create_app, initial_state
from pawrise_assistant.api.settings import Settings
from pawrise_assistant.components import owner_name
from pawrise_assistant.components.audit import MemoryAuditSink
from pawrise_assistant.domain.models import TurnRequest
from pawrise_assistant.graph.builder import build_graph
from pawrise_assistant.graph.deps import Deps, llm_deps
from pawrise_assistant.llm import prompts
from pawrise_assistant.llm.components import (
    ClaimOut,
    DraftOut,
    IntentOut,
    LLMGenerator,
    SmallTalkOut,
    UnderstandingOut,
)
from pawrise_assistant.llm.provider import ScriptedProvider


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        (
            "D'accord {prenom}, je comprends votre inquiétude.",
            "D'accord, je comprends votre inquiétude.",
        ),
        ("Merci, {prenom}.", "Merci."),
        ("Bonjour {prenom} ! Rex va bien.", "Bonjour ! Rex va bien."),
        ("{prenom}, ne vous inquiétez pas.", "Ne vous inquiétez pas."),
        ("Rex va bien. {prenom}, gardez un œil sur lui.", "Rex va bien. Gardez un œil sur lui."),
        ("Je vous comprends {Prénom}.", "Je vous comprends."),
        ("Bonjour { prenom }, ça va ?", "Bonjour, ça va ?"),
        ("Aucun emplacement ici.", "Aucun emplacement ici."),
    ],
)
def test_remove_leaves_no_placeholder_and_clean_punctuation(raw: str, clean: str) -> None:
    assert owner_name.remove(raw) == clean


def test_normalize_keeps_one_canonical_placeholder() -> None:
    assert owner_name.normalize("Bonjour {Prénom}, ça va.") == "Bonjour {prenom}, ça va."
    assert (
        owner_name.normalize("D'accord {prenom}, je comprends. Merci, {PRENOM}.")
        == "D'accord {prenom}, je comprends. Merci."
    )


def test_finalize_depends_on_the_client() -> None:
    text = "D'accord {prenom}, je comprends."
    assert owner_name.finalize(text, client_substitutes=True) == text
    assert owner_name.finalize(text, client_substitutes=False) == "D'accord, je comprends."


async def test_prompt_mentions_placeholder_only_for_clients_that_substitute() -> None:
    out = DraftOut(
        opening="D'accord {prenom}, je comprends.",
        claims=[ClaimOut(text="Un chien adulte dort beaucoup.", source_ids=["c#1"])],
        suggest_vet=False,
    )
    p = ScriptedProvider(
        {
            "DraftOut": [out, out],
            "SmallTalkOut": [SmallTalkOut(text="Avec plaisir !")] * 2,
        }
    )
    gen = LLMGenerator(p)
    common: dict[str, Any] = {
        "message": "Il dort beaucoup",
        "pet": None,
        "chunks": [],
        "hardened": False,
        "faults": frozenset(),
    }
    await gen.generate(**common)
    await gen.generate(**common, owner_placeholder=True)
    await gen.generate(**{**common, "message": "Merci"}, small_talk=True)
    await gen.generate(**{**common, "message": "Merci"}, small_talk=True, owner_placeholder=True)
    systems = [call[2] for call in p.calls]
    instruction = prompts.load("owner_name")
    assert [instruction in s for s in systems] == [False, True, False, True]
    # Le LLM n'apprend jamais un prénom : il n'y en a aucun dans ce qu'on lui envoie.
    assert "jamais un" in instruction and "{prenom}" in instruction


def _scripted_turn(opening: str) -> ScriptedProvider:
    return ScriptedProvider(
        {
            "IntentOut": [IntentOut(intent="clean", confidence=1, reason="merci")],
            "UnderstandingOut": [
                UnderstandingOut(
                    canonical_query="merci",
                    needs_retrieval=False,
                    telemetry_days=None,
                    alerts_days=None,
                )
            ],
            "SmallTalkOut": [SmallTalkOut(text=opening)],
            "GuardrailOut": [],
        }
    )


@pytest.mark.parametrize(
    ("substitutes", "expected"),
    [
        (True, "Avec plaisir {prenom}, je reste là pour Rex."),
        (False, "Avec plaisir, je reste là pour Rex."),
    ],
)
async def test_graph_only_emits_placeholder_to_clients_that_substitute(
    substitutes: bool, expected: str
) -> None:
    p = _scripted_turn("Avec plaisir {Prénom}, je reste là pour Rex. Merci {prenom} !")
    deps = llm_deps(p, audit=MemoryAuditSink())
    req = TurnRequest(
        thread_id="t",
        turn_id="1",
        pet_ref="pet_demo_rex",
        user_message="Merci !",
        owner_name_placeholder=substitutes,
    )
    out = await build_graph().ainvoke(initial_state(req), context=deps.for_run())
    text = out["response"].response_text
    # Un seul emplacement au plus (parcimonie), et aucun pour la console ou un autre client.
    assert text.startswith(expected)
    assert text.count("{prenom}") == (1 if substitutes else 0)


def _events(body: str) -> list[dict[str, Any]]:
    out = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        data = [line[5:].strip() for line in block.splitlines() if line.startswith("data:")]
        if data:
            out.append(json.loads("".join(data)))
    return out


def test_stream_and_console_runs(deps: Deps, tmp_path: Any) -> None:
    client = TestClient(create_app(Settings(audit_path=tmp_path / "a.jsonl"), deps=deps))
    turn = {"thread_id": "th", "turn_id": "t", "pet_ref": "pet_demo_rex", "user_message": "Merci !"}
    with client.stream(
        "POST", "/v1/turns/stream", json={**turn, "owner_name_placeholder": True}
    ) as r:
        app_events = _events(r.read().decode())
    with client.stream("POST", "/v1/turns/stream", json=turn) as r:
        other_events = _events(r.read().decode())
    with client.stream("POST", "/debug/runs", json={"user_message": "Merci !"}) as r:
        console_events = _events(r.read().decode())

    # La réponse arrive entière dans un seul événement : l'app remplace l'emplacement sur ce texte.
    app_text = next(e for e in app_events if e["type"] == "response")["response"]["response_text"]
    assert app_text.startswith("Avec plaisir {prenom} !")
    for events in (other_events, console_events):
        assert "{prenom}" not in json.dumps(events, ensure_ascii=False)
    console_text = console_events[-1]["response"]["response_text"]
    assert console_text.startswith("Avec plaisir ! Je reste là")


def test_turn_request_has_no_field_for_the_owner_name() -> None:
    fields = set(TurnRequest.model_fields)
    assert not {"first_name", "owner_name", "prenom"} & fields
    with pytest.raises(ValidationError, match="first_name"):
        TurnRequest(
            thread_id="t",
            turn_id="1",
            pet_ref="p",
            user_message="x",
            first_name="Alex",  # type: ignore[call-arg]
        )
