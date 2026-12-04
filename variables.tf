variable "aws_region" {
  description = "AWS region where the janitor runs."
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Prefix used for created resource names."
  type        = string
  default     = "finops-cloud-janitor"
}

variable "environment" {
  description = "Deployment environment label."
  type        = string
  default     = "shared"
}

variable "schedule_expression" {
  description = "EventBridge Scheduler expression for the daily run."
  type        = string
  default     = "cron(0 23 * * ? *)"
}

variable "schedule_timezone" {
  description = "IANA timezone used by EventBridge Scheduler."
  type        = string
  default     = "UTC"
}

variable "schedule_enabled" {
  description = "Whether the daily schedule is enabled."
  type        = bool
  default     = true
}

variable "dry_run" {
  description = "When true, report eligible resources without deleting or releasing them."
  type        = bool
  default     = true
}

variable "opt_out_tag_key" {
  description = "Tag key that excludes a resource when its value matches opt_out_tag_value."
  type        = string
  default     = "CloudJanitor"
}

variable "opt_out_tag_value" {
  description = "Tag value that opts a resource out of cleanup."
  type        = string
  default     = "true"
}

variable "unattached_volume_min_age_days" {
  description = "Minimum age in days for an available EBS volume to be considered. Uses CreateTime as an approximation, not its detach time."
  type        = number
  default     = 30

  validation {
    condition     = var.unattached_volume_min_age_days >= 1
    error_message = "unattached_volume_min_age_days must be at least 1."
  }
}

variable "snapshot_retention_days" {
  description = "Snapshots older than this number of days are considered for cleanup."
  type        = number
  default     = 30

  validation {
    condition     = var.snapshot_retention_days >= 1
    error_message = "snapshot_retention_days must be at least 1."
  }
}

variable "audit_ttl_days" {
  description = "Retention period for per-resource audit events."
  type        = number
  default     = 90
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention in days."
  type        = number
  default     = 90
}

variable "smtp_secret_arn" {
  description = "ARN of a pre-created Secrets Manager secret containing JSON keys username and password."
  type        = string
}

variable "smtp_host" {
  description = "SMTP server hostname."
  type        = string
}

variable "smtp_port" {
  description = "SMTP server port, commonly 587 for STARTTLS or 465 for implicit TLS."
  type        = number
  default     = 587
}

variable "smtp_use_starttls" {
  description = "Use STARTTLS before authentication. Must be true except for implicit TLS on port 465, where it must be false."
  type        = bool
  default     = true
}

variable "smtp_from" {
  description = "Sender address used in the executive report."
  type        = string
}

variable "smtp_recipients" {
  description = "Executive report recipient addresses."
  type        = list(string)
}

variable "monthly_ebs_volume_usd_per_gb" {
  description = "Regional price estimate in USD per GB-month for EBS volumes."
  type        = number
  default     = 0.08
}

variable "monthly_ebs_snapshot_usd_per_gb" {
  description = "Regional price estimate in USD per GB-month for EBS snapshots."
  type        = number
  default     = 0.05
}

variable "monthly_elastic_ip_usd" {
  description = "Estimated monthly USD cost for one unassociated public IPv4 address."
  type        = number
  default     = 3.60
}

variable "tags" {
  description = "Additional tags applied to infrastructure resources."
  type        = map(string)
  default     = {}
}