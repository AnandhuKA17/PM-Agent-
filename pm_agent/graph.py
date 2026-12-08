"""LangGraph for the PM agent.

A router sends scheduled and trigger-phrase requests into the skill that owns
them. Everything else goes to a ReAct agent with the same tools.
"""

from __future__ import annotations

import os
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from pm_agent.logic import classify_request
from pm_agent.skills import execute


class PMState(TypedDict, total=False):
    messages: Annotated[list, add_messages]
    skill: str
    report: str
    force: bool
    dry_run: bool
    user_email: str


def _last_user_text(state: PMState) -> str:
    for message in reversed(state.get("messages") or []):
        if isinstance(message, HumanMessage) or getattr(message, "type", "") == "human":
            content = message.content
            if isinstance(content, str):
                return content
            return str(content)
    return ""


def router(state: PMState) -> dict:
    requested = (state.get("skill") or "").strip().casefold()
    if requested in {"day", "standup", "collect", "reminder", "digest", "stale", "chat"}:
        return {"skill": requested}
    return {"skill": classify_request(_last_user_text(state))}


def _finish(skill: str, report: str) -> dict:
    return {"skill": skill, "report": report, "messages": [AIMessage(content=report)]}


def standup_node(state: PMState) -> dict:
    return _finish(
        "standup",
        execute("standup", dry_run=bool(state.get("dry_run")), force=bool(state.get("force"))),
    )


def collect_node(state: PMState) -> dict:
    return _finish("collect", execute("collect", dry_run=bool(state.get("dry_run"))))


def reminder_node(state: PMState) -> dict:
    return _finish(
        "reminder",
        execute("reminder", dry_run=bool(state.get("dry_run")), force=bool(state.get("force"))),
    )


def digest_node(state: PMState) -> dict:
    return _finish(
        "digest",
        execute("digest", dry_run=bool(state.get("dry_run")), force=bool(state.get("force"))),
    )


def day_node(state: PMState) -> dict:
    return _finish(
        "day",
        execute("day", dry_run=bool(state.get("dry_run")), force=bool(state.get("force"))),
    )


def stale_node(state: PMState) -> dict:
    return _finish(
        "stale",
        execute("stale", dry_run=bool(state.get("dry_run")), force=bool(state.get("force"))),
    )


def chat_node(state: PMState, config: RunnableConfig) -> dict:
    from langchain_openai import ChatOpenAI
    from langgraph.prebuilt import create_react_agent

    from pm_agent.config import OPENAI_MODEL
    from pm_agent.prompts import system_prompt
    from pm_agent.tools import TOOLS

    user = state.get("user_email") or ((config or {}).get("configurable") or {}).get("user_email") or ""
    model = ChatOpenAI(
        model=os.environ.get("OPENAI_MODEL", OPENAI_MODEL),
        api_key=os.environ.get("OPENAI_API_KEY") or None,
        temperature=0,
    )
    agent = create_react_agent(model=model, tools=TOOLS, prompt=system_prompt(user))
    result = agent.invoke(
        {"messages": state.get("messages") or []},
        {"configurable": {"user_email": user}},
    )
    previous = len(state.get("messages") or [])
    fresh = result["messages"][previous:]
    report = ""
    for message in reversed(fresh):
        if getattr(message, "type", "") == "ai" and message.content:
            report = message.content if isinstance(message.content, str) else str(message.content)
            break
    return {"messages": fresh, "report": report, "skill": "chat"}


def build_graph(checkpointer=None):
    graph = StateGraph(PMState)
    graph.add_node("router", router)
    graph.add_node("day", day_node)
    graph.add_node("standup", standup_node)
    graph.add_node("collect", collect_node)
    graph.add_node("reminder", reminder_node)
    graph.add_node("digest", digest_node)
    graph.add_node("stale", stale_node)
    graph.add_node("chat", chat_node)
    graph.add_edge(START, "router")
    graph.add_conditional_edges(
        "router",
        lambda state: state["skill"],
        {
            "day": "day",
            "standup": "standup",
            "collect": "collect",
            "reminder": "reminder",
            "digest": "digest",
            "stale": "stale",
            "chat": "chat",
        },
    )
    for name in ("day", "standup", "collect", "reminder", "digest", "stale", "chat"):
        graph.add_edge(name, END)
    return graph.compile(checkpointer=checkpointer)
