# KubeDeploy — Automated Microservices Deployment Platform Study Guide

**Project Root:** `G:\DevOps-Major-Project`  
**Branch:** `feature/terraform-iac` (`b826816`, `1c65bf9`, base `main` at `13ff357`)  
**Target Cluster:** Local `kind` (`devops-platform`, Kubernetes `v1.37.0`) via API Proxy `127.0.0.1:16443`  

---

## 1. Project Purpose & System Overview

**KubeDeploy** is a self-hosted Internal Developer Platform (IDP) that automates the build, containerization, Kubernetes deployment, GitHub CI/CD webhook automation, Prometheus/Grafana observability, and PostgreSQL/Terraform disaster recovery of independent microservices on a local Kubernetes (`kind`) cluster.

### Core Technology Stack

- **Control-Plane Backend:** Python 3.14 / FastAPI, SQLAlchemy ORM, Pydantic v2 (`backend/app/`) running natively on Windows (`127.0.0.1:8000`) to avoid Docker-in-Docker socket/kubeconfig complexities.
- **Control-Plane Database:** PostgreSQL 16 (`devops-platform-postgres`, `postgres:16-alpine` on `127.0.0.1:5432`, volume `devops_postgres_data`) storing `users`, `projects`, `services`, `deployments`, and `webhook_deliveries`.
- **Frontend Dashboard:** React 18, TypeScript, Vite (`frontend/` on `127.0.0.1:5173`).
- **Demo Microservices:**
  - `user-service` (`VishwajeetSinghChauhan/user-service-demo`, FastAPI + Argon2id + PostgreSQL 16, version `0.1.2`, commit `4f4bbd6`)
  - `product-service` (`VishwajeetSinghChauhan/product-service`, FastAPI + Atomic Stock Inventory + PostgreSQL 16, version `0.1.2`, commit `810a544`)
