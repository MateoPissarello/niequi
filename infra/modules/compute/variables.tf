variable "project_name" {
  type = string
}

variable "environment" {
  type = string
}

variable "aws_region" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "public_subnet_ids" {
  type = list(string)
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "alb_security_group_id" {
  type = string
}

variable "ecs_security_group_id" {
  type = string
}

variable "ecs_execution_role_arn" {
  type = string
}

variable "ecs_task_role_arn" {
  type = string
}

variable "origin_verify_secret" {
  type      = string
  sensitive = true
}

variable "log_retention_days" {
  type    = number
  default = 14
}

variable "image_tag" {
  type    = string
  default = "latest"
}

variable "app_port" {
  type    = number
  default = 8000
}

variable "desired_count" {
  type    = number
  default = 2
}

variable "wallets_table_name" {
  type = string
}

variable "transactions_table_name" {
  type = string
}

variable "idempotency_table_name" {
  type = string
}

variable "cognito_issuer" {
  type = string
}

variable "cognito_client_id" {
  type = string
}

variable "cognito_jwks_json" {
  type = string
}

variable "max_tx_amount_cop" {
  type    = number
  default = 2000000
}

variable "window_amount_limit_cop" {
  type    = number
  default = 5000000
}

variable "velocity_max_ops" {
  type    = number
  default = 5
}
