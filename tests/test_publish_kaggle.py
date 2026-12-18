import types
import sys
import os
import csv
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import boto3
import pytest
from moto import mock_aws
from requests import HTTPError, Response

from publish_kaggle import publish as publisher

BUCKET = "corpus-releases"
DATASET = "fixture/nahuatl-spanish-speech-tepetl"
RELEASE = "2027.01.08"
AUDIO = b"fixture waveform"
FIELDS = ["file", "entry_id", "take", "style", "speaker", "variant", "category", "kind",
          "text_original", "text_spanish", "split", "sha256", "duration_ms", "origin", "sex", "age_group"]


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


def row(speaker="spk-0123456789abcdef"):
    return {
        "file": f"audio/train/{speaker}/entry-a_1.wav", "entry_id": "entry-a", "take": "1",
        "style": "NORMAL", "speaker": speaker, "variant": "zongolica-ver", "category": "naturaleza",
        "kind": "WORD", "text_original": "atl", "text_spanish": "agua", "split": "train",
        "sha256": hashlib.sha256(AUDIO).hexdigest(), "duration_ms": "400", "origin": "natural",
        "sex": "F", "age_group": "18-29",
    }


def put_release(s3, release=RELEASE, *, rows=None, fields=FIELDS, counts=None, manifest=True,
                audio=True):
    rows = [row()] if rows is None else rows
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    s3.put_object(Bucket=BUCKET, Key=f"{release}/metadata.csv", Body=buffer.getvalue().encode())
    if audio:
        for item in rows:
            s3.put_object(Bucket=BUCKET, Key=f"{release}/{item['file']}", Body=AUDIO)
    if manifest:
        counts = counts if counts is not None else {"train": len(rows), "dev": 0, "test": 0}
        s3.put_object(Bucket=BUCKET, Key=f"{release}/manifest.json", Body=json.dumps({
            "release": release, "created": "2027-01-08T08:00:00Z", "counts": counts,
            "source": "http://corpus.internal.invalid",
        }).encode())


def state(s3):
    value = publisher.read_json(s3, BUCKET, publisher.STATE_KEY)
    return None if value is publisher.MISSING else value


def set_state(s3, release=RELEASE, entries=1, version=1):
    previous = {"release": release, "entries": entries, "datasetVersion": version,
                "publishedAt": "2027-01-08T12:00:00Z"}
    s3.put_object(Bucket=BUCKET, Key=publisher.STATE_KEY, Body=json.dumps(previous).encode())
    return previous


def http_error(status):
    response = Response()
    response.status_code = status
    return HTTPError("fixture error", response=response)


def kaggle(existing=None):
    api = MagicMock()
    get = api.build_kaggle_client.return_value.__enter__.return_value.datasets.dataset_api_client.get_dataset
    if existing is None:
        get.side_effect = http_error(404)
    else:
        get.return_value = existing
    ok = SimpleNamespace(status="ok", error="")
    api.dataset_create_new.return_value = ok
    api.dataset_create_version.return_value = ok
    factory = Mock(return_value=publisher.KagglePublisher(api, SimpleNamespace))
    return api, factory


def run(s3, work, factory, **kwargs):
    publisher.publish(s3, BUCKET, DATASET, work, kaggle_factory=factory, **kwargs)


def test_unchanged_skips_download_and_kaggle(s3, tmp_path, capsys):
    put_release(s3)
    previous = set_state(s3)
    keys = []
    s3.meta.events.register("before-parameter-build.s3.GetObject", lambda **kw: keys.append(kw["params"]["Key"]))
    _, factory = kaggle()
    run(s3, tmp_path, factory)
    assert keys == [f"{RELEASE}/manifest.json", publisher.STATE_KEY]
    factory.assert_not_called()
    assert state(s3) == previous
    assert not (tmp_path / "dataset").exists()
    assert "unchanged" in capsys.readouterr().out


def test_no_complete_release_skips_and_ignores_invalid_prefixes(s3, tmp_path):
    put_release(s3, manifest=False)
    put_release(s3, "2027.02.30")
    put_release(s3, "manual")
    _, factory = kaggle()
    run(s3, tmp_path, factory)
    factory.assert_not_called()
    assert state(s3) is None


