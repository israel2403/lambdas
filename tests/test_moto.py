import csv
import io
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from admin_summary.handler import email_summary
from common.runtime import HttpStatus
from export_corpus.handler import export, public_speaker, speaker_split
from send_push import handler as push


class Corpus:
    base = "https://corpus.example.invalid"

    def __init__(self, entries):
        self.entries = entries
        self.release = None
        self.reused = False

    def request(self, path, *, data=None):
        if data is not None:
            if self.release is not None:
                raise HttpStatus(409)
            self.release = data["id"]
        else:
            assert path.endswith("/releases/" + self.release)
            self.reused = True
        return {"data": {"attributes": {"entryIds": [entry["id"] for entry in self.entries],
                                        "entryCount": len(self.entries)}}}

    def pages(self, path, query):
        assert query == {"filter[release]": self.release}
        yield from self.entries


@moto.mock_aws
def test_export_reuses_release_copies_once_and_publishes_manifest_last():
    s3 = boto3.client("s3", region_name="us-east-1")
    for bucket in ("recordings", "cleaned", "corpus-releases"):
        s3.create_bucket(Bucket=bucket)
    s3.put_object(Bucket="recordings", Key="original/aa/bb/a.wav", Body=b"original")
    s3.put_object(Bucket="cleaned", Key="clean/a.wav", Body=b"clean")
    speaker = str(uuid4())

    def entry(entry_id, cleaned):
        return {"id": entry_id, "attributes": {"speaker": {"pseudoId": speaker}, "variant": "ver",
                 "category": "naturaleza", "kind": "WORD", "text": {"original": "atl", "spanish": "agua"},
                 "provenance": {"source": "recorded"}, "takes": [{"number": 1, "style": "NORMAL",
                 "durationMs": 100, "audio": {"uri": "s3://recordings/original/aa/bb/a.wav", "sha256": "a"},
                 "cleaned": {"uri": "s3://cleaned/" + cleaned, "sha256": "b"}}]}}

    corpus = Corpus([entry("entry-a", "clean/a.wav"), entry("entry-b", "missing.wav")])
    written = []

    def note(**kwargs):
        written.append(kwargs["params"]["Key"])

    s3.meta.events.register("before-parameter-build.s3.PutObject", note)
    now = datetime(2026, 12, 15, tzinfo=UTC)
    assert export(corpus, s3, "2026.12.15", now)["copied"] == 3
    assert written[-2:] == ["2026.12.15/metadata.csv", "2026.12.15/manifest.json"]
    assert export(corpus, s3, "2026.12.15", now)["copied"] == 0
    assert corpus.reused
    obj = s3.get_object(Bucket="corpus-releases", Key="2026.12.15/metadata.csv")
    rows = list(csv.DictReader(io.StringIO(obj["Body"].read().decode())))
    assert len(rows) == 3
    assert {row["split"] for row in rows} == {speaker_split(speaker)}
    assert {row["speaker"] for row in rows} == {public_speaker(speaker)}
    assert all(row["text_original"] == "atl" and row["origin"] == "natural" for row in rows)
    assert any(row["file"].endswith("_cleaned.wav") and row["sha256"] == "b" for row in rows)
    manifest = s3.get_object(Bucket="corpus-releases", Key="2026.12.15/manifest.json")
    assert sum(json.load(manifest["Body"])["counts"].values()) == 3


@moto.mock_aws
def test_summary_sends_spanish_counts_and_skips_empty_case():
    address = "summary@example.invalid"
    ses = boto3.client("ses", region_name="us-east-1")
    ses.verify_email_identity(EmailAddress=address)
    parts = []
    ses.meta.events.register("before-parameter-build.ses.SendEmail",
                             lambda **args: parts.append(args["params"]["Message"]["Body"]["Text"]["Data"]))
    user = str(uuid4())

    class Goals:
        cases = {"contributors": [], "specialists": []}

        def request(self, path):
            return {"data": {"attributes": self.cases}}

    api = Goals()
    assert not email_summary(api, ses, address, [address])
    assert parts == []
    api.cases["contributors"] = [{"userId": user, "daysSinceLast": 3}]
    api.cases["specialists"] = [{"userId": user, "pendingCount": 2, "oldestAgeHours": 52}]
    assert email_summary(api, ses, address, [address])
    assert "1 colaborador sin grabar, 1 especialista con retraso." in parts[0]
    assert user in parts[0] and "52 h" in parts[0] and address not in parts[0]


@moto.mock_aws
def test_sqs_delivery_contract(monkeypatch):
    queue = boto3.client("sqs", region_name="us-east-1")
    url = queue.create_queue(QueueName="notifications-delivery")["QueueUrl"]
    queue.send_message(QueueUrl=url, MessageBody=json.dumps({"userId": str(uuid4()), "notificationId": str(uuid4()),
                       "title": "fixture", "body": "fixture", "deepLink": "tepetl://inicio"}))
    message = queue.receive_message(QueueUrl=url)["Messages"][0]
    monkeypatch.delenv("FCM_PROJECT_ID", raising=False)
    assert push.handler({"Records": [{"messageId": message["MessageId"], "body": message["Body"]}]}, None) == {
        "batchItemFailures": []}
