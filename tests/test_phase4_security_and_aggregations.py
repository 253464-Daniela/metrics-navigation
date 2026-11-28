from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.bootstrap.container import build_container
from app.bootstrap.settings import Settings
from app.main import create_app
from app.shared.enums import Entorno, ModoOrigen, TipoCanal, TipoDominio, TipoSitio


async def test_fail_fast_blocks_memory_or_missing_mongo_uri_in_production():
    with pytest.raises(RuntimeError, match="STORAGE"):
        await build_container(
            Settings(
                app_env="production",
                storage="memory",
                mongo_uri="",
                internal_service_key="prod-key",
                bootstrap_on_start=False,
            )
        )

    with pytest.raises(RuntimeError, match="MONGO_URI"):
        await build_container(
            Settings(
                app_env="production",
                storage="mongo",
                mongo_uri="",
                internal_service_key="prod-key",
                bootstrap_on_start=False,
            )
        )


async def test_private_endpoints_fail_closed_and_public_ingest_stays_accessible():
    local_settings = Settings(
        app_env="test",
        storage="memory",
        mongo_uri="",
        admin_api_key="",
        internal_service_key="",
        bootstrap_on_start=False,
    )
    container = await build_container(local_settings)
    try:
        app = create_app(settings=local_settings, container=container)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as anon_client:
            # Public routes remain accessible
            assert (await anon_client.get("/health")).status_code == 200
            assert (await anon_client.get("/v1/beacon.js")).status_code == 200

            # Empty keys NEVER grant access (fail-closed)
            assert (
                await anon_client.get("/api/v1/documents/doc-1/metrics")
            ).status_code == 401
            assert (
                await anon_client.get("/api/v1/sites/demo/metrics")
            ).status_code == 401
            assert (
                await anon_client.post(
                    "/v1/query", json={"query": "query { sitios { slug } }"}
                )
            ).status_code == 401
    finally:
        await container.close()


async def test_internal_key_rejects_missing_and_invalid_and_cors_is_scoped(
    client: AsyncClient, sitio
):
    assert (await client.get("/api/v1/documents/doc-1/metrics")).status_code == 401
    assert (
        await client.get(
            "/api/v1/documents/doc-1/metrics",
            headers={"X-Internal-Key": "wrong-key"},
        )
    ).status_code == 403
    assert (
        await client.get(
            "/api/v1/sites/demo/metrics",
            headers={"X-Internal-Key": "wrong-key"},
        )
    ).status_code == 403

    # GitHub Pages origin allowed on /v1/collect, denied on private /api/v1/*
    gh_origin = "https://acme.github.io"
    collect_opt = await client.options(
        "/v1/collect", headers={"Origin": gh_origin}
    )
    assert collect_opt.headers.get("access-control-allow-origin") == gh_origin

    private_opt = await client.options(
        "/api/v1/sites/demo/metrics", headers={"Origin": gh_origin}
    )
    assert "access-control-allow-origin" not in private_opt.headers


