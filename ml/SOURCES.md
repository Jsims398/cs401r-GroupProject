# Provenance of copied files

Copied 2026-11-05 (plan task 3.1). Files are **unmodified copies** at the time of copying;
later edits in this repo (e.g. task 3.2 path fixes) diverge from the sources.

## From the DxAI training repo

Source: `C:\Users\Jared\Documents\Obsidian Vault\DxAI\DxAI` at commit `e6a2754`
**plus uncommitted working-tree changes** to `dxai/core.py`, `heart.py`, `lung.py`, `skin.py`
(the latest code — the committed versions are older).

| Source | Here |
|---|---|
| `dxai/__init__.py`, `core.py`, `image_base.py`, `heart.py`, `lung.py`, `ear.py`, `skin.py`, `yaseen.py`, `mobile_doc.py` | `ml/dxai/` |
| `requirements.txt` | `ml/requirements.txt` |
| `HANDOFF.md` | `ml/reference/HANDOFF.md` |
| `docs/mobile/{ear,heart,lung,skin}_notes.md` | `ml/reference/mobile/` |

From the sibling folder `DxAI_models/` (not under git):

| Source | Here |
|---|---|
| `DxAI_models/validate_pipeline.py` | `ml/evaluation/validate_pipeline.py` |

## From the app repo

Source: `Jsims398/cs401r-android-app` at commit `c369528`.

| Source | Here |
|---|---|
| `app/src/main/assets/models/*/*_spec.json` (4) | `ml/reference/specs/` |
| `app/src/main/assets/test/{ear,heart,lung,skin}/*` (18 files) | `sample_data/` |

## Deliberately not copied

See "Skip" in [docs/plan.md](../docs/plan.md#files-to-copy-from-dxai): notebooks (outputs may
contain personal recordings), `dxai_2/`, `pitch/`, virtualenvs, datasets and model weights
(those go to S3 in Phase 2).

## Known follow-ups

- `ml/dxai/core.py:17` hardcodes `PROJECT_ROOT` to a local Windows path → task 3.2.
- Training orchestration still lives in `DxAI.ipynb` cells 2–11 → task 3.3 (rewrite as `ml/training/train_*.py`).
- `ml/requirements.txt` needs `onnx` and `onnxruntime` enabled and versions pinned → task 3.2/3.4.
