"""ExpiryWatch HTTP API. Paste into the ExpiryWatchApi Lambda's lambda_function.py."""

import json
import os
import re
from contextlib import closing
from datetime import date, datetime, timezone
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

documents = boto3.resource("dynamodb").Table(
    os.environ.get("DOCUMENTS_TABLE", "ExpiryWatchDocuments")
)
s3 = boto3.client("s3", config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
max_pdf_bytes = 5 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def response(status, data):
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps(data),
    }


def list_documents():
    items = []
    scan_options = {}
    while True:
        page = documents.scan(**scan_options)
        for item in page["Items"]:
            if item.get("status") == "ACTIVE":
                items.append({
                    "documentId": item["documentId"],
                    "title": item["title"],
                    "expiryDate": item["expiryDate"],
                })
        if not page.get("LastEvaluatedKey"):
            return sorted(items, key=lambda item: item["expiryDate"])
        scan_options["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def read_upload_metadata(event):
    try:
        payload = json.loads(event.get("body") or "")
    except (TypeError, ValueError) as error:
        raise ApiError(400, "Send a JSON request body.") from error
    if not isinstance(payload, dict):
        raise ApiError(400, "Send a JSON object.")

    metadata = {}
    for field in ("title", "documentType", "ownerEmail", "expiryDate"):
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > 254:
            raise ApiError(400, f"Enter a valid {field}.")
        metadata[field] = value.strip()

    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", metadata["ownerEmail"]):
        raise ApiError(400, "Enter a valid owner email address.")
    try:
        expiry = date.fromisoformat(metadata["expiryDate"])
        if expiry.isoformat() != metadata["expiryDate"]:
            raise ValueError("Expected the full calendar date")
    except ValueError as error:
        raise ApiError(400, "Use YYYY-MM-DD for the expiry date.") from error
    return metadata


def begin_upload(event, user_id):
    metadata = read_upload_metadata(event)
    bucket = os.environ["DOCUMENTS_BUCKET"]
    document_id = str(uuid4())
    object_key = f"documents/{document_id}/certificate.pdf"
    upload = s3.generate_presigned_post(
        Bucket=bucket,
        Key=object_key,
        Fields={"Content-Type": "application/pdf"},
        Conditions=[{"Content-Type": "application/pdf"}, ["content-length-range", 5, max_pdf_bytes]],
        ExpiresIn=300,
    )
    documents.put_item(Item={
        **metadata,
        "documentId": document_id,
        "s3Key": object_key,
        "status": "PENDING_UPLOAD",
        "createdBy": user_id,
        "createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }, ConditionExpression="attribute_not_exists(documentId)")
    return response(201, {"documentId": document_id, "upload": upload})


def complete_upload(document_id, user_id):
    key = {"documentId": document_id}
    item = documents.get_item(Key=key, ConsistentRead=True).get("Item")
    if not item or item.get("createdBy") != user_id:
        raise ApiError(404, "Upload not found.")
    if item["status"] == "ACTIVE":
        return response(200, {"documentId": document_id, "status": "ACTIVE"})
    if item["status"] != "PENDING_UPLOAD":
        raise ApiError(409, "This upload cannot be completed.")

    object_location = {"Bucket": os.environ["DOCUMENTS_BUCKET"], "Key": item["s3Key"]}
    try:
        metadata = s3.head_object(**object_location)
    except ClientError as error:
        if error.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
            raise ApiError(409, "Upload the PDF to S3 first.") from error
        raise

    version = metadata.get("VersionId")
    if not version or version == "null":
        raise ApiError(409, "Enable S3 bucket versioning and upload the PDF again.")
    if metadata.get("ContentType") != "application/pdf" or not 5 <= metadata["ContentLength"] <= max_pdf_bytes:
        raise ApiError(400, "The upload must be a PDF of at most 5 MiB.")
    header = s3.get_object(**object_location, VersionId=version, Range="bytes=0-4")
    with closing(header["Body"]) as stream:
        if stream.read(5) != b"%PDF-":
            raise ApiError(400, "The uploaded file does not have a PDF header.")

    try:
        documents.update_item(
            Key=key,
            UpdateExpression="SET #state = :active, s3VersionId = :version",
            ConditionExpression="#state = :pending AND createdBy = :owner",
            ExpressionAttributeNames={"#state": "status"},
            ExpressionAttributeValues={
                ":active": "ACTIVE", ":pending": "PENDING_UPLOAD",
                ":version": version, ":owner": user_id,
            },
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        latest = documents.get_item(Key=key, ConsistentRead=True).get("Item", {})
        if latest.get("createdBy") != user_id or latest.get("status") != "ACTIVE":
            raise ApiError(409, "This upload changed before it could be completed.") from error
    return response(200, {"documentId": document_id, "status": "ACTIVE"})


def download_document(document_id):
    item = documents.get_item(
        Key={"documentId": document_id}, ConsistentRead=True
    ).get("Item", {})
    if item.get("status") != "ACTIVE" or not item.get("s3Key"):
        raise ApiError(404, "No downloadable PDF was found for this document.")

    filename = re.sub(r"[^A-Za-z0-9_-]+", "-", item["title"]).strip("-")[:80] or "document"
    params = {
        "Bucket": os.environ["DOCUMENTS_BUCKET"],
        "Key": item["s3Key"],
        "ResponseContentDisposition": f'attachment; filename="{filename}.pdf"',
        "ResponseContentType": "application/pdf",
        "ResponseCacheControl": "private, no-store",
    }
    if item.get("s3VersionId"):
        params["VersionId"] = item["s3VersionId"]
    url = s3.generate_presigned_url("get_object", Params=params, ExpiresIn=120)
    return response(200, {"downloadUrl": url})


def lambda_handler(event, context):
    # Keep the existing empty-event test in the Lambda console.
    if event == {}:
        return response(200, list_documents())

    route = event.get("routeKey")
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    try:
        if claims.get("token_use") != "access" or not claims.get("sub"):
            raise ApiError(401, "Sign in to ExpiryWatch first.")
        if route == "GET /documents":
            return response(200, list_documents())
        if route not in {
            "GET /documents/{id}/download", "POST /documents", "POST /documents/{id}/complete"
        }:
            raise ApiError(404, "Route not found.")

        groups = claims.get("cognito:groups", [])
        if isinstance(groups, str):
            groups = [group.strip(" \"'") for group in groups.strip("[]").split(",")]
        if route == "GET /documents/{id}/download":
            if not {"viewer", "manager", "admin"}.intersection(groups):
                raise ApiError(403, "Your role does not allow PDF downloads.")
            return download_document(event["pathParameters"]["id"])
        if not {"manager", "admin"}.intersection(groups):
            raise ApiError(403, "Only managers and admins can upload documents.")
        if route == "POST /documents":
            return begin_upload(event, claims["sub"])
        return complete_upload(event["pathParameters"]["id"], claims["sub"])
    except ApiError as error:
        return response(error.status, {"message": str(error)})
