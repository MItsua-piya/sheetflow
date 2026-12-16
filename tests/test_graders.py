import io
import json
import urllib.error

import pytest

import graders
from graders import PermanentError, RetryableError

QUESTIONS = [{"id": "1", "question": "Q", "model_answer": "A", "max_marks": 5}]


def answer(**changes):
    base = {
        "question_id": "1",
        "transcript": "text",
        "marks": 3,
        "feedback": "ok",
        "confidence": 0.9,
    }
    return {**base, **changes}


def gemini_says(monkeypatch, text=None, error=None, payload=None):
    requests = []

    def fake_urlopen(request, timeout):
        requests.append(request)
        if error:
            raise error
        body = payload or {
            "candidates": [
                {"content": {"parts": [{"text": "thinking", "thought": True}, {"text": text}]}}
            ],
            "usageMetadata": {
                "promptTokenCount": 1000,
                "candidatesTokenCount": 200,
                "thoughtsTokenCount": 50,
            },
        }
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(graders.urllib.request, "urlopen", fake_urlopen)
    return requests


def http_error(code, headers=None):
    return urllib.error.HTTPError("url", code, "", headers or {}, io.BytesIO(b"detail"))


def test_reads_a_gemini_answer(monkeypatch):
    requests = gemini_says(monkeypatch, json.dumps({"answers": [answer()]}))
    result = graders.grade_with_gemini(b"scan", "image/png", QUESTIONS)
    assert result["answers"][0]["marks"] == 3
    assert (result["tokens_in"], result["tokens_out"]) == (1000, 250)
    assert "test-key" not in requests[0].full_url  # keys in URLs end up in logs


@pytest.mark.parametrize("code", [429, 500, 503])
def test_busy_gemini_is_retryable(monkeypatch, code):
    gemini_says(monkeypatch, error=http_error(code, {"Retry-After": "30"}))
    with pytest.raises(RetryableError) as caught:
        graders.grade_with_gemini(b"scan", "image/png", QUESTIONS)
    assert caught.value.retry_after == 30


@pytest.mark.parametrize("code", [400, 403, 404])
def test_rejected_request_is_permanent(monkeypatch, code):
    gemini_says(monkeypatch, error=http_error(code))
    with pytest.raises(PermanentError):
        graders.grade_with_gemini(b"scan", "image/png", QUESTIONS)


def test_timeout_is_retryable(monkeypatch):
    gemini_says(monkeypatch, error=TimeoutError("timed out"))
    with pytest.raises(RetryableError):
        graders.grade_with_gemini(b"scan", "image/png", QUESTIONS)


@pytest.mark.parametrize("payload", [{"candidates": []}, {"candidates": [{"content": {}}]}])
def test_empty_answer_is_retryable(monkeypatch, payload):
    gemini_says(monkeypatch, payload=payload)
    with pytest.raises(RetryableError):
        graders.grade_with_gemini(b"scan", "image/png", QUESTIONS)


@pytest.mark.parametrize(
    "answers",
    [
        "not a list",
        ["not an object"],
        [],  # skipped the question
        [answer(marks=6)],  # more than max_marks
        [answer(marks=-1)],
        [answer(marks="five")],
        [answer(marks=float("nan"))],
        [answer(confidence=None)],
    ],
)
def test_bad_model_output_is_never_saved(answers):
    with pytest.raises(RetryableError):
        graders.check_answers(answers, QUESTIONS)


def test_marks_are_rounded_to_half_steps():
    assert graders.check_answers([answer(marks=3.3)], QUESTIONS)[0]["marks"] == 3.5
