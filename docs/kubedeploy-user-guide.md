# KubeDeploy Web Dashboard User Guide

**Dashboard URL (Development):** `http://127.0.0.1:5173/`  
**API Backend:** `http://127.0.0.1:8000` (`/api/v1/*`)  

This guide documents every page, inspector panel, button, status badge, internal API call, and Kubernetes impact implemented in `frontend/src/`.

---

## 1. Global Navigation, Header & Authentication

### Sidebar (`Sidebar.tsx`)

Displays six navigation tabs plus live footer health indicators:
- **Tabs:** `Dashboard`, `Projects`, `Services`, `Deployments`, `Monitoring`, `Settings`
- **Footer Badges:**
  - `API Controller`: `Checking` → `Online` (HTTP `GET /health` returns `"healthy"`) / `Offline`
  - `K8s Cluster`: `Unchecked` (when signed out) → `Ready` (`connected && node_ready`) / `NotReady` / `Unreachable`, plus `Target: devops-platform`

### Header (`Header.tsx`) & Auth Modal (`AuthModal.tsx`)

| Control | What It Does | When To Use | Internal Action | Modifies K8s? |
| --- | --- | --- | --- | --- |
| `Sign In / Register` | Opens `AuthModal` with `Sign In` and `Register as Developer` tabs. | Initial session login or creating a non-admin developer account. | Calls `POST /api/v1/auth/login` or `POST /api/v1/auth/register`; stores JWT in auth context. | No |
| `Logout` | Ends the current user session and clears client JWT state. | Switching accounts (`admin` ↔ `developer1`) or ending work. | Clears auth token in `AuthContext`; reloads gated views to `Authentication Required`. | No |

*Verified Session Behavior:* Prior to login, gated views render `"Authentication Required"` with `"Sign In / Register"` (verified visually in conversation evidence `final_step_2.png`).

---

## 2. Dashboard (`DashboardView.tsx`)

Overview landing page showing summary stat cards (`Projects`, `Services`, `Deployments`), latest deployment/webhook activity, and quick actions.

| Button | What It Does | When To Use | Internal Action | Modifies K8s? |
| --- | --- | --- | --- | --- |
| `🚀 Deploy Service` | Navigates directly to the **Services** tab (or opens **AuthModal** if unauthenticated). | Quickly jumping to service selection to deploy an individual microservice. | Switches `currentTab` to `'services'` (no API call until user triggers Deploy). | No |
| `+ New Project` | Opens `CreateProjectModal` to register a namespace-backed project. | Onboarding a new isolated application environment (`proj-*`). | Opens modal form; submitting calls `POST /api/v1/projects`. | No (until deploy) |
| `Refresh` | Reloads dashboard projects, services, deployments, and webhook deliveries. | Checking updated status after background operations. | Calls `GET /api/v1/projects`, `/services`, `/deployments`, and `/webhooks/deliveries`. | No |

---

## 3. Projects (`ProjectsView.tsx` & `CreateProjectModal.tsx`)

Lists user-owned (or all for `ADMIN`) projects, namespace bindings, and project inspector detail pane.

| Button | What It Does | When To Use | Internal Action | Modifies K8s? |
| --- | --- | --- | --- | --- |
| `+ New Project` | Opens `CreateProjectModal` for creating a project. | Grouping related microservices under one `proj-{slug}` namespace. | On submit: `POST /api/v1/projects`; validates namespace naming rules. | No (namespace created on first service deploy) |
| `Edit` | Opens `CreateProjectModal` prefilled with existing project description/details. | Updating project metadata without recreating services. | On submit: `PUT /api/v1/projects/{id}`. | No |
| Row / `Inspect` & `Close` | Fetches detailed project metadata and nested service summary (`getProjectDetailApi`), or closes inspector. | Reviewing services inside a project before deploying. | `GET /api/v1/projects/{id}`. | No |
| `Register Service` (from detail) | Jumps to **Services** tab and opens `ServiceFormModal` preselected with that project ID. | Adding a microservice directly to the inspected project. | Opens `ServiceFormModal` with `defaultProjectId`. | No |

---

## 4. Services & Service Inspector (`ServicesView.tsx`, `ServiceFormModal.tsx`)

