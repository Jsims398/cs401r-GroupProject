# Design-doc notes (running log)

Notes for the final detailed design doc: decisions, reasons and open questions that are
**not already written down** in [plan.md](../plan.md), the
[shadow release spec](../superpowers/specs/2026-12-01-shadow-model-release-design.md) or
[architecture.md](architecture.md). Newest first. Add to this as decisions are made.

## 2026-12-04 — Architecture review (diagram v0.1 → v0.3)

### Decisions

| Decision | Why | Affects |
|---|---|---|
| GitHub Actions workflows (shadow / promote / retire / approve PRs) are a **stretch goal** | Team may not have time; a production system would need them. Without them, model files, registry status and trial rows are updated by hand. | app repo, `model_release` module, OIDC role |
| **Remove the trial admin Lambda** | Its only caller was the GitHub workflows (mark trials superseded / promoted / retired). If the workflows are built later, they can update DynamoDB through the OIDC role or the admin Lambda can come back. | `services/shadow_trials/admin.py`, `ingest_api` module (still present in code) |
| **On-device model monitoring** for both the primary and the shadow model | Shadow models are hidden from users, so the only way to see how they behave in the field is telemetry from the phone. | app (new monitor), API, AWS |
| Telemetry path: app → `POST /telemetry` (same REST API, same API key) → **Telemetry Lambda** → **S3 monitoring bucket** + **Athena/Glue**; Lambda also emits **CloudWatch custom metrics** (EMF) | Team approved Lambda + Athena. S3 is cheap long-term storage, Athena gives SQL for primary-vs-shadow analysis, CloudWatch metrics are what alarms and dashboards attach to. Reuses the existing API Gateway and API key. | `ingest_api` module (new route), new Lambda, new bucket |
| Monitoring bucket is **separate** from the data bucket | Metrics contain no photos or sounds, so they can have their own retention and looser access than the KMS-protected health data. | `storage` module (third instance) |
| S3 data bucket folders by **data category**: `data/`, `model-results/primary/`, `model-results/shadow/`, `clinician-review/` (+ `datasets/`, `processed/`) | Team request. One folder per category makes IAM scoping, lifecycle rules and Athena tables per category simple. Replaces `app-uploads/raw/` and `app-uploads/labeled/`. | `storage` module prefixes, `services/ingest/uploads.py`, `labels.py`, IAM policies, tests |

### Assumptions to confirm

- The phone's clinician review page loads the **raw data stored on the phone**, not from S3.
  If it should fetch from S3 (e.g. reviewing exams from other phones), it needs a read route
  (presigned GET) and the diagram needs that arrow.
- Telemetry uses the same shared API key as ingest (same forged-data risk as labels; see spec §8).

### Open questions

- Telemetry retention in S3 and CloudWatch; cost of custom metric dimensions
  (modality × model version × role).
- Does telemetry respect the app's "share data" setting (default off)? It holds no photos or
  sounds, but the spec ties every upload to that setting.
- Who gets alarm notifications (SNS email to the team?).

### Code changes implied (not done yet)

- Rename data-bucket prefixes in Terraform, Lambdas, IAM and tests.
- Remove the trial admin Lambda and its Terraform, or keep it unused until the workflows exist.
- Add `/telemetry` route, Telemetry Lambda, monitoring bucket, Glue table, Athena workgroup.
- App: on-device monitor and batched telemetry upload.

### Tooling

- Diagram: [architecture.drawio](architecture.drawio), edited in draw.io desktop
  (`winget install JGraph.Draw`). Export with
  `draw.io -x -f png -e -b 10 -o architecture.drawio.png architecture.drawio`; `-e` embeds the
  editable diagram in the PNG.
