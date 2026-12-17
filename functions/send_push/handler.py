"""Handle each SQS delivery independently."""
import base64
import json
import os
import time
from typing import Protocol
from urllib.parse import urlencode
from uuid import UUID

from common.runtime import HttpStatus, http_json, log
from common.signing import sign_rs256

TOKEN_URL = "https://oauth2.googleapis.com/token"


class PushSender(Protocol):
    def send(self, delivery: dict[str, str]) -> None: ...


class RecordOnlySender:
    def __init__(self, context):
        self.context = context

    def send(self, delivery):
        log("send-push", self.context, "Delivery recorded")


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


class FcmSender:
    def __init__(self, project, credentials, context):
        self.context = context
        self.project = project
        self.credentials = credentials
        self.token = None

    def access_token(self):
        if self.token is None:
            now = int(time.time())
            claims = {"iss": self.credentials["client_email"], "aud": TOKEN_URL,
                      "scope": "https://www.googleapis.com/auth/firebase.messaging",
                      "iat": now, "exp": now + 3600}
            assertion = b64(b'{"alg":"RS256","typ":"JWT"}') + b"." + b64(json.dumps(claims).encode())
            signature = sign_rs256(self.credentials["private_key"], assertion)
            form = urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                              "assertion": (assertion + b"." + b64(signature)).decode()})
            response = http_json(TOKEN_URL, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"},
                                 body=form.encode())
            self.token = response["access_token"]
        return self.token

    def send(self, delivery):
        device = delivery.get("deviceToken")
        if not isinstance(device, str) or not device:
            raise ValueError("FCM delivery requires a registered device token")
        if not self.project or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789-" for ch in self.project):
            raise ValueError("Invalid FCM project")
        message = {"message": {"token": device, "android": {"priority": "HIGH"}, "data": {
            field: delivery[field] for field in ("userId", "title", "body", "notificationId", "deepLink")
        }}}
        try:
            http_json(f"https://fcm.googleapis.com/v1/projects/{self.project}/messages:send",
                      method="POST", headers={"Authorization": "Bearer " + self.access_token(),
                                              "Content-Type": "application/json"},
                      body=json.dumps(message).encode(), classify_fcm=True)
        except HttpStatus as error:
            if not ((error.status == 404 and error.fcm_status == "UNREGISTERED")
                    or (error.status == 400 and error.fcm_status == "INVALID_ARGUMENT")):
                raise
            log("send-push", self.context, "Delivery skipped for invalid device")


def make_sender(context):
    project, credentials = os.environ.get("FCM_PROJECT_ID"), os.environ.get("FCM_CREDENTIALS")
    return FcmSender(project, json.loads(credentials), context) if project and credentials else RecordOnlySender(context)


def handler(event, context):
    failures = []
    sender = None
    for record in event.get("Records", []):
        item_id = record["messageId"]
        try:
            delivery = json.loads(record["body"])
            fields = ("userId", "notificationId", "title", "body", "deepLink")
            if not isinstance(delivery, dict) or any(not isinstance(delivery.get(key), str) or not delivery[key]
                                                     for key in fields):
                raise ValueError("Invalid delivery request")
            for field in ("userId", "notificationId"):
                if str(UUID(delivery[field])) != delivery[field]:
                    raise ValueError("Invalid delivery identifier")
            if sender is None:
                sender = make_sender(context)
            sender.send(delivery)
        except Exception:
            failures.append({"itemIdentifier": item_id})
            log("send-push", context, "Delivery failed", messageId=item_id)
    return {"batchItemFailures": failures}
