import json
from types import SimpleNamespace
from uuid import uuid4

from common import runtime
from send_push import handler as push


def delivery():
    return {"userId": str(uuid4()), "notificationId": str(uuid4()), "title": str(uuid4()),
            "body": str(uuid4()), "deepLink": "tepetl://inicio"}


def test_push_retries_only_malformed_and_failed_items(monkeypatch, capsys):
    first, failing = delivery(), delivery()

    class SelectiveSender:
        def send(self, value):
            if value == failing:
                raise RuntimeError(value["body"])
            push.RecordOnlySender(context).send(value)

    context = SimpleNamespace(aws_request_id="request-id")
    monkeypatch.setattr(push, "make_sender", lambda _: SelectiveSender())
    records = [{"messageId": "ok", "body": json.dumps(first)}, {"messageId": "bad", "body": "{"},
               {"messageId": "retry", "body": json.dumps(failing)}]
    assert push.handler({"Records": records}, context) == {
        "batchItemFailures": [{"itemIdentifier": "bad"}, {"itemIdentifier": "retry"}]}
    output = capsys.readouterr().out
    rows = [json.loads(line) for line in output.splitlines()]
    assert all(row["request"]["id"] == "request-id" for row in rows)
    assert rows[0]["message"] == "Delivery recorded"
    assert all(value[field] not in output for value in [first, failing] for field in ("title", "body", "userId", "notificationId"))


def test_identity_refreshes_once_and_keeps_credentials_out_of_logs(monkeypatch, capsys):
    password, old_token, new_token = (str(uuid4()) for _ in range(3))
    monkeypatch.setenv("SERVICE_EMAIL", f"{uuid4()}@example.invalid")
    monkeypatch.setenv("SERVICE_PASSWORD", password)
    monkeypatch.setenv("IDENTITY_API", "https://identity.example.invalid")
    calls = []

    def fake(url, **kwargs):
        if url.endswith("/sessions"):
            assert json.loads(kwargs["body"])["data"]["attributes"]["password"] == password
            token = old_token if not calls else new_token
            calls.append("login")
            return {"data": {"attributes": {"accessToken": token}}}
        token = kwargs["headers"]["Authorization"].removeprefix("Bearer ")
        calls.append("api")
        if token == old_token:
            raise runtime.HttpStatus(401)
        assert token == new_token
        return {"data": []}

    monkeypatch.setattr(runtime, "http_json", fake)
    api = runtime.JsonApi("https://goals.example.invalid", runtime.IdentityClient())
    assert api.request("/goals") == {"data": []}
    api.request("/goals")
    assert calls == ["login", "api", "login", "api", "api"]
    logs = capsys.readouterr().out
    assert all(value not in logs for value in (password, old_token, new_token))


def test_json_api_paging(monkeypatch):
    api = runtime.JsonApi("https://corpus.example.invalid", None)
    calls = []

    def page(path, *, query):
        assert query["filter[release]"] == "fixture"
        number = query["page[number]"]
        calls.append(number)
        return {"data": [number], "meta": {"page": {"totalPages": 2}}}

    monkeypatch.setattr(api, "request", page)
    assert list(api.pages("/entries", {"filter[release]": "fixture"})) == calls == [1, 2]


def test_fcm_uses_registered_device_and_does_not_log_tokens(monkeypatch, capsys):
    delivery_request = delivery()
    delivery_request["deviceToken"] = str(uuid4())
    access = str(uuid4())
    monkeypatch.setenv("FCM_PROJECT_ID", "fixture-project")
    monkeypatch.setenv("FCM_CREDENTIALS", json.dumps({"client_email": f"{uuid4()}@example.invalid",
                                                    "private_key": str(uuid4())}))
    monkeypatch.setattr(push, "sign_rs256", lambda key, assertion: b"fixture signature")
    calls = []

    def http(url, **args):
        calls.append(url)
        if url == push.TOKEN_URL:
            return {"access_token": access}
        assert args["headers"]["Authorization"] == f"Bearer {access}"
        assert json.loads(args["body"])["message"]["token"] == delivery_request["deviceToken"]
        return {}

    monkeypatch.setattr(push, "http_json", http)
    assert push.handler({"Records": [{"messageId": "one", "body": json.dumps(delivery_request)}]}, None) == {
        "batchItemFailures": []}
    assert len(calls) == 2
    output = capsys.readouterr().out
    assert access not in output
    assert delivery_request["deviceToken"] not in output


