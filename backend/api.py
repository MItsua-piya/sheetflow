"""HTTP API behind API Gateway.

POST /batches                        create a batch, get one upload form per file
GET  /batches/{batch_id}             progress and marks for every sheet
GET  /batches/{batch_id}/sheets/{id} one sheet with answers, feedback and the scan
POST /batches/{batch_id}/retry       queue the failed sheets again
"""

import base64
import hmac
import json
import time
import uuid

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

import common
from common import (
    FAILED,
    FILE_TYPES,
    GRADED,
    MAX_UPLOAD_BYTES,
    WAITING,
    batch_key,
    env,
    log,
    now,
    secret,
    sheet_key,
    to_json,
)

MAX_FILES = 200
MAX_QUESTIONS = 20
UPLOAD_LINK_SECONDS = 15 * 60
KEEP_DAYS = 30


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def handler(event, context):
    try:
        check_token(event)
        path = event.get("pathParameters") or {}
        routes = {
            "POST /batches": lambda: (201, create_batch(read_body(event))),
            "GET /batches/{batch_id}": lambda: (200, get_batch(path["batch_id"])),
            "GET /batches/{batch_id}/sheets/{sheet_id}": lambda: (
                200,
                get_sheet(path["batch_id"], path["sheet_id"]),
            ),
            "POST /batches/{batch_id}/retry": lambda: (200, retry_failed(path["batch_id"])),
        }
        route = routes.get(event["routeKey"])
        if route is None:
            raise ApiError(404, "Not found")
        return respond(*route())
    except ApiError as error:
        return respond(error.status, {"error": str(error)})
    except Exception as error:  # noqa: BLE001 - the caller gets a clean 500, the log gets the cause
        log("Unhandled error", error=repr(error), route=event.get("routeKey"))
        return respond(500, {"error": "Something went wrong on the server. Check the API logs."})


def respond(status, body):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "cache-control": "no-store"},
        "body": to_json(body),
    }


def check_token(event):
    """Every grading call costs money, so the API is never open to the public."""
    header = (event.get("headers") or {}).get("authorization", "")
    given = header.removeprefix("Bearer ").strip()
    # compare_digest takes the same time wherever the mismatch is.
    if not given or not hmac.compare_digest(given.encode(), secret("API_TOKEN").encode()):
        raise ApiError(401, "Wrong or missing access token")


def read_body(event):
    raw = event.get("body") or ""
    try:
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw)
        body = json.loads(raw)
    except ValueError as error:
        raise ApiError(400, "The request body is not valid JSON") from error
    if not isinstance(body, dict):
        raise ApiError(400, "The request body must be a JSON object")
    return body


def text(value, label, longest):
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, f"{label} is missing")
    if len(value) > longest:
        raise ApiError(400, f"{label} is longer than {longest} characters")
    return value.strip()


def check_questions(questions):
    if not isinstance(questions, list) or not 1 <= len(questions) <= MAX_QUESTIONS:
        raise ApiError(400, f"Add between 1 and {MAX_QUESTIONS} questions")
    checked = []
    for number, question in enumerate(questions, 1):
        if not isinstance(question, dict):
            raise ApiError(400, f"Question {number} is not valid")
        marks = question.get("max_marks")
        if isinstance(marks, bool) or not isinstance(marks, (int, float)) or not 1 <= marks <= 100:
            raise ApiError(400, f"Question {number} needs marks between 1 and 100")
        if marks * 2 != int(marks * 2):
            raise ApiError(400, f"Question {number} marks must be in steps of 0.5")
        checked.append(
            {
                "id": str(number),
                "question": text(question.get("question"), f"Question {number}", 2000),
                "model_answer": text(question.get("model_answer"), f"Model answer {number}", 5000),
                "max_marks": marks,
            }
        )
    return checked


def check_files(files):
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise ApiError(400, f"Add between 1 and {MAX_FILES} answer sheets")
    for file in files:
        if not isinstance(file, dict):
            raise ApiError(400, "The list of files is not valid")
        name = text(file.get("name"), "A file name", 255)
        if file.get("type") not in FILE_TYPES:
            raise ApiError(400, f"{name} is not a JPG, PNG, WebP or PDF")
    return files


