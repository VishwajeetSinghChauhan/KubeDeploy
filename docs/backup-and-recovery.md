# KubeDeploy Phase 6D Backup & Verification Guide

Phase 6D implements host-driven, verifiable, off-repository backups for KubeDeploy's PostgreSQL databases, non-secret Kubernetes configuration, container image inventory, and Terraform state.

---

## 1. Backup Scope & Security Design

- **Backup Root (Strictly Outside Git):** `G:\KubeDeploy-Backups\`
- **Snapshot Layout:** `G:\KubeDeploy-Backups\snapshots\<YYYYMMDD-HHMMSS>\`
- **Included Components:**
  1. **PostgreSQL 16 Databases:**
     - `user_service_db` (`proj-ecommerce-demo/deploy/user-service-db`)
     - `product_service_db` (`proj-ecommerce-demo/deploy/product-service-db`)
     - `devops_platform` (Docker `devops-platform-postgres`)
     - Each database is exported as both a binary custom-format archive (`db/<name>.dump` via `pg_dump -Fc --no-owner --no-acl`) and a schema-only SQL file (`db/<name>.schema.sql`).
     - Container-local authentication (`PGPASSWORD="$POSTGRES_PASSWORD"`) is used inside each container shell so no plaintext credentials are hardcoded, logged, or passed on host CLI arguments.
  2. **Kubernetes Non-Secret Resources & Image Inventory:**
     - `k8s/proj-ecommerce-demo.yaml` and `k8s/monitoring.yaml` (Namespaces, Deployments, Services, ConfigMaps, PVCs, ResourceQuotas, LimitRanges, ServiceAccounts, Roles, RoleBindings).
     - `k8s/cluster-rbac-storage.yaml` (Prometheus / `kube-state-metrics` ClusterRoles, ClusterRoleBindings, `standard` StorageClass, and app PersistentVolumes).
     - **Kubernetes `Secret` objects are explicitly excluded** from all YAML exports.
     - `k8s/image-inventory.json` records active Deployment images plus preserved `0.1.1` and `0.1.2` tags across host Docker and `kind` containerd.
  3. **Terraform State (`backend "local"`):**
     - Copies `terraform/terraform.tfstate` and `terraform/.terraform.lock.hcl` to `terraform/` inside the snapshot and validates exact source-to-copy SHA-256 parity.
     - Preserves `backend "local"` without executing `terraform apply` or `terraform destroy`.
- **NTFS ACL Protection:** Enforces owner-only Windows permissions (`icacls <path> /inheritance:r /grant:r <OWNER>:(OI)(CI)F`) on the backup root and status files.

---

## 2. Running a Verified Backup

```powershell
cd G:\DevOps-Major-Project
# Preflight-only verification (read-only check of path, disk space, lock, Docker, Kubernetes):
.\backend\venv\Scripts\python.exe .\scripts\backup_platform.py --preflight-only

# Execute full backup snapshot:
.\backend\venv\Scripts\python.exe .\scripts\backup_platform.py
```

Optional flags:

- `--backup-root <PATH>`: Override destination root (must be absolute, non-drive-root, and strictly outside `G:\DevOps-Major-Project`).
- `--keep-daily <N>`: Number of newest daily snapshots to keep (default `7`).
- `--keep-weekly <N>`: Number of distinct ISO week anchor snapshots to keep (default `4`).
- `--min-free-mb <N>`: Minimum free disk space required before backup begins (default `512`).
- `--preflight-only`: Verify paths, disk space, lock absence, Docker, and Kubernetes without creating backups.

### Scheduled Backup Task (Created Disabled)

```powershell
# Registers 'KubeDeploy-Daily-Backup' in Disabled state (Daily 02:00, IgnoreNew overlap guard):
.\backend\venv\Scripts\python.exe .\scripts\register_backup_task.py
```

See [disaster-recovery-runbook.md](file:///G:/DevOps-Major-Project/docs/disaster-recovery-runbook.md) for full restoration workflows and measured RTOs.

---

## 3. Output Directory Structure

```text
G:\KubeDeploy-Backups\
├── backup-history.jsonl                  # Append-only JSONL run log
├── last_backup_status.json               # Latest run summary (SUCCESS / FAILED)
└── snapshots\
    └── <YYYYMMDD-HHMMSS>\
        ├── db\
        │   ├── user_service_db.dump      # PostgreSQL -Fc custom archive
        │   ├── user_service_db.schema.sql
        │   ├── product_service_db.dump
        │   ├── product_service_db.schema.sql
        │   ├── devops_platform.dump
        │   └── devops_platform.schema.sql
        ├── k8s\
        │   ├── proj-ecommerce-demo.yaml  # Secret payloads excluded
        │   ├── monitoring.yaml           # Secret payloads excluded
        │   ├── cluster-rbac-storage.yaml
        │   └── image-inventory.json      # 0.1.1 & 0.1.2 tags + digests
        ├── terraform\
        │   ├── terraform.tfstate
        │   └── .terraform.lock.hcl
        ├── sha256sums.txt                # Verified SHA-256 digests
        └── manifest.json                 # Complete run metadata & validation summary
```

---

## 4. Verification Criteria Before `SUCCESS`

A run marks `manifest.json` and `last_backup_status.json` as `SUCCESS` only if all checks pass:

1. `pg_dump -Fc` and `pg_dump --schema-only` exit `0` for all three databases and custom archives start with `PGDMP`.
2. `pg_restore --list` succeeds for every `.dump` file with non-empty TOC entries.
3. Kubernetes non-secret exports succeed and contain zero `kind: Secret` documents.
4. Terraform state and lock file copies match live source SHA-256 hashes.
5. All files in `sha256sums.txt` pass post-write SHA-256 verification.
