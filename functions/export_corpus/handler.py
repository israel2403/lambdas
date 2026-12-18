"""Freeze a corpus release and publish its audio, metadata and manifest."""
import csv
import hashlib
import io
import json
import os
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from common.runtime import HttpStatus, IdentityClient, JsonApi, log, s3_client

PATH = "/api/v1/corpus"
BUCKET = "corpus-releases"
COLUMNS = ("file", "entry_id", "take", "style", "speaker", "sex", "age_group", "variant",
           "category", "kind", "text_original", "text_spanish", "split", "sha256", "duration_ms", "origin")


def segment(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
        raise ValueError("Invalid object path segment")
    return value


def public_speaker(pseudo):
    # corpus-service pseudonyms are random UUIDs, indistinguishable from identity user ids; the
    # published label is a hash of the pseudonym in a format the Kaggle privacy gate can recognise.
    return "spk-" + hashlib.sha256(pseudo.encode()).hexdigest()[:16]


def speaker_split(speaker):
    bucket = int.from_bytes(hashlib.sha256(speaker.encode()).digest(), "big") % 100
    return "train" if bucket < 80 else "dev" if bucket < 90 else "test"


def head(s3, bucket, key):
    from botocore.exceptions import ClientError

    try:
        return s3.head_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 404:
            return None
        raise


def audio_source(uri, bucket):
    value = urlsplit(uri)
    if value.scheme != "s3" or value.netloc != bucket or not value.path.lstrip("/") or value.query or value.fragment:
        raise ValueError("Invalid corpus audio URI")
    return value.path.lstrip("/")


def export(api, s3, release, now):
    release = segment(release)
    try:
        doc = api.request(PATH + "/releases", data={"type": "releases", "id": release})
    except HttpStatus as error:
        if error.status != 409:
            raise
        doc = api.request(PATH + "/releases/" + release)
    frozen = doc["data"]["attributes"]
    entries = list(api.pages(PATH + "/entries", {"filter[release]": release}))
    ids = [item["id"] for item in entries]
    if len(ids) != frozen["entryCount"] or len(ids) != len(set(ids)) or set(ids) != set(frozen["entryIds"]):
        raise RuntimeError("Frozen release membership is unavailable")

    objects = []
    counts = dict.fromkeys(("train", "dev", "test"), 0)
    for entry in entries:
        attrs = entry["attributes"]
        speaker = attrs["speaker"]
        pseudo = segment(speaker["pseudoId"])
        entry_id = segment(entry["id"])
        split = speaker_split(pseudo)
        label = public_speaker(pseudo)
        origin = attrs["provenance"]["source"]
        for take in attrs["takes"]:
            number = segment(str(take["number"]))
            stem = f"audio/{split}/{label}/{entry_id}_{number}"
            original = take["audio"]
            sources = [("recordings", original, stem + ".wav")]
            cleaned = take.get("cleaned")
            if cleaned and cleaned.get("uri"):
                sources.append(("cleaned", cleaned, stem + "_cleaned.wav"))
            for bucket, audio, file in sources:
                key = audio_source(audio["uri"], bucket)
                source = head(s3, bucket, key)
                if source is None:
                    if bucket == "cleaned":
                        continue
                    raise RuntimeError("Original corpus audio is unavailable")
                row = (file, entry_id, number, take["style"], label, speaker.get("sex"), speaker.get("ageGroup"),
                       attrs["variant"], attrs["category"], attrs["kind"], attrs["text"]["original"],
                       attrs["text"].get("spanish"), split, audio.get("sha256"), take["durationMs"],
                       {"recorded": "natural"}.get(origin, origin))
                target = f"{release}/{file}"
                existing = head(s3, BUCKET, target)
                copy = existing is None or existing["ContentLength"] != source["ContentLength"]
                objects.append((bucket, key, target, row, copy))
                counts[split] += 1

    # Preserve the completion marker on unchanged reruns. Invalidate it before repairing audio.
    manifest_key = f"{release}/manifest.json"
    if any(item[-1] for item in objects) and head(s3, BUCKET, manifest_key):
        s3.delete_object(Bucket=BUCKET, Key=manifest_key)
    copied = 0
    metadata = io.StringIO(newline="")
    writer = csv.writer(metadata)
    writer.writerow(COLUMNS)
    for bucket, key, target, row, copy in objects:
        if copy:
            s3.copy_object(Bucket=BUCKET, Key=target, CopySource={"Bucket": bucket, "Key": key})
            copied += 1
        writer.writerow(row)
    s3.put_object(Bucket=BUCKET, Key=f"{release}/metadata.csv",
                  Body=metadata.getvalue().encode(), ContentType="text/csv; charset=utf-8")
    manifest = {"release": release, "created": frozen.get("createdAt", now.isoformat()),
                "counts": counts, "source": api.base}
    s3.put_object(Bucket=BUCKET, Key=manifest_key, Body=json.dumps(manifest).encode(), ContentType="application/json")
    return {**manifest, "copied": copied}


def handler(event, context):
    now = datetime.now(UTC)
    try:
        release = event.get("release", now.astimezone(ZoneInfo(os.environ.get("TZ_NAME", "America/Mexico_City"))).strftime("%Y.%m.%d"))
        result = export(JsonApi(os.environ["CORPUS_API"], IdentityClient()), s3_client(), release, now)
    except Exception:
        log("export-corpus", context, "Export failed")
        raise RuntimeError("Corpus export failed") from None
    log("export-corpus", context, "Export completed", copied=result["copied"], counts=result["counts"])
    return result
