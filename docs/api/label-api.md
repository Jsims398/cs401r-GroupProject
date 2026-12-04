# Label API contract — `POST exams/{examId}/label`

The app sends one request per clinician label (P4 label screen). Same base URL, API key header
and HTTPS rules as the ingest API (`cs401r-android-app/docs/api/ingest-api.md`), and it obeys the
app's "share data" setting.

```
POST {BASE}exams/{examId}/label
Headers: x-api-key: <key>   Content-Type: application/json
```

## Request

| Field | Type | Rule |
|---|---|---|
| `modality` | string | `heart` \| `lung` \| `ear` \| `skin` |
| `truthLabel` | string | one of the modality's labels below (case-sensitive) |
| `truthSource` | string | `confirmed` (later diagnosis) \| `review` (clinician's own read) |
| `reviewerId` | string | 1–64 chars: letters, digits, space `.` `_` `-` |
| `labeledAtMs` | integer | epoch milliseconds, > 0 |
| `modelVersion` | string | `release_version` of the shown model, 1–64 chars `[A-Za-z0-9._-]` |
| `current` | object | `{ "label": <model label>, "scores": {key: prob} }` — scores optional. Score keys are class names for ear/skin and the model's output-head names for heart (`abnormal`, `systolic`, `diastolic`) and lung (`crackle`, `wheeze`). Scores are stored as sent and not validated. |
| `shadowModelVersion` | string | only when a shadow result exists; same rule as `modelVersion` |
| `shadow` | object | only when a shadow result exists; same shape as `current` |

`shadow` and `shadowModelVersion` are sent together or not at all.
`examId` (path): 8–64 chars `[A-Za-z0-9-]`.

### Labels

| Modality | `truthLabel` | Model labels (`current.label`, `shadow.label`) |
|---|---|---|
| heart | `normal`, `refer` | same |
| lung | `normal`, `crackle`, `wheeze`, `both` | same |
| ear | `AOM`, `Cerumen`, `COM`, `Myringosclerosis`, `Normal`, `not_listed` | all except `not_listed` |
| skin | `AKIEC`, `BCC`, `BKL`, `DF`, `MEL`, `NV`, `VASC`, `not_listed` | all except `not_listed` |

The lung spec JSON lists classes capitalized (`Normal`); the app sends the lowercase labels it shows.

## Responses

| Status | Body | Meaning |
|---|---|---|
| 200 | `{"examId", "counted": bool, "decision": "open"\|"promote"\|"retire"}` | Stored. `counted` = it changed a trial tally. |
| 400 | `{"error": "..."}` | Invalid input — do not retry unchanged. |
| 403 | — | Missing/wrong API key. |
| 409 | `{"error": "..."}` | Permanent: the exam already has a label that cannot change (only `review` → `confirmed` for the same modality and model versions may replace it). Do not retry. |
| 503 | `{"error": "busy, please retry"}` | Temporary write conflict. Retry the same body. |
| 429 / other 5xx | — | Retry later (same body). Repeating an identical label is always safe (200, `counted: false`). |

## Example (synthetic)

```json
{
  "modality": "ear",
  "truthLabel": "AOM",
  "truthSource": "review",
  "reviewerId": "jd",
  "labeledAtMs": 1796047509000,
  "modelVersion": "baseline-1",
  "current": { "label": "COM", "scores": { "COM": 0.62, "AOM": 0.30 } },
  "shadowModelVersion": "3",
  "shadow": { "label": "AOM", "scores": { "AOM": 0.81 } }
}
```

→ `200 {"examId": "3f2a9c1e-7b4d-4e8a-9c2f-1a2b3c4d5e6f", "counted": true, "decision": "open"}`

## Server behaviour (for reference)

- Every valid label is written to `s3://<data>/app-uploads/labeled/<modality>/<examId>/label.json`.
- With a shadow result, the outcome (both right / only current / only shadow / both wrong) is added
  to the trial for `(modality, modelVersion#shadowModelVersion)` while that trial is `open`.
- When the rule decides (defaults: ≥ 50 labels, McNemar p < 0.05 to promote, retire at 200), the
  server sends GitHub one `model-promote` or `model-retire` dispatch.
