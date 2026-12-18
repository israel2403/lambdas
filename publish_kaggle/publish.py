"""Publish a completed corpus release to a private Kaggle dataset."""
import csv
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
from collections import Counter
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from botocore.exceptions import ClientError

STATE_KEY = "kaggle/state.json"
MISSING = object()
SPLITS = ("train", "dev", "test")
COLUMNS = frozenset(("file", "entry_id", "take", "style", "speaker", "variant", "category",
                     "kind", "text_original", "text_spanish", "split", "sha256", "duration_ms", "origin"))
DEMOGRAPHICS = frozenset(("sex", "age_group"))
REQUIRED = frozenset(("file", "speaker", "split", "sha256"))
SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
SPEAKER = re.compile(r"spk-[0-9a-f]{16}")
EMAIL_LIKE = re.compile(r"[^\s@]+@[^\s@]+")
SHA256 = re.compile(r"[0-9a-fA-F]{64}")
RELEASE = re.compile(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}")
DATASET = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]*/[a-zA-Z0-9][a-zA-Z0-9-]*")


class PrivacyError(RuntimeError):
    """A fixed, non-sensitive explanation of a privacy or integrity rejection."""


def log(message, **counts):
    print(json.dumps({
        "@timestamp": datetime.now(UTC).isoformat(),
        "service": {"name": "publish-kaggle"},
        "log": {"level": "INFO"},
        "message": message,
        **counts,
    }), flush=True)


def s3_client():
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3", endpoint_url=os.environ["S3_ENDPOINT"],
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
        region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
        config=Config(s3={"addressing_style": "path"},
                      request_checksum_calculation="when_required",
                      response_checksum_validation="when_required"),
    )


def missing_object(error):
    return (error.response.get("Error", {}).get("Code") in ("NoSuchKey", "NotFound", "404")
            or error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 404)


def read_json(s3, bucket, key):
    try:
        response = s3.get_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if missing_object(error):
            return MISSING
        raise
    with closing(response["Body"]) as body:
        return json.load(body)


def is_release(value):
    if not isinstance(value, str) or not RELEASE.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y.%m.%d")
    except ValueError:
        return False
    return True


def newest_release(s3, bucket):
    prefixes = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Delimiter="/"):
        for item in page.get("CommonPrefixes", ()):
            release = item["Prefix"].removesuffix("/")
            if is_release(release):
                prefixes.append(release)
    for release in sorted(prefixes, reverse=True):
        manifest = read_json(s3, bucket, f"{release}/manifest.json")
        if manifest is not MISSING:
            return release, manifest
    return None


def manifest_counts(release, manifest):
    if not isinstance(manifest, dict) or manifest.get("release") != release:
        raise PrivacyError("Invalid release manifest")
    counts = manifest.get("counts")
    if (not isinstance(counts, dict) or set(counts) != set(SPLITS)
            or any(type(count) is not int or count < 0 for count in counts.values())):
        raise PrivacyError("Invalid release counts")
    # The exporter counts each audio file, including available cleaned copies.
    return {split: counts[split] for split in SPLITS}


def download(s3, bucket, key, target, expected_sha256=None):
    try:
        response = s3.get_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if missing_object(error):
            raise PrivacyError("Release file missing") from None
        raise
    digest = hashlib.sha256()
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(response["Body"]) as body, target.open("xb") as output:
        for chunk in body.iter_chunks(chunk_size=1024 * 1024):
            output.write(chunk)
            digest.update(chunk)
    if expected_sha256 is not None and digest.hexdigest() != expected_sha256.lower():
        raise PrivacyError("Audio checksum mismatch")


def valid_speaker(value):
    # The exporter publishes speakers only as "spk-" plus 16 hex digits of a hash of the corpus
    # pseudonym. Anything else (a UUID could be an identity user id, a name) fails closed.
    return bool(SPEAKER.fullmatch(value))


