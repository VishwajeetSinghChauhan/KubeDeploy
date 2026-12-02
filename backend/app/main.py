from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.config import settings
from app.api.auth import router as auth_router
from app.api.projects import router as projects_router
from app.api.services import router as services_router

app = FastAPI(
    title=settings.PROJECT_NAME,
    description="Control-plane API for automated microservice deployment to local kind cluster",
    version="0.1.0"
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

@app.get("/health", tags=["System"])
def health_check():
    """Public unauthenticated probe endpoint for Kubernetes and container health monitoring."""
    return {
        "status": "healthy",
        "service": settings.PROJECT_NAME,
        "cluster": settings.KIND_CLUSTER_NAME
    }

@app.get("/", tags=["System"])
def root():
    return {
        "message": "Automated Microservices Deployment Platform API is running.",
        "docs": "/docs",
        "health": "/health"
    }
