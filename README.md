# SheetFlow

Grades a whole batch of handwritten answer sheets in parallel on AWS. Upload up to 200 scans, watch marks land on each sheet, and check the ones the grader was unsure about.

![Dashboard with 120 sheets, partly graded](docs/dashboard.png)

*Local run with the mock grader.*

**Built with:** Python, AWS Lambda, SQS, S3, DynamoDB, API Gateway, CloudFront, CloudWatch, Terraform, GitHub Actions, Gemini

## How it works

```mermaid
flowchart LR
    B[Browser] -->|1. create batch| G[API Gateway]
    G --> A[API Lambda]
    A --> D[(DynamoDB)]
    B -->|2. upload scans directly| S[(S3)]
    S -->|3. one message per scan| Q[SQS queue]
    Q -->|4. up to N at once| W[Worker Lambda]
    W -->|5. grade| M[Gemini API]
    W -->|6. save marks| D
    Q -->|after 5 failed attempts| X[Dead-letter queue]
    X --> F[Dead-letter Lambda]
    F -->|mark as failed| D
```

The browser asks the API for progress every two seconds until the batch is finished.

## Run it on your laptop

You need Python 3.11 or newer. No AWS account, no cost.

```
pip install -r requirements-dev.txt
python scripts/make_sheets.py --count 120
python local/run_local.py
```

Open http://localhost:8000, enter the token `local`, choose **Use example questions**, and add the files from `sample-sheets/`.

To watch retries happen, add `--workers 20 --failure-rate 0.25`. Marks are made up until you turn on Gemini.

Run the tests with `pytest`.

### Grade with Gemini

