# KubeDeploy — Automated Microservices Deployment Platform

**Local Release:** `v1.0.0-local` (Day 7 Final Local Release Baseline)

KubeDeploy is a full-stack DevOps control-plane platform for onboarding microservice repositories, building container images locally, automating Kubernetes rollouts on a local `kind` cluster (`devops-platform`), provisioning isolated per-service PostgreSQL databases, verifying GitHub Actions CI, and executing automatic single-step rollbacks upon runtime health-check failures.

---

## 1. Architecture & Technology Stack

- **Frontend:** React, TypeScript, Vite (`frontend/`) — operator dashboard, projects and service registry, deployment monitoring, Pod logs & runtime status inspection, and Settings/System visibility.
- **Backend Control Plane:** FastAPI, SQLAlchemy, Alembic (`backend/`) — REST API (`/api/v1/*`), serialized deployment worker queue (`deployment_queue`), and tunnel-free GitHub CI polling manager (`ci_polling_manager`).
- **Control-Plane Database:** PostgreSQL 16 via Docker Compose (`docker-compose.db.yml`, bound to `127.0.0.1:5432`) with persistent volume `devops_postgres_data`.
- **Container & Orchestration Runtime:** Docker Engine + local `kind` Kubernetes cluster (`devops-platform`), Namespace-per-Project isolation, Jinja2 Kubernetes manifests (`backend/app/templates/k8s/`), and Terraform IaC definitions (`terraform/`).
- **Observability:** Prometheus + Grafana monitoring stack (`k8s/monitoring/`) scraping platform API metrics (`/metrics`), `kube-state-metrics`, and kubelet/cAdvisor pod metrics.

---

## 2. Core Platform Capabilities

1. **Authentication & RBAC:**
   - Argon2id password hashing (`pwdlib`) and signed JWT authentication (`HS256`).
   - Role-Based Access Control (`admin` and `developer` roles) with configurable registration controls (`ALLOW_PUBLIC_REGISTRATION`) and production secret validation (`ENVIRONMENT=production` rejects insecure defaults).
2. **Project & Namespace Isolation:**
   - Each registered project provisions and maps cleanly to a dedicated Kubernetes namespace (e.g., `proj-ecommerce-demo`).
3. **GitHub Repository Onboarding & Security Boundaries:**
   - Validates GitHub repository URLs (`ALLOWED_GIT_REPOSITORIES` allowlist support and trusted deploy user gating via `TRUSTED_DEPLOY_USERS`).
   - Supports per-service build/deployment settings following the [Service Contract](docs/service-contract.md).
4. **Automated Docker Build & `kind` Deployment Pipeline:**
   - Clones target GitHub commit, builds immutable tagged images (`devops-local/<project>-<service>:<shortsha>-d<id>`), loads them into the `kind` cluster, renders Kubernetes manifests (`Deployment` + `Service`), and waits for rollout health verification.
   - Deployed application pods use non-root container security contexts and ClusterIP service routing.
5. **Automatic Per-Service PostgreSQL & PVC Provisioning:**
   - Services configured with managed database support (`0007_generic_postgres_db`) automatically receive an isolated PostgreSQL `Deployment`, `Service`, `Secret`, and `PersistentVolumeClaim` (`db_deployment.yaml.j2`, `db_service.yaml.j2`, `db_secret.yaml.j2`, `db_pvc.yaml.j2`) inside the project's Kubernetes namespace.
6. **Fernet-Encrypted Service Environment Variables:**
   - Service runtime environment secrets are encrypted at rest in the control-plane database using a locally configured `ENV_ENCRYPTION_KEY` (Fernet symmetric encryption).
7. **GitHub Actions CI Webhooks & Tunnel-Free Polling (`ci_poller`):**
   - Supports signed GitHub webhook triggers and authenticated read-only GitHub Actions CI polling (`GITHUB_CI_READ_TOKEN`) without requiring inbound webhook tunnels for local clusters.
   - Tracks `SKIPPED_DEPLOYED`, `Waiting for CI`, `Network Error`, `Rate Limited`, `Manual Only`, failed commit deduplication, and authoritative deployed commit SHA status (`deployed_commit_sha`).
8. **Automatic Single-Step Rollback & Failed-Commit Protection:**
   - When `auto_rollback_enabled` is turned on and a new deployment fails Kubernetes rollout/health checks (`HEALTH_CHECK_FAILED`), KubeDeploy automatically queues and executes a single-step `AUTO_ROLLBACK` back to the last known healthy commit and records failed commit protection to avoid infinite redeploy loops.
9. **Operational Controls:**
   - Replica scaling, rolling restart, Kubernetes pod status inspection, container log streaming, and standardized `kubectl port-forward svc/<service>` guidance.
10. **Observability & Disaster Recovery:**
    - Prometheus targets and Grafana dashboards monitor KubeDeploy control-plane latency/deployments alongside Kubernetes workload CPU/memory/readiness (`k8s/monitoring/`).
    - `scripts/backup_platform.py` snapshots the control-plane PostgreSQL database, Kubernetes manifests, and cluster metadata for restore verification (see [Backup & Recovery](docs/backup-and-recovery.md) and [Disaster Recovery Runbook](docs/disaster-recovery-runbook.md)).

---

## 3. Repository Layout

