# Automated Microservices Deployment Platform - Architecture

## 1. System Overview

The Automated Microservices Deployment Platform is an internal developer platform (IDP) designed to automate the build, containerization, and Kubernetes deployment of microservices on a local `kind` cluster.

### Core Goals
- Single-pane-of-glass dashboard for microservices management.
- Contract-based microservice onboarding from Git repositories.
- Deterministic Docker image build and kind image ingestion.
- Kubernetes rollout verification via official Kubernetes APIs.
- Real-time observability: pod statuses, live container logs, and deployment history.
- Dual deployment triggers: Authenticated manual trigger and GitHub push webhook with HMAC-SHA256 signature verification.

---

## 2. Component Architecture

```
[ User Browser / Client ]
           │
           │ HTTP / REST (JWT Auth)
           ▼
[ FastAPI Control Plane (Native Windows) ]
  ├── Auth & RBAC Guard (Admin / Developer)
  ├── Project & Service Registry
  ├── Single-Worker Serialized Deployment Queue
  ├── Git Engine (subprocess, shell=False)
  ├── Docker & Kind Engine (subprocess, shell=False)
  └── K8s Orchestrator (Kubernetes Python Client)
           │
           ├── Writes ──> [ SQLite DB (WAL Mode) ] in data/platform.db
           ├── Writes ──> [ Build Logs ] in data/build-logs/{id}.log
           │
           ▼ (kind load docker-image & kubectl apply)
[ Local kind Cluster: devops-platform ]
  ├── Namespace: proj-{project_name}
  │     ├── Pod: User Service (Python FastAPI)
  │     └── Pod: Product Service (Python FastAPI)
  └── Namespace: monitoring (Prometheus + Grafana - Optional Phase)
```

---

## 3. Technology Stack

- **Control Plane Backend:** Python 3.11+ / FastAPI, SQLAlchemy, SQLite (WAL mode), Pydantic v2.
- **Frontend Dashboard:** React 18, TypeScript, Vite, Tailwind CSS.
- **Container Runtime:** Docker Desktop with WSL2 engine (Docker 29.9.3, storage at `G:\DockerData`).
- **Cluster Orchestrator:** kind 0.33.0 (cluster: `devops-platform`), kubectl 1.36.1.
- **Demo Applications:** Python FastAPI for both User Service and Product Service.

---

## 4. Key Security & Reliability Measures

1. **Native Windows Control Plane:** The backend runs natively on the Windows host in a Python virtual environment to directly interact with `docker`, `kind`, `kubectl`, and the local `kubeconfig` without container-in-container complexities.
2. **Subprocess Sanitization:** All subprocess operations pass fixed argument arrays (`shell=False`) with input regex validation to prevent command injection.
3. **Webhook Security:** Incoming GitHub push webhooks are validated using HMAC-SHA256 constant-time comparison against a per-service 32-byte hex secret.
4. **Secret Protection:** Secrets and credentials are excluded from version control, omitted from build logs, and masked in API responses.
5. **Replica Limits:** Workload replicas are bounded (1–3) to ensure cluster stability within the 7.441 GiB Docker memory allocation.
