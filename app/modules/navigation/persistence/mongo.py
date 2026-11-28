"""Adaptador MongoDB para eventos de navegación."""

from __future__ import annotations

from datetime import datetime

from motor.motor_asyncio import AsyncIOMotorDatabase

from app.modules.navigation.domain.models import EventoNavegacion
from app.shared.mongo import from_doc, to_doc


class MongoEventoRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self.col = db["eventos_navegacion"]

    async def add_many(self, eventos: list[EventoNavegacion]) -> tuple[int, int]:
        insertados = 0
        for evento in eventos:
            documento = to_doc(evento)
            # El `_id` lo aporta el filtro del upsert; repetirlo en `$setOnInsert`
            # hace que MongoDB real rechace la escritura sobre un campo inmutable.
            documento.pop("_id", None)
            resultado = await self.col.update_one(
                {"_id": evento.id_evento},
                {"$setOnInsert": documento},
                upsert=True,
            )
            if resultado.upserted_id is not None:
                insertados += 1
        return insertados, len(eventos) - insertados

    async def list(
        self,
        propiedad_id: str,
        desde: datetime,
        hasta: datetime,
        ruta: str | None = None,
    ) -> list[EventoNavegacion]:
        consulta: dict = {
            "propiedad_id": propiedad_id,
            "ocurrio_en": {"$gte": desde, "$lte": hasta},
        }
        if ruta:
            consulta["ruta_patron"] = ruta
        cursor = self.col.find(consulta).sort("ocurrio_en", 1)
        return [from_doc(doc, EventoNavegacion) async for doc in cursor]

    async def list_for_document(
        self,
        *,
        document_id: str,
        desde: datetime,
        hasta: datetime,
        propiedad_id: str | None = None,
        path: str | None = None,
    ) -> list[EventoNavegacion]:
        or_filters: list[dict] = [{"document_id": document_id}]
        if path:
            clean_path = path.rstrip("/") or "/"
            or_filters.append({"path": clean_path})
            or_filters.append({"path": path})
            or_filters.append({"ruta_patron": clean_path})
        else:
            or_filters.append({"path": {"$regex": document_id}})

        consulta: dict = {
            "ocurrio_en": {"$gte": desde, "$lte": hasta},
            "$or": or_filters,
        }
        if propiedad_id is not None:
            consulta["propiedad_id"] = propiedad_id

        cursor = self.col.find(consulta).sort("ocurrio_en", 1)
        return [from_doc(doc, EventoNavegacion) async for doc in cursor]

    async def ultimo(self, propiedad_id: str) -> EventoNavegacion | None:
        doc = await self.col.find_one(
            {"propiedad_id": propiedad_id},
            sort=[("ocurrio_en", -1)],
        )
        return from_doc(doc, EventoNavegacion) if doc else None


async def ensure_indexes(
    db: AsyncIOMotorDatabase, retention_days: int = 90
) -> None:
    coleccion = db["eventos_navegacion"]
    await coleccion.create_index("id_evento", unique=True)
    await coleccion.create_index([("propiedad_id", 1), ("ocurrio_en", -1)])
    await coleccion.create_index([("propiedad_id", 1), ("document_id", 1), ("ocurrio_en", -1)])
    await coleccion.create_index([("propiedad_id", 1), ("path", 1), ("ocurrio_en", -1)])
    ttl_seconds = max(1, int(retention_days)) * 24 * 60 * 60
    try:
        await coleccion.create_index("ocurrio_en", expireAfterSeconds=ttl_seconds)
    except Exception:
        # mongomock no implementa TTL; en MongoDB real el índice se crea sin problema.
        pass
