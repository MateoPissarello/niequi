variable "project_name" {
  type        = string
  default     = "nequi"
  description = "Short project prefix for AWS resource naming"
}

variable "environment" {
  type        = string
  default     = "dev"
  description = "Deployment environment name"
}

variable "aws_region" {
  type        = string
  default     = "us-east-2"
  description = "AWS Region assigned to the project"
}

variable "image_tag" {
  type        = string
  default     = "latest"
  description = "Docker image tag in ECR (commit SHA in CI/CD)"
}

variable "desired_count" {
  type        = number
  default     = 2
  description = "Minimum ECS Fargate tasks across 2 AZs"
}

variable "log_retention_days" {
  type        = number
  default     = 14
  description = "CloudWatch Logs retention in days for cost control"
}

variable "budget_limit_usd" {
  type        = string
  default     = "15"
  description = "Monthly AWS Budget alert threshold in USD"
}

variable "max_tx_amount_cop" {
  type        = number
  default     = 2000000
  description = "Fraud Rule 1: max single transaction amount in COP"
}

variable "window_amount_limit_cop" {
  type        = number
  default     = 5000000
  description = "Fraud Rule 2: max cumulative outgoing amount in 60 min (COP)"
}

variable "velocity_max_ops" {
  type        = number
  default     = 5
  description = "Fraud Rule 3: max operations per 60 seconds"
}
