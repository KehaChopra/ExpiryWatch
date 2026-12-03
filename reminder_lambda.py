"""ExpiryWatch classroom reminder worker. Run in AWS Lambda with Python 3.13."""

import json
import logging
import os
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def due_threshold(days_left, thresholds):
    """Pick the most urgent reached threshold, including after a missed run."""
    if days_left < 0:
        return None
    return min((days for days in thresholds if days_left <= days), default=None)


def document_items(table):
    """A DynamoDB Scan returns at most one page per request."""
    options = {}
    while True:
        page = table.scan(**options)
        yield from page["Items"]
        if not page.get("LastEvaluatedKey"):
            return
        options["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def utc_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def reserve_alert(alerts, item):
    try:
        alerts.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(alertId) OR #status = :failed",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":failed": "FAILED"},
        )
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
    return True


def send_reminder(document, days_left, threshold, alerts, ses, sender, admin):
    document_id = document["documentId"]
    expiry = document["expiryDate"]
    alert_id = f"{document_id}#{expiry}#{threshold}#email"
    item = {
        "alertId": alert_id,
        "documentId": document_id,
        "expiryDate": expiry,
        "threshold": threshold,
        "channel": "email",
        "status": "PENDING",
        "attemptedAt": utc_timestamp(),
    }
    if not reserve_alert(alerts, item):
        return "already_claimed"

    recipients = [document["ownerEmail"]]
    if admin and admin.lower() != recipients[0].lower():
        recipients.append(admin)
    try:
        result = ses.send_email(
            Source=sender,
            Destination={"ToAddresses": recipients},
            Message={
                "Subject": {"Data": "ExpiryWatch renewal reminder"},
                "Body": {
                    "Text": {
                        "Charset": "UTF-8",
                        "Data": (
                            f"{document['title']} expires on {expiry}.\n"
                            f"Days remaining: {days_left}.\n"
                            "Please review the document and record its renewal."
                        ),
                    },
                },
            },
        )
    except ClientError as error:
        code = error.response["Error"]["Code"]
        status_code = error.response["ResponseMetadata"]["HTTPStatusCode"]
        if 400 <= status_code < 500 and status_code != 408:
            # SES rejected this request. A later run can reclaim this row.
            alerts.put_item(Item={**item, "status": "FAILED", "errorCode": code})
        # An uncertain outcome stays PENDING for operator review.
        logger.warning("SES error for alert %s (%s)", alert_id, code)
        return "failed"

    alerts.put_item(
        Item={
            **item,
            "status": "ACCEPTED",
            "messageId": result["MessageId"],
            "acceptedAt": utc_timestamp(),
        }
    )
    return "accepted"


def lambda_handler(event, context):
    zone = ZoneInfo(os.environ.get("APP_TIME_ZONE", "Asia/Kolkata"))
    thresholds = [int(value) for value in os.environ.get("THRESHOLDS", "30,15,7").split(",")]
    if not thresholds or min(thresholds) < 0:
        raise ValueError("THRESHOLDS must contain nonnegative whole numbers")
    today = datetime.now(zone).date()
    sender = os.environ["SENDER_EMAIL"]
    admin = os.environ.get("ADMIN_EMAIL", "")

    dynamodb = boto3.resource("dynamodb")
    documents = dynamodb.Table(os.environ["DOCUMENTS_TABLE"])
    alerts = dynamodb.Table(os.environ["ALERTS_TABLE"])
    # Avoid automatically repeating a request whose outcome could be unknown.
    ses = boto3.client("ses", config=Config(retries={"total_max_attempts": 1}))
    summary = {"today": today.isoformat(), "scanned": 0, "accepted": 0,
               "already_claimed": 0, "failed": 0, "invalid": 0}

    for document in document_items(documents):
        summary["scanned"] += 1
        if document.get("status") != "ACTIVE":
            continue
        try:
            expiry = date.fromisoformat(document["expiryDate"])
            for required in ("title", "ownerEmail"):
                if not isinstance(document[required], str) or not document[required].strip():
                    raise ValueError(f"Invalid {required}")
            if expiry.isoformat() != document["expiryDate"]:
                raise ValueError("Use YYYY-MM-DD")
        except (KeyError, TypeError, ValueError):
            logger.warning("Invalid metadata for %s", document["documentId"])
            summary["invalid"] += 1
            continue

        days_left = (expiry - today).days
        threshold = due_threshold(days_left, thresholds)
        if threshold is not None:
            outcome = send_reminder(document, days_left, threshold, alerts, ses, sender, admin)
            summary[outcome] += 1

    logger.info("ExpiryWatch summary %s", json.dumps(summary))
    if summary["failed"]:
        raise RuntimeError("SES failed for one or more reminders. Check logs and alert rows.")
    return summary
