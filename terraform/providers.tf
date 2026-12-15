terraform {
  required_version = ">= 1.9"
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 6.0" }
    archive = { source = "hashicorp/archive", version = "~> 2.7" }
  }
}

# LocalStack today. Against real AWS, drop the endpoints/skip_* settings and the fake credentials.
provider "aws" {
  region                      = var.region
  access_key                  = "test"
  secret_key                  = "test"
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true

  endpoints {
    iam       = var.localstack_endpoint
    lambda    = var.localstack_endpoint
    logs      = var.localstack_endpoint
    scheduler = var.localstack_endpoint
    ses       = var.localstack_endpoint
    sqs       = var.localstack_endpoint
    sts       = var.localstack_endpoint
  }
}
