"""Send the daily C3 and S2 summary through SES."""
import os
from uuid import UUID

from common.runtime import IdentityClient, JsonApi, log


def email_summary(api, ses, sender, recipients):
    doc = api.request("/api/v1/goals/admin-summary")["data"]["attributes"]
    contributors, specialists = doc["contributors"], doc["specialists"]
    if not contributors and not specialists:
        return False
    contributor_text = "colaborador sin grabar" if len(contributors) == 1 else "colaboradores sin grabar"
    specialist_text = "especialista con retraso" if len(specialists) == 1 else "especialistas con retraso"
    lines = [f"{len(contributors)} {contributor_text}, {len(specialists)} {specialist_text}."]
    lines += [f'Colaborador {UUID(item["userId"])}: {item["daysSinceLast"]} días sin grabar.' for item in contributors]
    lines += [f'Especialista {UUID(item["userId"])}: {item["pendingCount"]} pendientes, '
              f'más antiguo de {item["oldestAgeHours"]} h.' for item in specialists]
    ses.send_email(Source=sender, Destination={"ToAddresses": recipients}, Message={
        "Subject": {"Data": "Resumen diario de metas", "Charset": "UTF-8"},
        "Body": {"Text": {"Data": "\n".join(lines), "Charset": "UTF-8"}},
    })
    return True


def handler(event, context):
    import boto3

    try:
        api = JsonApi(os.environ["GOALS_API"], IdentityClient())
        ses = boto3.client("ses", endpoint_url=os.environ.get("SES_ENDPOINT") or None)
        recipients = [part.strip() for part in os.environ["SUMMARY_RECIPIENTS"].split(",") if part.strip()]
        sent = email_summary(api, ses, os.environ["SUMMARY_SENDER"], recipients)
    except Exception:
        log("admin-summary", context, "Summary failed")
        raise RuntimeError("Admin summary failed") from None
    log("admin-summary", context, "Summary sent" if sent else "Summary has no cases")
    return {"sent": sent}