def audio_path(row):
    speaker = row["speaker"]
    if not valid_speaker(speaker):
        raise PrivacyError("Invalid speaker pseudonym")
    split = row["split"]
    if split not in SPLITS:
        raise PrivacyError("Invalid split")
    path = PurePosixPath(row["file"])
    parts = path.parts
    if (len(parts) != 4 or parts[:3] != ("audio", split, speaker)
            or path.as_posix() != row["file"] or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.wav", parts[3])):
        raise PrivacyError("Invalid audio path")
    if "entry_id" in row and "take" in row:
        entry, take = row["entry_id"], row["take"]
        if not SEGMENT.fullmatch(entry) or not SEGMENT.fullmatch(take):
            raise PrivacyError("Invalid audio path")
        stem = f"{entry}_{take}"
        if parts[3] not in (f"{stem}.wav", f"{stem}_cleaned.wav"):
            raise PrivacyError("Audio path does not match metadata")
    if not SHA256.fullmatch(row["sha256"]):
        raise PrivacyError("Invalid audio checksum")
    return path


def stage_release(s3, bucket, release, counts, dataset, scratch, include_demographics):
    """Stream only listed audio files into a fresh upload tree."""
    source = scratch / "metadata.csv"
    download(s3, bucket, f"{release}/metadata.csv", source)
    actual = Counter()
    variants = Counter()
    speakers = {}
    with source.open(encoding="utf-8", newline="") as original, \
            (dataset / "metadata.csv").open("x", encoding="utf-8", newline="") as sanitized:
        reader = csv.DictReader(original, strict=True)
        fields = reader.fieldnames or []
        if (len(fields) != len(set(fields)) or not REQUIRED.issubset(fields)
                or not set(fields).issubset(COLUMNS | DEMOGRAPHICS)):
            raise PrivacyError("Unexpected metadata columns")
        selected = [field for field in fields if include_demographics or field not in DEMOGRAPHICS]
        writer = csv.DictWriter(sanitized, fieldnames=selected, extrasaction="ignore")
        writer.writeheader()
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise PrivacyError("Invalid metadata row")
            if any(EMAIL_LIKE.search(value) for value in row.values()):
                raise PrivacyError("Email-like metadata value")
            path = audio_path(row)
            split, speaker = row["split"], row["speaker"]
            if speakers.setdefault(speaker, split) != split:
                raise PrivacyError("Speaker appears in multiple splits")
            variant = row.get("variant")
            if variant:
                if not SEGMENT.fullmatch(variant):
                    raise PrivacyError("Invalid variant")
                variants[variant] += 1
            target = dataset.joinpath(*path.parts)
            if target.exists():
                raise PrivacyError("Duplicate metadata file")
            download(s3, bucket, f"{release}/{path.as_posix()}", target, row["sha256"])
            actual[split] += 1
            writer.writerow(row)
    if (dict.fromkeys(SPLITS, 0) | dict(actual)) != counts:
        raise PrivacyError("Manifest file count mismatch")
    return variants


def dataset_card(release, counts, variants, license_name, include_demographics):
    split_lines = "\n".join(f"- {split}: {counts[split]}" for split in SPLITS)
    variant_lines = "\n".join(f"- {variant}: {count}" for variant, count in sorted(variants.items())) or "- —"
    entries = sum(counts.values())
    demographics_es = "Incluye grupos demográficos autorizados." if include_demographics else "Se excluyen los campos demográficos."
    demographics_en = "Includes authorized demographic groups." if include_demographics else "Demographic fields are excluded."
    return f"""# Corpus de voz náhuatl–español (Tepetl)

**Vista previa privada.** La publicación abierta requiere la aprobación del consentimiento y la licencia.

Versión del corpus: {release}. {entries} archivos de audio y sus textos para investigar el reconocimiento automático del habla náhuatl y apoyar la preservación de la lengua.

Las personas colaboradoras registran palabras o frases mediante Tepetl. Especialistas revisan las tomas; el corpus reúne tomas validadas y, cuando existen, sus copias depuradas. Los identificadores de hablantes son seudónimos. {demographics_es}

## Variantes (archivos)
{variant_lines}

## Particiones (archivos)
{split_lines}

Las particiones se asignan por hablante (aproximadamente 80/10/10) para evitar compartir voces entre entrenamiento, desarrollo y prueba.

- Licencia propuesta: {license_name} (confirmación pendiente).
- Cita: [pendiente de completar por el equipo del corpus].

---

# Nahuatl–Spanish Speech Corpus (Tepetl)

**Private preview.** Open publication requires approval of the consent and licence.

Corpus release: {release}. {entries} audio files and their text for Nahuatl speech recognition research and language preservation.

Contributors record words or phrases with Tepetl. Specialists review the takes; this corpus includes validated takes and their cleaned copies when available. Speaker identifiers are pseudonyms. {demographics_en}

## Variants (files)
{variant_lines}

## Splits (files)
{split_lines}

Splits are assigned by speaker (approximately 80/10/10) to avoid shared voices across training, development and test sets.

- Proposed licence: {license_name} (pending confirmation).
- Citation: [to be completed by the corpus team].
"""


def write_dataset_files(dataset, dataset_id, release, counts, variants, license_name, include_demographics):
    card = dataset_card(release, counts, variants, license_name, include_demographics)
    metadata = {
        "id": dataset_id,
        "title": "Nahuatl-Spanish Speech Corpus (Tepetl)",
        "subtitle": "Validated Nahuatl recordings with Spanish translations",
        "description": card,
        "licenses": [{"name": license_name}],
        "keywords": ["audio", "languages", "linguistics"],
    }
    (dataset / "dataset-metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    (dataset / "README.md").write_text(card, encoding="utf-8")
    # The exporter manifest also contains an internal API URL, unnecessary in the dataset.
    (dataset / "manifest.json").write_text(json.dumps({"release": release, "counts": counts}), encoding="utf-8")


@contextmanager
def quiet_kaggle():
    """Suppress SDK progress, diagnostic output and errors that can contain credentials."""
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
            yield
    finally:
        logging.disable(previous)


class KagglePublisher:
    def __init__(self, api, request_type):
        self.api = api
        self.request_type = request_type

    def dataset_info(self, dataset_id):
        from requests.exceptions import HTTPError

        owner, slug = dataset_id.split("/")
        request = self.request_type()
        request.owner_slug = owner
        request.dataset_slug = slug
        try:
            with self.api.build_kaggle_client() as client:
                return client.datasets.dataset_api_client.get_dataset(request)
        except HTTPError as error:
            # Kaggle answers 403 PERMISSION_DENIED, not 404, for a dataset that does not exist yet
            # (it does not reveal private datasets). If one did exist, the private create would fail
            # loudly instead of overwriting anything.
            if error.response is not None and error.response.status_code in (403, 404):
                return None
            raise RuntimeError("Kaggle dataset lookup failed") from None

    def upload(self, dataset_id, folder, release, entries, first=True):
        existing = self.dataset_info(dataset_id)
        if existing is None and not first:
            # Published before (state.json exists) but now missing or refused: never create a second
            # dataset silently.
            raise RuntimeError("Published Kaggle dataset is missing or not accessible")
        if existing is None:
            version = 1
            response = self.api.dataset_create_new(str(folder), public=False, quiet=True, convert_to_csv=False, dir_mode="zip")
        else:
            if existing.is_private is not True:
                raise PrivacyError("Existing Kaggle dataset is not private")
            if type(existing.current_version_number) is not int or existing.current_version_number < 1:
                raise RuntimeError("Missing Kaggle dataset version")
            version = existing.current_version_number + 1
            response = self.api.dataset_create_version(
                str(folder), f"release {release} ({entries} entries)", quiet=True, convert_to_csv=False, dir_mode="zip",
            )
        # Kaggle 2.2.5 returns an acceptance status but no version number.
        if response is None or response.status.lower() != "ok" or response.error:
            raise RuntimeError("Kaggle rejected the upload")
        return version


def kaggle_client():
    # Importing kaggle authenticates, so keep this lazy until all validation succeeds.
    os.environ["VERBOSE"] = "false"
    os.environ["VERBOSE_OUTPUT"] = "false"
    configured = Path(os.environ["KAGGLE_CONFIG_DIR"])
    token_file = configured / "token"
    if token_file.is_file():
        # A named API token from kaggle.com/settings (revocable on its own). kaggle reads it from
        # KAGGLE_API_TOKEN; it stays inside this process.
        token = token_file.read_text(encoding="utf-8").strip()
        if not token or any(c.isspace() for c in token):
            raise RuntimeError("Invalid Kaggle API token")
        os.environ["KAGGLE_API_TOKEN"] = token
    else:
        with (configured / "kaggle.json").open(encoding="utf-8") as handle:
            credentials = json.load(handle)
        if not isinstance(credentials, dict) or any(
            not isinstance(credentials.get(key), str) or not credentials[key] for key in ("username", "key")
        ):
            raise RuntimeError("Invalid Kaggle credentials configuration")
    from kaggle import api
    from kagglesdk.datasets.types.dataset_api_service import ApiGetDatasetRequest

    return KagglePublisher(api, ApiGetDatasetRequest)


def publish(s3, bucket, dataset_id, work, *, include_demographics=False,
            license_name="CC-BY-NC-SA-4.0", kaggle_factory=kaggle_client):
    selected = newest_release(s3, bucket)
    if selected is None:
        log("No completed release")
        return
    release, manifest = selected
    counts = manifest_counts(release, manifest)
    entries = sum(counts.values())
    state = read_json(s3, bucket, STATE_KEY)
    if state is not MISSING:
        if (not isinstance(state, dict) or not is_release(state.get("release"))
                or type(state.get("entries")) is not int or state["entries"] < 0):
            raise RuntimeError("Invalid publication state")
        if state["release"] == release and state["entries"] == entries:
            log("unchanged", release=release, entries=entries)
            return
    if not DATASET.fullmatch(dataset_id):
        raise RuntimeError("Invalid KAGGLE_DATASET")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", license_name):
        raise RuntimeError("Invalid LICENSE")

    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    dataset = work / "dataset"
    dataset.mkdir(mode=0o700)
    try:
        with tempfile.TemporaryDirectory(prefix="publish-", dir=work) as scratch:
            variants = stage_release(s3, bucket, release, counts, dataset, Path(scratch), include_demographics)
        write_dataset_files(dataset, dataset_id, release, counts, variants, license_name, include_demographics)
        with quiet_kaggle():
            version = kaggle_factory().upload(dataset_id, dataset, release, entries, first=state is MISSING)
        state = {"release": release, "entries": entries, "datasetVersion": version,
                 "publishedAt": datetime.now(UTC).isoformat()}
        s3.put_object(Bucket=bucket, Key=STATE_KEY, Body=json.dumps(state).encode(), ContentType="application/json")
        log("Published private dataset", release=release, entries=entries, datasetVersion=version, counts=counts)
    finally:
        shutil.rmtree(dataset)


def main(work=Path("/work")):
    os.umask(0o077)
    try:
        # Kaggle's zip archives and resumable-upload state also live on the writable mount.
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = work / "tmp"
        temp.mkdir(mode=0o700, exist_ok=True)
        os.environ["TMPDIR"] = str(temp)
        tempfile.tempdir = str(temp)
        publish(s3_client(), os.environ.get("BUCKET", "corpus-releases"),
                os.environ.get("KAGGLE_DATASET", ""), work,
                include_demographics=os.environ.get("INCLUDE_DEMOGRAPHICS", "false").lower() == "true",
                license_name=os.environ.get("LICENSE", "CC-BY-NC-SA-4.0"), kaggle_factory=kaggle_client)
    except PrivacyError as error:
        log("Privacy gate failed", reason=str(error))
        return 1
    except (Exception, SystemExit):
        log("Publication failed")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