Main operational console for managing microservice contracts, triggering deployments, inspecting pods/logs, scaling, restarting, rolling back, and managing CI/CD automation.

### Service Registry & Registration Modal

| Button | What It Does | When To Use | Internal Action | Modifies K8s? |
| --- | --- | --- | --- | --- |
| Preset Buttons (`User Service`, `Product Service`, `Custom`) | Prefills repo URL, branch (`main`), ports (`8000 → 80`), `/health`, and env contract keys in `ServiceFormModal`. | Onboarding standard demo services or a custom FastAPI service. | Populates React form state; encrypted keys (`JWT_SECRET_KEY`, `DATABASE_URL`) are masked on edit. | No |
| `+ Add Variable` | Appends a custom plain or secret env var row (`is_secret` toggle). | Configuring service runtime variables (`ENV_ENCRYPTION_KEY` protects secrets). | Updates form array submitted via `POST /api/v1/services` or `PUT /api/v1/services/{id}`. | No (applied on deploy) |
| `Deploy` (Table Row) | Triggers a full manual build-and-deploy pipeline for that microservice. | Deploying latest `main` commit from GitHub into `kind`. | `POST /api/v1/services/{id}/deploy` (HTTP `202`), opens `DeploymentMonitorPanel` polling every `2.5s`. | **Yes** (Secret, Deployment, Service, DB pod/PVC on first run) |
| `Inspect` | Loads full Service Inspector: live K8s runtime, pods, scale/restart/rollback, CI/CD panel, pod logs, and service deployment history. | Inspecting live pod state, logs, webhooks, or operational controls. | Calls `getServiceDetailApi`, `getServiceRuntimeApi`, `listServiceDeploymentsApi`, webhook config APIs. | No |
| `Edit` | Opens `ServiceFormModal` to update git branch, ports, health path, or env vars. | Changing environment configuration or repository branch. | `PUT /api/v1/services/{id}`. | No (takes effect on next deploy/restart) |
| `Delete` → `Confirm` / `Cancel` | Deletes the service registry record after two-step confirmation (guarded against active deployments). | Removing an unused service record. | `DELETE /api/v1/services/{id}`. | **Depends / Backend guarded** (checks active deploy / cleanup rules) |

### Service Inspector Controls (`selectedService` Open)

| Button | What It Does | When To Use | Internal Action | Modifies K8s? |
| --- | --- | --- | --- | --- |
| `Deploy Latest Commit` | Queues a `MANUAL` deployment of the configured Git branch. | Deploying new commits manually when Auto-Deploy is disabled. | `POST /api/v1/services/{id}/deploy` → worker clones Git, builds Docker image, loads into `kind`, applies manifests, waits for readiness. | **Yes** (updates Deployment image & rolls pod) |
| `Refresh Runtime` | Queries live Kubernetes pod/replica state for the inspected service. | Checking pod phase, restarts, or image tags without redeploying. | `GET /api/v1/services/{id}/runtime` and deployment list. | No |
| `Close` | Closes the Service Inspector pane. | Returning focus to the services list. | Clears `selectedService` React state. | No |
| `Apply Scale` | Scales Deployment replicas between `1` and `3` pods. | Increasing capacity (`1–3` bound protects the `7.44 GiB` Docker VM) or scaling back to `1`. | `POST /api/v1/services/{id}/scale` (`ScaleRequest`), waits for K8s replica readiness, updates `service.replicas`. | **Yes** (updates `Deployment.spec.replicas`) |
| `Rolling Restart` | Triggers a rolling restart of existing pods without rebuilding code/image. | Picking up rotated runtime configuration or refreshing hung workers. | `POST /api/v1/services/{id}/restart` (annotations/rollout restart in Kubernetes). | **Yes** (recreates service pods via rolling update) |
| `Rollback...` → `Confirm Rollback` / `Cancel` | Rolls back the Deployment to a selected prior `SUCCESS` image (e.g., `0.1.2` → `0.1.1`). | Immediately reverting a bad release using preserved local/`kind` images (`87f2306e-d4` / `18bbb682-d5`). | `POST /api/v1/services/{id}/rollback` (`ROLLBACK` trigger), applies prior verified image tag, verifies `1/1` Ready. | **Yes** (updates Deployment image back to target tag & rolls pods) |
| Pod `Logs` Button | Fetches recent container stdout/stderr from a specific running pod (secret-scrubbed). | Debugging application startup errors or request logs inside `kind`. | `GET /api/v1/services/{id}/logs?pod_name=...` with in-memory secret redaction. | No |

