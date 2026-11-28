output "audit_bucket_name" {
  value = aws_s3_bucket.audit.id
}

output "fraud_sns_topic_arn" {
  value = aws_sns_topic.fraud_alerts.arn
}

output "fraud_dlq_url" {
  value = aws_sqs_queue.fraud_dlq.url
}

output "dashboard_name" {
  value = aws_cloudwatch_dashboard.nequi.dashboard_name
}
