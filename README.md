# lambdas

Python 3.13 Lambdas for the Náhuatl corpus platform, run in **LocalStack** on rocky2 (phase 6), and the
Terraform that creates their AWS resources. The same Terraform targets real AWS by removing the LocalStack
endpoints and fake credentials in `terraform/providers.tf`.

| Function | Trigger | Does (phase 6.2) |
|---|---|---|
| `send-push` | SQS `notifications-delivery` (DLQ after 5 receives) | Delivers a push (FCM, phase 5b) for notification-service |
| `export-corpus` | EventBridge Scheduler, 02:00 America/Mexico_City | Freezes a corpus release and copies its takes to `corpus-releases/` |
| `admin-summary` | EventBridge Scheduler, 08:00 America/Mexico_City | Emails the daily admin summary (A1) through SES |

Today the handlers are stubs that log a count and return; phase 6.2 adds the behaviour and moto tests.

## Where things run

- LocalStack: Podman on rocky2, `http://192.168.1.20:4566` (rocky-1 and pods only; see the infrastructure
  README, "LocalStack (phase 6)"). The laptop cannot reach it, so Terraform runs on rocky-1 in the official
  container (`scripts/tf.sh`).
- The Lambdas reach in-cluster services by name through CoreDNS: S3 at
  `http://storage-filer.storage.svc.cluster.local:8333` (`S3_ENDPOINT`), corpus-service (`CORPUS_API`).
  Their S3 credentials will come from the storage identities (phase 6.2), never from this repository.

## Commands

```sh
uv run --with pytest --python 3.13 pytest -q tests     # unit tests
scripts/tf.sh plan                                     # on rocky-1, against LocalStack
scripts/tf.sh apply
scripts/tf.sh output
```

Rule: functions log ids and counts only, never message bodies, tokens or personal data.
