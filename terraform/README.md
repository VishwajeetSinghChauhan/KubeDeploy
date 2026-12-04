# KubeDeploy Monitoring Infrastructure (Terraform)

Declarative, minimal Infrastructure as Code (IaC) provisioning the isolated `monitoring` namespace baseline on the existing local `kind-devops-platform` cluster.

## Scope & Preservation

- **Managed Resources:**
  - `kubernetes_namespace_v1.monitoring` (`monitoring` namespace)
  - `kubernetes_resource_quota_v1.monitoring` (strict CPU/memory/pod ceiling protecting the 7.441 GiB Docker Desktop VM)
  - `kubernetes_limit_range_v1.monitoring` (default and bounded per-container CPU/memory requests and limits)
  - `kubernetes_service_account_v1.prometheus`
  - `kubernetes_cluster_role_v1.prometheus` (read-only discovery for `nodes`, `nodes/metrics`, `nodes/proxy`, `services`, `endpoints`, `pods`, `namespaces`, and `/metrics`; **no `secrets` access and no mutating verbs**)
  - `kubernetes_cluster_role_binding_v1.prometheus`
- **Explicitly Untouched:**
  - `kind` cluster `devops-platform` lifecycle
  - Application namespace `proj-ecommerce-demo`, existing microservice Deployments/Pods, PostgreSQL databases, and PVCs
  - Phase 6B monitoring workloads (Prometheus/Grafana pods are deployed separately after Phase 6A)

## Provider Authentication & `kind` Kubeconfig

The `kubernetes` provider authenticates locally using your host `kubeconfig`:

- `kubeconfig_path` defaults to `~/.kube/config` (resolved via `pathexpand()`).
- `kube_context` defaults to `"kind-devops-platform"` and is validated so it only targets the intended local `kind` cluster.
- `kind export kubeconfig --name devops-platform` populates `~/.kube/config` with client TLS certificates (`client-certificate-data`, `client-key-data`) and cluster CA data for the `kind-devops-platform` control plane container.
- Never commit `~/.kube/config` or custom `.tfvars` files containing tokens or credentials.

## Local State & Git Hygiene

- State is stored locally in `terraform/terraform.tfstate` via explicit `backend "local"`.
- Root `.gitignore` excludes `.terraform/`, `*.tfstate`, `*.tfstate.*`, and `*.tfplan`.

## Standard Workflow

```powershell
cd G:\DevOps-Major-Project\terraform
terraform fmt -check
terraform init
terraform validate
terraform plan
terraform apply
terraform plan   # Confirm zero infrastructure drift
```