---

## 5. CI/CD & Auto-Deploy Panel (`ServiceCiCdPanel.tsx`)

Embedded inside the Service Inspector; displays **Latest GitHub CI Status** (`CI Passed`, `CI Failed`, `CI Pending`, `No CI Runs`, `CI Unchecked`), **Auto-Deployment & CI Gate** (`Auto-Deploy ON` vs `Manual Only`), **Webhook Secret & Endpoint**, and **Webhook & CI Sync Delivery History** (`QUEUED`, `REJECTED_SIGNATURE`, `IGNORED_CI`, etc.).

| Button | What It Does | When To Use | Internal Action | Modifies K8s? |
| --- | --- | --- | --- | --- |
| `Refresh CI/CD` | Refreshes webhook config and recent delivery audit records. | Checking latest webhook attempts or CI sync status. | `GET /api/v1/services/{id}/webhook` & `/webhooks/deliveries`. | No |
| `Check CI & Sync Deploy` | Queries GitHub Actions status for the service's branch and queues a deployment if CI passed and Auto-Deploy is enabled. | Pulling passing CI builds locally without keeping a public Cloudflare tunnel open. | `POST /api/v1/services/{id}/ci-sync` (checks GitHub API commits/runs; records CI audit + optional deploy). | **Conditional** (Only if CI passed & `auto_deploy_enabled=true` & new SHA) |
| `Enable Auto-Deploy` / `Disable Auto-Deploy` → `Confirm` | Toggles automatic CD deployment on passing CI/webhooks. | Enabling CD only during authorized deployment windows; disabling immediately afterward for safety. | `PATCH /api/v1/services/{id}/webhook` (`{auto_deploy_enabled}`). | No |
| `CI Gate: Required` / `CI Gate: Bypassed` | Toggles whether webhooks must pass `test` & `docker-build` GitHub Actions jobs before deploying. | Keeping `Required` (recommended) to enforce CI checks before CD rollout. | `PATCH /api/v1/services/{id}/webhook` (`{ci_required}`). | No |
| `Generate Webhook Secret` / `Rotate Webhook Secret` → `Confirm` | Generates a fresh 32-byte hex HMAC secret shown **once** (`Copy Secret`, `Copy Endpoint Path`, `Dismiss Secret`). | Configuring GitHub Actions `KUBEDEPLOY_WEBHOOK_SECRET` or rotating compromised credentials. | `POST /api/v1/services/{id}/webhook/secret`; encrypts with Fernet in PostgreSQL (old secret invalidated immediately). | No |
| `Revoke Secret` → `Confirm` | Permanently deletes the stored webhook secret and forces `auto_deploy_enabled=false`. | Closing temporary webhook tunnels after automated deployments complete. | `DELETE /api/v1/services/{id}/webhook/secret`. | No |

---

## 6. Deployments & Live Pipeline Monitor (`DeploymentsView.tsx`, `DeploymentMonitorPanel.tsx`)

### Deployments Tab

Displays filterable history (`All Projects` / project filter, status filter, trigger filter `MANUAL`/`WEBHOOK`/`ROLLBACK`) with audit columns (`ID`, `Service`, `Trigger`, `Commit`, `Image Tag`, `Status`, `Started / Duration`, `Actions`).

| Button | What It Does | When To Use | Internal Action | Modifies K8s? |
| --- | --- | --- | --- | --- |
| `Refresh` | Reloads deployment audit table (`listDeploymentsApi`). | Updating finished timestamps and statuses across services. | `GET /api/v1/deployments` (filtered by selected project/status/trigger). | No |
| `Deploy Project` | Queues sequential manual deployments for **every** service in the selected project. | Rolling out the entire `ecommerce-demo` stack (`user-service` + `product-service`) in one operation. | `POST /api/v1/projects/{id}/deploy` (disabled unless a specific project is selected). | **Yes** (deploys all services in project) |
| `Logs` / `Inspect` (Row Action) | Opens `DeploymentMonitorPanel` for that deployment record. | Inspecting build stages or reading historical `deploy-{id}.log` output. | Polls `GET /api/v1/deployments/{id}` & `/deployments/{id}/logs` every `2.5s` until terminal state (`SUCCESS` / `*_FAILED`) or 3 consecutive errors / 10m cap. | No |
| `Rollback` → `Confirm Rollback` (Row Action) | Queues an explicit `ROLLBACK` deployment to that historical `SUCCESS` row's image tag. | Restoring an earlier known-good version directly from Deployment History. | `POST /api/v1/services/{service_id}/rollback` with `{target_deployment_id}`. | **Yes** (updates Deployment image & rolls pods) |