```text
.
├── backend/                 # FastAPI API, Alembic migrations (0001..0007), K8s templates & pytest suite
├── frontend/                # React + TypeScript + Vite web UI, Vitest & Node unit tests
├── k8s/monitoring/          # Prometheus, kube-state-metrics & Grafana Kubernetes manifests
├── terraform/               # Infrastructure-as-Code templates for platform provisioning
├── scripts/                 # Operational tooling (e.g., backup_platform.py)
├── docs/                    # Architecture, service contract, user guide & DR runbooks
├── docker-compose.db.yml    # Local PostgreSQL 16 service definition (bound to 127.0.0.1:5432)
└── .env.example             # Safe environment configuration template (never commit real .env files)
```

For deeper documentation, see:
- [Architecture Overview](docs/architecture.md) and [Architecture Diagrams](docs/architecture-diagrams.md)
- [Service Contract](docs/service-contract.md)
- [KubeDeploy User Guide](docs/kubedeploy-user-guide.md)
- [Backup & Recovery](docs/backup-and-recovery.md) and [Disaster Recovery Runbook](docs/disaster-recovery-runbook.md)

---

## 4. Local Setup & Environment Configuration

### Prerequisites
- Python 3.11+ (tested on Python 3.14)
- Node.js 20+ and `npm`
- Docker Desktop / Engine
- `kubectl`, `kind`, and `terraform`

### Configuration (`.env.example`)
1. Copy `.env.example` to `.env` in the repository root and populate strong local values (never commit `.env`):
   - `SECRET_KEY` (JWT signing secret)
   - `ENV_ENCRYPTION_KEY` (Fernet key for stored service env vars)
   - `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`
   - `KIND_CLUSTER_NAME=devops-platform`
   - Optional restricted-mode settings: `ENVIRONMENT`, `CORS_ORIGINS`, `ALLOW_PUBLIC_REGISTRATION`, `ALLOWED_GIT_REPOSITORIES`, `TRUSTED_DEPLOY_USERS`, `METRICS_AUTH_TOKEN`, and read-only `GITHUB_CI_READ_TOKEN`.

### Start Local Stack
1. **Start Control-Plane PostgreSQL:**
   ```bash
   docker compose -f docker-compose.db.yml up -d
   ```
2. **Initialize Backend Environment & Migrations:**
   ```bash
   cd backend
   python -m venv venv
   # Activate venv, install dependencies, then migrate:
   alembic upgrade head
   uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
3. **Start Frontend Development Server:**
   ```bash
   cd frontend
   npm install
   npm run dev
   ```
4. **Access UI & API:**
   - Web UI: `http://localhost:5173`
   - API Health: `http://127.0.0.1:8000/health`
   - OpenAPI Docs: `http://127.0.0.1:8000/docs`

---

## 5. Security Boundary & Restricted Hosting Model

KubeDeploy is designed for **restricted single-tenant / operator-controlled operation**:
- Public unauthenticated `/health` exposes only minimal status (`status`, `service`, `cluster`); detailed metadata resides behind authenticated `/api/v1/system/info` (host storage paths restricted to `admin` users).
- `/metrics` supports bearer-token protection via `METRICS_AUTH_TOKEN` when exposed outside private/cluster networks.
- In production mode (`ENVIRONMENT=production`), startup validation rejects default or weak `SECRET_KEY` and `POSTGRES_PASSWORD` values, and public user self-registration is disabled unless explicitly enabled.
- Git onboarding and CI/webhook deployment triggers enforce `ALLOWED_GIT_REPOSITORIES` and `TRUSTED_DEPLOY_USERS` when configured.

---

## 6. Verified Local Baseline (`v1.0.0-local`)

All core platform workflows, reliability loops, and security controls were verified on the local `devops-platform` `kind` cluster (`0007_generic_postgres_db`):

- **Registered Workloads:** `1` active project (`proj-ecommerce-demo`), `3` registered microservices (`user-service`, `product-service`, `notification-service`), `9/9` Kubernetes workloads Ready, `3/3` database PVCs Bound, and `6/6` Prometheus scrape targets UP.
- **Automated CI Polling & Self-Healing Rollback:**
  - `14` total deployments recorded (`12` successful, `2` historical failures).
  - Deployment `#11`: `CI_POLL` `SUCCESS` (`47s`).
  - Deployment `#12`: controlled runtime failure (`CI_POLL` `HEALTH_CHECK_FAILED`, `59s`).
  - Deployment `#13`: automatic single-step rollback (`AUTO_ROLLBACK` `SUCCESS`, `16s`) restoring `notification-service` cleanly with existing notification record ID `1` preserved on its PostgreSQL PVC.
  - Deployment `#14`: clean recovery deployment (`CI_POLL` `SUCCESS`, `42s`).
- **Automated Test Verification:**
  - Backend `pytest`: `89 passed`.
  - Frontend Vitest: `12 passed`.
  - Frontend Node deployment-status suite: `7 passed`.
  - TypeScript check (`tsc --noEmit`) & production bundle (`vite build`): passing.

---

## 7. Current Scope, Limitations & Next Roadmap

- **Current Scope:** Completed and frozen for local `kind` Kubernetes demonstration and single-operator evaluation (`v1.0.0-local`).
- **Known Scope Boundaries:**
  - Not a multi-tenant public SaaS platform; built for trusted-operator deployment workflows.
  - Requires Docker socket access and local `kind`/Kubernetes cluster connectivity on the control-plane host.
- **Planned Next Phase (Not Yet Deployed):** Restricted single-node AWS EC2 hosting (Phase 8) is planned next and is not yet provisioned in this release.
