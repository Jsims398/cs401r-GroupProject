"""Labels a clinician can give, per modality. Must match the app's shown labels exactly."""

NOT_LISTED = "not_listed"

ALLOWED: dict[str, tuple[str, ...]] = {
    "heart": ("normal", "refer"),
    "lung": ("normal", "crackle", "wheeze", "both"),
    "ear": ("AOM", "Cerumen", "COM", "Myringosclerosis", "Normal", NOT_LISTED),
    "skin": ("AKIEC", "BCC", "BKL", "DF", "MEL", "NV", "VASC", NOT_LISTED),
}

MODALITIES = tuple(ALLOWED)


def model_labels(modality: str) -> tuple[str, ...]:
    """Labels a model can output (everything except not_listed)."""
    return tuple(label for label in ALLOWED[modality] if label != NOT_LISTED)
