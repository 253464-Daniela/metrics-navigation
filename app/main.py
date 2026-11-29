"""Punto de entrada: monta las puertas de consulta e ingesta."""

from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from strawberry.fastapi import GraphQLRouter

from app.bootstrap.container import Container, build_container
from app.bootstrap.seed import seed_from_yaml
from app.bootstrap.settings import Settings, get_settings
from app.entrypoints.ingest.rest.routes import router as ingest_router
from app.entrypoints.query.graphql.context import Context
from app.entrypoints.query.graphql.schema import schema
from app.entrypoints.query.rest.document_metrics import router as document_metrics_router
from app.shared.errors import DomainError
from app.shared.security import is_authorized_internal_request, require_internal_auth

logger = logging.getLogger(__name__)

_PUBLIC_CORS_PATHS = {"/v1/beacon.js", "/v1/collect", "/v1/collect/edge"}


def create_app(
    settings: Settings | None = None,
    container: Container | None = None,
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal container
        settings.validate_production_config()
        if container is None:
            container = await build_container(settings)
            app.state.container = container
            if settings.bootstrap_on_start:
                for mensaje in await seed_from_yaml(container, settings):
                    logger.info(mensaje)
        yield
        if container is not None:
            await container.close()

    app = FastAPI(
        title="Metrics Collector & Retriever",
        version="0.2.0",
        description="API privada de observación de sitios.",
        lifespan=lifespan,
        docs_url="/docs" if settings.es_local else None,
        redoc_url="/redoc" if settings.es_local else None,
    )
    app.state.settings = settings
    if container is not None:
        app.state.container = container

    async def get_context(request: Request) -> Context:
        actual = getattr(request.app.state, "container", None)
        if actual is None:
            raise RuntimeError("El contenedor no está inicializado.")
        admin = is_authorized_internal_request(request, settings)
        return Context(container=actual, admin=admin)

    origin_regex = (
        re.compile(settings.cors_origin_regex) if settings.cors_origin_regex else None
    )
    allowed_origins = set(settings.cors_origins_list)

    @app.middleware("http")
    async def scoped_cors_middleware(request: Request, call_next):
        origin = request.headers.get("origin")
        path = request.url.path
        is_public_ingest = path in _PUBLIC_CORS_PATHS

        origin_allowed = False
        if origin:
            if origin in allowed_origins:
                origin_allowed = True
            elif is_public_ingest and origin_regex and origin_regex.fullmatch(origin):
                origin_allowed = True

        if request.method == "OPTIONS":
            response = Response(status_code=204)
        else:
            response = await call_next(request)

        if origin and origin_allowed:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            if is_public_ingest:
                response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Allow-Headers"] = (
                "Content-Type"
                if is_public_ingest
                else "Content-Type, X-Admin-Key, X-Internal-Key"
            )
            response.headers["Access-Control-Max-Age"] = "600"
        return response

    @app.exception_handler(DomainError)
    async def domain_error_handler(_: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"error": exc.to_dict()})

    @app.get("/health", tags=["ops"])
    async def health() -> dict:
        return {
            "status": "ok",
            "env": settings.app_env,
            "storage": settings.storage,
        }

    graphql_router = GraphQLRouter(
        schema,
        context_getter=get_context,
        graphql_ide="graphiql" if settings.es_local else None,
    )
    app.include_router(
        graphql_router,
        prefix="/v1/query",
        dependencies=[Depends(require_internal_auth)],
    )
    app.include_router(ingest_router, prefix="/v1")
    app.include_router(document_metrics_router, prefix="/api/v1")
    return app


app = create_app()
