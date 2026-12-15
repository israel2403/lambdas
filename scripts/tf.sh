#!/usr/bin/env bash
# Run Terraform against LocalStack from rocky-1 (the laptop is firewalled away from LocalStack).
# Usage: scripts/tf.sh plan|apply|output|destroy [args...]
# The state lives on rocky-1 in ~/lambdas-tf/terraform/terraform.tfstate (not in Git).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
image=hashicorp/terraform:1.14
ssh rocky "docker image inspect $image >/dev/null 2>&1" || docker save "$image" | ssh rocky 'docker load -q'
# Sync code and the provider lock, never the remote state.
tar -cf - terraform/*.tf terraform/.terraform.lock.hcl functions | ssh rocky 'mkdir -p ~/lambdas-tf && tar -C ~/lambdas-tf -xf -'
ssh -t rocky "cd ~/lambdas-tf/terraform && docker run --rm -u \$(id -u):\$(id -g) -v ~/lambdas-tf:/w -w /w/terraform -e HOME=/tmp $image init -input=false >/dev/null && docker run --rm -it -u \$(id -u):\$(id -g) -v ~/lambdas-tf:/w -w /w/terraform -e HOME=/tmp $image $*"
