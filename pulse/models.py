"""The normalized review record (architecture §3.1).

This is the only shape review data takes after ingestion. It holds the
allowlisted fields and nothing else: author names, device models, review links
and any other column of the source file never reach it (EC-IN-06, EC-PII-10).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from pulse.weeks import IST


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    review_id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]  # SHA-256, never the source ID
    rating: Annotated[int, Field(ge=1, le=5)]
    title: str | None = None
    text: str
    review_date: datetime
    last_updated: datetime
    app_version: str | None = None
    language: str
    themable: bool
    redaction_count: Annotated[int, Field(ge=0)] = 0  # set by the PII scrubber (Phase 2)

    @field_validator("review_date", "last_updated")
    @classmethod
    def _ist(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("must have a timezone")
        return value.astimezone(IST)
