"""LangGraph flow: load the Taiga board, analyse the meeting or blocker, plan reviewable actions."""

from __future__ import annotations

from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from pm_agent import board as board_module
from pm_agent.agent import plan
from pm_agent.agent.models import BlockerAnalysis, MeetingAnalysis
from pm_agent.agent.prompts import blocker_messages, meeting_messages


class FlowState(TypedDict, total=False):
    kind: Literal["meeting", "blocker"]
    item: dict
    config: dict
    board: dict
    analysis: dict
    actions: list[dict]
    notes: list[str]


def build_flow(*, taiga, llm):
    def load_board(state: FlowState) -> FlowState:
        return {"board": board_module.snapshot(taiga)}

    def analyze(state: FlowState) -> FlowState:
        if state["kind"] == "meeting":
            messages = meeting_messages(state["item"], state["board"], state["config"])
            model = llm.with_structured_output(MeetingAnalysis, method="function_calling")
            return {"analysis": model.invoke(messages).model_dump(), "notes": []}
        messages = blocker_messages(state["item"], state["board"], state["config"])
        try:
            model = llm.with_structured_output(BlockerAnalysis, method="function_calling")
            return {"analysis": model.invoke(messages).model_dump(), "notes": []}
        except Exception as exc:
            return {
                "analysis": plan.fallback_blocker_analysis(state["item"]),
                "notes": [f"The model was unavailable ({str(exc)[:160]}), so default blocker actions were used."],
            }

    def build_actions(state: FlowState) -> FlowState:
        analysis = state["analysis"]
        actions, notes = plan.clean_taiga_actions(analysis.get("actions") or [], state["board"])
        if state["kind"] == "meeting":
            email = plan.meeting_email(analysis, state["config"])
        else:
            actions = plan.ensure_linked_task(actions, state["item"], state["board"])
            email = plan.blocker_email(analysis, state["item"], state["config"])
        if email:
            actions.append(email)
        return {"actions": actions, "notes": [*(state.get("notes") or []), *notes]}

    graph = StateGraph(FlowState)
    graph.add_node("load_board", load_board)
    graph.add_node("analyze", analyze)
    graph.add_node("plan", build_actions)
    graph.add_edge(START, "load_board")
    graph.add_edge("load_board", "analyze")
    graph.add_edge("analyze", "plan")
    graph.add_edge("plan", END)
    return graph.compile()


def run(kind: str, item: dict, config: dict, *, taiga, llm) -> FlowState:
    return build_flow(taiga=taiga, llm=llm).invoke({"kind": kind, "item": item, "config": config})
