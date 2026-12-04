variable "kubeconfig_path" {
  description = "Path to the local kubeconfig file used to authenticate against the kind cluster."
  type        = string
  default     = "~/.kube/config"
}

variable "kube_context" {
  description = "Kubeconfig context targeting the existing local kind cluster."
  type        = string
  default     = "kind-devops-platform"

  validation {
    condition     = trimspace(var.kube_context) == "kind-devops-platform"
    error_message = "Phase 6A Terraform configuration is strictly scoped to context 'kind-devops-platform'."
  }
}

variable "monitoring_namespace" {
  description = "Isolated Kubernetes namespace dedicated to monitoring components."
  type        = string
  default     = "monitoring"

  validation {
    condition = (
      can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", var.monitoring_namespace)) &&
      !contains(["default", "kube-system", "kube-public", "kube-node-lease", "local-path-storage"], var.monitoring_namespace) &&
      !startswith(var.monitoring_namespace, "proj-")
    )
    error_message = "monitoring_namespace must be a valid Kubernetes name and must never target system or proj-* application namespaces."
  }
}

variable "quota_pods" {
  description = "Maximum number of pods permitted inside the monitoring namespace."
  type        = number
  default     = 6

  validation {
    condition     = var.quota_pods >= 1 && var.quota_pods <= 12
    error_message = "quota_pods must stay between 1 and 12 to protect the 7.441 GiB Docker Desktop VM."
  }
}

variable "quota_requests_cpu" {
  description = "Total CPU requests ceiling for the monitoring namespace."
  type        = string
  default     = "500m"
}

variable "quota_requests_memory" {
  description = "Total memory requests ceiling for the monitoring namespace."
  type        = string
  default     = "512Mi"
}

variable "quota_limits_cpu" {
  description = "Total CPU limits ceiling for the monitoring namespace."
  type        = string
  default     = "1500m"
}

variable "quota_limits_memory" {
  description = "Total memory limits ceiling for the monitoring namespace."
  type        = string
  default     = "1Gi"
}

variable "quota_services" {
  description = "Maximum Services permitted inside the monitoring namespace."
  type        = number
  default     = 4
}

variable "quota_configmaps" {
  description = "Maximum ConfigMaps permitted inside the monitoring namespace."
  type        = number
  default     = 12
}

variable "quota_secrets" {
  description = "Maximum Secrets permitted inside the monitoring namespace."
  type        = number
  default     = 6
}

variable "quota_pvcs" {
  description = "Maximum PersistentVolumeClaims permitted inside the monitoring namespace."
  type        = number
  default     = 2
}

variable "limit_default_request_cpu" {
  description = "LimitRange default container CPU request in monitoring namespace."
  type        = string
  default     = "50m"
}

variable "limit_default_request_memory" {
  description = "LimitRange default container memory request in monitoring namespace."
  type        = string
  default     = "64Mi"
}

variable "limit_default_cpu" {
  description = "LimitRange default container CPU limit in monitoring namespace."
  type        = string
  default     = "200m"
}

variable "limit_default_memory" {
  description = "LimitRange default container memory limit in monitoring namespace."
  type        = string
  default     = "256Mi"
}

variable "limit_min_cpu" {
  description = "LimitRange minimum container CPU bound in monitoring namespace."
  type        = string
  default     = "10m"
}

variable "limit_min_memory" {
  description = "LimitRange minimum container memory bound in monitoring namespace."
  type        = string
  default     = "16Mi"
}

variable "limit_max_cpu" {
  description = "LimitRange maximum container CPU bound in monitoring namespace."
  type        = string
  default     = "500m"
}

variable "limit_max_memory" {
  description = "LimitRange maximum container memory bound in monitoring namespace."
  type        = string
  default     = "512Mi"
}

variable "prometheus_service_account_name" {
  description = "ServiceAccount name used by Prometheus for read-only cluster target discovery."
  type        = string
  default     = "prometheus"

  validation {
    condition     = can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", var.prometheus_service_account_name))
    error_message = "prometheus_service_account_name must be a valid Kubernetes ServiceAccount name."
  }
}

variable "common_labels" {
  description = "Standard Kubernetes ownership and component labels applied to Terraform-managed resources."
  type        = map(string)
  default = {
    "app.kubernetes.io/managed-by" = "terraform"
    "app.kubernetes.io/part-of"    = "kubedeploy"
    "kubedeploy.io/layer"          = "monitoring-infra"
  }
}
