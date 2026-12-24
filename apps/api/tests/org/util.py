"""Helpers for org tests: reading the emailed invitation token, ageing a step-up, quick lookups."""

from __future__ import annotations

import re
import uuid
from typing import Any

from tests.helpers import Actor, World, cr, dr

LINES = [dr("rent_expense", 5000), cr("bank_primary", 5000)]
_TOKEN = re.compile(r"/invite/accept\?token=([A-Za-z0-9_-]+)")


def emailed_token(world: World, email: str) -> str:
    """The token from the most recent invitation email to ``email`` (what the invitee would click)."""
    for mail in reversed(world.container.mailer.outbox):
        if mail.to == email.lower():
            match = _TOKEN.search(mail.body)
            if match:
                return match.group(1)
    raise AssertionError(f"no invitation email was sent to {email}")


async def invite(world: World, inviter: Actor, email: str, role: str, **extra: Any) -> tuple[dict[str, Any], str]:
    invitation = await inviter.ok("post", "/org/invitations", {"email": email, "role_key": role, **extra}, status=201)
    return invitation, emailed_token(world, email)


async def join(world: World, inviter: Actor, role: str, name: str = "Ravi Teammate", **extra: Any) -> Actor:
    """A brand-new person who joins through the real invite + accept flow."""
    person = await world.user(name)
    _, token = await invite(world, inviter, person.email, role, **extra)
    await person.ok("post", "/invitations/accept", {"token": token})
    await person.refresh_session()
    assert person.org_id == inviter.org_id
    return person


def age_step_up(world: World, actor: Actor) -> None:
    """Make the actor's last authenticator check an hour old."""
    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s",
              (actor.user_id,))


def default_entity(world: World, actor: Actor) -> uuid.UUID:
    return world.sql("SELECT id FROM entities WHERE org_id = %s AND is_default", (actor.org_id,))[0][0]


def audit_actions(world: World, actor: Actor) -> list[str]:
    return [r[0] for r in world.sql("SELECT action FROM audit_log WHERE org_id = %s ORDER BY seq", (actor.org_id,))]


def error_code(response: Any) -> str:
    return response.json()["error"]["code"]
