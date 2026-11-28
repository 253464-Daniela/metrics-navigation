"""Límites de tasa y autenticación interna fail-closed."""

from __future__ import annotations

import asyncio
import hmac
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

from app.bootstrap.settings import Settings


def verify_internal_token(provided: str | None, settings: Settings) -> bool:
    """Valida X-Internal-Key o X-Admin-Key en tiempo constante (fail-closed si están vacías)."""
    if not provided:
        return False
    candidates = [
        key.strip()
        for key in (settings.internal_service_key, settings.admin_api_key)
        if key and key.strip()
    ]
    if not candidates:
        return False
    return any(hmac.compare_digest(provided, expected) for expected in candidates)


def extract_request_key(request: Request) -> str | None:
    return request.headers.get("x-internal-key") or request.headers.get("x-admin-key")


def is_authorized_internal_request(request: Request, settings: Settings) -> bool:
    return verify_internal_token(extract_request_key(request), settings)


async def require_internal_auth(request: Request) -> str:
    """Dependencia fail-closed para endpoints privados (/api/v1/* y /v1/query)."""
    settings: Settings = request.app.state.settings
    candidates = [
        key.strip()
        for key in (settings.internal_service_key, settings.admin_api_key)
        if key and key.strip()
    ]
    if not candidates:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autenticación interna no configurada (fail-closed).",
        )
    provided = extract_request_key(request)
    if not provided:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Se requiere cabecera X-Internal-Key o X-Admin-Key.",
        )
    if not verify_internal_token(provided, settings):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Clave interna inválida.",
        )
    return provided


class SlidingWindowLimiter:
    def __init__(self, limite: int, ventana_segundos: int = 60) -> None:
        self.limite = max(1, limite)
        self.ventana = max(1, ventana_segundos)
        self._eventos: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def permitir(self, clave: str) -> bool:
        ahora = time.monotonic()
        async with self._lock:
            cola = self._eventos[clave]
            while cola and ahora - cola[0] > self.ventana:
                cola.popleft()
            if len(cola) >= self.limite:
                return False
            cola.append(ahora)
            if len(self._eventos) > 10_000:
                self._limpiar(ahora)
            return True

    def _limpiar(self, ahora: float) -> None:
        vacias = [
            clave
            for clave, cola in self._eventos.items()
            if not cola or ahora - cola[-1] > self.ventana
        ]
        for clave in vacias:
            self._eventos.pop(clave, None)
