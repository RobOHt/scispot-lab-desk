# Each Lambda gets its own role, with only what it needs.

locals {
  secret_read = { Effect = "Allow", Action = "secretsmanager:GetSecretValue", Resource = aws_secretsmanager_secret.mq.arn }
  # Lambda needs these to listen to RabbitMQ. AWS doesn't allow narrowing the network ones.
  mq_listen = [
    local.secret_read,
    { Effect = "Allow", Action = "mq:DescribeBroker", Resource = aws_mq_broker.rabbit.arn },
    { Effect = "Allow", Resource = "*", Action = [
      "ec2:CreateNetworkInterface", "ec2:DeleteNetworkInterface", "ec2:DescribeNetworkInterfaces",
      "ec2:DescribeSecurityGroups", "ec2:DescribeSubnets", "ec2:DescribeVpcs",
    ] },
  ]
  ai_key       = "/lab-desk/openrouter-key" # put there by hand, so it never ends up in the state file
  ai_key_arn   = "arn:aws:ssm:${var.region}:${local.account}:parameter${local.ai_key}"
  search_write = { Effect = "Allow", Action = ["es:ESHttpGet", "es:ESHttpPut", "es:ESHttpDelete"], Resource = "${aws_opensearch_domain.search.arn}/*" }

  fns = {
    set_up    = { timeout = 60, allow = [local.secret_read, local.search_write] }
    on_upload = { timeout = 30, allow = [local.secret_read] }
    on_files = { timeout = 60, allow = concat(local.mq_listen, [
      { Effect = "Allow", Action = ["s3:GetObject", "s3:GetObjectVersion"], Resource = "${aws_s3_bucket.files.arn}/uploads/*" },
      { Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"], Resource = aws_dynamodb_table.lab.arn },
      { Effect = "Allow", Action = "ssm:GetParameter", Resource = local.ai_key_arn },
    ]) }
    on_row = { timeout = 30, allow = [local.secret_read, {
      Effect   = "Allow"
      Action   = ["dynamodb:GetRecords", "dynamodb:GetShardIterator", "dynamodb:DescribeStream", "dynamodb:ListStreams"]
      Resource = aws_dynamodb_table.lab.stream_arn
    }] }
    api = { timeout = 28, allow = [
      local.secret_read,
      { Effect = "Allow", Action = "es:ESHttpPost", Resource = "${aws_opensearch_domain.search.arn}/rows/_search" },
      { Effect = "Allow", Action = "s3:PutObject", Resource = "${aws_s3_bucket.files.arn}/uploads/*" },
      { Effect = "Allow", Resource = aws_dynamodb_table.lab.arn, Action = [
        "dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem",
        "dynamodb:BatchWriteItem",
      ] },
    ] }
    sweep    = { timeout = 60, allow = [local.secret_read] }
    on_index = { timeout = 60, allow = concat(local.mq_listen, [local.search_write]) }
  }
}

resource "aws_iam_role" "fn" {
  for_each = toset(["set_up", "on_upload", "on_files", "on_row", "on_index", "api", "sweep"])
  name     = "${local.name}-${each.key}"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}
resource "aws_iam_role_policy" "fn" {
  for_each = aws_iam_role.fn
  role     = each.value.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(local.fns[each.key].allow, [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "${aws_cloudwatch_log_group.fn[each.key].arn}:*"
    }])
  })
}
resource "aws_cloudwatch_log_group" "fn" {
  for_each          = aws_iam_role.fn
  name              = "/aws/lambda/${local.name}-${each.key}"
  retention_in_days = 14
}

