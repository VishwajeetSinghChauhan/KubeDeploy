# KubeDeploy Final Architecture Diagrams

All diagrams reflect the verified live Day 1–6 architecture (`feature/terraform-iac`, commits `1c65bf9` and `b826816`).

---

## 1. Overall System Architecture

```mermaid
flowchart TB
    Browser["User Browser (React + Vite UI :5173)"]
    Backend["KubeDeploy FastAPI Control Plane (Windows :8000)"]
    CtrlDB[("devops-platform-postgres (:5432, devops_postgres_data)")]
    Docker["Docker Desktop Engine (WSL2, G:\\DockerData)"]
    Proxy["kubedeploy-api-proxy (alpine/socat 127.0.0.1:16443 -> :6443)"]
    Backups[("G:\\KubeDeploy-Backups (Off-Repo Snapshots & Checksums)")]

    subgraph KindCluster["kind Cluster: devops-platform (v1.37.0)"]
        subgraph AppNS["Namespace: proj-ecommerce-demo"]
            US["user-service 0.1.2 (1/1 Running :8000 /metrics)"]
            USDB[("user-service-db + PVC 512Mi")]
            PS["product-service 0.1.2 (1/1 Running :8000 /metrics)"]
            PSDB[("product-service-db + PVC 512Mi")]
        end
        subgraph MonNS["Namespace: monitoring (Terraform Baseline)"]
            Prom["Prometheus (:9090, 5/5 UP)"]
            KSM["kube-state-metrics (:8080)"]
            Graf["Grafana 11.3.1 (:3000, 13 Panels)"]
        end
    end

    Browser -->|"HTTP /api/v1/* + JWT"| Backend
    Backend -->|"SQLAlchemy + psycopg"| CtrlDB
    Backend -->|"docker build / kind load"| Docker
    Backend -->|"kubectl / Python K8s Client"| Proxy
    Proxy --> KindCluster
    Backend -->|"Allowlisted PromQL (127.0.0.1:9090)"| Prom
    Browser -->|"Open Grafana (127.0.0.1:3000)"| Graf
    Prom -->|"Scrape /metrics"| US
    Prom -->|"Scrape /metrics"| PS
    Prom --> KSM
    Graf -->|"Datasource: Prometheus"| Prom
    US --> USDB
    PS --> PSDB
    CtrlDB -.->|"pg_dump -Fc"| Backups
    USDB -.->|"pg_dump -Fc"| Backups
    PSDB -.->|"pg_dump -Fc"| Backups
```

---

## 2. GitHub Actions CI & Signed Webhook / CI Sync Workflow

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant GH as GitHub Repo (user-service / product-service)
    participant GHA as GitHub Actions (test -> docker-build)
    participant CD as KubeDeploy Webhook / CI Sync
    participant K8s as kind Cluster (proj-ecommerce-demo)

    Dev->>GH: git push origin main
    GH->>GHA: Trigger workflow ci.yml
    GHA->>GHA: Job 1: pytest (isolated SQLite)
    GHA->>GHA: Job 2: docker buildx (linux/amd64, no push)
    alt Webhook Secrets Configured & Auto-Deploy ON
        GHA->>CD: POST /api/v1/webhooks/github/{id} (X-Hub-Signature-256 + Delivery ID)
        CD->>CD: Verify HMAC-SHA256, replay guard, rate limit, CI gate
        CD->>K8s: Queue WEBHOOK deploy (exact commit_sha)
    else Local Tunnel-Free Mode (Secrets Revoked)
        GHA->>GHA: Skip CD dispatch (exit 0)
        Dev->>CD: POST /api/v1/services/{id}/deploy or /ci-sync
        CD->>K8s: Queue MANUAL deploy / rollback
    end
