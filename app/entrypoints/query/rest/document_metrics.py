"""Rutas REST privadas para métricas reales por documento y por sitio."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from app.shared.security import require_internal_auth

router = APIRouter(tags=["metrics-rest"], dependencies=[Depends(require_internal_auth)])


class ProvenancePayload(BaseModel):
    source: str
    channel: str
    site_slug: str | None = None
    date_from: str
    date_to: str
    isolated_by_tenant: bool = False


class DocumentMetricsPayload(BaseModel):
    document_id: str
    site_slug: str | None = None
    source: str = "beacon"
    provenance: ProvenancePayload
    views_total: int
    unique_visitors: int
    sessions_total: int
    avg_dwell_time_sec: int
    bounce_rate_bp: int


class TopPageItem(BaseModel):
    path: str
    views: int


class DailySeriesItem(BaseModel):
    date: str
    views: int
    sessions: int


class AgentTrafficBlock(BaseModel):
    source: str = "edge_agents"
    total_visits: int
    by_category: dict[str, int]
    top_agents: list[dict[str, Any]]


class SiteMetricsPayload(BaseModel):
    site_slug: str
    source: str = "beacon"
    provenance: ProvenancePayload
    views_total: int
    sessions_total: int
    unique_visitors: int
    avg_dwell_time_sec: int
    bounce_rate_bp: int
    top_pages: list[TopPageItem]
    daily_series: list[DailySeriesItem]
    agent_traffic: AgentTrafficBlock


@router.get("/documents/{document_id}/metrics", response_model=DocumentMetricsPayload)
async def get_document_metrics(
    document_id: str,
    request: Request,
    site_slug: Optional[str] = Query(None),
    path: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
) -> DocumentMetricsPayload:
    container = request.app.state.container
    data = await container.trafico_service.document_metrics(
        document_id=document_id,
        site_slug=site_slug,
        path=path,
        date_from=date_from,
        date_to=date_to,
    )
    return DocumentMetricsPayload(**data)


@router.get("/sites/{site_slug}/metrics", response_model=SiteMetricsPayload)
async def get_site_metrics(
    site_slug: str,
    request: Request,
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
) -> SiteMetricsPayload:
    container = request.app.state.container
    data = await container.trafico_service.site_metrics(
        site_slug=site_slug,
        date_from=date_from,
        date_to=date_to,
    )
    return SiteMetricsPayload(**data)
