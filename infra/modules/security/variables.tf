variable "project_name" {
  type = string
}

variable "environment" {
  type = string
}

variable "aws_region" {
  type = string
}

variable "ecr_repository_name" {
  type = string
}

variable "log_group_name" {
  type = string
}

variable "wallets_table_arn" {
  type = string
}

variable "transactions_table_arn" {
  type = string
}

variable "idempotency_table_arn" {
  type = string
}
