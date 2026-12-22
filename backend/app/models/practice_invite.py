# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Request and response models for practice invitations."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from ..permissions.practice_roles import MemberKind, registered_roles


class CreatePracticeInviteRequest(BaseModel):
    """Who to invite: the address the link is sent to, and what they join as."""

    email: str = Field(min_length=3, max_length=255)
    kind: MemberKind = "clinician"
    roles: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("roles")
    @classmethod
    def _registered(cls, value: list[str]) -> list[str]:
        if set(value) - set(registered_roles()):
            raise ValueError("No such role")
        return sorted(set(value))

    @field_validator("email")
    @classmethod
    def _looks_like_an_address(cls, value: str) -> str:
        value = value.strip()
        local, _, domain = value.rpartition("@")
        if not local or not domain or "." not in domain or any(c.isspace() for c in value):
            raise ValueError("Enter an email address")
        return value


class PracticeInvite(BaseModel):
    """A pending invitation, as the practice's owner and admins see it. No token."""

    id: str
    email: str
    kind: MemberKind
    roles: list[str]
    invited_by: str | None
    created_at: datetime
    expires_at: datetime


class CreatePracticeInviteResponse(PracticeInvite):
    """The invitation just created, and whether its email went out."""

    email_sent: bool


class PracticeInvitesResponse(BaseModel):
    """The practice's pending invitations, newest first."""

    invites: list[PracticeInvite]


class InvitePreviewRequest(BaseModel):
    """The link token, from the invitation link's fragment. Never sent in a URL."""

    token: str = Field(min_length=1, max_length=128)


class InvitePreviewResponse(BaseModel):
    """What the invitation page shows before anyone signs in."""

    practice_name: str
    email: str


class RedeemInviteRequest(BaseModel):
    """The link token, and whether to redeem with an account whose address differs."""

    token: str = Field(min_length=1, max_length=128)
    confirm_mismatch: bool = False


class RedeemInviteResponse(BaseModel):
    """The practice the redeeming account now belongs to."""

    practice_id: str
    practice_name: str
