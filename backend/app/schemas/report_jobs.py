"""Report job API contracts."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

ReportKind = Literal["planning", "execution"]
ReportJobStatus = Literal["QUEUED", "COMPLETED", "FAILED"]


class ReportJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ReportKind
    source_id: uuid.UUID


class ReportJobView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: ReportKind
    source_id: uuid.UUID
    status: ReportJobStatus
    filename: str | None
    markdown: str | None
    error_message: str | None
    created_at: datetime
    completed_at: datetime | None
