output "dashboard_url" {
  description = "Open this in your browser."
  value       = local.site_url
}

output "api_url" {
  description = "Pass this to scripts/load_test.py."
  value       = aws_apigatewayv2_api.http.api_endpoint
}

output "worker_function" {
  description = "Pass this to scripts/load_test.py to change concurrency between runs."
  value       = aws_lambda_function.this["worker"].function_name
}

output "metrics_url" {
  description = "CloudWatch dashboard."
  value       = "https://${var.region}.console.aws.amazon.com/cloudwatch/home?region=${var.region}#dashboards/dashboard/${var.project}"
}
