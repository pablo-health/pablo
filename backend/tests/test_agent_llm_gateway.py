"""Unit tests for the agent gateway's loop and pure helpers.

Network-free: the production Gemini path is not exercised here. The Fake
gateway drives the tool-dispatch loop, and the helpers are tested directly.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from backend.app.db import _request_session
from backend.app.services import agent_llm_gateway as agent_module
from backend.app.services.agent_llm_gateway import (
    AgentResult,
    FakeAgentLLMGateway,
    GeminiAgentLLMGateway,
    ToolCall,
    ToolSpec,
    _function_calls,
    get_default_agent_llm_gateway,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}}


def _echo_tool(recorder: list[dict[str, object]]) -> ToolSpec:
    def handler(args: dict[str, object]) -> str:
        recorder.append(args)
        return "ok"

    return ToolSpec(
        name="lookup",
        description="Look something up.",
        parameters={"type": "object", "properties": {"q": {"type": "string"}}},
        handler=handler,
    )


class TestFakeAgentLLMGateway:
    def test_zero_tool_path_emits_immediately(self) -> None:
        gw = FakeAgentLLMGateway(final={"answer": "42"})
        result = gw.run_agent(
            model="google:gemini-x",
            system_prompt="sys",
            user_prompt="hi",
            tools=[],
            response_schema=_SCHEMA,
        )
        assert isinstance(result, AgentResult)
        assert result.data == {"answer": "42"}
        assert result.tool_calls == []
        assert result.hit_step_limit is False

    def test_scripted_tools_run_their_handlers(self) -> None:
        seen: list[dict[str, object]] = []
        gw = FakeAgentLLMGateway(
            final={"answer": "done"},
            script=[ToolCall("lookup", {"q": "a"}), ToolCall("lookup", {"q": "b"})],
        )
        result = gw.run_agent(
            model="google:gemini-x",
            system_prompt="sys",
            user_prompt="hi",
            tools=[_echo_tool(seen)],
            response_schema=_SCHEMA,
        )
        assert seen == [{"q": "a"}, {"q": "b"}]
        assert [c.name for c in result.tool_calls] == ["lookup", "lookup"]

    def test_unknown_scripted_tool_raises(self) -> None:
        gw = FakeAgentLLMGateway(final={}, script=[ToolCall("nope", {})])
        with pytest.raises(KeyError):
            gw.run_agent(
                model="m",
                system_prompt="s",
                user_prompt="u",
                tools=[_echo_tool([])],
                response_schema=_SCHEMA,
            )

    def test_step_limit_truncates_the_script(self) -> None:
        seen: list[dict[str, object]] = []
        gw = FakeAgentLLMGateway(
            final={"answer": "x"},
            script=[ToolCall("lookup", {"q": str(i)}) for i in range(5)],
        )
        result = gw.run_agent(
            model="m",
            system_prompt="s",
            user_prompt="u",
            tools=[_echo_tool(seen)],
            response_schema=_SCHEMA,
            max_steps=2,
        )
        assert len(seen) == 2
        assert result.hit_step_limit is True


class _BoundSession:
    """A request-bound session: a handler's read opens a transaction, commit ends it."""

    def __init__(self) -> None:
        self.open = False

    def in_transaction(self) -> bool:
        return self.open

    def commit(self) -> None:
        self.open = False


@pytest.fixture
def bound_session() -> Iterator[_BoundSession]:
    session = _BoundSession()
    token = _request_session.set(session)  # type: ignore[arg-type]
    try:
        yield session
    finally:
        _request_session.reset(token)


def _db_reading_tool(session: _BoundSession) -> ToolSpec:
    def handler(args: dict[str, object]) -> str:
        session.open = True  # the read leaves the transaction open
        return "rows"

    return ToolSpec(name="lookup", description="Read the DB.", parameters={}, handler=handler)


class TestHeldConnectionRelease:
    def test_every_model_call_follows_a_release(
        self,
        bound_session: _BoundSession,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(agent_module, "model_standin_base_url", lambda: None)
        tool_turn = SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[
                            SimpleNamespace(function_call=SimpleNamespace(name="lookup", args={}))
                        ]
                    )
                )
            ]
        )
        responses = iter(
            [tool_turn, SimpleNamespace(candidates=[]), SimpleNamespace(text='{"answer": "ok"}')]
        )
        held_at_call: list[bool] = []

        def generate_content(**_: Any) -> Any:
            held_at_call.append(bound_session.in_transaction())
            return next(responses)

        gw = GeminiAgentLLMGateway()
        gw._client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
        bound_session.open = True  # the caller held one too
        with caplog.at_level(logging.WARNING):
            result = gw.run_agent(
                model="google:gemini-x",
                system_prompt="s",
                user_prompt="u",
                tools=[_db_reading_tool(bound_session)],
                response_schema=_SCHEMA,
            )

        assert result.data == {"answer": "ok"}
        # entry, the turn after the handler's read, and the final emit
        assert held_at_call == [False, False, False]
        assert "released_db_connection_before_external_call context=agent-llm" in caplog.text

    def test_standin_call_follows_a_release(
        self, bound_session: _BoundSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(agent_module, "model_standin_base_url", lambda: "http://standin")
        held_at_call: list[bool] = []

        def complete_structured(self: object, **_: Any) -> Any:
            held_at_call.append(bound_session.in_transaction())
            return SimpleNamespace(data={"answer": "ok"})

        monkeypatch.setattr(
            agent_module.HttpStructuredLLMGateway, "complete_structured", complete_structured
        )
        bound_session.open = True
        result = GeminiAgentLLMGateway().run_agent(
            model="m", system_prompt="s", user_prompt="u", tools=[], response_schema=_SCHEMA
        )

        assert result.data == {"answer": "ok"}
        assert held_at_call == [False]


class TestHelpers:
    def test_function_calls_is_defensive_on_empty_response(self) -> None:
        assert _function_calls(object()) == []
        assert _function_calls(None) == []


def test_default_gateway_is_singleton() -> None:
    assert get_default_agent_llm_gateway() is get_default_agent_llm_gateway()
