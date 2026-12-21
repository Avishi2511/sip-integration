"""Turns adapter failures into what the user sees: what failed in plain words, and the fix."""

from __future__ import annotations

from typing import Any

from sip_connect.adapters.base import StepError
from sip_connect.adapters.http import ApiError

VOBIZ_CREDENTIALS_HELP = "Find them under Account in the Vobiz Console."


def describe(exc: StepError | ApiError, *, step: str, partner: str) -> dict[str, Any]:
    """Error payload for a step result: {code, message, hint, partner_message, status}."""
    if isinstance(exc, StepError):
        error: dict[str, Any] = {"code": exc.code, "message": exc.message, "hint": exc.hint}
        if exc.details:
            error["details"] = exc.details
        return error | exc.extra

    side = "Vobiz" if exc.side == "vobiz" else partner
    base: dict[str, Any] = {"status": exc.status, "partner_message": exc.message}
    if exc.unknown_outcome:
        return base | {
            "code": "unknown_outcome",
            "message": f"We couldn't tell whether {side} finished this step.",
            "hint": "Retry: we check what already exists before creating anything.",
        }
    if exc.status is None:
        return base | {
            "code": "unreachable",
            "message": f"{side} couldn't be reached.",
            "hint": "Retry this step in a moment.",
        }
    if exc.side == "vobiz" and exc.status == 401:
        return base | {
            "code": "vobiz_401",
            "message": "Vobiz didn't accept this Auth ID and Token.",
            "hint": f"Re-enter them. {VOBIZ_CREDENTIALS_HELP}",
        }
    if exc.side == "partner" and exc.status in (401, 403):
        return base | {
            "code": "partner_401",
            "message": f"{partner} rejected this key.",
            "hint": "Paste a key with the listed permissions.",
        }
    held_elsewhere = ("already in use", "already exists", "another org", "already registered")
    if (
        exc.side == "partner"
        and step == "2.3"
        and exc.status in (400, 409)
        and any(phrase in exc.message.lower() for phrase in held_elsewhere)
    ):
        return base | {
            "code": "number_registered_elsewhere",
            "message": f"{partner} says this number is already registered, and not in a "
            f"way we can reuse here, so it can't be imported.",
            "hint": f"Look for it under Phone Numbers in your {partner} dashboard (check every "
            f"workspace or org you have) and delete it there. If it isn't in any of yours, ask "
            f"{partner} support to release it or pick another number: a shared or recycled "
            "trial number can't be imported until it's released.",
        }
    if exc.side == "partner" and step == "2.3" and exc.status == 400:
        return base | {
            "code": "partner_import_rejected",
            "message": f"{partner} rejected the number import.",
            "hint": f"Check {partner}'s message above. If it's about the number's format, "
            "numbers must be in E.164 (+ and country code).",
        }
    if exc.status == 409 and exc.side == "vobiz":
        return base | {
            "code": "vobiz_conflict",
            "message": "Vobiz refused because the object is in use (for example, active calls).",
            "hint": "Wait for calls to end, then retry.",
        }
    return base | {
        "code": f"{exc.side}_{exc.status}",
        "message": f"{side} returned an error ({exc.status}).",
        "hint": "Check the message below, then retry this step.",
    }


TEST_CALL_ERRORS = {
    401: ("Vobiz rejected the login {partner} sent.", "Re-run 1.1 and 2.1 with a fresh login."),
    403: (
        "The caller ID isn't a number on your Vobiz account, or international dialing is off.",
        "Pick a Vobiz number; check your dialing settings in the Vobiz Console.",
    ),
    484: ("The number format is wrong.", "Use the full E.164 number, with + and country code."),
}


def describe_test_call(status: int | None, partner: str, message: str) -> dict[str, Any]:
    text, hint = TEST_CALL_ERRORS.get(
        status or 0, (f"{partner} couldn't place the call.", "Check the message, then try again.")
    )
    return {
        "code": f"test_call_{status}",
        "message": text.format(partner=partner),
        "hint": hint,
        "partner_message": message,
        "status": status,
    }
