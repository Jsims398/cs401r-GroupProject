# Shadow Model Release — Plan Overview

**Spec:** [2026-12-01-shadow-model-release-design.md](../specs/2026-12-01-shadow-model-release-design.md)

The spec spans two repos and four independent subsystems. Each gets its own plan that ships
working, tested software on its own.

| # | Plan | Repo | Needs AWS? | Depends on | Status |
|---|---|---|---|---|---|
| P1 | App shadow runtime: specs from JSON, `current/`+`shadow/` assets, model cache fix, shadow run + DB columns | app | No | — | Plan written: `cs401r-android-app/docs/superpowers/plans/2026-12-01-shadow-runtime.md` |
| P2 | Model-release dispatch: test harness, GitHub client, dispatch Lambda, `model_release` + `ml_pipeline` modules, LocalStack E2E (plan.md 4.2, 4.6.2–4.6.4, 4.6.7). Live apply (1.6) is a user step. | platform | LocalStack only | — | [Plan written](2026-12-01-p2-model-release-dispatch.md) |
| P3 | Ingest + label API: validation, upload routes, label route, trial tally (DynamoDB), McNemar rule, promote/retire dispatch, trial admin Lambda, `ingest_api` module, LocalStack E2E | platform | LocalStack only | P2 Tasks 1–2 | [Plan written](2026-12-01-p3-ingest-label-api.md) |

> **Rule for every plan:** no `git push`, no `terraform apply`/`destroy` or mutating calls against real AWS. LocalStack, moto and unit tests only; anything needing a real account is a written **USER STEP**.
| P4 | App clinician mode + "Review exams" entry on Start + Review list + blind label screen + Past Result "Add label" + label upload (spec 5.3 "How clinicians get there") | app | No (MockWebServer) | P1 (DB columns) | Built on `feat/shadow-runtime`; device checks pending |
| P5 | Workflows: shadow PR, promote, retire, approve changes; E2E dry run | app + platform | Yes | P1–P4 | Replaced by [2026-12-08-ota-shadow-release.md](2026-12-08-ota-shadow-release.md) |

Order: P1 now. P3's pure logic (scoring, McNemar, tally, validation) can start in parallel
with P1. P2 needs the team's AWS account and budget sign-off before any real apply.

## Deviations from spec found while planning

- The spec says the release version is written into the spec JSON `version` field. That
  field already holds the training version (`"2.0"` for heart). P1 uses a **new key
  `release_version`** instead (`"baseline-1"` for today's models), so training history is kept.
- Runners copy models to `filesDir` only if the file is missing, so an app update with a new
  model would keep running the old cached copy. P1 fixes this (cache keyed by install time).
  Promotion depends on it.