- **Container & Cluster Runtime:** Docker Desktop WSL2 engine (`7.44 GiB` RAM, `12` vCPUs, storage on `G:\DockerData`), `kind` (`devops-platform`), `kubectl`, `kubedeploy-api-proxy` (`alpine/socat` forwarding `127.0.0.1:16443 -> devops-platform-control-plane:6443`).
- **Infrastructure & Observability:** Terraform (`backend "local"`), Prometheus, `kube-state-metrics`, Grafana (`11.3.1`).
- **Backup & Disaster Recovery:** Host-driven `scripts/backup_platform.py` + `scripts/register_backup_task.py` storing verified snapshots off-repo at `G:\KubeDeploy-Backups\`.

---

## 2. Day 1–6 Chronological Implementation

| Day / Phase | Scope Delivered | Key Engineering Artifacts |
| --- | --- | --- |
| **Day 1** | Core platform scaffold, PostgreSQL DB (`docker-compose.db.yml`), FastAPI `/health`, Vite UI shell | `backend/app/main.py`, `backend/app/config.py`, `frontend/` |
| **Day 2** | Argon2id password hashing, HS256 JWT authentication, Admin/Developer RBAC (`UserRole`) | `backend/app/core/security.py`, `dependencies.py`, `api/auth.py` |
| **Day 3** | Project & Microservice registry, Fernet-encrypted environment/secret storage (`ENV_ENCRYPTION_KEY`), `user-service` & `product-service` repos | `api/projects.py`, `api/services.py`, `core/encryption.py`, `demo-apps/*` |
| **Day 4** | Automated Git -> Docker -> `kind load` -> Jinja2 K8s Deployment/Service/Secret + PostgreSQL PVCs, serialized single-worker queue, Rollout verification, Pod logs, Scale/Restart/Rollback | `services/deploy_pipeline.py`, `docker_service.py`, `k8s_service.py`, `templates/k8s/*.j2` |
| **Day 5** | GitHub Actions CI (`test`, `docker-build`, `trigger-kubedeploy`), HMAC-SHA256 webhook receiver + `X-GitHub-Delivery` replay guard + CI sync + live automated `0.1.1` deployments via Cloudflare Quick Tunnel & local path-allowlist proxy | `api/webhooks.py`, `demo-apps/*/.github/workflows/ci.yml`, `components/ServiceCiCdPanel.tsx` |
| **Day 6 (6A)** | Declarative Terraform IaC managing `monitoring` namespace, `ResourceQuota`, `LimitRange`, Prometheus `ServiceAccount`/`ClusterRole`/`ClusterRoleBinding` | `terraform/*.tf`, `backend/tests/test_phase6a_terraform.py` |
| **Day 6 (6B)** | Lean Prometheus, `kube-state-metrics`, Grafana (`11.3.1`) with 10 -> 13-panel dashboard, allowlisted read-only `/api/v1/monitoring/overview`, React Monitoring tab | `k8s/monitoring/*.yaml`, `api/monitoring.py`, `services/monitoring_service.py`, `MonitoringView.tsx` |
| **Day 6 (6C)** | Prometheus HTTP instrumentation (`/metrics` with route-template labels only) on backend, `user-service` (`0.1.2`), `product-service` (`0.1.2`); `kubedeploy-microservices` scrape job & panels `11–13` live | `app/core/metrics.py` (all 3 services), `templates/k8s/service.yaml.j2`, `test_phase6c_metrics.py` |
| **Day 6 (6D)** | Off-repo `pg_dump -Fc` + K8s non-Secret YAML + `terraform.tfstate` backups, SHA-256 verification, `7` daily / `4` weekly retention, owner-only NTFS ACLs, non-destructive DR drills, DR runbook, disabled Windows Scheduled Task | `scripts/backup_platform.py`, `scripts/register_backup_task.py`, `docs/disaster-recovery-runbook.md`, `test_phase6d_backup.py` |

---

## 3. Authentication, Encryption & RBAC

- **Authentication (`backend/app/api/auth.py`):**
  - `POST /api/v1/auth/register` hashes passwords with Argon2id (`pwdlib[argon2]`) and strictly enforces `role=DEVELOPER` (`extra="forbid"` rejects attempts to pass `"role": "admin"`).
  - `POST /api/v1/auth/login` verifies credentials and returns a signed HS256 JWT (`sub`, `uid`, `role`, `exp`, `iat`).
- **RBAC Enforcement (`dependencies.py`):**
  - Project creators (`DEVELOPER`) only view and mutate projects, services, deployments, webhooks, and monitoring metrics belonging to `Project.owner_id == current_user.id`.
  - `ADMIN` users (`require_role(UserRole.ADMIN)`) can access system-wide user listings (`GET /api/v1/auth/users` / `SettingsView`) and full cluster monitoring (`include_all_namespaces=True`).
- **Secret Protection (`core/encryption.py` & `docker_service.py`):**
  - Microservice sensitive environment variables and per-service GitHub webhook secrets are encrypted at rest with Fernet (`ENV_ENCRYPTION_KEY`) in PostgreSQL and decrypted only in memory when generating Kubernetes Secrets or validating HMAC signatures.
  - Logs are scrubbed via `redact_secrets()` before writing to `data/build-logs/` or streaming pod stdout.

---

## 4. Projects, Microservices & Deployment Engine

- **Namespace Isolation:** Each KubeDeploy project maps to a dedicated Kubernetes namespace prefixed `proj-` (e.g., Project #4 `ecommerce-demo` → `proj-ecommerce-demo`).
- **Serialized Deployment Queue (`deploy_pipeline.py`):**
  - Single-worker queue prevents concurrent builds/rollouts on the same service (`DuplicateDeploymentError` → HTTP `409 Conflict`).
  - Pipeline stages: `QUEUED` → `CLONING` → `BUILDING` → `LOADING_IMAGE` → `DEPLOYING` → `VERIFYING` → `SUCCESS` (or `BUILD_FAILED`, `DEPLOY_FAILED`, `HEALTH_CHECK_FAILED`).
- **Command & Workspace Safety:**
  - All `git`, `docker`, and `kind` invocations use explicit argument arrays (`shell=False`) with strict regex branch/Dockerfile validation.
  - Ephemeral Git checkouts run in `builds/` and are cleaned after building.
  - Deterministic image tags: `devops-local/<project>-<service>:<short_sha>-d<deployment_id>`.
- **Container Hardening (`backend/app/templates/k8s/deployment.yaml.j2`):**
  - `runAsNonRoot: true`, `runAsUser: 100`, `runAsGroup: 101`, `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]`, `automountServiceAccountToken: false`, `seccompProfile: RuntimeDefault`, bounded CPU/memory (`50m/64Mi` requests, `250m/256Mi` limits), and `imagePullPolicy: Never` (paired with `kind load docker-image`).

---

## 5. GitHub Actions CI & HMAC-SHA256 Auto-Deploy Architecture

1. **Microservice CI (`test` → `docker-build` → `trigger-kubedeploy`):**
   - Push to `main` triggers isolated SQLite `pytest`, Buildx Dockerfile validation (`linux/amd64`, `--provenance=false`), and (when GitHub Actions secrets are configured) signed webhook delivery.
2. **Webhook Receiver (`POST /api/v1/webhooks/github/{service_id}`):**
   - Verifies raw payload size (`<= 1 MiB`), per-service rate limit (`20/min`), `X-Hub-Signature-256` constant-time HMAC-SHA256 verification against the Fernet-decrypted per-service secret, and idempotent `X-GitHub-Delivery` replay protection in `webhook_deliveries`.
   - Enforces `ci_required` gate against GitHub Actions commit status (`test`, `docker-build`) before queueing a `WEBHOOK` deployment checking out the exact push `commit_sha`.
3. **Tunnel-Free CI Sync Fallback:** `POST /api/v1/services/{service_id}/ci-sync` polls GitHub REST API directly from the host control plane and triggers deployment if CI passed and `auto_deploy_enabled` is enabled.

---

## 6. Terraform IaC, Prometheus, Grafana & Application Metrics

- **Terraform Baseline (`terraform/`):**
  - Uses `backend "local"` (`terraform/terraform.tfstate`) with `hashicorp/kubernetes` provider (`kube_context = "kind-devops-platform"`).
  - Strictly scoped to `monitoring` namespace, `monitoring-quota` (`ResourceQuota`), `monitoring-limits` (`LimitRange`), `prometheus` `ServiceAccount`, read-only `monitoring-prometheus-reader` `ClusterRole` (excludes `secrets` and mutating verbs), and `ClusterRoleBinding`.
- **Kubernetes Monitoring Stack (`k8s/monitoring/`):**
  - Prometheus (`15s` scrape & evaluation interval, 3 workload alert rules: `PodNotReady`, `HighPodRestarts`, `ControlPlaneDown`).
  - `kube-state-metrics` with least-privilege `monitoring-kube-state-metrics-reader` RBAC (excludes `secrets`).
  - Grafana (`11.3.1`) with provisioned Prometheus datasource and 13-panel dashboard (`kubedeploy-overview`), separating application CPU/memory (`namespace="proj-ecommerce-demo"`, `pod!~".*-db-.*"`) from monitoring infrastructure (`namespace="monitoring"`), and distinguishing lifetime cumulative restarts (`kube_pod_container_status_restarts_total`) from windowed restart events (`increase(...[$__range])`).
- **Application Metrics & PromQL (`0.1.2`):**
  - Both `user-service` (`0.1.2`) and `product-service` (`0.1.2`) plus KubeDeploy backend expose `/metrics` with `http_requests_total{method,path,status_code}` and `http_request_duration_seconds_bucket{le,method,path}`.
  - Middleware binds `path` strictly to FastAPI `route.path` templates (or `"unmatched"`), never raw IDs, emails, or tokens, and skips `/metrics` self-scrapes.
  - `backend/app/templates/k8s/service.yaml.j2` annotates Kubernetes Services with `prometheus.io/scrape: "true"`, `prometheus.io/port: "8000"`, `prometheus.io/path: "/metrics"` for the `kubedeploy-microservices` scrape job.
  - Grafana Panels `11–13` and `monitoring_service.py` execute strictly **allowlisted** PromQL expressions (`ALLOWED_PROMQL_QUERIES`) for request rate (`req/s`), HTTP `5xx` error %, and `p95` latency (`ms`).

---

## 7. Backup, Recovery & Measured RPO/RTO Benchmarks

- **Architecture:** Off-repository snapshots stored at `G:\KubeDeploy-Backups\snapshots\<YYYYMMDD-HHMMSS>\` with owner-only Windows NTFS ACLs (`LAPTOP-M0H8FFH6\Admin:(OI)(CI)(F)`), SHA-256 checksum manifest verification, `pg_restore --list` validation, Secret-stripped Kubernetes YAML exports, `0.1.1`/`0.1.2` image inventory, Terraform state parity checks, atomic `.backup.lock` overlap protection, disk-space pre-checks, and `7` daily / `4` weekly retention.
- **Measured Phase 6D-2 Recovery Drills (Snapshot `20261204-085539`):**
  - `user_service_db` → `user_service_restore_test`: **`3.798 s`** (Target RTO <= 5 min)
  - `product_service_db` → `product_service_restore_test`: **`3.719 s`** (Target RTO <= 5 min)
  - `devops_platform` → `devops_platform_restore_test`: **`6.500 s`** (Target RTO <= 5 min; all `7` deployments verified)
  - `terraform/terraform.tfstate` scratch drill: **`1.063 s`** (Target RTO <= 3 min; all `6` resources verified)
  - **Combined DB + State Restoration Time:** **`15.080 s`**

See [docs/kubedeploy-user-guide.md](file:///G:/DevOps-Major-Project/docs/kubedeploy-user-guide.md), [docs/architecture-diagrams.md](file:///G:/DevOps-Major-Project/docs/architecture-diagrams.md), and [docs/disaster-recovery-runbook.md](file:///G:/DevOps-Major-Project/docs/disaster-recovery-runbook.md) for detailed procedures.
