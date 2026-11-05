"""Mobile-app reference doc renderer.

Each modality's exported model dir gets a `MOBILE.md` next to its
TorchScript / ONNX / weights / spec JSON. The doc is generated from the
spec dict at export time so its constants stay in sync with what was
actually trained; the only hand-authored prose lives in per-modality
notes files under `docs/mobile/`, which are appended verbatim at the
bottom under a "Developer notes" heading.

Public API: ``write_mobile_doc(spec, export_dir, notes_path=None)``.

Part of the DxAI diagnostic toolkit.
"""

import os


def write_mobile_doc(spec, export_dir, notes_path=None):
    """Render MOBILE.md for a single model into ``export_dir``.

    Args:
        spec: model_spec dict (output of build_*_model_spec).
        export_dir: directory containing the exported model files.
            The markdown is written to ``{export_dir}/MOBILE.md``.
        notes_path: optional path to a hand-authored markdown notes file
            (e.g., ``docs/mobile/heart_notes.md``). Its contents are
            appended verbatim under a "Developer notes" heading.

    Returns the path of the written markdown file.
    """
    sections = [_render_header(spec)]

    if 'audio_preprocessing' in spec:
        sections.append(_render_audio_input(spec))
    elif 'image_preprocessing' in spec:
        sections.append(_render_image_input(spec))

    sections.append(_render_output(spec))
    sections.append(_render_decision(spec))
    sections.append(_render_manifest(spec))

    if 'audio_preprocessing' in spec:
        sections.append(_render_audio_pseudocode(spec))
    elif 'image_preprocessing' in spec:
        sections.append(_render_image_pseudocode(spec))

    notes_text = _read_notes(notes_path)
    if notes_text:
        sections.append("## Developer notes\n\n" + notes_text)

    out_path = os.path.join(export_dir, 'MOBILE.md')
    with open(out_path, 'w') as f:
        f.write('\n\n'.join(sections).rstrip() + '\n')
    return out_path


# ============================================================
# Section renderers — each returns a markdown string (no trailing blanks).
# ============================================================

def _render_header(spec):
    name = spec.get('model_name', 'Model')
    version = spec.get('version', '?')
    task = spec.get('task', 'classification')
    lines = [f"# {name} — Mobile Reference (v{version})",
             "",
             f"Task: **{task}**. This file is regenerated on every model "
             "export. Treat `*_spec.json` in this directory as the "
             "authoritative source for preprocessing constants and "
             "thresholds; this markdown is a human-readable mirror."]
    heads = spec.get('heads')
    if heads:
        descriptions = spec.get('head_descriptions') or {}
        lines += ["", "Output heads:", ""]
        for h in heads:
            d = descriptions.get(h, '').strip()
            if d:
                lines.append(f"- **`{h}`** — {d}")
            else:
                lines.append(f"- **`{h}`**")
    classes = spec.get('classes')
    if classes and not heads:
        lines += ["", f"Classes: {', '.join(f'`{c}`' for c in classes)}"]
    return '\n'.join(lines)


def _render_audio_input(spec):
    p = spec['audio_preprocessing']
    sg = spec.get('spectrogram', {})
    sg_params = sg.get('params', {})
    rows = [
        ("Sample rate (Hz)", p.get('expected_sample_rate_hz')),
        ("Target samples", p.get('target_samples')),
        ("Bandpass lowcut (Hz)", sg_params.get('fmin_hz')),
        ("Bandpass highcut (Hz)", sg_params.get('fmax_hz')),
        ("STFT n_fft", sg_params.get('n_fft')),
        ("STFT hop length", sg_params.get('hop_length')),
        ("Mel bins", sg_params.get('n_mels')),
        ("Spectrogram shape", sg.get('output_shape')),
    ]
    lines = ["## Input contract", "",
             "| Parameter | Value |", "|---|---|"]
    for label, val in rows:
        if val is None:
            continue
        lines.append(f"| {label} | `{val}` |")
    lines += ["", "Preprocessing steps (in order):", ""]
    for s in p.get('steps', []):
        step_no = s.get('step', '?')
        step_name = s.get('name', '?')
        desc = s.get('description', '').strip()
        params = s.get('params')
        lines.append(f"{step_no}. **{step_name}** — {desc}")
        if params:
            param_str = ', '.join(f"`{k}={v}`" for k, v in params.items())
            lines.append(f"   - parameters: {param_str}")
    channels = sg.get('channels')
    chan_desc = sg.get('channel_description')
    if channels and chan_desc:
        lines += ["", f"Spectrogram has {channels} channels:"]
        for c in chan_desc:
            lines.append(f"- {c}")
    return '\n'.join(lines)


