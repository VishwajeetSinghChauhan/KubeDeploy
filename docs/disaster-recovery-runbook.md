# KubeDeploy Disaster Recovery & Restoration Runbook

**Project:** Automated Microservices Deployment Platform (`G:\DevOps-Major-Project`)  
**Cluster:** `kind` (`devops-platform`) via `https://127.0.0.1:16443`  
**Backup Root (Off-Repo):** `G:\KubeDeploy-Backups\`  
**Verified Snapshot Reference:** `G:\KubeDeploy-Backups\snapshots\20261204-085539\`  

---

## 1. RPO / RTO Targets vs. Measured Recovery Timings

**Proposed Targets** define operational recovery objectives; **Measured Timings** record observed Phase 6D-2 non-destructive restoration drills against snapshot `20261204-085539`.

| Recovery Component | Proposed RPO Target | Proposed RTO Target | Measured Drill Time (Phase 6D-2) | Notes |
| --- | --- | --- | --- | --- |
| `user_service_db` (`proj-ecommerce-demo`) | <= 24h (daily) / ~0 pre-release | <= 5 min | **3.798 s** | Isolated `user_service_restore_test` via `pg_restore` |
| `product_service_db` (`proj-ecommerce-demo`) | <= 24h (daily) / ~0 pre-release | <= 5 min | **3.719 s** | Isolated `product_service_restore_test` via `pg_restore` |
| `devops_platform` (host `devops-platform-postgres`) | <= 24h (daily) / ~0 pre-release | <= 5 min | **6.500 s** | Isolated `devops_platform_restore_test` (`7` deployments verified) |
| `terraform/terraform.tfstate` (`backend "local"`) | Pre/post IaC change | <= 3 min | **1.063 s** | Scratch copy SHA-256 + offline `init` + `state list` (`6` resources) |
| **Combined Verified DB + State Drills** | **<= 24h** | **<= 15 min total** | **15.080 s** | Excludes manual pod restart / PVC provisioning wait |
| Microservice `0.1.2` -> `0.1.1` rollback | 0 (preserved local/kind images) | <= 2 min | — | Uses pre-loaded `87f2306e-d4` / `18bbb682-d5` + KubeDeploy rollback API |
| API Proxy (`127.0.0.1:16443`) recreation | N/A (stateless) | <= 2 min | — | Docker container recreation on `kind` network |

---

## 2. Backup Verification Before Restoration

Never restore from an unverified archive. Before executing any recovery procedure:

```powershell
cd G:\DevOps-Major-Project
Get-Content G:\KubeDeploy-Backups\last_backup_status.json
# Confirm "status": "SUCCESS", "sha256_verified": true

.\backend\venv\Scripts\python.exe -c "from pathlib import Path; import sys; sys.path.insert(0,'scripts'); import backup_platform as bp; snap=Path(r'G:\KubeDeploy-Backups\snapshots\20261204-085539'); print('Verified:', len(bp.verify_checksum_manifest(snap, snap/'sha256sums.txt')))"
```

---

## 3. PostgreSQL Backup & Isolated Restoration Drills

### Create an On-Demand Verified Backup

```powershell
cd G:\DevOps-Major-Project
.\backend\venv\Scripts\python.exe .\scripts\backup_platform.py
```

### Safe Non-Destructive Drill Pattern (Isolated Temporary DB)

Always test unknown backups against an isolated temporary database first:

```powershell
# Example for user_service_db:
kubectl exec -n proj-ecommerce-demo deploy/user-service-db -- sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -c "CREATE DATABASE user_service_restore_test;"'
Get-Content G:\KubeDeploy-Backups\snapshots\20261204-085539\db\user_service_db.dump -AsByteStream | kubectl exec -i -n proj-ecommerce-demo deploy/user-service-db -- sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" pg_restore --no-owner --no-acl -U "$POSTGRES_USER" -d user_service_restore_test'
# Verify row counts, then drop ONLY the temporary DB:
kubectl exec -n proj-ecommerce-demo deploy/user-service-db -- sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "DROP DATABASE user_service_restore_test;"'
```

*(Note: in PowerShell 5.1, read raw bytes using `[System.IO.File]::ReadAllBytes(...)` via Python `subprocess.run(..., input=dump_bytes)` rather than text pipes to guarantee binary `-Fc` integrity.)*

---

## 4. Microservice Database & Application Recovery (`user-service`, `product-service`)

### Scenario A: Logical Data Corruption in Live Microservice DB

1. Scale the affected application Deployment temporarily to `0` (`kubectl scale deploy/user-service -n proj-ecommerce-demo --replicas=0`) so active writes stop.
2. Take an emergency pre-recovery dump of the broken DB if forensics are needed.
3. Verify the target backup `.dump` using `pg_restore --list`.
4. Recreate clean schema/data into a restored DB or run `pg_restore --clean --if-exists --no-owner --no-acl` against the target DB inside `deploy/user-service-db` or `deploy/product-service-db`.
5. Scale the Deployment back to `1` (`kubectl scale ... --replicas=1`) and confirm `/health` returns `"version":"0.1.2","database":"connected"`.

### Scenario B: Application Code Regression (`0.1.2` -> `0.1.1` Rollback)

Both `0.1.1` images (`devops-local/ecommerce-demo-user-service:87f2306e-d4` and `devops-local/ecommerce-demo-product-service:18bbb682-d5`) are preserved in host Docker and `kind` containerd (`devops-platform-control-plane`).

1. Trigger rollback via KubeDeploy API (`POST /api/v1/services/5/rollback` for User Service -> deployment `#4`, or `POST /api/v1/services/6/rollback` for Product Service -> deployment `#5`) or the KubeDeploy UI **Rollback** button.
2. If an image was pruned from `kind`, reload from host Docker without rebuilding:
   ```powershell
   kind load docker-image devops-local/ecommerce-demo-user-service:87f2306e-d4 --name devops-platform
   ```
