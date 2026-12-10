# OTA shadow release: phone end-to-end on the emulator (LocalStack)

Date: 2026-12-09. App: cs401r-android-app `main` 414049b, debug build (`com.aiforlife.app.debug`),
Pixel_10_Pro AVD (`emulator-5554`). Server: `environments/local` on LocalStack (us-east-1, test
credentials only). API URL `https://<rest_api_id>.execute-api.localhost.localstack.cloud:4566/v1/`
reached through `adb reverse tcp:4566 tcp:4566`. The API key is not recorded here.

## Result

| Step | Result |
|---|---|
| 1. LocalStack state | PASS |
| 2. adb reverse and DNS | PASS |
| 3. Install and configure app, Check | PASS |
| 4. Logs and on-device files | PASS |
| 5. Skin exam with virtual camera | PASS |
| 6. Label in Clinician mode, trial row | PASS (see note on `n`) |
| 7. Promote, Check | PASS |
| 8. Publish shadow, Check, retire, Check | PASS |

## Step 1: server state

Reset `models/skin/` and the trials table (LocalStack only), then published skin current
`2026-12-07` and shadow `2026-12-08` with `scripts/publish-model.sh`.

Finding: the first attempt published the same bytes for both versions. The phone then logged

```
skin current: installed 2026-12-07
skin shadow: installed 2026-12-07
```

and `shadow.json` carried version `2026-12-07`: the app reuses an on-disk bundle with the same
sha256 and labels the slot with the folder's version. An exam would then record
`shadowModelVersion = 2026-12-07`, which never matches the server trial pair
`2026-12-07#2026-12-08`. Real shadow releases differ in bytes, so this only affects tests that
publish identical bundles. For the rest of the run the shadow `2026-12-08` was a copy of the
skin bundle with one trailing newline added to `skin_cnn_spec.json` (sha256 `73c780d6...`,
current sha256 `28df3aa1...`).

## Step 2

`adb shell ping -c1 s3.localhost.localstack.cloud` and the `execute-api` host both resolve to
127.0.0.1 (`localhost.localstack.cloud`).

## Steps 3 and 4

Settings: API URL and key typed in, Save, "Check for model updates".

```
12-09 22:44:04 I DxAI/ModelUpdate: skin current: installed 2026-12-07
12-09 22:44:05 I DxAI/ModelUpdate: skin shadow: installed 2026-12-08
```

`run-as com.aiforlife.app.debug ls -l files/models-ota/skin/`:

```
2026-12-04  2026-12-07  2026-12-08  current.json  shadow.json
```

```
current.json {"version":"2026-12-07",...,"sha256":"28df3aa1...","previous":"2026-12-04"}
shadow.json  {"version":"2026-12-08",...,"sha256":"73c780d6..."}
```

(`2026-12-04` is the previous OTA install from an earlier session.)

## Step 5: exam

Skin exam with the emulator's virtual camera scene (screenshot
`img/shadow-ota-phone-1-exam-result.png`; top class MEL). Exam database row
(`dxai.db` copied off the device, queried with Python sqlite3):

```
id=13 modality=skin modelVersion=2026-12-07 shadowModelVersion=2026-12-08
```

## Step 6: label

Existing clinician PIN used to unlock Review exams. Labeled the exam "My review", BCC
(`img/shadow-ota-phone-2-label.png`, `img/shadow-ota-phone-3-label-saved.png`). The app showed
"Shown model said: MEL / Trial model said: MEL", so both models were wrong against BCC.
LocalStack trials table afterwards:

```
modality=skin pair=2026-12-07#2026-12-08 both_wrong=1 status=open
```

Note: the row stores per-outcome counters, not a field named `n`; `both_wrong = 1` is the one
label, so n = 1. Also, the server had already promoted `2026-12-08` (the Step 7 command) before
this label arrived, so the late label opened a fresh `open` row for the old pair. It was marked
`superseded` after the later publish/retire in Step 8.

## Step 7: promote

Order note: `--promote skin 2026-12-08` was run before the label was posted (the phone was
still on current `2026-12-07` / shadow `2026-12-08` for the exam, because it had not checked
yet). Then Check on the phone:

```
12-09 22:57:02 I DxAI/ModelUpdate: skin current: installed 2026-12-08
```

Only one log line, no download (the `2026-12-08` folder modified time is unchanged at 22:44,
same sha256 reused). `shadow.json` is gone; `current.json`:

```
{"version":"2026-12-08","publishedAt":1796881807988,"sha256":"73c780d6...","previous":"2026-12-07"}
```

## Step 8: new shadow and retire

Published shadow `2026-12-10`, Check:

```
12-09 22:57:43 I DxAI/ModelUpdate: skin shadow: installed 2026-12-10
```

`shadow.json` version `2026-12-10`. Then `--retire skin 2026-12-10`, Check: `shadow.json`
removed, `current.json` still `2026-12-08`. The `2026-12-10` folder stays on disk until the
next successful install prunes it, as the contract describes.

## How the checks were driven

- Steps 3 to 4 and 7 to 8: the "Check for model updates" button (UI taps via adb).
- Logs: `adb logcat -d -s DxAI/ModelUpdate DxAI/Model`.
- The emulator rendered the app black and unresponsive after several relaunches (memory
  pressure, heavy swap). `adb reboot` of the same emulator fixed it; the `adb reverse` was
  re-added afterwards.
