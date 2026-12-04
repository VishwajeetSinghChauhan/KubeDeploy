# KubeDeploy Demonstration & Viva Preparation Guide

---

## Part A — Structured Project Demonstration Walkthrough (10 Minutes)

### Step 1: Architecture & Local Runtime Overview (1 min)
- Show all running Docker components (`devops-platform-control-plane`, `devops-platform-postgres`, `kubedeploy-api-proxy` on `127.0.0.1:16443`) and all `7` running Kubernetes pods across `proj-ecommerce-demo` (`4` pods + `2` `Bound` PVCs) and `monitoring` (`3` pods).

### Step 2: Authentication & RBAC in Dashboard (1.5 min)
- Open `http://127.0.0.1:5173/`, show the `Authentication Required` gate prior to login, sign in as `developer1` via `AuthModal`, and show sidebar footer (`API Controller: Online`, `K8s Cluster: Ready`, `Target: devops-platform`).

### Step 3: Services, Inspector & Rollout History (2 min)
- Open **Services** tab → click **Inspect** on `user-service` and `product-service`.
- Point out:
  - Live cluster image tags (`4f4bbd6d-d6` and `810a5440-d7` at version `0.1.2`) vs preserved `0.1.1` rollback targets (`87f2306e-d4` and `18bbb682-d5`).
  - Bounded runtime controls (`Scale Replicas 1–3`, `Rolling Restart`, `Confirm Rollback`).
  - **ServiceCiCdPanel**: webhook secret management (`Generate` / `Rotate` / `Revoke Secret`), `Auto-Deploy` toggle (`Manual Only` for safety), CI Gate (`test, docker-build`), and audit delivery history.
- Open **Deployments** tab to show all `7` historical deployments (`MANUAL` and `WEBHOOK` triggers) and `DeploymentMonitorPanel` logs (`deploy-6.log`, `deploy-7.log`).

### Step 4: Observability — Monitoring Tab, Prometheus & Grafana (3 min)
- Open **Monitoring** tab: show `Prometheus Connection: CONNECTED`, `Scrape Targets UP: 5 / 5`, `Firing Workload Alerts: 0`, and live HTTP metrics (`APP SCRAPE: UP`, `REQ RATE`, `5XX ERROR %`, `P95 LATENCY`) alongside **Monitoring Stack Footprint**.
- Open Grafana (`http://127.0.0.1:3000/d/kubedeploy-overview/kubedeploy-cluster-and-microservices-overview`) and show Panels `1–13`, highlighting separate Application vs Monitoring infrastructure CPU/Memory graphs, Window vs Cumulative Restarts, and Panels `11–13` HTTP metrics.

