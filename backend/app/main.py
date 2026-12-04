from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.auth import router as auth_router
from app.api.deployments import router as deployments_router
from app.api.monitoring import router as monitoring_router
from app.api.projects import router as projects_router
from app.api.services import router as services_router
from app.api.webhooks import router as webhooks_router
from app.config import settings
from app.core.metrics import register_metrics
from app.services.deploy_pipeline import (
    deployment_queue,
    recover_interrupted_deployments,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Recovers interrupted deployment jobs from prior runs and manages the single worker."""
    recover_interrupted_deployments()
    deployment_queue.start()
    try:
        yield
    finally:
        deployment_queue.stop(timeout=5.0)


app = FastAPI(
    title=settings.PROJECT_NAME,
    description="Control-plane API for automated microservice deployment to local kind cluster",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register API v1 Routers
app.include_router(auth_router, prefix=settings.API_V1_STR)
app.include_router(projects_router, prefix=settings.API_V1_STR)
app.include_router(services_router, prefix=settings.API_V1_STR)
app.include_router(deployments_router, prefix=settings.API_V1_STR)
app.include_router(webhooks_router, prefix=settings.API_V1_STR)
app.include_router(monitoring_router, prefix=settings.API_V1_STR)
register_metrics(app)


@app.get("/health", tags=["System"])
def health_check():
    """Public unauthenticated probe endpoint for Kubernetes and container health monitoring."""
    return {
        "status": "healthy",
        "service": settings.PROJECT_NAME,
        "cluster": settings.KIND_CLUSTER_NAME,
    }


@app.get("/", tags=["System"])
def root():
    return {
        "message": "Automated Microservices Deployment Platform API is running.",
        "docs": "/docs",
        "health": "/health",
    }
