#!/usr/bin/env bash
# Terraform state stays on rocky-1 in ~/lambdas-tf/terraform/.
set +x
set -euo pipefail
umask 077
cd "$(dirname "${BASH_SOURCE[0]}")/.."
image=hashicorp/terraform:1.14
if [[ ${1:-} != --on-rocky ]]; then
    if [[ $# == 0 ]]; then
        printf 'Usage: %s plan|apply|output|destroy|validate [args...]\n' "$0" >&2
        exit 2
    fi
    ssh rocky "docker image inspect $image >/dev/null 2>&1" || docker save "$image" | ssh rocky 'docker load -q'
    tar -cf - terraform/*.tf terraform/.terraform.lock.hcl functions scripts/tf.sh |
        ssh rocky 'mkdir -p ~/lambdas-tf && tar -C ~/lambdas-tf -xf -'
    printf -v remote_args ' %q' "$@"
    ssh -t rocky "cd ~/lambdas-tf && bash scripts/tf.sh --on-rocky$remote_args"
    exit
fi
shift
action=${1:-}
if [[ -z $action ]]; then
    printf 'Usage: %s plan|apply|output|destroy|validate [args...]\n' "$0" >&2
    exit 2
fi

vars=()
if [[ $action == plan || $action == apply || $action == destroy ]]; then
    kubectl() { sudo -n /usr/local/bin/k3s kubectl "$@"; }
    secret_key() {
        local namespace=$1 secret=$2 key=$3 value
        if ! value=$(kubectl -n "$namespace" get secret "$secret" -o "jsonpath={.data.$key}" 2>/dev/null | base64 -d) ||
            [[ -z $value ]]; then
            printf 'Missing Secret %s/%s or its %s key.\n' "$namespace" "$secret" "$key" >&2
            return 1
        fi
        printf '%s' "$value"
    }

    TF_VAR_service_email=$(secret_key lambdas lambda-service-account email)
    TF_VAR_service_password=$(secret_key lambdas lambda-service-account password)
    TF_VAR_s3_access_key=$(secret_key storage s3-corpus-export accessKey)
    TF_VAR_s3_secret_key=$(secret_key storage s3-corpus-export secretKey)
    TF_VAR_summary_recipients=${TF_VAR_summary_recipients:-$(secret_key lambdas lambda-service-account summaryRecipients)}
    TF_VAR_fcm_credentials=$(secret_key lambdas fcm-service-account 'credentials\.json')
    export TF_VAR_fcm_credentials
    export TF_VAR_service_email TF_VAR_service_password TF_VAR_s3_access_key TF_VAR_s3_secret_key TF_VAR_summary_recipients
    vars=(-e TF_VAR_service_email -e TF_VAR_service_password -e TF_VAR_s3_access_key
        -e TF_VAR_s3_secret_key -e TF_VAR_summary_recipients -e TF_VAR_fcm_credentials)
fi

run=(docker run --rm -u "$(id -u):$(id -g)" -v "$PWD:/w" -w /w/terraform -e HOME=/tmp)
mkdir -p terraform/build
"${run[@]}" "$image" init -input=false >/dev/null
terminal=()
if [[ -t 0 && -t 1 ]]; then terminal=(-it); fi
"${run[@]}" "${terminal[@]}" "${vars[@]}" "$image" "$@"
