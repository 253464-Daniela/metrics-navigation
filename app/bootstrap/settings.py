"""Configuración tipada por entorno."""

from __future__ import annotations

import os
from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_env: str = "local"
    app_mode: str = "minimal"
    app_port: int = 8000

    storage: str = "auto"
    mongo_uri: str = Field(
        default="",
        validation_alias=AliasChoices("MONGO_URI", "MONGODB_URI"),
    )
    mongo_db: str = "metrics"
    event_retention_days: int = 90

    admin_api_key: str = "dev-admin-key"
    internal_service_key: str = ""
    ip_hash_salt: str = "dev-salt-change-me"

    cors_origins: str = Field(
        default="http://localhost:8000,http://localhost:8080",
        validation_alias=AliasChoices("ALLOWED_ORIGINS", "CORS_ORIGINS"),
    )
    cors_origin_regex: str = r"https://.*\.(github\.io|vercel\.app)"

    bootstrap_file: str = "config/bootstrap.yaml"
    bootstrap_on_start: bool = True

    dev_beacon_key: str = "pk_live_dev_00000000000000000000000000000000"
    beacon_rate_limit_per_minute: int = 600

    @property
    def resolved_mongo_uri(self) -> str:
        return (
            self.mongo_uri
            or os.getenv("MONGO_URI", "")
            or os.getenv("MONGODB_URI", "")
        ).strip()

    @property
    def cors_origins_list(self) -> list[str]:
        origins = [
            origen.strip()
            for origen in self.cors_origins.split(",")
            if origen.strip()
        ]
        if self.app_env.strip().lower() == "production":
            origins = [origen for origen in origins if origen != "*"]
        return origins

    @property
    def es_local(self) -> bool:
        return self.app_env.strip().lower() in {"local", "test"}

    def validate_production_config(self) -> None:
        if self.app_env.strip().lower() != "production":
            return
        if self.storage.strip().lower() != "mongo":
            raise RuntimeError(
                "En APP_ENV=production, STORAGE debe ser estrictamente 'mongo' (mongomock/memory bloqueado)."
            )
        if not self.resolved_mongo_uri:
            raise RuntimeError(
                "En APP_ENV=production, MONGO_URI/MONGODB_URI es obligatorio."
            )
        if not (self.internal_service_key.strip() or self.admin_api_key.strip()):
            raise RuntimeError(
                "En APP_ENV=production, INTERNAL_SERVICE_KEY o ADMIN_API_KEY es obligatorio (fail-closed)."
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
