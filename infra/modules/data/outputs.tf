output "wallets_table_name" {
  value = aws_dynamodb_table.wallets.name
}

output "wallets_table_arn" {
  value = aws_dynamodb_table.wallets.arn
}

output "transactions_table_name" {
  value = aws_dynamodb_table.transactions.name
}

output "transactions_table_arn" {
  value = aws_dynamodb_table.transactions.arn
}

output "transactions_stream_arn" {
  value = aws_dynamodb_table.transactions.stream_arn
}

output "idempotency_table_name" {
  value = aws_dynamodb_table.idempotency.name
}

output "idempotency_table_arn" {
  value = aws_dynamodb_table.idempotency.arn
}