data "archive_file" "code" {
  type        = "zip"
  source_dir  = "${path.module}/../build/lambda"
  output_path = "${path.module}/../build/lambda.zip"
}
resource "aws_lambda_function" "fn" {
  for_each         = local.fns
  function_name    = "${local.name}-${each.key}"
  role             = aws_iam_role.fn[each.key].arn
  handler          = "handlers.${each.key}"
  runtime          = "python3.13"
  architectures    = ["arm64"]
  memory_size      = 1024
  timeout          = each.value.timeout
  filename         = data.archive_file.code.output_path
  source_code_hash = data.archive_file.code.output_base64sha256
  environment {
    variables = merge(each.key == "api" ? { SITE_SECRET = random_password.site.result } : {}, {
      TABLE      = aws_dynamodb_table.lab.name
      BUCKET     = aws_s3_bucket.files.id
      MQ_URL     = aws_mq_broker.rabbit.instances[0].endpoints[0]
      AI_KEY     = local.ai_key
      MQ_SECRET  = aws_secretsmanager_secret.mq.arn
      SEARCH_URL = "https://${aws_opensearch_domain.search.endpoint}"
    })
  }
  depends_on = [aws_iam_role_policy.fn]
}

# Creates the queues and the search index. Runs again whenever the code changes.
resource "aws_lambda_invocation" "set_up" {
  function_name = aws_lambda_function.fn["set_up"].function_name
  input         = jsonencode({ code = data.archive_file.code.output_base64sha256 })
  depends_on    = [aws_opensearch_domain_policy.search, aws_secretsmanager_secret_version.mq]
}

# File lands in S3 -> on_upload

resource "aws_lambda_permission" "s3" {
  function_name  = aws_lambda_function.fn["on_upload"].function_name
  action         = "lambda:InvokeFunction"
  principal      = "s3.amazonaws.com"
  source_arn     = aws_s3_bucket.files.arn
  source_account = local.account
}
resource "aws_s3_bucket_notification" "files" {
  bucket     = aws_s3_bucket.files.id
  depends_on = [aws_lambda_permission.s3, aws_lambda_invocation.set_up]
  lambda_function {
    lambda_function_arn = aws_lambda_function.fn["on_upload"].arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "uploads/"
  }
}

# RabbitMQ -> on_files and on_index

resource "aws_lambda_event_source_mapping" "queue" {
  for_each         = { files = "on_files", index = "on_index" }
  function_name    = aws_lambda_function.fn[each.value].arn
  event_source_arn = aws_mq_broker.rabbit.arn
  queues           = [each.key]
  batch_size       = each.key == "files" ? 1 : 20
  source_access_configuration {
    type = "BASIC_AUTH"
    uri  = aws_secretsmanager_secret.mq.arn
  }
  source_access_configuration {
    type = "VIRTUAL_HOST"
    uri  = "/"
  }
  depends_on = [aws_lambda_invocation.set_up]
}

# After an outage, messages for search that ran out of tries go back in line.

resource "aws_cloudwatch_event_rule" "sweep" {
  name                = "${local.name}-sweep"
  schedule_expression = "rate(10 minutes)"
}
resource "aws_cloudwatch_event_target" "sweep" {
  rule = aws_cloudwatch_event_rule.sweep.name
  arn  = aws_lambda_function.fn["sweep"].arn
}
resource "aws_lambda_permission" "sweep" {
  function_name = aws_lambda_function.fn["sweep"].function_name
  action        = "lambda:InvokeFunction"
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.sweep.arn
}

# A row changes in DynamoDB -> on_row

resource "aws_lambda_event_source_mapping" "rows" {
  function_name     = aws_lambda_function.fn["on_row"].arn
  event_source_arn  = aws_dynamodb_table.lab.stream_arn
  starting_position = "TRIM_HORIZON"
  batch_size        = 50
  filter_criteria {
    filter {
      pattern = jsonencode({
        dynamodb = { Keys = { sk = { S = [{ prefix = "ROW#" }] } } }
      })
    }
  }
  depends_on = [aws_lambda_invocation.set_up]
}

output "table" { value = aws_dynamodb_table.lab.name }
output "bucket" { value = aws_s3_bucket.files.id }
output "mq_url" { value = aws_mq_broker.rabbit.instances[0].endpoints[0] }
output "mq_secret" { value = aws_secretsmanager_secret.mq.arn }
output "search_url" { value = "https://${aws_opensearch_domain.search.endpoint}" }
