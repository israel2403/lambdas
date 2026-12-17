variable "region" {
  type    = string
  default = "us-east-1"
}

variable "localstack_endpoint" {
  description = "LocalStack edge URL as seen from where Terraform runs (rocky-1 or a pod)."
  type        = string
  default     = "http://192.168.1.20:4566"
}

variable "time_zone" {
  type    = string
  default = "America/Mexico_City"
}

variable "summary_sender" {
  description = "SES identity for the admin summary (LocalStack only stores the messages)."
  type        = string
  default     = "resumen@nahuatl-corpus.local"
}

variable "s3_endpoint" {
  description = "The real object store (phase 4.0), reached from the Lambda containers through cluster DNS."
  type        = string
  default     = "http://storage-filer.storage.svc.cluster.local:8333"
}

variable "corpus_api" {
  type    = string
  default = "http://corpus-service.corpus.svc.cluster.local:8080"
}

variable "service_email" {
  type      = string
  sensitive = true
}

variable "service_password" {
  type      = string
  sensitive = true
}

variable "s3_access_key" {
  type      = string
  sensitive = true
}

variable "s3_secret_key" {
  type      = string
  sensitive = true
}

variable "summary_recipients" {
  type      = string
  sensitive = true
}

variable "identity_api" {
  type    = string
  default = "http://identity-service.identity-staging.svc.cluster.local"
}

variable "goals_api" {
  type    = string
  default = "http://goals-service.goals.svc.cluster.local"
}

variable "fcm_project_id" {
  type    = string
  default = ""
}

variable "fcm_credentials" {
  type      = string
  sensitive = true
  default   = ""
}

variable "ses_endpoint" {
  description = "Optional SES endpoint override. The Lambda SDK otherwise uses its runtime configuration."
  type        = string
  default     = ""
}