3. Verify pod reaches `1/1 Running` and `/health` reports `"version": "0.1.1"`.

---

## 5. KubeDeploy Control-Plane PostgreSQL Recovery (`devops_platform`)

`devops-platform-postgres` (`postgres:16-alpine`) runs via `G:\DevOps-Major-Project\docker-compose.db.yml` (`127.0.0.1:5432`, volume `devops_postgres_data`).

1. Stop KubeDeploy backend `uvicorn` (`127.0.0.1:8000`) to halt deployment worker DB writes.
2. Ensure `devops-platform-postgres` is running (`docker compose -f docker-compose.db.yml up -d`).
3. Validate `db/devops_platform.dump` with `pg_restore --list`.
4. Restore into `devops_platform` (use a verified clean DB or `--clean --if-exists --no-owner --no-acl` inside `devops-platform-postgres` using container `POSTGRES_*` env vars).
5. Verify table counts (`users`, `projects`, `services`, `deployments`, `webhook_deliveries`) match pre-failure state.
6. Restart `uvicorn` in `G:\DevOps-Major-Project\backend` and confirm `/health` and `/api/v1/deployments` show full history.

---

## 6. PVC Loss & Recovery Under `local-path` Storage

Because `kind`'s default `standard` StorageClass (`rancher.io/local-path`) uses `RECLAIMPOLICY=Delete` and lacks CSI `VolumeSnapshot` support:

1. **If a PVC (`user-service-db-pvc` or `product-service-db-pvc`) is deleted or host storage is lost:**
   - Do **not** rely on Kubernetes PV retention (`Delete` removes host data once the PVC is deleted).
2. Re-apply the PVC & database Deployment definitions from the KubeDeploy deployment pipeline or exported `k8s\proj-ecommerce-demo.yaml` (paired with separately restored K8s Secrets — see Section 10).
3. Wait for `kubectl get pvc -n proj-ecommerce-demo` to show `Bound` (triggered when `WaitForFirstConsumer` schedules the DB pod) and DB pod `1/1 Running`.
4. Stream `db/user_service_db.dump` and/or `db/product_service_db.dump` via `pg_restore --no-owner --no-acl` into the fresh database.
5. Restart app pods if needed (`kubectl rollout restart deploy/user-service deploy/product-service -n proj-ecommerce-demo`) and verify `/health` and row counts.

---

## 7. Kubernetes Resource Recovery (Non-Secret Exports)

Snapshots exclude `Secret` payloads intentionally. Apply restored configuration in dependency order:

1. Recreate `Secret` objects first using Section 10.
2. Apply Cluster RBAC and Namespaces (`k8s\cluster-rbac-storage.yaml`, namespace manifests).
3. Apply `monitoring` resources (`terraform/` for baseline namespace/quota/limitrange/RBAC + `k8s\monitoring\00..30*.yaml`) and `proj-ecommerce-demo` resources (`k8s\proj-ecommerce-demo.yaml`, excluding live `status` fields if applying individual specs).
4. Load preserved `0.1.1` / `0.1.2` container images from host Docker into `kind` if the node was recreated.

---

## 8. Terraform State Recovery (`backend "local"`)

1. Copy the verified `terraform\terraform.tfstate` and `terraform\.terraform.lock.hcl` from the latest validated snapshot into a staging path first.
2. Compare SHA-256 against `sha256sums.txt`:
   ```powershell
   Get-FileHash G:\KubeDeploy-Backups\snapshots\<SNAPSHOT>\terraform\terraform.tfstate -Algorithm SHA256
   ```