### Deployment Status Badges (`deploymentStatus.ts`)

- **Active Stages (`QUEUED`, `CLONING`, `BUILDING`, `LOADING_IMAGE`, `DEPLOYING`, `VERIFYING`):** `badge-info` (`QUEUED`) or `badge-warning` (in-progress step highlighted in stage stepper).
- **Terminal Success (`SUCCESS`):** Green `badge-healthy`; all 6 stepper stages marked `done`.
- **Terminal Failures (`BUILD_FAILED`, `DEPLOY_FAILED`, `HEALTH_CHECK_FAILED`):** Red `badge-danger`; failed stage marked `failed` while prior completed steps remain `done`.

---

## 7. Monitoring & Grafana Integration (`MonitoringView.tsx`)

Pairs Kubernetes API runtime status (`getServiceRuntimeApi`) with Prometheus + `kube-state-metrics` read-only telemetry (`GET /api/v1/monitoring/overview`).

| Button / Link | What It Does | When To Use | Internal Action | Modifies K8s? |
| --- | --- | --- | --- | --- |
| `Refresh Telemetry` | Re-queries backend monitoring overview and K8s pod runtimes. | Inspecting updated CPU (`m`), Memory (`MiB`), Req Rate (`req/s`), `5xx` Error `%`, `p95` Latency (`ms`), scrape health (`UP`/`DOWN`/`NOT SCRAPED`), and active alerts. | `GET /api/v1/monitoring/overview` (runs fixed `ALLOWED_PROMQL_QUERIES` against `127.0.0.1:9090`). | No |
| `Open Grafana` (Link Button) | Opens `http://127.0.0.1:3000/d/kubedeploy-overview/kubedeploy-cluster-and-microservices-overview` in a new browser tab. | Inspecting full 13-panel historical time-series graphs in Grafana (`kubedeploy-overview`). | Direct browser link (requires local `kubectl port-forward -n monitoring svc/grafana 3000:3000 --address 127.0.0.1`). | No |

### Telemetry Metric Semantics

- **`APP SCRAPE` Badge:** `UP` (green) when Prometheus `kubedeploy-microservices` target `up == 1`, `DOWN` (red) if `0`, `NOT SCRAPED` (blue) if target absent.
- **HTTP Metrics (`REQ RATE`, `5XX ERROR %`, `P95 LATENCY`):** Distinguishes genuine `0.00 req/s` / `0.00%` error rate from unavailable telemetry (`Unavailable` when null/Prometheus unreachable).
- **Monitoring Stack Footprint Section:** Displays `prometheus`, `grafana`, and `kube-state-metrics` pod readiness, CPU, memory, and restarts within `monitoring` `ResourceQuota`.

*Verified Live Render (`final_step_12.png`):* Confirmed `Prometheus Connection: CONNECTED`, `Scrape Targets UP: 5 / 5`, `Firing Workload Alerts: 0`, `product-service` (`3.3m`, `69.1 MiB`, `UP`, `0.29 req/s`, `0.00%`, `4.8 ms`, `810a5440-d7`), and `user-service` (`3.1m`, `67.0 MiB`, `UP`, `0.30 req/s`, `0.00%`, `4.9 ms`, `4f4bbd6d-d6`).

---

## 8. Settings (`SettingsView.tsx`)

Displays authenticated account profile (`username`, `role`) and, for `ADMIN` users only, calls `GET /api/v1/auth/users` to inspect registered platform users (developers see an RBAC notice instead of user enumeration). Contains read-only configuration status with no K8s-mutating buttons.
