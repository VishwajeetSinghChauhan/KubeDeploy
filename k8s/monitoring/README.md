# KubeDeploy Lean Kubernetes Monitoring Stack (`monitoring` namespace)

Static Kubernetes manifests deployed inside the Terraform-managed `monitoring` namespace.
Designed for the 7.441 GiB Docker Desktop VM (zero Helm, ~272Mi total requests / ~544Mi total limits).

## Components

1. `00-rbac-kube-state-metrics.yaml`: Dedicated read-only `ServiceAccount` (`kube-state-metrics`) and `ClusterRole` (`list`/`watch` only, no `secrets`).
2. `10-prometheus-config.yaml`: Prometheus scrape config (`prometheus`, `kube-state-metrics`, direct kubelet `/metrics/cadvisor`) and alert rules (`PodNotReady`, `HighPodRestarts`, `ControlPlaneDown`).
3. `20-prometheus-and-ksm.yaml`: Non-root Deployments and `ClusterIP` Services for Prometheus (`24h` / `512MB` bounded retention) and `kube-state-metrics`.
4. `30-grafana.yaml`: Non-root Grafana Deployment (`ClusterIP` only) with provisioned Prometheus datasource and `KubeDeploy Cluster & Microservices Overview` dashboard.

## Grafana Secret Prerequisite

Grafana credentials are **never hardcoded in Git**. Create the Kubernetes Secret locally before applying `30-grafana.yaml`:

```powershell
kubectl --context kind-devops-platform -n monitoring create secret generic grafana-admin `
  --from-literal=admin-user=kubedeploy_admin `
  --from-literal=admin-password='<STRONG_RANDOM_PASSWORD>'
```

## Local Access (Port-Forward Only)

```powershell
kubectl --context kind-devops-platform -n monitoring port-forward svc/prometheus 9090:9090
kubectl --context kind-devops-platform -n monitoring port-forward svc/grafana 3000:3000
```