def test_first_private_upload_then_version_and_state_written_after_acceptance(s3, tmp_path):
    put_release(s3)
    put_release(s3, "2027.01.09", manifest=False)
    api, factory = kaggle()

    def first(folder, **options):
        assert state(s3) is None
        assert options == {"public": False, "quiet": True, "convert_to_csv": False, "dir_mode": "zip"}
        root = Path(folder)
        metadata = json.loads((root / "dataset-metadata.json").read_text())
        assert metadata["id"] == DATASET
        assert metadata["licenses"] == [{"name": "CC-BY-NC-SA-4.0"}]
        assert "isPrivate" not in metadata or metadata["isPrivate"] is True
        assert (root / row()["file"]).read_bytes() == AUDIO
        assert "Vista previa privada" in (root / "README.md").read_text()
        assert "Private preview" in (root / "README.md").read_text()
        with (root / "metadata.csv").open() as handle:
            reader = csv.DictReader(handle)
            assert "sex" not in reader.fieldnames and "age_group" not in reader.fieldnames
            assert len(list(reader)) == 1
        assert "corpus.internal" not in (root / "manifest.json").read_text()
        return SimpleNamespace(status="ok", error="")

    api.dataset_create_new.side_effect = first
    run(s3, tmp_path, factory)
    api.dataset_create_new.assert_called_once()
    api.dataset_create_version.assert_not_called()
    before = state(s3)
    assert before["release"] == RELEASE
    assert before["entries"] == before["datasetVersion"] == 1
    assert not (tmp_path / "dataset").exists()

    put_release(s3, "2027.01.09")
    version_api, version_factory = kaggle(SimpleNamespace(is_private=True, current_version_number=1))

    def later(folder, message, **options):
        assert state(s3) == before
        assert message == "release 2027.01.09 (1 entries)"
        assert options == {"quiet": True, "convert_to_csv": False, "dir_mode": "zip"}
        return SimpleNamespace(status="ok", error="")

    version_api.dataset_create_version.side_effect = later
    run(s3, tmp_path, version_factory)
    version_api.dataset_create_new.assert_not_called()
    version_api.dataset_create_version.assert_called_once()
    assert state(s3)["release"] == "2027.01.09"
    assert state(s3)["datasetVersion"] == 2


@pytest.mark.parametrize("failure", ["exception", "rejected", "public", "unauthorized"])
def test_failure_does_not_advance_state(s3, tmp_path, failure):
    previous = set_state(s3, "2027.01.07")
    put_release(s3)
    api, factory = kaggle(SimpleNamespace(is_private=failure != "public", current_version_number=1))
    if failure == "exception":
        api.dataset_create_version.side_effect = RuntimeError("fixture-secret")
    elif failure == "rejected":
        api.dataset_create_version.return_value = SimpleNamespace(status="error", error="fixture-secret")
    elif failure == "unauthorized":
        api.build_kaggle_client.return_value.__enter__.return_value.datasets.dataset_api_client.get_dataset.side_effect = http_error(403)
    with pytest.raises(RuntimeError):
        run(s3, tmp_path, factory)
    assert state(s3) == previous
    api.dataset_create_new.assert_not_called()
    if failure in ("public", "unauthorized"):
        api.dataset_create_version.assert_not_called()
    assert not (tmp_path / "dataset").exists()


@pytest.mark.parametrize("problem", ["extra", "email", "email-demographic", "uuid", "compact-uuid", "name", "short-label",
                                     "name", "missing", "checksum", "count", "split-count", "traversal"])
def test_privacy_gate_rejects_before_any_kaggle_call(s3, tmp_path, problem):
    item = row()
    fields = list(FIELDS)
    counts = {"train": 1, "dev": 0, "test": 0}
    if problem == "extra":
        fields.append("full_name")
        item["full_name"] = "Fixture Person"
    elif problem == "email":
        item["text_spanish"] = "alguien@example.invalid"
    elif problem == "email-demographic":
        item["age_group"] = "alguien@example.invalid"
    elif problem == "uuid":
        item = row(str(uuid4()))
    elif problem == "compact-uuid":
        item = row(uuid4().hex)
    elif problem == "name":
        item = row("Maria Lopez")
    elif problem == "short-label":
        item = row("spk-0123")
    elif problem == "name":
        item = row("Fixture Person")
    elif problem == "checksum":
        item["sha256"] = "0" * 64
    elif problem == "count":
        counts["train"] = 2
    elif problem == "split-count":
        counts = {"train": 0, "dev": 1, "test": 0}
    elif problem == "traversal":
        item["file"] = "audio/train/spk-0123456789abcdef/../../other.wav"
    put_release(s3, rows=[item], fields=fields, counts=counts, audio=problem != "missing")
    _, factory = kaggle()
    with pytest.raises(publisher.PrivacyError):
        run(s3, tmp_path, factory)
    factory.assert_not_called()
    assert state(s3) is None
    assert not (tmp_path / "dataset").exists()