def _render_image_input(spec):
    p = spec['image_preprocessing']
    norm = p.get('normalization', {})
    rows = [
        ("Input shape", p.get('input_shape')),
        ("Resize (short edge)", p.get('resize')),
        ("Center-crop size", p.get('center_crop')),
        ("Pixel range", p.get('pixel_range')),
        ("Normalization mean", norm.get('mean')),
        ("Normalization std", norm.get('std')),
        ("Normalization source", norm.get('source')),
    ]
    lines = ["## Input contract", "",
             "| Parameter | Value |", "|---|---|"]
    for label, val in rows:
        if val is None:
            continue
        lines.append(f"| {label} | `{val}` |")
    return '\n'.join(lines)


def _render_output(spec):
    inf = spec.get('inference', {})
    arch = spec.get('architecture', {})
    lines = ["## Output contract", ""]
    out_shape = inf.get('output_shape') or arch.get('output')
    activation = inf.get('activation', '?')
    output_type = inf.get('output_type', 'logits')
    lines.append(f"- **Output type:** `{output_type}`")
    if out_shape is not None:
        lines.append(f"- **Output shape:** `{out_shape}`")
    lines.append(f"- **Activation:** {activation}")
    heads = spec.get('heads')
    if heads:
        lines += ["", "Per-head ordering of the output vector:"]
        for i, h in enumerate(heads):
            lines.append(f"  {i}. `{h}`")
    classes = spec.get('classes')
    if classes and not heads:
        lines += ["", "Class index ordering:"]
        for i, c in enumerate(classes):
            lines.append(f"  {i}. `{c}`")
    return '\n'.join(lines)


def _render_decision(spec):
    inf = spec.get('inference', {})
    lines = ["## Decision logic", ""]
    thresholds = inf.get('thresholds')
    threshold = inf.get('threshold')
    rule = inf.get('decision_rule') or inf.get('decision')

    if thresholds:
        lines += ["Default per-head thresholds (read these at startup "
                  "from the spec JSON — they can be tuned without "
                  "recompiling):", "",
                  "| Head | Threshold |", "|---|---|"]
        for name, t in thresholds.items():
            lines.append(f"| `{name}` | `{t}` |")
    elif threshold is not None:
        lines += [f"Default threshold: `{threshold}`."]

    if rule:
        lines += ["", "Recommended rule:", "", f"> {rule}"]

    notes = spec.get('rhd_screening_notes')
    if notes:
        lines += ["", "Important screening notes (from the spec):", ""]
        for n in notes:
            lines.append(f"- {n}")
    return '\n'.join(lines)


def _render_manifest(spec):
    # Filenames mirror what export_model / export_image_model write.
    # The model_name in the spec is title-cased (HeartSoundCNN); the file
    # stem is the lowercase-with-underscores form used by the exporters.
    stem = _spec_file_stem(spec)
    lines = ["## File manifest", "",
             "All files live in this directory next to `MOBILE.md`:",
             "",
             f"- `{stem}.pt` — TorchScript module (PyTorch Mobile / LibTorch).",
             f"- `{stem}.onnx` — ONNX export for cross-runtime inference.",
             f"- `{stem}_weights.pth` — raw `state_dict`, for re-training only.",
             f"- `{stem}_spec.json` — authoritative preprocessing + decision spec.",
             "- `MOBILE.md` — this file (regenerated on every export)."]
    return '\n'.join(lines)


