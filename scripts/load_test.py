"""Measure how long a batch takes with different numbers of workers.

Against the local version, one run at a time:
  python scripts/load_test.py --api http://localhost:8000/api --token local --count 40

Against AWS, changing the number of workers between runs:
  python scripts/load_test.py --api <api_url> --token <token>
      --function sheetflow-worker --concurrency 2 5 10 20

Every run is added to results/results.csv, and results/scaling.png is redrawn.
"""

import argparse
import csv
import json
import statistics
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from make_sheets import draw_sheet

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = [
    {
        "question": "Differentiate between a process and a thread.",
        "model_answer": "A process is a program in execution with its own address space. A thread "
        "is a unit of execution inside a process. Threads share memory and files but have their "
        "own stack and registers, and are cheaper to create and switch.",
        "max_marks": 5,
    },
    {
        "question": "State the four necessary conditions for deadlock.",
        "model_answer": "Mutual exclusion, hold and wait, no preemption, circular wait. "
        "One mark for each.",
        "max_marks": 4,
    },
    {
        "question": "What is a page fault and how is it handled?",
        "model_answer": "A process accesses a page that is not in main memory. The OS traps, finds "
        "the page on disk, loads it into a free frame (evicting one if needed), updates the page "
        "table and restarts the instruction.",
        "max_marks": 6,
    },
]
COLUMNS = [
    "run_at",
    "grader",
    "workers",
    "sheets",
    "failed",
    "total_seconds",
    "sheets_per_minute",
    "median_seconds",
    "p95_seconds",
    "extra_attempts",
    "tokens_in",
    "tokens_out",
    "estimated_usd",
]


def request(url, method="GET", token=None, body=None, content_type="application/json"):
    headers = {"content-type": content_type}
    if token:
        headers["authorization"] = f"Bearer {token}"
    call = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(call, timeout=60) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")[:500]
        raise SystemExit(f"{method} {url.split('?')[0]} answered {error.code}: {detail}") from error


def upload(form, data):
    """Send one file with the presigned form, as a browser would."""
    boundary = uuid.uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in form["fields"].items()
    ]
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="sheet.jpg"\r\n'
        f"Content-Type: image/jpeg\r\n\r\n".encode()
    )
    body = b"".join(parts) + data + f"\r\n--{boundary}--\r\n".encode()
    kind = f"multipart/form-data; boundary={boundary}"
    request(form["url"], "POST", body=body, content_type=kind)


def jpeg(number):
    from io import BytesIO

    buffer = BytesIO()
    draw_sheet(number).save(buffer, "JPEG", quality=80)
    return buffer.getvalue()


def set_workers(function, workers, region):
    """Change the concurrency cap on the queue trigger, and wait until it is active."""
    import boto3

    client = boto3.client("lambda", region_name=region)
    mapping = client.list_event_source_mappings(FunctionName=function)["EventSourceMappings"][0]
    client.update_event_source_mapping(
        UUID=mapping["UUID"], ScalingConfig={"MaximumConcurrency": workers}
    )
    while client.get_event_source_mapping(UUID=mapping["UUID"])["State"] != "Enabled":
        time.sleep(3)
    return mapping.get("ScalingConfig", {}).get("MaximumConcurrency")


