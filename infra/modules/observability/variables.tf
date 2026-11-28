variable "project_name" {
  type = string
}

variable "environment" {
  type = string
}

variable "aws_region" {
  type = string
}

variable "backend_log_group_name" {
  type = string
}

variable "log_retention_days" {
  type    = number
  default = 14
}

variable "transactions_stream_arn" {
  type = string
}

variable "alb_arn_suffix" {
  type = string
}

variable "ecs_cluster_name" {
  type = string
}

variable "ecs_service_name" {
  type = string
}

variable "wallets_table_name" {
  type = string
}

variable "lambda_source_file" {
  type = string
}

variable "budget_limit_usd" {
  type    = string
  default = "15"
}
