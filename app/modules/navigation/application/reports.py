"""Reporte de tráfico de navegación a partir de eventos crudos.

En F1 se calcula sobre los eventos; el rollup materializado llega con el worker de agregados.
Así el contrato de consulta queda estable desde el primer día.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

from app.modules.agents.persistence.repository import VisitaAgenteRepository
from app.modules.navigation.domain.models import (
    FilaDimension,
    PuntoTrafico,
    Procedencia,
    Trafico,
)
from app.modules.navigation.persistence.repository import EventoRepository
from app.modules.properties.application.services import PropertiesService
from app.shared.enums import Completitud, EstadoCanal, Grano, TipoCanal, TipoEvento
from app.shared.errors import DomainError
from app.shared.ids import ahora_utc, host_de_referer
from app.shared.time import asegurar_utc, cubos, inicio_cubo, validar_rango

LIMITE_DIMENSIONES = 50


def parse_date_window(
    date_from: str | None, date_to: str | None, default_days: int = 30
) -> tuple[datetime, datetime]:
    now = ahora_utc()
    if date_to:
        hasta = datetime.fromisoformat(date_to.replace("Z", "+00:00"))
        if len(date_to) == 10:
            hasta = hasta.replace(hour=23, minute=59, second=59, microsecond=999999)
        hasta = asegurar_utc(hasta)
    else:
        hasta = now

    if date_from:
        desde = asegurar_utc(datetime.fromisoformat(date_from.replace("Z", "+00:00")))
    else:
        desde = hasta - timedelta(days=default_days)
    return validar_rango(desde, hasta, Grano.DIA)


class TraficoService:
    def __init__(
        self,
        properties: PropertiesService,
        eventos: EventoRepository,
        agente_visitas: VisitaAgenteRepository | None = None,
    ) -> None:
        self.properties = properties
        self.eventos = eventos
        self.agente_visitas = agente_visitas

    async def trafico(
        self,
        *,
        sitio_slug: str,
        desde: datetime,
        hasta: datetime,
        grano: Grano = Grano.DIA,
        ruta: str | None = None,
    ) -> Trafico:
        propiedad = await self.properties.obtener_sitio(sitio_slug)
        desde, hasta = validar_rango(desde, hasta, grano)
        canales = await self.properties.canales_de(propiedad.id)
        beacon = next(
            (
                canal
                for canal in canales
                if canal.tipo == TipoCanal.BEACON and canal.estado != EstadoCanal.INACTIVO
            ),
            None,
        )
        if beacon is None:
            raise DomainError(
                "COBERTURA_INSUFICIENTE",
                "La propiedad no tiene un canal beacon activo; el tráfico no es observable.",
                status_code=422,
            )

        eventos = await self.eventos.list(propiedad.id, desde, hasta, ruta)
        pageviews = [evento for evento in eventos if evento.tipo == TipoEvento.PAGEVIEW]
        sesiones = {evento.clave_sesion for evento in pageviews}
        visitantes = {evento.clave_visitante for evento in pageviews}

        por_ruta = Counter(evento.ruta_patron for evento in pageviews)
        por_host = Counter(evento.host for evento in pageviews)
        por_referrer = Counter(
            host_de_referer(evento.referrer) or "(directo)" for evento in pageviews
        )

        agrupados: dict[datetime, list] = defaultdict(list)
        for evento in pageviews:
            agrupados[inicio_cubo(evento.ocurrio_en, grano, propiedad.zona_horaria)].append(evento)
        serie: list[PuntoTrafico] = []
        for cubo in cubos(desde, hasta, grano, propiedad.zona_horaria):
            del_cubo = agrupados.get(cubo, [])
            serie.append(
                PuntoTrafico(
                    cubo=cubo,
                    pageviews=len(del_cubo),
                    sesiones=len({evento.clave_sesion for evento in del_cubo}),
                )
            )

        ultimo = max((evento.ocurrio_en for evento in eventos), default=None)
        completitud = Completitud.COMPLETA if eventos else Completitud.PARCIAL
        if beacon.estado == EstadoCanal.DEGRADADO:
            completitud = Completitud.OBSOLETA

        return Trafico(
            desde=desde,
            hasta=hasta,
            grano=grano,
            pageviews=len(pageviews),
            sesiones=len(sesiones),
            visitantes_unicos_estimados=len(visitantes),
            por_ruta=self._filas(por_ruta),
            por_host=self._filas(por_host),
            por_referrer=self._filas(por_referrer),
            serie=serie,
            procedencia=Procedencia(
                fuente="beacon",
                canal="BEACON",
                grano=grano,
                extraido_en=ahora_utc(),
                datos_hasta=ultimo,
                completitud=completitud,
                muestreo=1.0,
                zona_horaria=propiedad.zona_horaria,
            ),
            cobertura=await self.properties.cobertura(propiedad),
        )

    @staticmethod
    def _filas(contador: Counter) -> list[FilaDimension]:
        return [
            FilaDimension(clave=clave, valor=valor)
            for clave, valor in contador.most_common(LIMITE_DIMENSIONES)
        ]

    @staticmethod
    def _compute_engagement_and_bounce(eventos: list) -> tuple[int, int]:
        pageviews = [e for e in eventos if e.tipo == TipoEvento.PAGEVIEW]
        engagements = [
            e
            for e in eventos
            if e.tipo == TipoEvento.ENGAGEMENT and e.duracion_ms is not None
        ]
        avg_dwell_sec = (
            round(
                sum(e.duracion_ms for e in engagements if e.duracion_ms is not None)
                / len(engagements)
                / 1000
            )
            if engagements
            else 0
        )

        pv_by_session: Counter[str] = Counter(e.clave_sesion for e in pageviews)
        engaged_sessions = {e.clave_sesion for e in engagements}
        total_sessions = len(pv_by_session)
        if total_sessions == 0:
            return avg_dwell_sec, 0
        bounced = sum(
            1
            for sess_id, count in pv_by_session.items()
            if count <= 1 and sess_id not in engaged_sessions
        )
        bounce_rate_bp = round((bounced / total_sessions) * 10000)
        return avg_dwell_sec, bounce_rate_bp

    async def document_metrics(
        self,
        *,
        document_id: str,
        site_slug: str | None = None,
        path: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> dict[str, Any]:
        desde, hasta = parse_date_window(date_from, date_to)
        propiedad_id: str | None = None
        if site_slug:
            propiedad = await self.properties.obtener_sitio(site_slug)
            propiedad_id = propiedad.id

        eventos = await self.eventos.list_for_document(
            document_id=document_id,
            desde=desde,
            hasta=hasta,
            propiedad_id=propiedad_id,
            path=path,
        )
        pageviews = [e for e in eventos if e.tipo == TipoEvento.PAGEVIEW]
        sesiones = {e.clave_sesion for e in pageviews}
        visitantes = {e.clave_visitante for e in pageviews}
        avg_dwell_sec, bounce_rate_bp = self._compute_engagement_and_bounce(eventos)

        return {
            "document_id": document_id,
            "site_slug": site_slug,
            "source": "beacon",
            "provenance": {
                "source": "beacon",
                "channel": "BEACON",
                "site_slug": site_slug,
                "date_from": desde.isoformat(),
                "date_to": hasta.isoformat(),
                "isolated_by_tenant": bool(propiedad_id),
            },
            "views_total": len(pageviews),
            "unique_visitors": len(visitantes),
            "sessions_total": len(sesiones),
            "avg_dwell_time_sec": avg_dwell_sec,
            "bounce_rate_bp": bounce_rate_bp,
        }

    async def site_metrics(
        self,
        *,
        site_slug: str,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> dict[str, Any]:
        propiedad = await self.properties.obtener_sitio(site_slug)
        desde, hasta = parse_date_window(date_from, date_to)

        eventos = await self.eventos.list(propiedad.id, desde, hasta)
        pageviews = [e for e in eventos if e.tipo == TipoEvento.PAGEVIEW]
        sesiones = {e.clave_sesion for e in pageviews}
        visitantes = {e.clave_visitante for e in pageviews}
        avg_dwell_sec, bounce_rate_bp = self._compute_engagement_and_bounce(eventos)

        top_counts = Counter(e.path for e in pageviews)
        top_pages = [
            {"path": p, "views": count}
            for p, count in top_counts.most_common(LIMITE_DIMENSIONES)
        ]

        por_dia: dict[str, list] = defaultdict(list)
        for ev in pageviews:
            dia = inicio_cubo(ev.ocurrio_en, Grano.DIA, propiedad.zona_horaria).date().isoformat()
            por_dia[dia].append(ev)

        daily_series = [
            {
                "date": dia,
                "views": len(evs),
                "sessions": len({e.clave_sesion for e in evs}),
            }
            for dia, evs in sorted(por_dia.items())
        ]

        agent_block: dict[str, Any] = {
            "source": "edge_agents",
            "total_visits": 0,
            "by_category": {},
            "top_agents": [],
        }
        if self.agente_visitas is not None:
            by_cat = await self.agente_visitas.contar_por_categoria(
                propiedad.id, desde, hasta
            )
            top_ag = await self.agente_visitas.top_agentes(
                propiedad.id, desde, hasta, limite=10
            )
            agent_block["total_visits"] = sum(by_cat.values())
            agent_block["by_category"] = by_cat
            agent_block["top_agents"] = [
                {"agent_id": agent_id, "visits": count}
                for agent_id, count in top_ag
            ]

        return {
            "site_slug": propiedad.slug,
            "source": "beacon",
            "provenance": {
                "source": "beacon",
                "channel": "BEACON",
                "site_slug": propiedad.slug,
                "date_from": desde.isoformat(),
                "date_to": hasta.isoformat(),
                "isolated_by_tenant": True,
            },
            "views_total": len(pageviews),
            "sessions_total": len(sesiones),
            "unique_visitors": len(visitantes),
            "avg_dwell_time_sec": avg_dwell_sec,
            "bounce_rate_bp": bounce_rate_bp,
            "top_pages": top_pages,
            "daily_series": daily_series,
            "agent_traffic": agent_block,
        }
