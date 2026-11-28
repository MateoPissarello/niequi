locals {
  name_prefix = "${var.project_name}-${var.environment}"
}

module "network" {
  source = "./modules/network"

  project_name = var.project_name
  environment  = var.environment
  aws_region   = var.aws_region
}

module "data" {
  source = "./modules/data"

  project_name = var.project_name
  environment  = var.environment
}

module "security" {
  source = "./modules/security"

  project_name           = var.project_name
  environment            = var.environment
  aws_region             = var.aws_region
  ecr_repository_name    = "${local.name_prefix}-backend"
  log_group_name         = "/ecs/${local.name_prefix}-backend"
  wallets_table_arn      = module.data.wallets_table_arn
  transactions_table_arn = module.data.transactions_table_arn
  idempotency_table_arn  = module.data.idempotency_table_arn
}

module "compute" {
  source = "./modules/compute"

  project_name            = var.project_name
  environment             = var.environment
  aws_region              = var.aws_region
  vpc_id                  = module.network.vpc_id
  public_subnet_ids       = module.network.public_subnet_ids
  private_subnet_ids      = module.network.private_subnet_ids
  alb_security_group_id   = module.network.alb_security_group_id
  ecs_security_group_id   = module.network.ecs_security_group_id
  ecs_execution_role_arn  = module.security.ecs_execution_role_arn
  ecs_task_role_arn       = module.security.ecs_task_role_arn
  origin_verify_secret    = module.security.origin_verify_secret
  log_retention_days      = var.log_retention_days
  image_tag               = var.image_tag
  desired_count           = var.desired_count
  wallets_table_name      = module.data.wallets_table_name
  transactions_table_name = module.data.transactions_table_name
  idempotency_table_name  = module.data.idempotency_table_name
  cognito_issuer          = module.security.cognito_issuer
  cognito_client_id       = module.security.cognito_client_id
  cognito_jwks_json       = module.security.cognito_jwks_json
  max_tx_amount_cop       = var.max_tx_amount_cop
  window_amount_limit_cop = var.window_amount_limit_cop
  velocity_max_ops        = var.velocity_max_ops
}

module "edge" {
  source = "./modules/edge"

  providers = {
    aws           = aws
    aws.us_east_1 = aws.us_east_1
  }

  project_name         = var.project_name
  environment          = var.environment
  alb_dns_name         = module.compute.alb_dns_name
  origin_verify_secret = module.security.origin_verify_secret
  log_retention_days   = var.log_retention_days
}

module "observability" {
  source = "./modules/observability"

  project_name            = var.project_name
  environment             = var.environment
  aws_region              = var.aws_region
  backend_log_group_name  = module.compute.backend_log_group_name
  log_retention_days      = var.log_retention_days
  transactions_stream_arn = module.data.transactions_stream_arn
  alb_arn_suffix          = module.compute.alb_arn_suffix
  ecs_cluster_name        = module.compute.ecs_cluster_name
  ecs_service_name        = module.compute.ecs_service_name
  wallets_table_name      = module.data.wallets_table_name
  lambda_source_file      = "${path.root}/../lambda/fraud_processor.py"
  budget_limit_usd        = var.budget_limit_usd
}