```

---

## 3. Docker-to-Kubernetes Deployment Pipeline

```mermaid
flowchart LR
    Q["QUEUED"] --> C["CLONING (git clone exact SHA, shell=False)"]
    C --> B["BUILDING (docker build immutable tag <sha>-d<id>)"]
    B --> L["LOADING_IMAGE (kind load docker-image)"]
    L --> D["DEPLOYING (Secret + Deployment + Service + DB/PVC)"]
    D --> V["VERIFYING (Rollout readiness 1/1 & probes)"]
    V --> S["SUCCESS (Update current_image & last_healthy_img)"]

    C -.->|"Git error"| BF["BUILD_FAILED"]
    B -.->|"Build error"| BF
    L -.->|"kind error"| DF["DEPLOY_FAILED"]
    D -.->|"Manifest error"| DF
    V -.->|"Probe timeout"| HF["HEALTH_CHECK_FAILED"]
```

---

## 4. Prometheus & Grafana Monitoring Architecture

```mermaid
flowchart LR
    subgraph Targets["Scraped Targets (15s Interval)"]
        T1["kubedeploy-microservices: user-service & product-service (/metrics)"]
        T2["kube-state-metrics (Deployments, Pods, Restarts)"]
        T3["kubernetes-nodes-cadvisor (CPU & Working Set Memory)"]
        T4["prometheus (Self Health)"]
    end

    Prom["Prometheus Server (alerts.yml: PodNotReady, HighPodRestarts, ControlPlaneDown)"]
    Graf["Grafana 11.3.1 (13-Panel Dashboard: Panels 1-13)"]
    Backend["KubeDeploy /api/v1/monitoring/overview (ALLOWED_PROMQL_QUERIES)"]
    UI["MonitoringView.tsx (Cluster Runtime & Telemetry Table)"]

    T1 --> Prom
    T2 --> Prom
    T3 --> Prom
    T4 --> Prom
    Prom -->|"http://prometheus.monitoring.svc:9090"| Graf
    Prom -->|"port-forward 127.0.0.1:9090"| Backend
    Backend -->|"RBAC-scoped JSON"| UI
```

---

## 5. Backup & Disaster Recovery Architecture

```mermaid
flowchart TB
    Runner["scripts/backup_platform.py (Disk Check + .backup.lock + No Plaintext Creds)"]
    Task["Windows Task Scheduler: KubeDeploy-Daily-Backup (Disabled, Daily 02:00, IgnoreNew)"]

    subgraph Sources["Live Sources"]
        S1["user_service_db (deploy/user-service-db)"]
        S2["product_service_db (deploy/product-service-db)"]
        S3["devops_platform (devops-platform-postgres)"]
        S4["Kubernetes API (Non-Secret YAML + Image Inventory)"]
        S5["Terraform Local Files (terraform.tfstate + .terraform.lock.hcl)"]
    end

    subgraph Dest["G:\\KubeDeploy-Backups (Owner-Only NTFS ACL)"]
        Snap["snapshots/<YYYYMMDD-HHMMSS>/ (12 Verified Files + sha256sums.txt + manifest.json)"]
        Audit["backup-history.jsonl + last_backup_status.json"]
        Ret["Retention Engine (7 Daily / 4 Weekly Safe Pruning)"]
    end

    subgraph Drills["Phase 6D-2 Non-Destructive Verification"]
        D1["Isolated Temp DBs (*_restore_test): pg_restore + parity -> DROP"]
        D2["Terraform Scratch Copy: SHA-256 + offline init + state list"]
    end

    Task -.->|"When explicitly enabled"| Runner
    S1 -->|"pg_dump -Fc + schema.sql"| Runner
    S2 -->|"pg_dump -Fc + schema.sql"| Runner
    S3 -->|"pg_dump -Fc + schema.sql"| Runner
    S4 -->|"Secret kind stripped"| Runner
    S5 -->|"Copy + SHA-256 parity"| Runner
    Runner -->|"pg_restore --list + SHA-256 verify"| Snap
    Runner --> Audit
    Runner --> Ret
    Snap --> D1
    Snap --> D2
```