3. Validate offline before swapping into `G:\DevOps-Major-Project\terraform\terraform.tfstate`:
   ```powershell
   terraform -chdir=G:\DevOps-Major-Project\terraform init -input=false -plugin-dir=G:\DevOps-Major-Project\terraform\.terraform\providers
   terraform -chdir=G:\DevOps-Major-Project\terraform state list
   terraform -chdir=G:\DevOps-Major-Project\terraform plan -detailed-exitcode
   ```
4. Confirm all `6` monitoring baseline resources exist and `plan` reports zero drift (`exit code 0`). Do **not** run `apply` or `destroy` during state verification.

---

## 9. Kubernetes API Proxy (`127.0.0.1:16443`) & Monitoring Stack Recovery

### Recovering `kubedeploy-api-proxy` on Port `16443`

If Windows reserves the original `kind` API port or `kubedeploy-api-proxy` is removed:

```powershell
docker rm -f kubedeploy-api-proxy 2>$null
docker run -d --name kubedeploy-api-proxy --network kind --restart unless-stopped -p 127.0.0.1:16443:6443 alpine/socat TCP-LISTEN:6443,fork,reuseaddr TCP:devops-platform-control-plane:6443
# Ensure ~/.kube/config server URL is https://127.0.0.1:16443
kubectl cluster-info
```

### Recovering Prometheus, `kube-state-metrics` & Grafana

1. Verify `terraform/` monitoring baseline (`namespace/monitoring`, quotas, limitrange, Prometheus RBAC).
2. Re-apply declarative manifests if needed: `k8s/monitoring/00-rbac-kube-state-metrics.yaml`, `10-prometheus-config.yaml`, `20-prometheus-and-ksm.yaml`, `30-grafana.yaml` (ensure `grafana-admin-secret` exists per Section 10).
3. Restore local port-forwards for KubeDeploy UI & browser access:
   ```powershell
   kubectl port-forward -n monitoring svc/prometheus 9090:9090 --address 127.0.0.1
   kubectl port-forward -n monitoring svc/grafana 3000:3000 --address 127.0.0.1
   ```
4. Restart KubeDeploy `uvicorn` (`127.0.0.1:8000`) if local processes restarted and confirm Prometheus shows `5/5` targets `UP`.

---

## 10. Secret Recovery & Offline Credential Handling

Automated backup archives **never** store:
- `G:\DevOps-Major-Project\.env` (`POSTGRES_PASSWORD`, `SECRET_KEY`, `ENV_ENCRYPTION_KEY`)
- Kubernetes `Secret` objects (`DATABASE_URL`, `JWT_SECRET_KEY`, `INTERNAL_SERVICE_TOKEN`, `grafana-admin-secret`)
- GitHub Actions webhook secrets

**Recovery Protocol:**
1. Retrieve `.env` and service secret values from the operator's offline encrypted password manager / vault.
2. Restore `G:\DevOps-Major-Project\.env` with owner-only NTFS ACL (`icacls .env /inheritance:r /grant:r "<OWNER>:F"`).
3. Re-apply microservice K8s Secrets cleanly via KubeDeploy deployment (using `ENV_ENCRYPTION_KEY`) or `kubectl create secret generic` for `grafana-admin-secret` (never commit Secret YAML).
4. Re-verify `G:\KubeDeploy-Backups` NTFS ACLs remain owner-only (`icacls G:\KubeDeploy-Backups`).

---

## 11. Post-Recovery Validation Checklist

- [ ] `kubectl cluster-info` succeeds via `https://127.0.0.1:16443` (`devops-platform`).
- [ ] All `4` pods in `proj-ecommerce-demo` and all `3` pods in `monitoring` report `1/1 Running`.
- [ ] Both `user-service-db-pvc` and `product-service-db-pvc` report `Bound`.
- [ ] `user-service` & `product-service` `/health` endpoints report expected version (`0.1.2`, or `0.1.1` if rolled back) and `"database":"connected"`.
- [ ] `user-service` & `product-service` `/metrics` expose `http_requests_total` and `http_request_duration_seconds_bucket`.
- [ ] Prometheus (`127.0.0.1:9090/api/v1/targets`) reports `5/5` targets `up` (`kubedeploy-microservices` included).
- [ ] Grafana (`127.0.0.1:3000/api/health`) returns `"database":"ok"`.
- [ ] KubeDeploy backend (`127.0.0.1:8000/health`) is healthy and preserves deployment records `#1`–`#7`.
- [ ] `terraform plan -detailed-exitcode` reports zero drift (`exit code 0`).
