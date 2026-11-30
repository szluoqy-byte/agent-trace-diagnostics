"""Shared request validation and human review contracts."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Review(Contract):
    decision: Literal["confirmed", "modified", "rejected"]
    critical_step: int | None = Field(default=None, ge=0)
    category: str = Field(max_length=200)
    summary: str = Field(min_length=1, max_length=5000)
    notes: str = Field(default="", max_length=5000)
