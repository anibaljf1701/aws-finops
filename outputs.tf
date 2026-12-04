output "lambda_function_name" {
  description = "Deployed janitor Lambda function name."
  value       = aws_lambda_function.janitor.function_name
}

output "audit_table_name" {
  description = "DynamoDB table used for per-resource audit events and lifetime savings."
  value       = aws_dynamodb_table.audit.name
}

output "schedule_arn" {
  description = "Daily EventBridge Scheduler schedule ARN."
  value       = aws_scheduler_schedule.daily.arn
}