def _render_audio_pseudocode(spec):
    p = spec['audio_preprocessing']
    sg_params = spec.get('spectrogram', {}).get('params', {})
    fs = p.get('expected_sample_rate_hz', '<fs>')
    samples = p.get('target_samples', '<samples>')
    n_fft = sg_params.get('n_fft', '<n_fft>')
    hop = sg_params.get('hop_length', '<hop>')
    n_mels = sg_params.get('n_mels', '<n_mels>')
    fmin = sg_params.get('fmin_hz', '<fmin>')
    fmax = sg_params.get('fmax_hz', '<fmax>')
    out_shape = spec.get('inference', {}).get('output_shape') or [1, 1]
    inf_threshold_key = _primary_threshold_key(spec)
    code = [
        "## Inference pseudocode",
        "",
        "Mirrors the Python reference implementation in `dxai/core.py` "
        "(`build_preprocessor_from_spec`, `build_model_from_spec`) and "
        "`dxai/heart.py:cnn_score_record`. Read the spec JSON at startup "
        "and pull constants from it rather than hardcoding.",
        "",
        "```",
        "spec = readJSON(\"" + _spec_file_stem(spec) + "_spec.json\")",
        "audio = recordWav(durationSeconds = spec.audio_preprocessing.target_samples"
        " / spec.audio_preprocessing.expected_sample_rate_hz)",
        "",
        f"samples = resample(audio, targetRate = {fs})",
        f"samples = trimOrZeroPad(samples, length = {samples})",
        "samples = normalize(samples)                 // mean-center, peak-scale",
        f"samples = butterworthBandpass(samples, low = {fmin}, high = {fmax}, order = 5)",
        "",
        f"mel    = logMelSpectrogram(samples, nFft = {n_fft}, hop = {hop},",
        f"                           nMels = {n_mels}, fMin = {fmin}, fMax = {fmax})",
        "mel    = perSpectrogramStandardize(mel)",
        "delta  = centralDifferenceTime(mel)",
        "input  = stack([mel, delta]).asFloat32()     // shape "
        + str(spec.get('spectrogram', {}).get('output_shape', '[2, n_mels, T]')),
        "",
        f"logits = model.run(input)                    // shape {out_shape}",
        "probs  = sigmoid(logits[0])                  // per-head probabilities",
    ]
    if inf_threshold_key:
        code.append("")
        code.append("flagged = probs[0] >= spec.inference.thresholds[\""
                    + inf_threshold_key + "\"]")
        code.append("if (flagged) { showRefer(probsBreakdown(probs, spec)) }")
        code.append("else         { showNormalWithDisclaimer(spec) }")
    code.append("```")
    return '\n'.join(code)


def _render_image_pseudocode(spec):
    p = spec['image_preprocessing']
    code = [
        "## Inference pseudocode",
        "",
        "Mirrors the Python reference implementation in "
        "`dxai/image_base.py` (`classify_image`). Read the spec JSON at "
        "startup and pull constants from it rather than hardcoding.",
        "",
        "```",
        f"spec = readJSON(\"{_spec_file_stem(spec)}_spec.json\")",
        "img  = loadRGB(imagePath)",
        f"img  = resizeShortEdge(img, {p.get('resize')})",
        f"img  = centerCrop(img, {p.get('center_crop')})",
        "img  = toFloat32In01(img)",
        f"img  = normalize(img, mean = {p.get('normalization', {}).get('mean')}, "
        f"std = {p.get('normalization', {}).get('std')})",
        "input  = img.permute([C, H, W]).asFloat32()",
        "",
        "logits = model.run(input)                    // shape [1, num_classes]",
        "probs  = softmax(logits[0])",
        "predIx = argMax(probs)",
        "label  = spec.classes[predIx]",
        "```",
    ]
    return '\n'.join(code)


# ============================================================
# Small helpers
# ============================================================

def _spec_file_stem(spec):
    """Map model_name in the spec to the export-file stem."""
    # The exporters (export_model, export_image_model) accept model_name
    # explicitly. Per current usage: heart_sound_cnn, lung_sound_cnn,
    # ear_cnn, skin_cnn. Derive from spec.model_name with a small mapping.
    name = spec.get('model_name', '')
    mapping = {
        'HeartSoundCNN': 'heart_sound_cnn',
        'LungSoundCNN':  'lung_sound_cnn',
        'EarCNN':        'ear_cnn',
        'SkinCNN':       'skin_cnn',
    }
    if name in mapping:
        return mapping[name]
    # Fallback: camel-case to snake-case.
    out = []
    for i, ch in enumerate(name):
        if ch.isupper() and i > 0:
            out.append('_')
        out.append(ch.lower())
    return ''.join(out) or 'model'


def _primary_threshold_key(spec):
    """Best-effort guess at which threshold to use for the primary flag.

    Heart's spec uses a thresholds dict keyed by head name; the
    audible_abnormal head is the screen. Lung uses a scalar threshold
    and no thresholds dict.
    """
    thresholds = spec.get('inference', {}).get('thresholds')
    if not thresholds:
        return None
    for preferred in ('audible_abnormal', 'abnormal'):
        if preferred in thresholds:
            return preferred
    return next(iter(thresholds), None)


def _read_notes(notes_path):
    if not notes_path or not os.path.isfile(notes_path):
        return ''
    with open(notes_path) as f:
        return f.read().strip()
