#!/usr/bin/env bash
# Runs on rocky from a systemd user timer (scripts/systemd/). LocalStack's free licence keeps nothing across
# restarts, so after rocky2 reboots the functions, schedules and queues are gone while terraform.tfstate still
# lists them. When an expected function or schedule is missing, re-apply the code last deployed with tf.sh
# (the copy in ~/lambdas-tf). Prints only resource names, never secrets.
set +x
set -euo pipefail
umask 077
cd "$(dirname "${BASH_SOURCE[0]}")/.."

endpoint=${LOCALSTACK_ENDPOINT:-http://192.168.1.20:4566}
functions=(send-push export-corpus admin-summary)
schedules=(export-corpus-nightly admin-summary-daily)

# LocalStack routes a request by the service named in the signature; it does not check the signature itself.
aws_get() {
    curl -fsS -m 20 "$endpoint$2" \
        -H "Authorization: AWS4-HMAC-SHA256 Credential=test/$(date -u +%Y%m%d)/us-east-1/$1/aws4_request, SignedHeaders=host, Signature=0"
}

if ! curl -fsS -m 10 -o /dev/null "$endpoint/_localstack/health"; then
    echo "LocalStack is not reachable at $endpoint; nothing to do."
    exit 0
fi
present=$(
    aws_get lambda /2015-03-31/functions/ | jq -r '.Functions[].FunctionName'
    aws_get scheduler /schedules | jq -r '.Schedules[].Name'
)
missing=()
for name in "${functions[@]}" "${schedules[@]}"; do
    grep -qxF "$name" <<< "$present" || missing+=("$name")
done
if (( ${#missing[@]} == 0 )); then
    echo 'All Lambdas and schedules are present.'
    exit 0
fi
echo "Missing in LocalStack: ${missing[*]}. Re-applying Terraform."
bash scripts/tf.sh --on-rocky apply -auto-approve -input=false -no-color
