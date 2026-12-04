locals {
  prometheus_role_name = "${var.monitoring_namespace}-prometheus-reader"
}

resource "kubernetes_namespace_v1" "monitoring" {
  metadata {
    name   = var.monitoring_namespace
    labels = var.common_labels
  }
}

resource "kubernetes_resource_quota_v1" "monitoring" {
  metadata {
    name      = "${var.monitoring_namespace}-quota"
    namespace = kubernetes_namespace_v1.monitoring.metadata[0].name
    labels    = var.common_labels
  }

  spec {
    hard = {
      "pods"                   = tostring(var.quota_pods)
      "requests.cpu"           = var.quota_requests_cpu
      "requests.memory"        = var.quota_requests_memory
      "limits.cpu"             = var.quota_limits_cpu
      "limits.memory"          = var.quota_limits_memory
      "services"               = tostring(var.quota_services)
      "configmaps"             = tostring(var.quota_configmaps)
      "secrets"                = tostring(var.quota_secrets)
      "persistentvolumeclaims" = tostring(var.quota_pvcs)
    }
  }
}

resource "kubernetes_limit_range_v1" "monitoring" {
  metadata {
    name      = "${var.monitoring_namespace}-limits"
    namespace = kubernetes_namespace_v1.monitoring.metadata[0].name
    labels    = var.common_labels
  }

  spec {
    limit {
      type = "Container"

      default = {
        cpu    = var.limit_default_cpu
        memory = var.limit_default_memory
      }

      default_request = {
        cpu    = var.limit_default_request_cpu
        memory = var.limit_default_request_memory
      }

      min = {
        cpu    = var.limit_min_cpu
        memory = var.limit_min_memory
      }

      max = {
        cpu    = var.limit_max_cpu
        memory = var.limit_max_memory
      }
    }
  }
}

resource "kubernetes_service_account_v1" "prometheus" {
  metadata {
    name      = var.prometheus_service_account_name
    namespace = kubernetes_namespace_v1.monitoring.metadata[0].name
    labels    = var.common_labels
  }
}

resource "kubernetes_cluster_role_v1" "prometheus" {
  metadata {
    name   = local.prometheus_role_name
    labels = var.common_labels
  }

  # Least-privilege read-only discovery for Prometheus Kubernetes SD & kubelet/cAdvisor scraping.
  # Deliberately omits nodes/proxy, secrets, and all mutating verbs.
  rule {
    api_groups = [""]
    resources = [
      "nodes",
      "nodes/metrics",
      "services",
      "endpoints",
      "pods",
      "namespaces",
    ]
    verbs = ["get", "list", "watch"]
  }

  rule {
    non_resource_urls = ["/metrics"]
    verbs             = ["get"]
  }
}

resource "kubernetes_cluster_role_binding_v1" "prometheus" {
  metadata {
    name   = "${local.prometheus_role_name}-binding"
    labels = var.common_labels
  }

  role_ref {
    api_group = "rbac.authorization.k8s.io"
    kind      = "ClusterRole"
    name      = kubernetes_cluster_role_v1.prometheus.metadata[0].name
  }

  subject {
    kind      = "ServiceAccount"
    name      = kubernetes_service_account_v1.prometheus.metadata[0].name
    namespace = kubernetes_namespace_v1.monitoring.metadata[0].name
  }
}
