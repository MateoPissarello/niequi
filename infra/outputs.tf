output "cloudfront_url" {
  description = "Primary HTTPS URL for Nequi SPA and /api/*"
  value       = module.edge.cloudfront_url
}

output "cloudfront_distribution_id" {
  value = module.edge.cloudfront_distribution_id
}

output "frontend_bucket_name" {
  value = module.edge.frontend_bucket_name
}

output "ecr_repository_url" {
  value = module.compute.ecr_repository_url
}

output "alb_dns_name" {
  value = module.compute.alb_dns_name
}

output "cognito_user_pool_id" {
  value = module.security.cognito_user_pool_id
}

output "cognito_client_id" {
  value = module.security.cognito_client_id
}

output "cloudwatch_dashboard_name" {
  value = module.observability.dashboard_name
}

output "fraud_sns_topic_arn" {
  value = module.observability.fraud_sns_topic_arn
}

output "fraud_dlq_url" {
  value = module.observability.fraud_dlq_url
}