def test_export_publishes_metadata_after_audio_and_reuses_completed_release(monkeypatch):
    import csv
    import io
    from datetime import UTC, datetime

    from export_corpus import handler as exporter

    speaker, entry_id = str(uuid4()), str(uuid4())
    entry = {"id": entry_id, "attributes": {"speaker": {"pseudoId": speaker}, "variant": "ver",
             "category": "naturaleza", "kind": "WORD", "text": {"original": "atl", "spanish": "agua"},
             "provenance": {"source": "recorded"}, "takes": [{"number": 1, "style": "NORMAL",
             "durationMs": 100, "audio": {"uri": "s3://recordings/original/a.wav", "sha256": "a"}}]}}
    release = "2026.12.15"

    class Api:
        base = "https://corpus.example.invalid"
        created = False

        def request(self, path, *, data=None):
            if data is not None:
                if self.created:
                    raise runtime.HttpStatus(409)
                assert data["id"] == release
                self.created = True
            else:
                assert path.endswith(release)
            return {"data": {"attributes": {"entryCount": 1, "entryIds": [entry_id]}}}

        def pages(self, path, query):
            assert query == {"filter[release]": release}
            yield entry

    class Storage:
        def __init__(self):
            self.objects = {("recordings", "original/a.wav"): b"fixture audio"}
            self.writes = []

        def copy_object(self, *, Bucket, Key, CopySource):
            self.put_object(Bucket=Bucket, Key=Key, Body=self.objects[CopySource["Bucket"], CopySource["Key"]])

        def put_object(self, *, Bucket, Key, Body, **kwargs):
            self.writes.append(Key)
            self.objects[Bucket, Key] = Body

    def head(storage, bucket, key):
        content = storage.objects.get((bucket, key))
        return {"ContentLength": len(content)} if content is not None else None

    monkeypatch.setattr(exporter, "head", head)
    storage, api = Storage(), Api()
    now = datetime(2026, 12, 15, tzinfo=UTC)
    assert exporter.export(api, storage, release, now)["copied"] == 1
    assert exporter.export(api, storage, release, now)["copied"] == 0
    assert storage.writes[-2:] == [f"{release}/metadata.csv", f"{release}/manifest.json"]
    csv_bytes = storage.objects["corpus-releases", f"{release}/metadata.csv"]
    [row] = list(csv.DictReader(io.StringIO(csv_bytes.decode())))
    assert row["split"] == exporter.speaker_split(speaker)
    assert row["speaker"] == exporter.public_speaker(speaker)
    assert speaker not in csv_bytes.decode() and all(speaker not in key for _, key in storage.objects)
    assert row["text_original"] == "atl"
    assert {exporter.speaker_split(str(i)) for i in range(100)} == {"train", "dev", "test"}


def test_fcm_retries_only_non_device_errors(monkeypatch, capsys):
    from io import BytesIO
    from urllib.error import HTTPError

    request = delivery()
    token = request["deviceToken"] = str(uuid4())
    sender = push.FcmSender("fixture-project", {}, None)
    sender.token = str(uuid4())
    monkeypatch.setattr(push, "make_sender", lambda _: sender)

    cases = iter([(404, "UNREGISTERED"), (400, "INVALID_ARGUMENT"),
                  (400, None), (404, None), (503, None)])

    class Opener:
        def open(self, request, timeout):
            status, code = next(cases)
            error = {"message": token}
            if code:
                error["details"] = [{"@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError",
                                     "errorCode": code}]
            raise HTTPError(request.full_url, status, token, {}, BytesIO(json.dumps({"error": error}).encode()))

    monkeypatch.setattr(runtime, "build_opener", lambda _: Opener())
    records = [{"messageId": str(i), "body": json.dumps(request)} for i in range(5)]
    assert push.handler({"Records": records}, None)["batchItemFailures"] == [
        {"itemIdentifier": str(i)} for i in range(2, 5)]
    assert token not in capsys.readouterr().out
