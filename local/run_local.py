"""Run the whole project on your laptop. No AWS account, no cost.

python local/run_local.py
python local/run_local.py --workers 20 --failure-rate 0.15
python local/run_local.py --gemini          (needs GEMINI_API_KEY)

moto stands in for S3, SQS and DynamoDB, and a few threads stand in for
API Gateway and Lambda. The code in backend/ runs exactly as it does on AWS.
"""

import argparse
import json
import mimetypes
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AWS_PORT = 5055
TOKEN = "local"
MAX_ATTEMPTS = 5

ROUTES = [
    ("POST", r"/batches", "POST /batches"),
    ("GET", r"/batches/(?P<batch_id>[^/]+)", "GET /batches/{batch_id}"),
    (
        "GET",
        r"/batches/(?P<batch_id>[^/]+)/sheets/(?P<sheet_id>[^/]+)",
        "GET /batches/{batch_id}/sheets/{sheet_id}",
    ),
    ("POST", r"/batches/(?P<batch_id>[^/]+)/retry", "POST /batches/{batch_id}/retry"),
]


def configure(options):
    """Set the variables that Terraform sets on AWS."""
    os.environ.update(
        AWS_ACCESS_KEY_ID="local",
        AWS_SECRET_ACCESS_KEY="local",
        AWS_REGION="ap-south-1",
        AWS_DEFAULT_REGION="ap-south-1",
        AWS_ENDPOINT_URL=f"http://127.0.0.1:{AWS_PORT}",
        TABLE_NAME="sheets",
        UPLOAD_BUCKET="uploads",
        API_TOKEN=TOKEN,
        LEASE_SECONDS="130",
        MAX_ATTEMPTS=str(MAX_ATTEMPTS),
        GRADER="gemini" if options.gemini else "mock",
        MOCK_SECONDS=options.mock_seconds,
        MOCK_FAILURE_RATE=str(options.failure_rate),
    )
    if options.gemini:
        if not os.environ.get("GEMINI_API_KEY"):
            sys.exit("Set the GEMINI_API_KEY environment variable first.")
        os.environ.setdefault("GEMINI_MODEL", "gemini-3.8-flash")
    else:
        os.environ["RETRY_BASE_SECONDS"] = "2"
    sys.path.insert(0, str(ROOT / "backend"))


def create_resources():
    import boto3

    s3, sqs = boto3.client("s3"), boto3.client("sqs")
    dead = sqs.create_queue(QueueName="dead-letters")["QueueUrl"]
    dead_arn = sqs.get_queue_attributes(QueueUrl=dead, AttributeNames=["QueueArn"])["Attributes"]
    queue = sqs.create_queue(
        QueueName="grading",
        Attributes={
            "VisibilityTimeout": "720",
            "RedrivePolicy": json.dumps(
                {"deadLetterTargetArn": dead_arn["QueueArn"], "maxReceiveCount": MAX_ATTEMPTS}
            ),
        },
    )["QueueUrl"]
    queue_arn = sqs.get_queue_attributes(QueueUrl=queue, AttributeNames=["QueueArn"])["Attributes"]
    os.environ["QUEUE_URL"] = queue

    s3.create_bucket(
        Bucket="uploads", CreateBucketConfiguration={"LocationConstraint": "ap-south-1"}
    )
    s3.put_bucket_notification_configuration(
        Bucket="uploads",
        NotificationConfiguration={
            "QueueConfigurations": [
                {"QueueArn": queue_arn["QueueArn"], "Events": ["s3:ObjectCreated:*"]}
            ]
        },
    )
    boto3.client("dynamodb").create_table(
        TableName="sheets",
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    return queue, dead


def poll_queue(queue, handler):
    """Do what Lambda does with SQS: receive, invoke, delete unless it failed."""
    import boto3

    sqs = boto3.client("sqs")
    while True:
        messages = sqs.receive_message(
            QueueUrl=queue, MaxNumberOfMessages=1, AttributeNames=["All"]
        ).get("Messages", [])
        if not messages:
            time.sleep(0.3)
            continue
        message = messages[0]
        record = {
            "messageId": message["MessageId"],
            "receiptHandle": message["ReceiptHandle"],
            "body": message["Body"],
            "attributes": message["Attributes"],
        }
        try:
            result = handler({"Records": [record]}, None) or {}
        except Exception as error:  # noqa: BLE001 - Lambda also survives a crashing handler
            print(f"Worker crashed: {error!r}")
            continue
        if not result.get("batchItemFailures"):
            sqs.delete_message(QueueUrl=queue, ReceiptHandle=message["ReceiptHandle"])


class LocalGateway(BaseHTTPRequestHandler):
    """Serves the dashboard and passes /api calls to the API function."""

    def do_GET(self):
        if self.path.startswith("/api/"):
            return self.call_api("GET")
        path = self.path.split("?")[0].lstrip("/") or "index.html"
        file = (ROOT / "frontend" / path).resolve()
        if not file.is_relative_to(ROOT / "frontend") or not file.is_file():
            return self.reply(404, "text/plain", b"Not found")
        kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        self.reply(200, "text/javascript" if file.suffix == ".js" else kind, file.read_bytes())

    def do_POST(self):
        self.call_api("POST")

    def call_api(self, method):
        import api

        body = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
        event = {
            "routeKey": "$default",
            "headers": {name.lower(): value for name, value in self.headers.items()},
            "body": body,
        }
        for verb, pattern, route_key in ROUTES:
            match = re.fullmatch("/api" + pattern, self.path)
            if match and verb == method:
                event.update(routeKey=route_key, pathParameters=match.groupdict())
        response = api.handler(event, None)
        self.reply(response["statusCode"], "application/json", response["body"].encode())

    def reply(self, status, content_type, body):
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--workers", type=int, default=10, help="sheets graded at the same time")
    parser.add_argument("--mock-seconds", default="2,5", help="shortest,longest grading time")
    parser.add_argument("--failure-rate", type=float, default=0, help="0.15 fails 15%% of calls")
    parser.add_argument("--gemini", action="store_true", help="grade with Gemini, not the mock")
    options = parser.parse_args()
    configure(options)

    import logging

    from moto.server import ThreadedMotoServer

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    ThreadedMotoServer(ip_address="127.0.0.1", port=AWS_PORT, verbose=False).start()
    queue, dead = create_resources()

    import dead_letter
    import worker

    jobs = [(queue, worker.handler)] * options.workers + [(dead, dead_letter.handler)]
    for job in jobs:
        threading.Thread(target=poll_queue, args=job, daemon=True).start()

    print(f"\nDashboard:    http://localhost:{options.port}")
    print(f"Access token: {TOKEN}")
    print(f"Grader:       {os.environ['GRADER']}, {options.workers} workers")
    print("Press Ctrl+C to stop. Everything is kept in memory and disappears when you do.\n")
    try:
        ThreadingHTTPServer(("127.0.0.1", options.port), LocalGateway).serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")


if __name__ == "__main__":
    main()