async def test_real_aggregations_for_documents_and_sites_with_tenant_isolation(
    container,
):
    settings = Settings(
        app_env="test",
        storage="memory",
        mongo_uri="",
        admin_api_key="admin-key",
        internal_service_key="internal-key",
        ip_hash_salt="salt-123",
        bootstrap_on_start=False,
        cors_origins="http://localhost:8080",
    )
    local_container = await build_container(settings)
    try:
        app = create_app(settings=settings, container=local_container)

        async def _seed_site(slug: str, host: str, key: str):
            prop = await local_container.properties_service.crear_sitio(
                slug=slug, nombre=slug.title(), tipo=TipoSitio.PROPIA
            )
            await local_container.properties_service.registrar_dominio(
                propiedad=prop,
                host=host,
                tipo=TipoDominio.PLATAFORMA,
                entorno=Entorno.PRODUCTION,
                es_canonico=True,
            )
            await local_container.properties_service.crear_canal(
                propiedad=prop,
                tipo=TipoCanal.BEACON,
                modo_origen=ModoOrigen.EXACTO,
                origenes=[f"https://{host}"],
                entornos=[Entorno.PRODUCTION],
                clave_publica=key,
            )
            return prop

        key_a = "pk_live_site_a_000000000000000000"
        key_b = "pk_live_site_b_000000000000000000"
        await _seed_site("site-a", "a.github.io", key_a)
        await _seed_site("site-b", "b.github.io", key_b)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as test_client:
            # Site A: 2 pageviews + 1 engagement on doc-1, 1 pageview on doc-2
            r1 = await test_client.post(
                "/v1/collect",
                headers={"Origin": "https://a.github.io"},
                json={
                    "key": key_a,
                    "site": "site-a",
                    "events": [
                        {
                            "id": "a-1",
                            "type": "PAGEVIEW",
                            "path": "/posts/doc-1",
                            "documentId": "doc-1",
                            "host": "a.github.io",
                            "session": "sess-a1",
                            "visitor": "vis-a1",
                        },
                        {
                            "id": "a-2",
                            "type": "PAGEVIEW",
                            "path": "/posts/doc-1",
                            "documentId": "doc-1",
                            "host": "a.github.io",
                            "session": "sess-a2",
                            "visitor": "vis-a2",
                        },
                        {
                            "id": "a-3",
                            "type": "ENGAGEMENT",
                            "path": "/posts/doc-1",
                            "documentId": "doc-1",
                            "host": "a.github.io",
                            "session": "sess-a1",
                            "visitor": "vis-a1",
                            "durationMs": 40000,
                        },
                        {
                            "id": "a-4",
                            "type": "PAGEVIEW",
                            "path": "/posts/doc-2",
                            "documentId": "doc-2",
                            "host": "a.github.io",
                            "session": "sess-a3",
                            "visitor": "vis-a3",
                        },
                    ],
                },
            )
            assert r1.status_code == 202

            # Site B: 5 pageviews on a different site with same document path
            r2 = await test_client.post(
                "/v1/collect",
                headers={"Origin": "https://b.github.io"},
                json={
                    "key": key_b,
                    "site": "site-b",
                    "events": [
                        {
                            "id": f"b-{idx}",
                            "type": "PAGEVIEW",
                            "path": "/posts/doc-1",
                            "documentId": "doc-1",
                            "host": "b.github.io",
                            "session": f"sess-b{idx}",
                            "visitor": f"vis-b{idx}",
                        }
                        for idx in range(5)
                    ],
                },
            )
            assert r2.status_code == 202

            headers = {"X-Internal-Key": "internal-key"}
            doc_a = await test_client.get(
                "/api/v1/documents/doc-1/metrics?site_slug=site-a",
                headers=headers,
            )
            assert doc_a.status_code == 200
            body_doc_a = doc_a.json()
            assert body_doc_a["source"] == "beacon"
            assert body_doc_a["provenance"]["source"] == "beacon"
            assert body_doc_a["provenance"]["isolated_by_tenant"] is True
            assert body_doc_a["views_total"] == 2
            assert body_doc_a["unique_visitors"] == 2
            assert body_doc_a["sessions_total"] == 2
            assert body_doc_a["avg_dwell_time_sec"] == 40
            assert body_doc_a["bounce_rate_bp"] == 5000

            site_a_res = await test_client.get(
                "/api/v1/sites/site-a/metrics", headers=headers
            )
            assert site_a_res.status_code == 200
            site_a = site_a_res.json()
            assert site_a["source"] == "beacon"
            assert site_a["views_total"] == 3
            assert site_a["unique_visitors"] == 3
            assert site_a["top_pages"][0] == {"path": "/posts/doc-1", "views": 2}
            assert site_a["agent_traffic"]["source"] == "edge_agents"
            assert len(site_a["daily_series"]) >= 1

            site_b_res = await test_client.get(
                "/api/v1/sites/site-b/metrics", headers=headers
            )
            assert site_b_res.status_code == 200
            assert site_b_res.json()["views_total"] == 5
    finally:
        await local_container.close()
