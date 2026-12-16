import json
import os

import boto3
import pytest
from moto import mock_aws

os.environ.update(
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",
    AWS_DEFAULT_REGION="ap-south-1",
    AWS_REGION="ap-south-1",
    TABLE_NAME="sheets",
    UPLOAD_BUCKET="uploads",
    API_TOKEN="right-token",
    GEMINI_API_KEY="test-key",
    GEMINI_MODEL="test-model",
    GRADER="mock",
    MOCK_SECONDS="0,0",
    LEASE_SECONDS="130",
    MAX_ATTEMPTS="5",
)
os.environ.pop("AWS_ENDPOINT_URL", None)

import api  # noqa: E402
import common  # noqa: E402

QUESTIONS = [
    {"question": "What is a process?", "model_answer": "A running program", "max_marks": 5},
    {"question": "What is a thread?", "model_answer": "A unit of execution", "max_marks": 3},
]


@pytest.fixture
def aws():
    """Fresh in-memory S3, SQS and DynamoDB for each test."""
    caches = (common.table, common.s3, common.sqs, common.secret)
    for cached in caches:
        cached.cache_clear()
    with mock_aws():
        region = os.environ["AWS_REGION"]
        boto3.client("s3").create_bucket(
            Bucket="uploads", CreateBucketConfiguration={"LocationConstraint": region}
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
        os.environ["QUEUE_URL"] = boto3.client("sqs").create_queue(QueueName="grading")["QueueUrl"]
        yield
    for cached in caches:
        cached.cache_clear()


def call(route, body=None, token="right-token", **path):
    response = api.handler(
        {
            "routeKey": route,
            "headers": {"authorization": f"Bearer {token}"},
            "pathParameters": path,
            "body": json.dumps(body) if body is not None else None,
        },
        None,
    )
    return response["statusCode"], json.loads(response["body"])


@pytest.fixture
def batch(aws):
    """A batch with two uploaded sheets. Returns the batch id."""
    status, body = call(
        "POST /batches",
        {
            "name": "Operating Systems",
            "questions": QUESTIONS,
            "files": [{"name": f"roll-{n}.png", "type": "image/png"} for n in (1, 2)],
        },
    )
    assert status == 201
    for upload in body["uploads"]:
        common.s3().put_object(
            Bucket="uploads", Key=upload["form"]["fields"]["key"], Body=upload["sheet_id"].encode()
        )
    return body["batch_id"]


@pytest.fixture
def deliver(batch):
    """Send a sheet through the real queue and build the event Lambda would receive."""

    def _deliver(sheet_id="001", attempt=1):
        queue = boto3.client("sqs")
        record = {"s3": {"object": {"key": f"uploads/{batch}/{sheet_id}.png"}}}
        queue.send_message(
            QueueUrl=os.environ["QUEUE_URL"], MessageBody=json.dumps({"Records": [record]})
        )
        message = queue.receive_message(QueueUrl=os.environ["QUEUE_URL"])["Messages"][0]
        return {
            "Records": [
                {
                    "messageId": message["MessageId"],
                    "receiptHandle": message["ReceiptHandle"],
                    "body": message["Body"],
                    "attributes": {"ApproximateReceiveCount": str(attempt)},
                }
            ]
        }

    return _deliver


@pytest.fixture
def sheet(batch):
    def _sheet(sheet_id="001"):
        return common.table().get_item(Key=common.sheet_key(batch, sheet_id))["Item"]

    return _sheet
