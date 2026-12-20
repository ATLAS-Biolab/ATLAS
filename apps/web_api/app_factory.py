"""FastAPI application factory."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from core.auth.errors import AuthError
from core.config import load_settings
from core.config.models import AtlasSettings
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from apps.web_api.di import build_container, shutdown_container, startup_container
from apps.web_api.middleware import (
    CSRFMiddleware,
    MetricsMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    TraceIdMiddleware,
)
from apps.web_api.routes import (
    admin_agent_skills,
    admin_community_skills,
    admin_config,
    admin_models,
    admin_monitoring,
    admin_notifications,
    admin_runtime,
    admin_skill_mgmt,
    admin_skills,
    agents,
    artifacts,
    assistant_dream,
    auth,
    auth_email,
    auth_password,
    auth_security,
    auth_setup,
    avatar,
    catalog,
    community_skills,
    composer,
    compute_hosts,
    filesystem,
    filesystem_uploads,
    hpc_jobs,
    image_canvas,
    llm,
    llm_gateway,
    notifications,
    plugin_packs,
    project_members,
    projects,
    resources,
    runtime,
    sandbox_jobs,
    sessions,
    snapshots,
    storage_quota,
    stream,
    system,
    todos,
    usage,
)

logger = logging.getLogger(__name__)


def create_app(settings: AtlasSettings | None = None, *, dsn: str | None = None) -> FastAPI:
    resolved = settings or load_settings()
    container = build_container(resolved, dsn=dsn)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.container = container
        await startup_container(container)
        yield
        await shutdown_container(container)

    from apps.web_api.auth_cookie import LOCAL_DEV_ORIGIN_RE

    app = FastAPI(title=resolved.app_name, lifespan=lifespan)
    # Middleware wraps in reverse order (last added = outermost):
    # TraceId -> CORS -> Metrics -> SecurityHeaders -> CSRF -> RateLimit -> Router.
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(CSRFMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(MetricsMiddleware)
    cors_origins = [
        cleaned for origin in resolved.cors_allow_origins if (cleaned := origin.strip().rstrip("/"))
    ]
    if cors_origins:
        if "*" in cors_origins:
            # Never pair wildcard origins with credentials (prevents cross-site credential theft).
            app.add_middleware(
                CORSMiddleware,
                allow_origins=["*"],
                allow_credentials=False,
                allow_methods=["*"],
                allow_headers=["*"],
            )
        else:
            app.add_middleware(
                CORSMiddleware,
                allow_origins=cors_origins,
                allow_credentials=True,
                allow_methods=["*"],
                allow_headers=["*"],
            )
    else:
        # Same-origin deployments (Nginx / Vite proxy) work from anywhere without CORS;
        # allow local dev cross-port origins without opening wildcard credentialed CORS.
        app.add_middleware(
            CORSMiddleware,
            allow_origin_regex=LOCAL_DEV_ORIGIN_RE.pattern,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.add_middleware(TraceIdMiddleware)

    @app.exception_handler(AuthError)
    async def domain_auth_error(_request: Request, exc: AuthError):
        status = 403 if exc.code in {"account_retired", "account_disabled"} else 400
        return JSONResponse(status_code=status, content={"detail": exc.to_detail()})

    app.include_router(system.router)
    app.include_router(auth.router)
    app.include_router(auth_password.router)
    app.include_router(auth_email.router)
    app.include_router(auth_security.router)
    app.include_router(auth_setup.router)
    app.include_router(avatar.router)
    app.include_router(llm.router)
    app.include_router(llm_gateway.router)
    app.include_router(usage.router)
    app.include_router(admin_models.router)
    app.include_router(admin_config.router)
    app.include_router(sessions.router)
    app.include_router(sessions.assistant_router)
    app.include_router(stream.router)
    app.include_router(assistant_dream.router)
    app.include_router(runtime.router)
    app.include_router(filesystem.router)
    app.include_router(filesystem_uploads.router)
    app.include_router(image_canvas.router)
    app.include_router(storage_quota.router)
    app.include_router(artifacts.router)
    app.include_router(hpc_jobs.router)
    app.include_router(sandbox_jobs.router)
    app.include_router(todos.router)
    app.include_router(projects.router)
    app.include_router(projects.admin_router)
    app.include_router(project_members.router)
    app.include_router(project_members.invite_router)
    app.include_router(snapshots.router)
    app.include_router(snapshots.link_router)
    app.include_router(snapshots.admin_router)
    app.include_router(plugin_packs.router)
    app.include_router(resources.router)
    app.include_router(compute_hosts.router)
    app.include_router(resources.composer_router)
    app.include_router(composer.router)
    app.include_router(community_skills.router)
    app.include_router(agents.router)
    app.include_router(catalog.router)
    app.include_router(admin_monitoring.router)
    app.include_router(admin_runtime.router)
    app.include_router(admin_skills.router)
    app.include_router(admin_skill_mgmt.router)
    app.include_router(admin_agent_skills.router)
    app.include_router(admin_community_skills.router)
    app.include_router(admin_notifications.router)
    app.include_router(notifications.router)

    return app
