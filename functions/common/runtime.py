"""Shared Lambda clients and structured logging."""
import json
import os
from datetime import UTC, datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

MEDIA = "application/vnd.api+json"


def log(service, context, message, **counts):
    print(json.dumps({
        "@timestamp": datetime.now(UTC).isoformat(),
        "service": {"name": service},
        "log": {"level": "INFO"},
        "request": {"id": getattr(context, "aws_request_id", None)},
        "message": message,
        **counts,
    }), flush=True)


class HttpStatus(RuntimeError):
    def __init__(self, status, fcm_status=None):
        super().__init__(f"HTTP request failed ({status})")
        self.status = status
        self.fcm_status = fcm_status


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_json(url, *, method="GET", headers=None, body=None, classify_fcm=False):
    try:
        request = Request(url, data=body, headers=headers or {}, method=method)
        with build_opener(NoRedirects()).open(request, timeout=20) as response:
            return json.load(response)
    except HTTPError as error:
        status = None
        with error:
            if classify_fcm and error.code in (400, 404):
                try:
                    details = json.loads(error.read(65536))["error"]["details"]
                    status = next((item.get("errorCode") for item in details
                                   if item.get("@type") == "type.googleapis.com/google.firebase.fcm.v1.FcmError"
                                   and item.get("errorCode") in ("UNREGISTERED", "INVALID_ARGUMENT")), None)
                except (ValueError, KeyError, TypeError, AttributeError, OSError):
                    pass
        raise HttpStatus(error.code, status) from None
    except (URLError, ValueError, OSError):
        raise RuntimeError("HTTP request or response failed") from None


class IdentityClient:
    def __init__(self):
        self.token = None

    def access_token(self):
        if self.token is None:
            body = {"data": {"type": "sessions", "attributes": {
                "email": os.environ["SERVICE_EMAIL"],
                "password": os.environ["SERVICE_PASSWORD"],
            }}}
            doc = http_json(os.environ["IDENTITY_API"].rstrip("/") + "/api/v1/sessions",
                            method="POST", headers={"Accept": MEDIA, "Content-Type": MEDIA},
                            body=json.dumps(body).encode())
            self.token = doc["data"]["attributes"]["accessToken"]
        return self.token


class JsonApi:
    def __init__(self, base, identity):
        self.base = base.rstrip("/")
        self.identity = identity

    def request(self, path, *, query=None, data=None):
        url = self.base + path + ("?" + urlencode(query) if query else "")
        body = json.dumps({"data": data}).encode() if data is not None else None

        def send():
            headers = {"Accept": MEDIA, "Authorization": "Bearer " + self.identity.access_token()}
            if body is not None:
                headers["Content-Type"] = MEDIA
            return http_json(url, method="POST" if body is not None else "GET", headers=headers, body=body)

        try:
            return send()
        except HttpStatus as error:
            if error.status != 401:
                raise
        self.identity.token = None
        return send()

    def pages(self, path, query):
        page = 1
        while True:
            doc = self.request(path, query={**query, "page[number]": page, "page[size]": 100})
            yield from doc["data"]
            if page >= doc["meta"]["page"]["totalPages"]:
                return
            page += 1


def s3_client():
    import boto3
    from botocore.config import Config

    return boto3.client("s3", endpoint_url=os.environ["S3_ENDPOINT"],
                        aws_access_key_id=os.environ["S3_ACCESS_KEY"],
                        aws_secret_access_key=os.environ["S3_SECRET_KEY"],
                        config=Config(s3={"addressing_style": "path"},
                                      request_checksum_calculation="when_required",
                                      response_checksum_validation="when_required"))
