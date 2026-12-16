"""Marks a sheet as failed once the queue has given up on it.

This also catches crashes and timeouts, where the worker never got the chance
to record anything itself.
"""

import json

from botocore.exceptions import ClientError

import common
from common import FAILED, GRADED, emit_metrics, log, now, sheet_key
from worker import object_keys, parse_key


def handler(event, context):
    for message in event["Records"]:
        for key in object_keys(json.loads(message["body"])):
            batch_id, sheet_id, _ = parse_key(key)
            mark_failed(batch_id, sheet_id)


def mark_failed(batch_id, sheet_id):
    try:
        common.table().update_item(
            Key=sheet_key(batch_id, sheet_id),
            UpdateExpression=(
                "SET #s = :failed, finished_at = :now, "
                "last_error = if_not_exists(last_error, :unknown) "
                "REMOVE lease_token, lease_until"
            ),
            # A late duplicate must not overwrite a good result.
            ConditionExpression="attribute_exists(pk) AND #s <> :graded",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":failed": FAILED,
                ":graded": GRADED,
                ":now": now(),
                ":unknown": "The grader stopped without reporting an error",
            },
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return
    emit_metrics(SheetsFailed=1)
    log("Gave up on sheet", batch_id=batch_id, sheet_id=sheet_id)
