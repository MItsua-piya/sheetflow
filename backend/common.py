"""Things every function needs: configuration, AWS clients, secrets and metrics."""

import json
import os
import time
from decimal import Decimal
from functools import lru_cache

import boto3
from botocore.config import Config

# A sheet is always in exactly one of these states.
WAITING = "WAITING"  # created, not picked up by a worker yet
PROCESSING = "PROCESSING"  # a worker holds the lease
RETRYING = "RETRYING"  # last attempt failed, the queue will redeliver it
GRADED = "GRADED"  # finished
FAILED = "FAILED"  # gave up, can be retried from the dashboard

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
FILE_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "application/pdf": "pdf",
}
CONTENT_TYPES = {ext: mime for mime, ext in FILE_TYPES.items()}


def env(name, default=None):
    value = os.environ.get(name, default)
    if value is None:
        raise RuntimeError(f"Missing environment variable {name}")
    return value


@lru_cache
def table():
    return boto3.resource("dynamodb").Table(env("TABLE_NAME"))


@lru_cache
def sqs():
    return boto3.client("sqs")


@lru_cache
def s3():
    local_endpoint = os.environ.get("AWS_ENDPOINT_URL")
    if local_endpoint:
        return boto3.client("s3", config=Config(s3={"addressing_style": "path"}))
    # Presigned URLs must point at the regional endpoint. The global one answers
    # with a redirect for new buckets, and browsers refuse to follow it on upload.
    region = env("AWS_REGION")
    return boto3.client(
        "s3",
        endpoint_url=f"https://s3.{region}.amazonaws.com",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


@lru_cache
def secret(name):
    """Read a secret from SSM Parameter Store once per warm container.

    Locally, the plain environment variable (for example API_TOKEN) is used.
    """
    if name in os.environ:
        return os.environ[name]
    parameter = env(f"{name}_PARAMETER")
    response = boto3.client("ssm").get_parameter(Name=parameter, WithDecryption=True)
    return response["Parameter"]["Value"]


def batch_key(batch_id):
    return {"pk": f"BATCH#{batch_id}", "sk": "META"}


def sheet_key(batch_id, sheet_id):
    return {"pk": f"BATCH#{batch_id}", "sk": f"SHEET#{sheet_id}"}


def now():
    return Decimal(str(round(time.time(), 3)))


def to_json(value):
    def convert(item):
        if isinstance(item, Decimal):
            return int(item) if item == item.to_integral_value() else float(item)
        raise TypeError(f"Cannot serialise {type(item)}")

    return json.dumps(value, default=convert)


def log(message, **fields):
    print(to_json({"message": message, **fields}))


def emit_metrics(**metrics):
    """Publish CloudWatch metrics by printing one log line (Embedded Metric Format).

    No API call, so it adds no latency to the function.
    """
    print(
        to_json(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": "SheetFlow",
                            "Dimensions": [["Environment"]],
                            "Metrics": [
                                {
                                    "Name": name,
                                    "Unit": "Seconds" if name.endswith("Seconds") else "Count",
                                }
                                for name in metrics
                            ],
                        }
                    ],
                },
                "Environment": os.environ.get("ENVIRONMENT", "local"),
                **metrics,
            }
        )
    )
