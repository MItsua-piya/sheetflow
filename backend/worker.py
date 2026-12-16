"""Grades one sheet per invocation. Triggered by the SQS queue.

SQS delivers every message at least once, so the same sheet can arrive twice.
Two conditional writes make that harmless:
  claim()  only one worker can hold the lease on a sheet
  finish() a result is saved only by the worker that still holds the lease
"""

import json
import os
import random
import time
import urllib.parse
import uuid
from decimal import Decimal

from botocore.exceptions import ClientError

import common
from common import (
    CONTENT_TYPES,
    FAILED,
    GRADED,
    MAX_UPLOAD_BYTES,
    PROCESSING,
    RETRYING,
    WAITING,
    batch_key,
    emit_metrics,
    env,
    log,
    now,
    sheet_key,
)
from graders import PermanentError, RetryableError, grade

REVIEW_BELOW_CONFIDENCE = 0.7


class AlreadyDone(Exception):
    """A duplicate message for a sheet that is finished."""


class HeldByAnotherWorker(Exception):
    """A duplicate message for a sheet that is being graded right now."""

    def __init__(self, seconds_left):
        super().__init__("Another worker is grading this sheet")
        self.seconds_left = seconds_left


def handler(event, context):
    failures = []
    for message in event["Records"]:
        if not process_message(message):
            failures.append({"itemIdentifier": message["messageId"]})
    # Only the listed messages go back to the queue.
    return {"batchItemFailures": failures}


def process_message(message):
    """Return True when the message is finished with, False to have it redelivered."""
    for key in object_keys(json.loads(message["body"])):
        batch_id, sheet_id, content_type = parse_key(key)
        try:
            lease = claim(batch_id, sheet_id)
        except AlreadyDone:
            log("Skipped duplicate", batch_id=batch_id, sheet_id=sheet_id)
            continue
        except HeldByAnotherWorker as error:
            delay_redelivery(message, error.seconds_left + 5)
            return False

        started = time.monotonic()
        try:
            result = grade_object(key, batch_id, content_type)
        except PermanentError as error:
            finish(batch_id, sheet_id, lease, FAILED, last_error=str(error))
            emit_metrics(SheetsFailed=1)
        except RetryableError as error:
            finish(batch_id, sheet_id, lease, RETRYING, last_error=str(error))
            emit_metrics(SheetRetries=1)
            log("Will retry", batch_id=batch_id, sheet_id=sheet_id, error=str(error))
            delay_redelivery(message, retry_delay(message, error.retry_after))
            return False
        else:
            seconds = round(time.monotonic() - started, 2)
            save_result(batch_id, sheet_id, lease, result, seconds)
            emit_metrics(
                SheetsGraded=1,
                GradingSeconds=seconds,
                TokensIn=result["tokens_in"],
                TokensOut=result["tokens_out"],
            )
    return True


def object_keys(body):
    """Accept S3 upload events and the plain messages sent by the retry button."""
    if "key" in body:
        return [body["key"]]
    # S3 sends one test event with no Records when the notification is created.
    return [
        urllib.parse.unquote_plus(record["s3"]["object"]["key"])
        for record in body.get("Records", [])
    ]


def parse_key(key):
    """uploads/<batch>/<sheet>.<ext>"""
    _, batch_id, filename = key.split("/")
    sheet_id, extension = filename.rsplit(".", 1)
    return batch_id, sheet_id, CONTENT_TYPES[extension]


def claim(batch_id, sheet_id):
    """Take the lease on a sheet, or raise if someone else has it or it is done."""
    token = uuid.uuid4().hex
    current = now()
    try:
        common.table().update_item(
            Key=sheet_key(batch_id, sheet_id),
            UpdateExpression=(
                "SET #s = :processing, lease_token = :token, lease_until = :until, "
                "first_started_at = if_not_exists(first_started_at, :now) ADD attempts :one"
            ),
            ConditionExpression=(
                "#s IN (:waiting, :retrying) OR (#s = :processing AND lease_until < :now)"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":processing": PROCESSING,
                ":waiting": WAITING,
                ":retrying": RETRYING,
                ":token": token,
                ":until": current + int(env("LEASE_SECONDS")),
                ":now": current,
                ":one": 1,
            },
            ReturnValuesOnConditionCheckFailure="ALL_OLD",
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        sheet = error.response.get("Item", {})
        if sheet.get("status", {}).get("S") == PROCESSING:
            raise HeldByAnotherWorker(
                max(0, int(Decimal(sheet["lease_until"]["N"]) - current))
            ) from error
        raise AlreadyDone from error
    return token


def grade_object(key, batch_id, content_type):
    batch = common.table().get_item(Key=batch_key(batch_id))["Item"]
    stored = common.s3().get_object(Bucket=env("UPLOAD_BUCKET"), Key=key)
    if stored["ContentLength"] > MAX_UPLOAD_BYTES:
        raise PermanentError("The file is larger than 10 MB")
    return grade(stored["Body"].read(), content_type, json.loads(batch["questions"]))


def save_result(batch_id, sheet_id, lease, result, seconds):
    answers = result["answers"]
    finish(
        batch_id,
        sheet_id,
        lease,
        GRADED,
        marks=Decimal(str(sum(answer["marks"] for answer in answers))),
        needs_review=any(a["confidence"] < REVIEW_BELOW_CONFIDENCE for a in answers),
        answers=json.dumps(answers, ensure_ascii=False),
        grading_seconds=Decimal(str(seconds)),
        model=result["model"],
        tokens_in=result["tokens_in"],
        tokens_out=result["tokens_out"],
    )


def finish(batch_id, sheet_id, lease, status, **fields):
    """Save the outcome, unless our lease expired and another worker took over."""
    values = {"status": status, "finished_at": now(), **fields}
    remove = " REMOVE lease_token, lease_until"
    if status == GRADED:
        remove += ", last_error"
    try:
        common.table().update_item(
            Key=sheet_key(batch_id, sheet_id),
            UpdateExpression="SET " + ", ".join(f"#{name} = :{name}" for name in values) + remove,
            ConditionExpression="lease_token = :lease",
            ExpressionAttributeNames={f"#{name}": name for name in values},
            ExpressionAttributeValues={
                ":lease": lease,
                **{f":{name}": value for name, value in values.items()},
            },
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        log("Lease lost, result dropped", batch_id=batch_id, sheet_id=sheet_id)


def retry_delay(message, retry_after=None):
    """Exponential backoff with jitter, so throttled workers do not retry in step."""
    attempt = int(message["attributes"]["ApproximateReceiveCount"])
    if attempt >= int(env("MAX_ATTEMPTS")):
        return 0  # Last attempt: let SQS move it to the dead-letter queue right away.
    base = float(os.environ.get("RETRY_BASE_SECONDS", "10"))
    delay = min(300, base * 2 ** (attempt - 1)) * random.uniform(0.5, 1)
    return int(max(delay, min(retry_after or 0, 600)))


def delay_redelivery(message, seconds):
    common.sqs().change_message_visibility(
        QueueUrl=env("QUEUE_URL"),
        ReceiptHandle=message["receiptHandle"],
        VisibilityTimeout=int(seconds),
    )
