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