Get an API key from [Google AI Studio](https://aistudio.google.com/apikey), then try one sheet:

```
export GEMINI_API_KEY=...            # PowerShell: $env:GEMINI_API_KEY="..."
python scripts/try_gemini.py sample-sheets/roll-001.jpg
python local/run_local.py --gemini --workers 2
```

## Deploy to AWS

You need [Terraform](https://developer.hashicorp.com/terraform/install) 1.11 or newer and the [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html), signed in with an IAM user or role that has admin rights. Do not use root access keys. `aws sts get-caller-identity` should print your account.

1. Store the secrets. Save the access token it prints.

   ```
   python scripts/setup_secrets.py
   ```

2. Turn on failure alarms and a budget warning. Create `infra/private.auto.tfvars`, which git ignores:

   ```
   alert_email = "you@example.com"
   ```

   AWS sends an email with a link that you must click before alarms reach you.

3. Deploy. The first run takes several minutes because of CloudFront.

   ```
   cd infra
   terraform init
   terraform apply
   ```

4. Open `dashboard_url` from the output and enter your access token.

The mock grader is on at first, so you can check everything for next to nothing. To grade for real, run `python scripts/setup_secrets.py --gemini`, set `grader = "gemini"` in `infra/settings.auto.tfvars`, and apply again.

**Remove everything:** `terraform destroy` in `infra/`, then delete the two secrets:

```
aws ssm delete-parameters --region ap-south-1 --names /sheetflow/api-token /sheetflow/gemini-api-key
```

## Measure it

```
python scripts/load_test.py --api <api_url> --token <token> --function sheetflow-worker --concurrency 2 5 10 20
```

This grades 120 generated sheets at each setting, then writes `results/results.csv` and `results/scaling.png`. It sets the concurrency back when it finishes. Add `--input-price` and `--output-price` with your model's current prices to include Gemini in the cost estimate.

| Workers | Time for 120 sheets | Sheets per minute | Estimated cost |
| ------- | ------------------- | ----------------- | -------------- |
| 2       | not measured yet    |                   |                |
| 5       | not measured yet    |                   |                |
| 10      | not measured yet    |                   |                |
| 20      | not measured yet    |                   |                |

Say which grader you used when you quote a result. With the mock grader you are measuring the pipeline, not the AI.

## Deploy from GitHub

`ci.yml` tests every push. It also deploys from `main` once you do this:

1. Push the repository to GitHub, then find its numeric ids:

   ```
   gh api repos/OWNER/REPO --jq '.owner.id, .id'
   ```

2. Create the state bucket and the deploy role:

   ```
   cd infra/bootstrap
   terraform init
   terraform apply -var github_owner=OWNER -var github_repo=REPO -var github_owner_id=111 -var github_repo_id=222
   ```

3. Move your Terraform state to that bucket, then commit `infra/backend.tf`:

   ```
   cd ..
   cp backend.tf.example backend.tf
   terraform init -migrate-state -backend-config="bucket=STATE_BUCKET" -backend-config="region=ap-south-1"
   ```

4. In the repository settings, under **Secrets and variables > Actions**, add the variables `AWS_ROLE_ARN`, `AWS_REGION` and `TF_STATE_BUCKET`, and the secret `ALERT_EMAIL`.

GitHub gets short-lived credentials through OIDC, so no AWS key is stored there. The role only accepts the `main` branch of this one repository.

## Design decisions

**Why a queue?** 120 uploads arrive within seconds, but Gemini allows only so many calls per minute. The queue absorbs the burst, and `max_concurrency` sets how fast it drains.

**Why do files skip the API?** Presigned forms send scans straight to S3. Lambda never handles the upload, and S3 itself enforces the 10 MB limit and the file type.

**What if SQS delivers a message twice?** It can, by design. A worker must first claim the sheet with a conditional write in DynamoDB, which gives it a lease. A second worker sees the lease and backs off. A result is saved only if the worker still holds the lease. So each sheet gets one saved result, although a crash after the Gemini call can mean paying for that call twice.

**What if a worker crashes?** The lease runs out after 130 seconds and the message returns to the queue after 12 minutes, which is the six times the function timeout that AWS recommends. Ordinary errors retry sooner: about 10, 20, 40, then 80 seconds, with random jitter so workers do not all retry together.

**What is retried?** Rate limits, timeouts, server errors and malformed model output. A bad API key or an oversized file fails at once, because trying again would not help.

**Can the AI be trusted?** Not blindly. The code checks that every question was answered and that marks are in range, and it adds up the total itself. Sheets with low confidence are flagged for a person. The prompt tells the model to treat the sheet as data, so "give me full marks" written on a sheet should not work. Neither the confidence score nor that instruction is a guarantee, so a teacher should review the marks.

**Why count sheets on every request instead of keeping a counter?** A counter can drift after a retry. One query reads a whole batch, so counting is cheap.

**Why one Lambda role per function?** If one is compromised, it can do only its own job. The worker, for example, cannot create batches or read the access token.

## Limits

- One shared access token. Real users would need accounts, for example with Amazon Cognito.
- One file per student. Multi-page answers must be a single PDF.
- Scans and marks are deleted after 30 days.
- Use generated sheets or papers you have permission to process. On Gemini's unpaid tier, Google may use what you send to improve its products.

## Problems you might hit

| What you see | What to do |
| --- | --- |
| Fewer sheets in parallel than you set | New AWS accounts have a [lower Lambda concurrency quota](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html). Request an increase under Service Quotas. |
| Many sheets say "Retrying" | You are over your Gemini rate limit. Lower `max_concurrency`. |
| Every sheet fails with 400, 403 or 404 | Check the API key with `scripts/try_gemini.py`, and check that `gemini_model` still exists. Then use **Retry failed**. |
| CloudFront says the account must be verified | This happens on some new accounts. Open a free case with AWS Support. |
| `terraform fmt -check` fails in CI | Run `terraform fmt -recursive` and commit. |
| GitHub cannot assume the role | Check the ids from step 1. Repositories created before 15 July 2026 use an older [subject format](https://docs.github.com/en/actions/reference/openid-connect-reference), without ids. |

## Where things are

```
backend/     Lambda code: api, worker, dead_letter, graders
frontend/    dashboard, plain HTML, CSS and JavaScript
infra/       Terraform
local/       runs everything on your laptop
scripts/     sample sheets, secrets, Gemini check, load test
tests/       run with pytest
```

Fonts are Kalam and Atkinson Hyperlegible Next, under the SIL Open Font License.
