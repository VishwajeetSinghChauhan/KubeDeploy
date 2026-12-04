output "monitoring_namespace" {
  description = "Name of the provisioned monitoring Kubernetes namespace."
  value       = kubernetes_namespace_v1.monitoring.metadata[0].name
}

output "resource_quota_name" {
  description = "ResourceQuota enforcing memory, CPU, and pod bounds in the monitoring namespace."
  value       = kubernetes_resource_quota_v1.monitoring.metadata[0].name
}

output "limit_range_name" {
  description = "LimitRange enforcing default and maximum per-container bounds in monitoring."
  value       = kubernetes_limit_range_v1.monitoring.metadata[0].name
}

output "prometheus_service_account" {
  description = "ServiceAccount created for least-privilege Prometheus scraping."
  value       = kubernetes_service_account_v1.prometheus.metadata[0].name
}

output "prometheus_cluster_role" {
  description = "Least-privilege read-only ClusterRole bound to Prometheus."
  value       = kubernetes_cluster_role_v1.prometheus.metadata[0].name
}

output "prometheus_cluster_role_binding" {
  description = "ClusterRoleBinding associating Prometheus ServiceAccount with its ClusterRole."
  value       = kubernetes_cluster_role_binding_v1.prometheus.metadata[0].name
}