def create_batch(body):
    name = text(body.get("name"), "Batch name", 120)
    questions = check_questions(body.get("questions"))
    files = check_files(body.get("files"))

    batch_id = uuid.uuid4().hex
    created_at = now()
    expires_at = int(time.time()) + KEEP_DAYS * 86400
    uploads = []

    with common.table().batch_writer() as writer:
        writer.put_item(
            Item={
                **batch_key(batch_id),
                "name": name,
                "questions": json.dumps(questions, ensure_ascii=False),
                "created_at": created_at,
                "expires_at": expires_at,
            }
        )
        for number, file in enumerate(files, 1):
            sheet_id = f"{number:03d}"
            key = f"uploads/{batch_id}/{sheet_id}.{FILE_TYPES[file['type']]}"
            writer.put_item(
                Item={
                    **sheet_key(batch_id, sheet_id),
                    "sheet_id": sheet_id,
                    "filename": file["name"],
                    "object_key": key,
                    "status": WAITING,
                    "attempts": 0,
                    "expires_at": expires_at,
                }
            )
            # The browser sends the file straight to S3. S3 itself enforces the size
            # and type in this form, so the limits hold even if the page is bypassed.
            uploads.append(
                {
                    "sheet_id": sheet_id,
                    "form": common.s3().generate_presigned_post(
                        env("UPLOAD_BUCKET"),
                        key,
                        Fields={"Content-Type": file["type"]},
                        Conditions=[
                            {"Content-Type": file["type"]},
                            ["content-length-range", 1, MAX_UPLOAD_BYTES],
                        ],
                        ExpiresIn=UPLOAD_LINK_SECONDS,
                    ),
                }
            )
    return {"batch_id": batch_id, "uploads": uploads}


def load(batch_id):
    """Read a batch and all of its sheets with one query."""
    items = []
    query = {"KeyConditionExpression": Key("pk").eq(f"BATCH#{batch_id}")}
    while True:
        page = common.table().query(**query)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            break
        query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    batch = next((item for item in items if item["sk"] == "META"), None)
    if batch is None:
        raise ApiError(404, "There is no batch with this link")
    return batch, [item for item in items if item["sk"] != "META"]


def get_batch(batch_id):
    batch, sheets = load(batch_id)
    questions = json.loads(batch["questions"])

    # Counts come from the sheets themselves. A separate counter could drift.
    done = [sheet for sheet in sheets if sheet["status"] in (GRADED, FAILED)]
    graded = [sheet for sheet in sheets if sheet["status"] == GRADED]
    started = [sheet["first_started_at"] for sheet in sheets if "first_started_at" in sheet]
    complete = len(done) == len(sheets)
    started_at = min(started, default=None)
    finished_at = max((s["finished_at"] for s in done), default=None) if complete else None

    fields = (
        "sheet_id filename status attempts marks needs_review grading_seconds "
        "tokens_in tokens_out last_error"
    ).split()
    return {
        "batch_id": batch_id,
        "name": batch["name"],
        "questions": questions,
        "max_marks": sum(question["max_marks"] for question in questions),
        "created_at": batch["created_at"],
        "started_at": started_at,
        "finished_at": finished_at,
        "server_time": now(),
        "complete": complete,
        "total": len(sheets),
        "graded": len(graded),
        "failed": len(done) - len(graded),
        # What the batch would have taken with a single worker.
        "grading_seconds": sum(sheet["grading_seconds"] for sheet in graded),
        "mock": any(sheet.get("model") == "mock" for sheet in graded),
        "sheets": [{f: sheet[f] for f in fields if f in sheet} for sheet in sheets],
    }


def get_sheet(batch_id, sheet_id):
    sheet = common.table().get_item(Key=sheet_key(batch_id, sheet_id)).get("Item")
    if sheet is None:
        raise ApiError(404, "There is no such sheet in this batch")
    return {
        "sheet_id": sheet_id,
        "filename": sheet["filename"],
        "status": sheet["status"],
        "marks": sheet.get("marks"),
        "last_error": sheet.get("last_error"),
        "answers": json.loads(sheet.get("answers", "[]")),
        "is_pdf": sheet["object_key"].endswith(".pdf"),
        "scan_url": common.s3().generate_presigned_url(
            "get_object",
            Params={"Bucket": env("UPLOAD_BUCKET"), "Key": sheet["object_key"]},
            ExpiresIn=600,
        ),
    }


def retry_failed(batch_id):
    _, sheets = load(batch_id)
    queued = 0
    for sheet in sheets:
        if sheet["status"] != FAILED:
            continue
        try:
            common.table().update_item(
                Key=sheet_key(batch_id, sheet["sheet_id"]),
                UpdateExpression="SET #s = :waiting, attempts = :zero REMOVE last_error",
                ConditionExpression="#s = :failed",  # two clicks must not queue it twice
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":waiting": WAITING, ":failed": FAILED, ":zero": 0},
            )
        except ClientError as error:
            if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            continue
        common.sqs().send_message(
            QueueUrl=env("QUEUE_URL"), MessageBody=json.dumps({"key": sheet["object_key"]})
        )
        queued += 1
    return {"queued": queued}
