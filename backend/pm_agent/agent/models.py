"""Structured output the LLM returns. The app validates every field before it becomes a proposal."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

TaigaActionType = Literal["create_task", "update_task", "comment_task", "create_user_story"]


class TaigaActionDraft(BaseModel):
    type: TaigaActionType
    rationale: str = Field(description="Why this change is needed, quoting or paraphrasing what was said.")
    task_id: int | None = Field(default=None, description="Existing task id from the board. Required for update_task and comment_task.")
    subject: str | None = Field(default=None, description="Title for create_task or create_user_story.")
    description: str | None = Field(default=None, description="Description for create_task or create_user_story.")
    user_story_id: int | None = Field(default=None, description="Existing story id from the board, only when the new task belongs to it.")
    assignee_email: str | None = Field(default=None, description="Team member email from the roster.")
    status: str | None = Field(default=None, description="One of the allowed task statuses, exactly as written.")
    comment: str | None = Field(default=None, description="Comment text for comment_task, or a note added with update_task.")
    is_blocked: bool | None = Field(default=None, description="true to mark the task blocked, false to unblock it.")
    blocked_note: str | None = Field(default=None, description="Why the task is blocked.")
    project_id: int | None = Field(default=None, description="Taiga project id from the project list. Required when more than one project is in the meeting.")


class PersonUpdate(BaseModel):
    name: str
    yesterday: str = ""
    today: str = ""
    blockers: str = ""


class MeetingAnalysis(BaseModel):
    overview: str = Field(description="Two or three sentences on how the standup went.")
    people: list[PersonUpdate]
    risks: list[str] = Field(default_factory=list)
    actions: list[TaigaActionDraft] = Field(default_factory=list)
    email_subject: str
    email_body: str


class BlockerAnalysis(BaseModel):
    summary: str = Field(description="One or two sentences restating the blocker and its impact.")
    severity: Literal["low", "medium", "high", "critical"]
    actions: list[TaigaActionDraft] = Field(default_factory=list)
    escalate: bool = Field(description="true when people outside the team must be told.")
    escalate_to: list[str] = Field(default_factory=list, description="Emails from the escalation contact list.")
    email_subject: str = ""
    email_body: str = ""
    project_id: int | None = Field(default=None, description="Project this blocker belongs to, when the description makes it clear.")
    task_id: int | None = Field(default=None, description="Open task id this blocker is about, when one matches.")
