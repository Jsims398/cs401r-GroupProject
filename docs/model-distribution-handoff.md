# Model distribution — handoff to the mobile app owner

**Status: deployed and verified 2026-12-04.** The endpoint is live in `dev` and a sample
bundle is published, so you can build against the real thing today.

| | |
|---|---|
| **Owner of the backend** | Infrastructure (`cs401r-GroupProject`) |
| **Audience** | Mobile app (`cs401r-android-app`) |
| **Also relevant** | `cs401r-android-app/docs/api/ingest-api.md` — the upload contract already implemented |

---

## 1. What this is and what changes for you

The four ONNX models currently ship **inside the APK** as assets:

```
app/src/main/assets/models/<modality>/<slot>/{*.onnx, *.onnx.data, *_spec.json}
```

That directory is gitignored (`# Bundled exported models — copied from sibling DxAI repo
at build time`), so shipping a retrained model today means a manual copy, an APK rebuild,
and a Play Store update.

**The change:** models live in S3. The phone asks an endpoint "what is the current model
for `heart`?", gets a manifest with a short-lived download URL, fetches the bundle,
verifies it, and installs it locally. No APK rebuild for a weights-only retrain.

Your job in one sentence: **make the app prefer a verified on-device OTA model over the
bundled asset, and fall back to the asset whenever anything is wrong.**

## 2. Division of work

**Infrastructure — done**

- Artifacts bucket layout `models/<modality>/<version>/` + `models/<modality>/current.json`.
- Lambda `ai-for-life-dev-model-dist` behind `POST /v1/models/{modality}/latest`.
- Presigned `s3:GetObject` URLs, 15-minute expiry, least-privilege read-only role.
- `scripts/publish-model.sh` to publish a bundle and to roll back.
- All four models published and verified (see §10).

**Mobile app — you**

- Manifest client, background update worker, download + verify + install, slot selection,
  rollback, and a Settings row showing the model version.

**Not yours:** Glue, SageMaker, training, evaluation, promotion, publishing, key rotation.

## 3. Endpoint

Live values (same base URL and `x-api-key` the app already stores as
`SyncPrefs.ingest_base_url` / `ingest_api_key` — no new setting, no new auth):

```
BASE : https://qtq1o58tjh.execute-api.us-east-2.amazonaws.com/v1/
ROUTE: POST {BASE}models/{modality}/latest
```

`{modality}` is `heart`, `lung`, `ear`, or `skin`. POST only — the REST API has no GET
methods, so do not use one.

```bash
BASE=https://qtq1o58tjh.execute-api.us-east-2.amazonaws.com/v1/
KEY=<the shared API key>

curl -s -X POST "${BASE}models/heart/latest" \
  -H "x-api-key: $KEY" -H 'Content-Type: application/json; charset=utf-8' -d '{}'
```

**200 — a model is published:**

```json
{
  "modality": "heart",
  "version": "2026-12-04",
  "publishedAt": 1796425298250,
  "specVersion": "2.0",
  "sizeBytes": 377629,
  "sha256": "0268b6612c03ba161c5b5d19a3d1df5f5eefa9dc09f5d4a930df0d018ddb25a0",
  "url": "https://ai-for-life-dev-artifacts-313859888070.s3.us-east-2.amazonaws.com/models/heart/2026-12-04/heart-2026-12-04.tar.bz2?X-Amz-Algorithm=...",
  "expiresAt": 1796423823920,
  "files": ["heart_sound_cnn.onnx", "heart_sound_cnn_spec.json"]
}
```

| Field | Meaning |
|---|---|
| `version` | Date-based: `YYYY-MM-DD`, or `YYYY-MM-DD.N` for a second publish the same day |
| `publishedAt` | Epoch **ms**. **The only field to compare when deciding "is this newer"** — do not parse version strings |
| `specVersion` | The `version` value inside the bundle's `_spec.json`. Your compatibility gate (§5) |
| `sizeBytes` | Exact bundle size |
| `sha256` | Hex sha256 of the bundle. Verify **before** extracting |
| `url` | Presigned GET, ~15 min. Regional endpoint — **never follow a redirect**, same rule as the upload S3 POST |
| `expiresAt` | Epoch ms when `url` dies |
| `files` | Files that must exist after extraction, all non-empty. Feed straight into `archiveRequiredFiles` |

**404 — nothing published for that modality.** Normal, not an error: keep the bundled
asset and stop asking until the next scheduled check. Verified live: `lung`, `ear` and
`skin` currently return 404.

