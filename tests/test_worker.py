"""The guarantees that matter: graded once, retried when useful, never stuck."""

import json

import common
import dead_letter
import worker
from graders import PermanentError, RetryableError

DONE = {"batchItemFailures": []}


def count_calls(monkeypatch, outcome=None):
    calls = []
    real_grade = worker.grade

    def fake_grade(*args):
        calls.append(args)
        if isinstance(outcome, Exception):
            raise outcome
        return real_grade(*args)

    monkeypatch.setattr(worker, "grade", fake_grade)
    return calls


def test_grades_a_sheet(deliver, sheet):
    assert worker.handler(deliver(), None) == DONE
    saved = sheet()
    answers = json.loads(saved["answers"])
    assert saved["status"] == common.GRADED
    assert float(saved["marks"]) == sum(answer["marks"] for answer in answers)
    assert "lease_token" not in saved


def test_duplicate_message_does_not_grade_twice(deliver, sheet, monkeypatch):
    calls = count_calls(monkeypatch)
    worker.handler(deliver(), None)
    first = sheet()
    assert worker.handler(deliver(), None) == DONE
    assert len(calls) == 1
    assert sheet() == first


def test_second_worker_backs_off_while_the_first_is_grading(batch, deliver, sheet, monkeypatch):
    calls = count_calls(monkeypatch)
    lease = worker.claim(batch, "001")
    event = deliver()
    result = worker.handler(event, None)
    # The message goes back to the queue: if the first worker dies, this one takes over.
    assert result["batchItemFailures"] == [{"itemIdentifier": event["Records"][0]["messageId"]}]
    assert calls == []
    assert sheet()["lease_token"] == lease


def test_takes_over_when_a_worker_crashed(batch, deliver, sheet, monkeypatch):
    monkeypatch.setenv("LEASE_SECONDS", "-1")  # a lease that has already run out
    worker.claim(batch, "001")
    monkeypatch.setenv("LEASE_SECONDS", "130")
    assert worker.handler(deliver(), None) == DONE
    assert sheet()["status"] == common.GRADED
    assert sheet()["attempts"] == 2


def test_slow_worker_cannot_overwrite_the_new_owner(batch, deliver, sheet, monkeypatch):
    monkeypatch.setenv("LEASE_SECONDS", "-1")
    old_lease = worker.claim(batch, "001")
    monkeypatch.setenv("LEASE_SECONDS", "130")
    worker.handler(deliver(), None)
    worker.finish(batch, "001", old_lease, common.FAILED, last_error="too late")
    assert sheet()["status"] == common.GRADED


def test_retryable_error_goes_back_to_the_queue(deliver, sheet, monkeypatch):
    count_calls(monkeypatch, RetryableError("Gemini answered 429"))
    assert len(worker.handler(deliver(), None)["batchItemFailures"]) == 1
    assert sheet()["status"] == common.RETRYING
    assert sheet()["last_error"] == "Gemini answered 429"


def test_success_after_a_retry_clears_the_error(deliver, sheet, monkeypatch):
    with monkeypatch.context() as patch:
        count_calls(patch, RetryableError("Gemini answered 429"))
        worker.handler(deliver(), None)
    worker.handler(deliver(attempt=2), None)
    assert sheet()["status"] == common.GRADED
    assert "last_error" not in sheet()


def test_permanent_error_is_not_retried(deliver, sheet, monkeypatch):
    count_calls(monkeypatch, PermanentError("Gemini rejected the request (403)"))
    assert worker.handler(deliver(), None) == DONE
    assert sheet()["status"] == common.FAILED


def test_file_over_the_limit_fails_without_calling_the_grader(deliver, sheet, monkeypatch):
    calls = count_calls(monkeypatch)
    monkeypatch.setattr(worker, "MAX_UPLOAD_BYTES", 1)
    assert worker.handler(deliver(), None) == DONE
    assert sheet()["status"] == common.FAILED
    assert calls == []


def test_backoff_grows_and_ends_at_zero(monkeypatch):
    def delay(attempt, **kwargs):
        message = {"attributes": {"ApproximateReceiveCount": str(attempt)}}
        return worker.retry_delay(message, **kwargs)

    monkeypatch.setattr(worker.random, "uniform", lambda low, high: high)
    assert [delay(n) for n in (1, 2, 3, 4)] == [10, 20, 40, 80]
    assert delay(1, retry_after=60) == 60
    assert delay(5) == 0


def test_s3_test_event_is_ignored(aws):
    event = {"Records": [{"messageId": "1", "body": json.dumps({"Event": "s3:TestEvent"})}]}
    assert worker.handler(event, None) == DONE


def test_dead_letter_marks_the_sheet_failed(batch, deliver, sheet):
    worker.claim(batch, "001")  # crashed: the lease was never released
    dead_letter.handler(deliver(), None)
    assert sheet()["status"] == common.FAILED
    assert sheet()["last_error"]


def test_dead_letter_never_overwrites_a_result(deliver, sheet):
    worker.handler(deliver(), None)
    dead_letter.handler(deliver(), None)
    assert sheet()["status"] == common.GRADED
