"""export-corpus Lambda (phase 6.2 fills in the behaviour). Logs only counts and ids, never message bodies."""
import json
import logging

log = logging.getLogger()
log.setLevel(logging.INFO)


def handler(event, context):
    records = event.get("Records") if isinstance(event, dict) else None
    log.info(json.dumps({"message": "invoked", "function": "export-corpus", "records": len(records or [])}))
    return {"ok": True, "records": len(records or [])}
