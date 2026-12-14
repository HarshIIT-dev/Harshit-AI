"""Read-only authenticated Domain Intelligence endpoints under /api/v1/domains."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import User
from app.db.session import get_db
from app.orchestration.provider import ModelProvider
from app.schemas.domains import (
    DomainContextResponse,
    DomainListResponse,
    DomainSummaryResponse,
    PrimaryDomain,
)
from app.services.domain_intelligence import (
    get_domain_service,
    list_domains_overview,
)

router = APIRouter(prefix="/domains", tags=["domains"])

_ALLOWED_LIST_PARAMS: frozenset[str] = frozenset({"max_items"})
_ALLOWED_CONTEXT_PARAMS: frozenset[str] = frozenset(
    {"q", "max_items", "max_serialized_bytes", "include_ai"}
)
_ALLOWED_SUMMARY_PARAMS: frozenset[str] = frozenset({"max_items"})


def _reject_unknown_params(request: Request, allowed: frozenset[str]) -> None:
    unknown = sorted(set(request.query_params.keys()) - allowed)
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown query parameter(s): {', '.join(unknown)}",
        )


@router.get("", response_model=DomainListResponse, summary="List domain summaries")
def list_domains_endpoint(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    max_items: Annotated[int, Query(ge=1, le=25)] = 10,
) -> DomainListResponse:
    """Return owner-scoped summaries for all four primary domains and unclassified counts."""
    _reject_unknown_params(request, _ALLOWED_LIST_PARAMS)
    return list_domains_overview(db, user=user, max_items=max_items)


@router.get(
    "/{domain}/context",
    response_model=DomainContextResponse,
    summary="Get domain intelligence context",
)
def get_domain_context_endpoint(
    domain: PrimaryDomain,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    q: Annotated[str, Query(max_length=500)] = "",
    max_items: Annotated[int, Query(ge=1, le=25)] = 10,
    max_serialized_bytes: Annotated[int, Query(ge=4096, le=65536)] = 32768,
    include_ai: Annotated[bool, Query()] = False,
) -> DomainContextResponse:
    """Assemble and return a read-only, owner-scoped Domain Intelligence snapshot."""
    _reject_unknown_params(request, _ALLOWED_CONTEXT_PARAMS)
    provider: ModelProvider | None = getattr(request.app.state, "model_provider", None)
    service = get_domain_service(domain)
    return service.build_context(
        db,
        user=user,
        query=q,
        max_items=max_items,
        max_serialized_bytes=max_serialized_bytes,
        include_ai=include_ai,
        provider=provider,
    )


@router.get(
    "/{domain}/summary",
    response_model=DomainSummaryResponse,
    summary="Get domain intelligence summary",
)
def get_domain_summary_endpoint(
    domain: PrimaryDomain,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    max_items: Annotated[int, Query(ge=1, le=25)] = 10,
) -> DomainSummaryResponse:
    """Return a deterministic read-only summary for a primary domain."""
    _reject_unknown_params(request, _ALLOWED_SUMMARY_PARAMS)
    service = get_domain_service(domain)
    return service.build_summary(db, user=user, max_items=max_items)
