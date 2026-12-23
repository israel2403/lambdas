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

LocalStack's free licence keeps no state, so a restart of rocky2 removes the
functions, schedules and queues. On rocky-1 a systemd user timer runs
`scripts/reapply-lost.sh` five minutes after boot and every ten minutes. When
a function or schedule is missing, it applies the code last copied by
`tf.sh` to `~/lambdas-tf`. Install or update it after `scripts/tf.sh apply`:

```sh
ssh rocky 'mkdir -p ~/.config/systemd/user &&
  cp ~/lambdas-tf/scripts/systemd/lambdas-reapply.* ~/.config/systemd/user/ &&
  systemctl --user daemon-reload &&
  systemctl --user enable --now lambdas-reapply.timer'
ssh rocky 'systemctl --user status lambdas-reapply.service'
```

## publish-kaggle

The nightly Kubernetes job runs `publish_kaggle/publish.py` in its own image.
Build it with `docker build -t publish-kaggle:dev publish_kaggle`. The image
runs as UID/GID 10001 with a read-only root filesystem. Mount a writable
`emptyDir` at `/work` (sized for the staged audio plus compressed archives)
and a read-only Secret volume at `KAGGLE_CONFIG_DIR` (default `/etc/kaggle`).

Set `S3_ENDPOINT`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` using the
corpus-export storage identity, and `KAGGLE_DATASET` to the intended
`owner/dataset-slug`. `BUCKET` defaults to `corpus-releases`.
The mounted Secret must contain either `token` (a named API token from
kaggle.com/settings, preferred: revocable on its own) or a `kaggle.json` file with the legacy
`username` and `key` fields, readable by UID/GID 10001. The pinned
[Kaggle 2.2.5 API](https://github.com/Kaggle/kaggle-api/tree/v2.2.5) can also
authenticate with an API token, but this job uses the mounted legacy
configuration. That authentication reads the file; archive and resumable
upload state use `TMPDIR=/work/tmp`. No credential material is logged.
Store the Secret via the existing secret-management workflow.

The publisher selects the latest dated release with a completion manifest and
uses the sum of its train/dev/test **file counts** (including cleaned copies).
A matching release and count in `corpus-releases/kaggle/state.json` skips all
downloads of dataset files and Kaggle calls. Before any upload, the job
checks column names, email-like values, speaker pseudonyms, split membership,
safe audio paths, hashes and file counts. It uploads only the referenced
audio, sanitized CSV, release counts and bilingual dataset card. Demographic
columns are removed unless `INCLUDE_DEMOGRAPHICS=true`; the proposed licence
is set by `LICENSE` (default `CC-BY-NC-SA-4.0`).

Creation is always private, and an already-public dataset is rejected before
versioning. The state is written only after Kaggle returns an accepted create
or version response; Kaggle acknowledges version creation before processing
finishes, so the recorded version is the next version number. The job never
changes visibility or deletes previous versions.

**Speaker-format prerequisite:** the current corpus-service implementation
generates random UUIDv4 pseudonyms, and the exporter passes them through
unchanged. Identity IDs are also UUIDs. As required by the publication
privacy gate, UUID-shaped speaker values are rejected. Before using this
job with real releases, give corpus pseudonyms a recognizable non-UUID
format and regenerate the exported metadata/audio paths; the gate does
not have access to the private identity mapping.

Run `uv run pytest` to exercise the S3 flow using moto and mock the Kaggle
API without uploading data.
