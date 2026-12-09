from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class FetchRequest(BaseModel):
    doi: str = ""
    url: str = ""
    title: str = ""
    publicationTitle: str = ""
    publisher: str = ""
    needFullText: bool = False
    needSi: bool = True
    candidateSiUrls: list[str] = Field(default_factory=list)
    responseMode: Optional[Literal["url", "base64"]] = None


class AttachmentEntry(BaseModel):
    url: Optional[str] = None
    base64: Optional[str] = None
    ext: str = "pdf"
    title: str = "Supporting Information PDF"


class FetchResponse(BaseModel):
    ok: bool = True
    fullText: Optional[AttachmentEntry] = None
    si: list[AttachmentEntry] = Field(default_factory=list)
    publisher: str = "unknown"
    cached: bool = False
    message: str = ""
    debug: dict[str, Any] = Field(default_factory=dict)


class HealthResponse(BaseModel):
    ok: bool = True
    service: str = "si-auto-attach-server"
    version: str = "1.0.0"
    authRequired: bool = False
    authenticated: bool = True
