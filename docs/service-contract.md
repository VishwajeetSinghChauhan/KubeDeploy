# Custom Microservice Registration Contract

This document defines the interface specification that any custom or third-party Git repository must satisfy to be automatically deployed by the platform without modifying platform source code.

## 1. Specification Requirements

### 1.1 Dockerfile Requirement
- Every repository must provide a functional `Dockerfile` at the repository root or at a documented relative path (e.g. `./Dockerfile`).
- The Dockerfile must build a container image that runs the microservice in the foreground.
- The build context must be self-contained within the repository.

### 1.2 Port Contract
- The container must listen on a single TCP port (default `8000`).
- The port number must be specified during service registration via the `internal_port` attribute.
- The Kubernetes service resource routes traffic from the designated target port (default `80`) to this container port.

### 1.3 Readiness and Health Check Probe
- The microservice must implement an HTTP GET endpoint (default `/health`).
- The health endpoint must return an HTTP status code `200 OK` when the service is ready to accept traffic.
- Kubernetes readiness and liveness probes query this endpoint:
  - Readiness initial delay: 5 seconds
  - Period: 5 seconds
  - Failure threshold: 3 attempts

### 1.4 Environment Variable Injection
- All runtime configurations (such as database URLs, service URLs, tokens, and ports) must be read from standard environment variables.
- The platform injects environment variables defined in the service configuration directly into the Kubernetes Pod specification.

### 1.5 Stateless Operation
- Local container filesystem storage is ephemeral. Persistent data must be managed via an external database or persistent volume.

---

## 2. Sample Compliant Service

```python
# main.py (FastAPI example)
from fastapi import FastAPI
import os

app = FastAPI(title="Sample Microservice")

@app.get("/health")
def health_check():
    return {"status": "ok"}

@app.get("/")
def read_root():
    return {"message": "Service is running"}
```

```dockerfile
# Dockerfile
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```
