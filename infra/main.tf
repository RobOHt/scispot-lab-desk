terraform {
  required_version = ">= 1.8"
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 6.0" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
  }
}

variable "region" { default = "us-east-1" }
variable "alert_email" { type = string }
variable "mq_instance" { default = "mq.m7g.medium" }
variable "mq_version" { default = "4.3" }

provider "aws" {
  region = var.region
  default_tags { tags = { project = "lab-desk" } }
}

data "aws_caller_identity" "me" {}
locals {
  name    = "lab-desk"
  account = data.aws_caller_identity.me.account_id
}

# Money: an email when spending or the forecast passes these amounts, before free credit is taken off.
resource "aws_budgets_budget" "spend" {
  name         = local.name
  budget_type  = "COST"
  limit_amount = "50"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"
  cost_types { include_credit = false }
  dynamic "notification" {
    for_each = { 20 = "ACTUAL", 50 = "ACTUAL", 100 = "ACTUAL" }
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.key
      threshold_type             = "PERCENTAGE"
      notification_type          = notification.value
      subscriber_email_addresses = [var.alert_email]
    }
  }
}

# S3: the files machines produce

resource "aws_s3_bucket" "files" {
  bucket        = "${local.name}-files-${local.account}"
  force_destroy = true
}
resource "aws_s3_bucket_public_access_block" "files" {
  bucket                  = aws_s3_bucket.files.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}
resource "aws_s3_bucket_versioning" "files" {
  bucket = aws_s3_bucket.files.id
  versioning_configuration { status = "Enabled" }
}
resource "aws_s3_bucket_lifecycle_configuration" "files" {
  bucket     = aws_s3_bucket.files.id
  depends_on = [aws_s3_bucket_versioning.files]
  rule {
    id     = "forget"
    status = "Enabled"
    filter {}
    expiration { days = 7 }
    noncurrent_version_expiration { noncurrent_days = 1 }
  }
}

# Browsers put files straight into the bucket, with a form the API signs for one file.
resource "aws_s3_bucket_cors_configuration" "files" {
  bucket = aws_s3_bucket.files.id
  cors_rule {
    allowed_methods = ["POST"]
    allowed_origins = ["https://${aws_cloudfront_distribution.site.domain_name}"]
    allowed_headers = ["*"]
  }
}

# DynamoDB: the records

resource "aws_dynamodb_table" "lab" {
  name             = local.name
  billing_mode     = "PAY_PER_REQUEST"
  hash_key         = "pk"
  range_key        = "sk"
  stream_enabled   = true
  stream_view_type = "NEW_IMAGE"
  attribute {
    name = "pk"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }
  ttl {
    attribute_name = "expires"
    enabled        = true
  }
  point_in_time_recovery { enabled = true }
}

# RabbitMQ. It has a public address, so the Lambdas need no private network (that would add about
# $32 a month). TLS only, with a long random password.

resource "random_password" "mq" {
  length  = 40
  special = false
}
resource "aws_mq_broker" "rabbit" {
  broker_name                = local.name
  engine_type                = "RabbitMQ"
  engine_version             = var.mq_version
  host_instance_type         = var.mq_instance
  deployment_mode            = "SINGLE_INSTANCE"
  publicly_accessible        = true
  auto_minor_version_upgrade = true
  apply_immediately          = true
  user {
    username = "labdesk"
    password = random_password.mq.result
  }
}
resource "aws_secretsmanager_secret" "mq" {
  name                    = "${local.name}/rabbitmq"
  recovery_window_in_days = 0
}
resource "aws_secretsmanager_secret_version" "mq" {
  secret_id     = aws_secretsmanager_secret.mq.id
  secret_string = jsonencode({ username = "labdesk", password = random_password.mq.result })
}

# OpenSearch, Amazon's version of Elasticsearch. Only our Lambdas may call it.

resource "aws_opensearch_domain" "search" {
  domain_name    = local.name
  engine_version = "OpenSearch_2.19"
  cluster_config {
    instance_type  = "t3.small.search"
    instance_count = 1
  }
  ebs_options {
    ebs_enabled = true
    volume_type = "gp3"
    volume_size = 10
  }
  encrypt_at_rest { enabled = true }
  node_to_node_encryption { enabled = true }
  domain_endpoint_options {
    enforce_https       = true
    tls_security_policy = "Policy-Min-TLS-1-2-PFS-2023-10"
  }
}
resource "aws_opensearch_domain_policy" "search" {
  domain_name = aws_opensearch_domain.search.domain_name
  access_policies = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Allow"
        Principal = { AWS = [for f in ["set_up", "on_index"] : aws_iam_role.fn[f].arn] }
        Action    = ["es:ESHttpGet", "es:ESHttpPut", "es:ESHttpDelete"]
        Resource  = "${aws_opensearch_domain.search.arn}/*"
      },
      { # The Lambda the public can reach may search, and nothing else.
        Effect    = "Allow"
        Principal = { AWS = aws_iam_role.fn["api"].arn }
        Action    = "es:ESHttpPost"
        Resource  = "${aws_opensearch_domain.search.arn}/rows/_search"
      },
    ]
  })
}