**Errors:** `400` bad modality (a bug — log it), `401`/`403` bad API key (stop the whole
update run, same as the upload path), `429`/`5xx` retry later.

## 4. Bundle format — `.tar.bz2`, not zip

Deliberate. `ArchiveInstaller.extractTarBz2()` already exists in this repo, already strips
a single top-level folder, already refuses symlinks and path traversal, and already deletes
the archive on success. Reusing it means **no extraction code**.

Layout is flat, **no top-level folder**:

```
heart_sound_cnn.onnx
heart_sound_cnn.onnx.data      # only for models with external weights (lung/ear/skin)
heart_sound_cnn_spec.json
```

## 5. What you already have — reuse it

Most of this exists already for the Whisper speech model. Do not build a parallel stack.

| Existing piece | How to use it |
|---|---|
| `core/translate/download/ArchiveInstaller.kt` | `extractTarBz2(archive, destDir)` + `isInstalled(dir, required)` |
| `core/translate/ModelDownloadManager.kt` | `DownloadManager` job, `DownloadState` progress, `installMutex`, resume handling |
| `core/translate/download/DownloadableModel.kt` | Small interface, but `url` is a `val` constant — you need an implementation whose `url` comes from the manifest |
| `core/model/ModelAssets.kt` — `AssetReader { list, open }` | Already source-agnostic. Add a reader that prefers the OTA directory |
| `core/model/ModelAssets.kt` — `ModelSlot { Current, Shadow }` | Slots already exist; a later phase can download into `shadow` |

## 6. The compatibility gate — do not skip this

A retrained model with changed preprocessing or classes **cannot** be loaded by an older
APK; the runners and `MelSpectrogram.kt` hardcode parts of the pipeline. That is why
`MODEL_UPDATE.md` exists.

Rule: **compare `manifest.specVersion` with the `version` field of the spec bundled in the
APK for that modality. If they differ, refuse the download**, keep the bundled model, and
surface "App update required" for that modality.

Read the bundled spec's version with the parser that already exists
(`ModelSpecParser.parse(...).version`) — not by string-matching JSON.

## 7. Where to install it — the gotcha

**Do not** drop downloaded files into `ModelAssets`' cache
(`filesDir/models/<buildId>/<modality>/<slot>/`). Two of its behaviours will fight you:

- `removeOtherBuilds()` deletes every folder whose name is not the current `buildId`.
- `modelFile()` copies an asset **only if the destination is missing**, so a downloaded
  file there would be silently ignored, or silently deleted on the next app update.

Install OTA models to their own tree:

```
filesDir/models-ota/<modality>/<version>/
```

Then teach the model source to prefer it:

```
OTA dir present AND verified  →  use it
otherwise                     →  fall back to assets (current behaviour)
```

`AssetReader` is the seam. Leave `ModelAssets`' cache handling untouched so the bundled
path cannot regress.

## 8. Suggested shape

```mermaid
sequenceDiagram
    participant W as ModelUpdateWorker
    participant A as API Gateway + Lambda
    participant S3
    participant D as Device storage

    W->>D: read installed {version, publishedAt}
    W->>A: POST /v1/models/heart/latest (x-api-key)
    A-->>W: 200 manifest (presigned url, sha256, specVersion)
    alt 404 OR publishedAt <= installed OR specVersion mismatch
        W-->>W: nothing to do, keep current model
    else newer and compatible
        W->>S3: GET presigned url
        S3-->>W: tar.bz2
        W->>W: verify sha256
        W->>W: ArchiveInstaller.extractTarBz2 -> models-ota/heart/<version>/
        W->>W: verify manifest.files all present and non-empty
        W->>D: commit pointer (version + publishedAt)
    end
```

Pieces to add:

- `ModelUpdateClient` — OkHttp, mirroring `OkHttpIngestClient` (same base URL and key,
  redirects off, 15 s connect / 60 s IO).
- `ModelUpdateWorker` — `CoroutineWorker`, reuse the `SyncScheduler` pattern: one periodic
  request plus an on-demand one. **Never block app startup on it.**
- Installed-state record in `SharedPreferences`/DataStore:
  `{modality: {version, publishedAt, sha256}}`.
- Settings row: "Heart model — 2026-12-04 (bundled 2026-11-01)", a *Check for updates*
  button, and progress from the existing `DownloadState`.

## 9. Failure and rollback rules

