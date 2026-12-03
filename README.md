# ExpiryWatch

ExpiryWatch is an AWS coursework project for tracking document expiry dates. A signed-in manager can upload a certificate or other PDF, record its expiry date, and retrieve it from a private S3 bucket. A scheduled job checks active documents every morning and emails their owners when reminders are due.

## What the demo supports

- Sign in through Amazon Cognito and view the live document list.
- Upload a PDF of up to 5 MiB as a manager or admin. The record becomes active after the API verifies the upload.
- Download a PDF using a two-minute signed link as a viewer, manager, or admin.
- Receive email reminders at the 30-, 15-, and 7-day thresholds. The job checks daily at 9 a.m. India time and records each alert to prevent duplicate sends.

## Architecture

```mermaid
flowchart LR
    Browser["Browser dashboard"] <-->|Sign-in| Cognito["Amazon Cognito"]
    Browser <-->|HTTPS API requests| Gateway["API Gateway"]
    Gateway <-->|JWT verification and invocation| Api["ExpiryWatchApi Lambda"]
    Api <--> Documents[("DynamoDB documents")]
    Api -->|Verify uploads and sign requests| S3[("Private S3 bucket")]
    Browser <-->|Signed PDF upload and download| S3
    Scheduler["EventBridge Scheduler"] --> Reminder["ExpiryWatchReminder Lambda"]
    Reminder -->|Read expiry dates| Documents
    Reminder -->|Claim and record alerts| Alerts[("DynamoDB alerts")]
    Reminder --> SES["Amazon SES"]
    SES --> Inbox["Document owner inbox"]
    Reminder --> Logs["CloudWatch Logs"]
```

The demo frontend runs on the laptop, and the AWS resources are in Sydney (`ap-southeast-2`). IAM execution roles give the functions and scheduler permission to make AWS calls. Cognito groups govern what signed-in people can do in the application.

## Run the dashboard locally

Clone the repository and start the built-in Python HTTP server:

```powershell
git clone https://github.com/KehaChopra/ExpiryWatch.git
Set-Location .\ExpiryWatch
python -m http.server 8000 --bind 127.0.0.1
```

Open [http://localhost:8000/](http://localhost:8000/) and click **Sign in**. The existing AWS demo uses an administrator-created Cognito account. To use your own AWS deployment, set `cognitoDomain`, `clientId`, `apiUrl`, and `redirectUri` in `dashboard.js`. Register the same callback URL in Cognito and allow the dashboard origin in API Gateway and S3 CORS.

## Repository files

| File | Purpose |
| --- | --- |
| `index.html` | Dashboard markup and styles |
| `dashboard.js` | Cognito sign-in, document listing, upload, and download |
| `documents_api.py` | Python source for the `ExpiryWatchApi` Lambda |
| `reminder_lambda.py` | Python source for the scheduled `ExpiryWatchReminder` Lambda |

## AWS deployment notes

- Deploy each Python file to its corresponding AWS Lambda. In the console editor, paste the source into that function's `lambda_function.py` and use `lambda_function.lambda_handler` as its handler.
- Set `DOCUMENTS_BUCKET` on `ExpiryWatchApi`. The documents table defaults to `ExpiryWatchDocuments`.
- Set `DOCUMENTS_TABLE`, `ALERTS_TABLE`, and a verified `SENDER_EMAIL` on `ExpiryWatchReminder`. Use the exact alerts table name from your deployment, including any punctuation. The defaults are `APP_TIME_ZONE=Asia/Kolkata` and `THRESHOLDS=30,15,7`.
- Use DynamoDB String partition keys `documentId` and `alertId`. Enable S3 bucket versioning and keep public access blocked.
- Attach the Cognito JWT authorizer to the HTTP API routes. Configure EventBridge Scheduler to invoke the reminder Lambda at `cron(0 9 * * ? *)` in `Asia/Kolkata`.

## API routes

| Route | What it does |
| --- | --- |
| `GET /documents` | Lists active documents for signed-in users |
| `POST /documents` | Checks the writer's role, creates a pending record, and issues a five-minute signed S3 upload form |
| `POST /documents/{id}/complete` | Confirms the uploaded PDF, saves its S3 version ID, and activates the record |
| `GET /documents/{id}/download` | Checks the reader's role and returns a short-lived S3 download link |

`ExpiryWatchDocuments` uses `documentId` as its partition key and stores metadata such as `expiryDate`, `ownerEmail`, and `s3Key`. The alerts table uses `alertId`, which combines the document ID, expiry date, threshold, and channel. A conditional write claims the alert before sending. If the expiry date changes, the new date produces a new alert ID.

## Demo walkthrough

1. Sign in as a manager and upload a sample PDF with an expiry date seven days away.
2. Confirm the document appears in the list, then download and open the PDF.
3. Run `ExpiryWatchReminder` with `{}` in the Lambda console. Use an SES-verified recipient for the sandbox demo, and check the inbox and Spam folder.
4. Run the same test again and check CloudWatch for `already_claimed` on the repeat run.

Renewal editing and history, application audit logs, SMS, and public frontend hosting are future work.
