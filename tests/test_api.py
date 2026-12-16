import os

import boto3
import pytest
from conftest import QUESTIONS, call

import common
import worker

FILES = [{"name": "roll-1.png", "type": "image/png"}]
VALID = {"name": "OS quiz", "questions": QUESTIONS, "files": FILES}


@pytest.mark.parametrize("token", ["", "wrong-token", "right-token-and-more"])
def test_rejects_bad_tokens(aws, token):
    status, _ = call("POST /batches", VALID, token=token)
    assert status == 401


def test_progress_counts_come_from_the_sheets(batch, deliver):
    worker.handler(deliver("001"), None)
    _, body = call("GET /batches/{batch_id}", batch_id=batch)
    assert (body["total"], body["graded"], body["failed"]) == (2, 1, 0)
    assert body["complete"] is False and body["finished_at"] is None

    worker.handler(deliver("002"), None)
    _, body = call("GET /batches/{batch_id}", batch_id=batch)
    assert body["graded"] == 2 and body["complete"] is True
    assert body["finished_at"] >= body["started_at"]
    assert body["max_marks"] == 8


def test_sheet_detail_links_to_the_scan(batch, deliver):
    worker.handler(deliver("001"), None)
    status, body = call("GET /batches/{batch_id}/sheets/{sheet_id}", batch_id=batch, sheet_id="001")
    assert status == 200
    assert len(body["answers"]) == 2
    assert f"uploads/{batch}/001.png" in body["scan_url"]


def test_retry_queues_each_failed_sheet_once(batch, deliver, sheet):
    lease = worker.claim(batch, "001")
    worker.finish(batch, "001", lease, common.FAILED, last_error="bad key")
    assert call("POST /batches/{batch_id}/retry", batch_id=batch) == (200, {"queued": 1})
    assert call("POST /batches/{batch_id}/retry", batch_id=batch) == (200, {"queued": 0})

    message = boto3.client("sqs").receive_message(QueueUrl=os.environ["QUEUE_URL"])["Messages"][0]
    assert worker.object_keys(common.json.loads(message["Body"])) == [f"uploads/{batch}/001.png"]
    worker.handler(deliver("001"), None)
    assert sheet()["status"] == common.GRADED


def test_upload_form_limits_size_and_type(aws):
    _, body = call("POST /batches", VALID)
    fields = body["uploads"][0]["form"]["fields"]
    assert fields["Content-Type"] == "image/png"
    policy = common.json.loads(__import__("base64").b64decode(fields["policy"]))
    assert ["content-length-range", 1, common.MAX_UPLOAD_BYTES] in policy["conditions"]


@pytest.mark.parametrize(
    "change",
    [
        {"name": "  "},
        {"questions": []},
        {"questions": [{**QUESTIONS[0], "max_marks": 0}]},
        {"questions": [{**QUESTIONS[0], "max_marks": True}]},
        {"questions": [{**QUESTIONS[0], "max_marks": 2.3}]},
        {"files": []},
        {"files": FILES * 201},
        {"files": [{"name": "virus.exe", "type": "application/x-msdownload"}]},
    ],
)
def test_rejects_invalid_batches(aws, change):
    status, body = call("POST /batches", {**VALID, **change})
    assert status == 400
    assert body["error"]


def test_unknown_batch_is_a_404(aws):
    status, _ = call("GET /batches/{batch_id}", batch_id="nope")
    assert status == 404
