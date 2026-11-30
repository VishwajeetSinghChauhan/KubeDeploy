from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.config import settings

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

@app.get("/health", tags=["System"])
def health_check():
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
