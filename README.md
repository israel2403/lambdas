# Náhuatl corpus Lambdas

| Function | Trigger | Behavior |
|---|---|---|
| `send-push` | SQS `notifications-delivery`, batches of 10 | Sends Android data messages via FCM HTTP v1. Invalid device tokens are acknowledged. Other failures are retried independently and move to the DLQ after five receives. |
| `export-corpus` | 02:00 America/Mexico_City | Freezes the day's corpus release and publishes its audio, CSV, and completion manifest. |
| `admin-summary` | 08:00 America/Mexico_City | Emails C3 contributor and S2 specialist cases through SES. Empty summaries produce a log entry. |

The exporter uses `YYYY.MM.DD` in the schedule's time zone or an explicit
`release` from the event. It reuses existing releases and verifies their frozen
membership before writing. A release with unavailable frozen entries fails
instead of publishing a partial dataset. A SHA-256 bucket of the speaker
pseudonym assigns the train, dev, or test split. Cleaned copies, when present,
use a separate `_cleaned.wav` filename in the same split. Metadata includes each
exported audio file. Existing destination objects of the same size are reused.
`manifest.json` is the release's completion marker.

Terraform sets `FCM_PROJECT_ID` to `nahuatl-corpus`. The server-side wrapper
reads `FCM_CREDENTIALS` from `lambdas/fcm-service-account` using the
`credentials.json` key. Delivery requests contain the registered Android token.
The RS256 signer uses the Linux Lambda runtime's OpenSSL 3 library via the
Python standard library.

## Configuration and checks

The two scheduled functions authenticate to identity-service with the service
account used by the Lambdas. It needs ADMIN for the current corpus release and
goals summary endpoints. Export uses the `corpus-export` S3 identity. The
summary uses the configured SES sender and comma-separated recipients.

`scripts/tf.sh` runs Terraform on rocky-1. It loads `email`, `password`, and
`summaryRecipients` from `lambdas/lambda-service-account` and the storage keys
from `storage/s3-corpus-export`. Terraform variables and container environment
carry those values. Keep the Terraform state on rocky-1 because it contains
the function configuration. Terraform packages `functions/common/` into
each handler archive. The functions log JSON with request IDs and operational
counts or delivery IDs.

```sh
uv run pytest
scripts/tf.sh plan
```

Terraform targets LocalStack. The functions use the in-cluster identity,
goals, corpus, and SeaweedFS service endpoints. `SES_ENDPOINT` can override
the Lambda runtime's SES endpoint.