### Step 5: Disaster Recovery & Backup Evidence (2.5 min)
- Show `terraform/main.tf` and run `terraform -chdir=terraform plan -detailed-exitcode` proving zero drift across the `6` baseline resources.
- Show `G:\KubeDeploy-Backups\snapshots\20261204-085539\` (`12` SHA-256 verified files, owner-only NTFS ACLs, Secret-excluded K8s exports), explain the isolated `*_restore_test` drills (`15.080s` combined restore time), and show `KubeDeploy-Daily-Backup` in Task Scheduler (`Disabled`, `IgnoreNew`).

---

## Part B — Viva Preparation Questions & Model Answers

1. **Why does the KubeDeploy FastAPI backend run natively on Windows (`127.0.0.1:8000`) instead of inside a Docker container?**
   - Running natively avoids Docker-in-Docker socket sharing security issues and lets the backend invoke host `git`, `docker`, `kind`, and `C:\Users\Admin\.kube\config` directly via bounded `subprocess.run(..., shell=False)` arrays.

2. **Why did you add `kubedeploy-api-proxy` (`alpine/socat`) on `127.0.0.1:16443`?**
   - After Windows host reboots, Windows occasionally reserves the dynamic ephemeral host port originally assigned to `kind` (`57483`). Running `alpine/socat` (`--restart=unless-stopped`) on the `kind` Docker network forwards `127.0.0.1:16443` stably to `devops-platform-control-plane:6443`.

3. **How does KubeDeploy prevent command injection during Git clones and Docker builds?**
   - Every external binary runs with `shell=False` and fixed list arguments, never shell interpolation. Git URLs, branches (`git_branch`), and Dockerfile paths (`dockerfile_path`) undergo strict allowlist regex validation (`validate_git_branch`, `validate_dockerfile_path`) before reaching subprocess calls.

4. **How are Kubernetes Secrets and database credentials protected in your platform?**
   - Application secrets (`JWT_SECRET_KEY`, `INTERNAL_SERVICE_TOKEN`, `DATABASE_URL`) and webhook secrets are encrypted at rest in PostgreSQL using Fernet (`ENV_ENCRYPTION_KEY`), decrypted only in memory when building K8s Secrets or checking HMAC signatures, scrubbed from build/pod logs via `redact_secrets()`, and completely excluded from automated backup YAML exports.

5. **How does webhook authentication prevent spoofing and replay attacks?**
   - Every GitHub webhook must include `X-Hub-Signature-256` validated in constant time (`hmac.compare_digest`) against the per-service secret, enforces a `1 MiB` payload limit and `20 req/min` per-service rate limit, checks `X-GitHub-Delivery` uniqueness in `webhook_deliveries` to block replay attacks, and verifies GitHub Actions `test` and `docker-build` status before deploying.

6. **How did you prevent Prometheus high-cardinality label explosion on microservice HTTP metrics?**
   - `app/core/metrics.py` resolves FastAPI's matched `request.scope["route"].path` template (e.g., `/api/v1/users/{user_id}`) or `"unmatched"` for unknown paths—never raw URLs, IDs, emails, or tokens—and skips self-scraping `/metrics`. Verified explicitly in `test_metrics_endpoint_and_route_template_safety`.

7. **How does KubeDeploy's backend safely expose Prometheus metrics without letting users inject arbitrary PromQL?**
   - `backend/app/services/monitoring_service.py` accepts zero user-supplied query strings; it only executes fixed entries in `ALLOWED_PROMQL_QUERIES`, authenticates via JWT, and scopes returned services to `Project.owner_id == current_user.id` unless the user is an `ADMIN`.

8. **Why couldn't you use CSI `VolumeSnapshot` for Kubernetes PVC backups in `kind`?**
   - `kind`'s default `standard` StorageClass uses `rancher.io/local-path` with `RECLAIMPOLICY=Delete` and no CSI snapshot CRDs (`kubectl get volumesnapshotclass` fails). Therefore Phase 6D uses application-consistent PostgreSQL `pg_dump -Fc` logical archives inside running DB pods paired with exported non-Secret K8s YAML manifests.

9. **What is the difference between your RPO/RTO targets and your measured Phase 6D-2 drill results?**
   - Targets set acceptable limits (`RPO <= 24h`, `RTO <= 5 min` per DB, `<= 3 min` for Terraform state), whereas Phase 6D-2 directly timed non-destructive restorations against snapshot `20261204-085539`: `3.798s` (`user_service_db`), `3.719s` (`product_service_db`), `6.500s` (`devops_platform`), and `1.063s` (`terraform.tfstate`), totaling `15.080s` with exact row-count and MD5 parity.

10. **Why did you use Terraform `backend "local"` instead of S3/remote state, and how is `monitoring` separated from app workloads?**
    - This is a local single-host `kind` project without cloud accounts, so `backend "local"` avoids unnecessary cloud cost while Phase 6D backs up and SHA-256-verifies `terraform.tfstate` off-repo. Terraform strictly manages only the `monitoring` namespace, `ResourceQuota`, `LimitRange`, and read-only Prometheus RBAC, leaving `proj-ecommerce-demo` and app PVCs untouched.
