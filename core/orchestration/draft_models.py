"""Composer edit DTOs; these are not canonical conversation messages."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DraftPart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    type: Literal["text", "protected"]
    text: str = ""
    label: str = ""

    @model_validator(mode="after")
    def validate_part(self) -> DraftPart:
        if self.type == "text" and self.label:
            raise ValueError("text parts cannot contain reference metadata")
        if self.type == "protected" and self.text:
            raise ValueError("protected parts cannot contain editable text")
        return self


class DraftEnhancementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_revision: int = Field(ge=0)
    session_id: str | None = None
    project_id: str | None = None
    model_selection: str = "auto"
    parts: list[DraftPart] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_ids(self) -> DraftEnhancementRequest:
        ids = [part.id for part in self.parts]
        if len(ids) != len(set(ids)):
            raise ValueError("draft part ids must be unique")
        if any(
            a.type == b.type == "text" for a, b in zip(self.parts, self.parts[1:], strict=False)
        ):
            raise ValueError("adjacent text parts must be merged")
        return self


class DraftTextUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    text: str


class DraftEnhancementResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_revision: int = Field(ge=0)
    updates: list[DraftTextUpdate]