def run(options, sheets, workers):
    files = [{"name": f"roll-{n:03d}.jpg", "type": "image/jpeg"} for n in range(1, len(sheets) + 1)]
    body = {
        "name": f"Load test, {len(sheets)} sheets, {workers} workers",
        "questions": QUESTIONS,
        "files": files,
    }
    created = json.loads(
        request(f"{options.api}/batches", "POST", options.token, json.dumps(body).encode())
    )
    with ThreadPoolExecutor(16) as pool:
        forms = [item["form"] for item in created["uploads"]]
        list(pool.map(upload, forms, sheets))

    url = f"{options.api}/batches/{created['batch_id']}"
    while True:
        batch = json.loads(request(url, token=options.token))
        done = batch["graded"] + batch["failed"]
        print(f"\r  {done} of {batch['total']} done", end="", flush=True)
        if batch["complete"]:
            print()
            break
        time.sleep(3)

    graded = [sheet for sheet in batch["sheets"] if sheet["status"] == "GRADED"]
    if not graded:
        raise SystemExit("No sheet was graded. Open the batch in the dashboard to see why.")
    times = sorted(float(sheet["grading_seconds"]) for sheet in graded)
    total = batch["finished_at"] - batch["started_at"]
    tokens_in = sum(sheet.get("tokens_in", 0) for sheet in graded)
    tokens_out = sum(sheet.get("tokens_out", 0) for sheet in graded)
    cost = (
        sum(times) * options.memory_gb * options.lambda_price
        + tokens_in / 1e6 * options.input_price
        + tokens_out / 1e6 * options.output_price
    )
    return {
        "run_at": datetime.now().isoformat(timespec="seconds"),
        "grader": "mock" if batch["mock"] else "gemini",
        "workers": workers,
        "sheets": batch["total"],
        "failed": batch["failed"],
        "total_seconds": round(total, 1),
        "sheets_per_minute": round(len(graded) / total * 60, 1),
        "median_seconds": round(statistics.median(times), 1),
        "p95_seconds": round(times[max(0, -(-len(times) * 95 // 100) - 1)], 1),
        "extra_attempts": sum(max(0, sheet["attempts"] - 1) for sheet in batch["sheets"]),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "estimated_usd": round(cost, 5),
    }


def save(row, folder):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "results.csv"
    is_new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, COLUMNS)
        if is_new:
            writer.writeheader()
        writer.writerow(row)
    with path.open(encoding="utf-8") as file:
        return list(csv.DictReader(file))


def draw_chart(rows, latest, folder):
    """Plot the newest run for each worker count, for the same grader and batch size."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    same = [
        r for r in rows if (r["grader"], int(r["sheets"])) == (latest["grader"], latest["sheets"])
    ]
    newest = {int(row["workers"]): row for row in same}
    workers = sorted(newest)
    if len(workers) < 2:
        return None
    minutes = [float(newest[w]["total_seconds"]) / 60 for w in workers]

    figure, axes = plt.subplots(figsize=(8, 4.5), layout="constrained")
    axes.plot(workers, minutes, color="#1b2a5e", marker="o", linewidth=2)
    for x, y in zip(workers, minutes, strict=True):
        axes.annotate(f"{y:.1f} min", (x, y), textcoords="offset points", xytext=(8, 8))
    axes.set_title(
        f"Time to grade {latest['sheets']} sheets ({latest['grader']} grader)", loc="left"
    )
    axes.set_xlabel("Sheets graded at the same time")
    axes.set_ylabel("Minutes")
    axes.set_xticks(workers)
    axes.set_ylim(0, max(minutes) * 1.15)
    axes.set_xlim(0, max(workers) * 1.12)
    axes.spines[["top", "right"]].set_visible(False)
    axes.grid(axis="y", color="#d9e2e4")
    path = folder / "scaling.png"
    figure.savefig(path, dpi=150)
    return path


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--api", required=True, help="api_url from terraform output")
    parser.add_argument("--token", required=True, help="dashboard access token")
    parser.add_argument("--count", type=int, default=120, help="sheets per run, at most 200")
    parser.add_argument("--function", help="worker function name, to change concurrency on AWS")
    parser.add_argument("--concurrency", type=int, nargs="+", default=[10], help="AWS minimum is 2")
    parser.add_argument("--region", default="ap-south-1")
    parser.add_argument("--out", type=Path, default=ROOT / "results")
    parser.add_argument("--memory-gb", type=float, default=0.5)
    parser.add_argument(
        "--lambda-price", type=float, default=0.0000133334, help="USD per GB-second"
    )
    parser.add_argument("--input-price", type=float, default=0, help="USD per million tokens in")
    parser.add_argument("--output-price", type=float, default=0, help="USD per million tokens out")
    options = parser.parse_args()
    options.api = options.api.rstrip("/")
    if len(options.concurrency) > 1 and not options.function:
        parser.error("--function is needed to test more than one concurrency")

    print(f"Drawing {options.count} sheets")
    sheets = [jpeg(number) for number in range(1, options.count + 1)]
    original = None
    try:
        for workers in options.concurrency:
            print(f"{workers} workers")
            if options.function:
                previous = set_workers(options.function, workers, options.region)
                original = original or previous
            row = run(options, sheets, workers)
            rows = save(row, options.out)
            chart = draw_chart(rows, row, options.out)
            print(
                f"  {row['total_seconds']} s in total, {row['sheets_per_minute']} sheets a minute, "
                f"{row['failed']} failed, about ${row['estimated_usd']}"
            )
    finally:
        if original:
            set_workers(options.function, original, options.region)
            print(f"Concurrency set back to {original}")
    print(f"Saved {options.out / 'results.csv'}" + (f" and {chart}" if chart else ""))


if __name__ == "__main__":
    main()
