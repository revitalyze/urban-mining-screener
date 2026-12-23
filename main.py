"""
Main entry point for the Building Materials Estimator FastAPI application.

Configures middleware, database, and API routers for the backend service.
"""

import os
from fastapi import FastAPI, Request, HTTPException, Depends, Response
from fastapi.staticfiles import StaticFiles
from itsdangerous import URLSafeTimedSerializer, BadSignature
from pydantic import BaseModel

from app.routes.building_estimation import building_estimation_router
from app.routes import csv_router, estimation_router
from app.routes.archetype_options import router as archetype_options_router
from app.routes.archetype_compute import router as archetype_compute_router
from app.routes import refurbishment_options as refurbishment_options_router
from app.config import settings
from app.database import Base, engine

# Setup for serving frontend in container/production (Docker)
ENV = os.environ.get("ENV", "development")
if ENV in ("docker", "production"):
    STATIC_ROOT = "/app/static_root"
    INDEX_FILE = os.path.join(STATIC_ROOT, "index.html")
else:
    STATIC_ROOT = None
    INDEX_FILE = None

# Tag grouping and descriptions for the OpenAPI UI
tags_metadata = [
    {
        "name": "CSV Upload",
        "description": "Upload CSVs for Products, Components, Archetypes and relations. Drops and recreates tables, then ingests data in the correct order.",
    },
    {
        "name": "Material Estimation",
        "description": "Estimate materials for a target building referencing an archetype and target dimensions. Returns transparent factors and category breakdowns.",
    },
    {
        "name": "Building Estimation",
        "description": "Estimate building ground area, perimeter and height based on geospatial data for the given address.",
    },
    {
        "name": "archetype",
        "description": "Compute the appropriate archetype ID based on address (country), typology, construction type, and energy class.",
    },
]

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description=(
        "Building Materials Estimator API.\n\n"
        "This backend provides endpoints to:\n"
        "• Upload reference datasets (products, components, archetypes)\n"
        "• Compute building metrics for an address (area, perimeter, height)\n"
        "• Determine an archetype from address and parameters\n"
        "• Estimate material quantities for a target building\n\n"
    ),
    openapi_tags=tags_metadata,
    docs_url="/docs",
)

# Create database tables if they don't exist
Base.metadata.create_all(bind=engine)

# ----------------------------
# Simple password auth (cookie)
# ----------------------------
COOKIE_NAME = "ums_auth"
SESSION_MAX_AGE_SECONDS = 7 * 24 * 60 * 60
# The salt changes with the cookie's rules, so a cookie set under older ones is refused.
_serializer = URLSafeTimedSerializer(settings.AUTH_SECRET, salt="ums-cookie-lax")


def _is_cookie_secure() -> bool:
    # Secure cookie only in production, per user approval
    return settings.ENV == "production"


class LoginBody(BaseModel):
    password: str


def _is_signed_in(request: Request) -> bool:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return False
    try:
        payload = _serializer.loads(token, max_age=SESSION_MAX_AGE_SECONDS)
    except BadSignature:  # also raised for an expired cookie
        return False
    return payload.get("ok") is True


def verify_session(request: Request):
    """Dependency to protect API routes with a signed cookie."""
    if not _is_signed_in(request):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return True


@app.post("/auth/login", include_in_schema=False)
def auth_login(body: LoginBody, response: Response):
    """Login by validating password and issuing signed session cookie."""
    if body.password != settings.APP_PASSWORD:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = _serializer.dumps({"ok": True})
    # SameSite=Lax: the browser leaves the cookie off requests another website triggers.
    # The backend serves the frontend itself, so the app needs it for its own site only.
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=_is_cookie_secure(),
        path="/",
    )
    return {"success": True}


@app.post("/auth/logout", include_in_schema=False)
def auth_logout(response: Response):
    """Logout by clearing the session cookie."""
    response.delete_cookie(key=COOKIE_NAME, path="/")
    return {"success": True}


@app.get("/auth/status", include_in_schema=False)
def auth_status(request: Request):
    """Public endpoint to check whether the current cookie is valid."""
    return {"authenticated": _is_signed_in(request)}


# No CORS: only the app's own pages may call the API. The dev server passes /api and
# /auth on to the backend (frontend/vite.config.ts), so it needs none either.

# Include API routers for different functional areas
app.include_router(csv_router, prefix="/api", dependencies=[Depends(verify_session)])
app.include_router(
    estimation_router, prefix="/api", dependencies=[Depends(verify_session)]
)
app.include_router(
    building_estimation_router, prefix="/api", dependencies=[Depends(verify_session)]
)
app.include_router(archetype_options_router, dependencies=[Depends(verify_session)])
app.include_router(
    archetype_compute_router, prefix="/api", dependencies=[Depends(verify_session)]
)
app.include_router(
    refurbishment_options_router.router,
    dependencies=[Depends(verify_session)],
)


# Serve frontend static files at root, using StaticFiles with html=True for SPA support.
if STATIC_ROOT and os.path.exists(STATIC_ROOT):
    app.mount("/", StaticFiles(directory=STATIC_ROOT, html=True), name="frontend")

    # Expose health check at /health since "/" is handled by static mount
    @app.get("/health", include_in_schema=False)
    def health_check():
        return {"status": "ok"}