| Situation | Behaviour |
|---|---|
| `sha256` mismatch | Delete the download, keep current model, log. Never extract |
| Extraction fails | `ArchiveInstaller` already cleans `destDir`; keep current model |
| A file in `files` is missing/empty after extraction | Treat as a failed install |
| Model fails to load at runtime | Fall back to the bundled asset; do **not** retry-loop |
| Download URL 403 (expired) | Re-fetch the manifest once, then give up for this run |
| Offline / 5xx | Keep current model, retry next scheduled run |
| `publishedAt` older than installed | Do nothing. Rollback is the *server's* job and it re-dates the pointer |

Keep the **previous** installed version on disk until the new one has loaded successfully
once, so a bad model is one pointer-flip from recovery. Cost is a few MB.

## 10. What is already published for you

**All four real models are live**, published 2026-12-04 and verified end to end through
the public endpoint (manifest → presigned download → sha256 → extract → ONNX load):

| Modality | Version | Bundle | Files | Size |
|---|---|---|---|---|
| heart | `2026-12-04` | `heart-2026-12-04.tar.bz2` | `.onnx`, `_spec.json` | 377,629 B |
| lung | `2026-12-04` | `lung-2026-12-04.tar.bz2` | `.onnx`, `.onnx.data`, `_spec.json` | 380,611 B |
| ear | `2026-12-04` | `ear-2026-12-04.tar.bz2` | `.onnx`, `.onnx.data`, `_spec.json` | 4,121,563 B |
| skin | `2026-12-04` | `skin-2026-12-04.tar.bz2` | `.onnx`, `.onnx.data`, `_spec.json` | 4,124,388 B |

The earlier `heart` stub has been removed, so this is a real model set — your download and
load path can be exercised for genuine, not against placeholder bytes.

Two things in this model set you should know:

- **`heart` has no `.onnx.data`.** Its weights are embedded in the `.onnx` (the supplied
  sidecar was a stale leftover and is deliberately excluded). So do not assume every
  modality has a sidecar.
- **`lung`'s spec lists 4 classes but the graph has 2 outputs.** `onnx.checker` confirms
  `logit: [batch, 2]` against `classes: [Normal, Crackle, Wheeze, Both]`. The app's
  `ScoreLabels.LUNG` is `[crackle, wheeze]`, which matches the graph, so the app behaves
  correctly — but do not derive class names from the lung spec. Use the same source the
  runtime already uses.

`specVersion` values are `heart 2.0`, `lung 1.0`, `ear 1.0`, `skin 1.0` — identical to the
specs of the models currently shipped in the APK (the supplied specs differ only by an
added `release_version` label). That means the current APK passes the compatibility gate
for all four.

## 11. Publishing (for reference — not your job)

`scripts/publish-model.sh` in the infra repo:

```bash
scripts/publish-model.sh heart ./exported-model/            # version = today's UTC date
scripts/publish-model.sh heart ./exported-model/ 2026-12-05 # explicit version
scripts/publish-model.sh --rollback heart 2026-12-04        # re-point, re-dated so phones accept it
```

It packs the directory into `<modality>-<version>.tar.bz2`, hashes it once, writes
`publish.json` and the `current.json` pointer, and refuses to publish a bundle whose
archive contents disagree with its file list.

Versioning behaviour: a second publish on the same day becomes `2026-12-04.2`, `.3`.
Rollback reuses the existing bundle and sets a **new** `publishedAt`, which is why a
downgrade reaches phones.

## 12. Open questions I need your answers on

1. **`specVersion` source** — I echo the spec's existing `version` field. Does that field
   reliably change whenever preprocessing or classes change in your build? If not, tell me
   and I will add a separate integer the data team must bump.
2. **Network policy** — allow the download on metered connections, or Wi-Fi only (the
   nightly upload job also requires charging)? Bundles are a few MB.
3. **Shadow slot** — ANSWERED: done. A shadow is published with `publish-model.sh --slot shadow`
   (or automatically by the retrain publish Lambda) and the update worker refreshes
   `ModelSlot.Shadow`. See [model-shadow-ops.md](model-shadow-ops.md) for the engineer runbook.
4. **Do you want the version visible** in the UI, or silent background updates?
5. **Bundle naming** — currently `<modality>-<version>.tar.bz2` inside
   `models/<modality>/<version>/`. Fine?

## 13. Out of scope for you

Training, Glue, SageMaker, evaluation, promotion decisions, bucket naming, key rotation,
and the clinician-label route. If a model arrives in S3 with a correct manifest, the phone
does not care how it got there.