def test_demographics_opt_in_and_unlisted_file_not_uploaded(s3, tmp_path):
    put_release(s3)
    s3.put_object(Bucket=BUCKET, Key=f"{RELEASE}/private.csv", Body=b"fixture@example.invalid")
    api, factory = kaggle()

    def check(folder, **_options):
        root = Path(folder)
        with (root / "metadata.csv").open() as handle:
            exported = next(csv.DictReader(handle))
            assert exported["sex"] == "F"
            assert exported["age_group"] == "18-29"
        assert not (root / "private.csv").exists()
        return SimpleNamespace(status="ok", error="")

    api.dataset_create_new.side_effect = check
    run(s3, tmp_path, factory, include_demographics=True)
    assert state(s3)["entries"] == 1


def test_main_returns_nonzero_without_logging_kaggle_errors(s3, tmp_path, monkeypatch, capsys):
    previous = set_state(s3, "2027.01.07")
    put_release(s3)
    api, factory = kaggle(SimpleNamespace(is_private=True, current_version_number=1))
    api.dataset_create_version.side_effect = RuntimeError("fixture-sensitive-error")
    monkeypatch.setattr(publisher, "s3_client", lambda: s3)
    monkeypatch.setattr(publisher, "kaggle_client", factory)
    monkeypatch.setenv("KAGGLE_DATASET", DATASET)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(publisher.tempfile, "tempdir", None)
    monkeypatch.setattr(publisher.os, "umask", lambda _: None)
    assert publisher.main(work=tmp_path) == 1
    assert state(s3) == previous
    assert "fixture-sensitive-error" not in capsys.readouterr().out


def test_api_token_file_is_preferred_and_validated(tmp_path, monkeypatch):
    import publish_kaggle.publish as module
    monkeypatch.setenv("KAGGLE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("KAGGLE_API_TOKEN", raising=False)
    (tmp_path / "token").write_text("bad token\n")
    with pytest.raises(RuntimeError):
        module.kaggle_client()
    assert "KAGGLE_API_TOKEN" not in os.environ
    (tmp_path / "token").write_text("KGAT_fixture\n")
    fake = types.ModuleType("kaggle"); fake.api = object()
    sdk = types.ModuleType("kagglesdk.datasets.types.dataset_api_service"); sdk.ApiGetDatasetRequest = object
    monkeypatch.setitem(sys.modules, "kaggle", fake)
    monkeypatch.setitem(sys.modules, "kagglesdk.datasets.types.dataset_api_service", sdk)
    module.kaggle_client()
    assert os.environ["KAGGLE_API_TOKEN"] == "KGAT_fixture"


@pytest.mark.parametrize("status", [403, 404])
def test_missing_dataset_is_created_private_whether_kaggle_says_403_or_404(status):
    api, factory = kaggle()
    get = api.build_kaggle_client.return_value.__enter__.return_value.datasets.dataset_api_client.get_dataset
    get.side_effect = http_error(status)
    assert factory().dataset_info(DATASET) is None


@pytest.mark.parametrize("status", [401, 429, 500])
def test_other_lookup_errors_fail(status):
    api, factory = kaggle()
    get = api.build_kaggle_client.return_value.__enter__.return_value.datasets.dataset_api_client.get_dataset
    get.side_effect = http_error(status)
    with pytest.raises(RuntimeError):
        factory().dataset_info(DATASET)


def test_missing_dataset_after_a_publication_fails_instead_of_creating():
    api, factory = kaggle()
    api.build_kaggle_client.return_value.__enter__.return_value.datasets.dataset_api_client.get_dataset.side_effect = http_error(403)
    with pytest.raises(RuntimeError):
        factory().upload(DATASET, Path("."), "2027.01.08", 1, first=False)
    api.dataset_create_new.assert_not_called()
