output "delivery_queue_url" { value = aws_sqs_queue.delivery.url }
output "delivery_dlq_url" { value = aws_sqs_queue.delivery_dlq.url }
output "functions" { value = { for k, f in aws_lambda_function.function : k => f.arn } }
output "schedules" { value = { for k, s in aws_scheduler_schedule.schedule : k => s.schedule_expression } }
