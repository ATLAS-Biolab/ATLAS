"""HITL clarification — first-class ``ask_user`` tool.

Renders a ``feedback.form`` panel (up to 10 questions) and pauses the turn until
the user replies. Self-contained schema validation directly against
``contracts/ui/feedback_form.schema.json`` with zero legacy ``chat_ui`` coupling.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from functools import lru_cache
from pathlib import Path

import jsonschema

from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput

ASK_USER_UI_KIND = "feedback.form"
_SCHEMA_PATH = (
    Path(__file__).resolve().parents[3] / "contracts" / "ui" / "feedback_form.schema.json"
)


@lru_cache(maxsize=1)
def _feedback_form_validator() -> jsonschema.Draft202012Validator:
    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema)


def validate_feedback_form_payload(payload: dict) -> str | None:
    """Validate an ``ask_user`` form payload against its JSON Schema."""
    errors = sorted(_feedback_form_validator().iter_errors(payload), key=lambda e: list(e.path))
    if errors:
        return errors[0].message
    return None


class AskUserTool:
    """Ask the user clarifying questions in one panel and wait for the answer."""

    name = "ask_user"
    description = (
        "Show a clarification/confirmation form and immediately pause until user replies. "
        "UI has a Cancel button; exact 'Cancel' or '取消' declines — do not re-ask or proceed."
    )
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="non_deniable",
        timeout_seconds=None,
        ui_role="ui_surface",
    )

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Title (user's language)"},
                "prompt": {"type": "string"},
                "questions": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 10,
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {
                                "type": "string",
                                "description": "Display title (not raw key)",
                            },
                            "type": {
                                "type": "string",
                                "enum": ["single_select", "multi_select", "text"],
                                "description": "Default: single_select if options set, else text",
                            },
                            "options": {"type": "array", "items": {"type": "string"}},
                            "placeholder": {"type": "string"},
                            "required": {"type": "boolean"},
                            "default": {"description": "Scalar or string/number[]"},
                        },
                        "required": ["label"],
                    },
                },
                "submit_label": {"type": "string"},
            },
            "required": ["questions"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        del ctx
        payload: dict = {"questions": parameters.get("questions")}
        prompt = parameters.get("prompt")
        if prompt:
            payload["prompt"] = str(prompt)
        submit_label = parameters.get("submit_label")
        if submit_label:
            payload["submit_label"] = str(submit_label)

        validation_error = validate_feedback_form_payload(payload)
        if validation_error is not None:
            yield ToolOutput(
                summary="ask_user rejected: invalid questions",
                details=validation_error,
                details_format="text",
                is_error=True,
            )
            return

        title = str(parameters.get("title") or "请先确认几点")
        ui_block = {"kind": ASK_USER_UI_KIND, "title": title, "payload": payload}
        yield ToolOutput(
            summary=title,
            details=json.dumps(ui_block, ensure_ascii=False, indent=2),
            details_format="json",
            extra_data={"ui": ui_block},
            # Clarification always pauses the turn (HITL). Control returns to the user;
            # their reply resumes with full history.
            await_input=True,
        )
