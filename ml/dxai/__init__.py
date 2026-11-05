"""DxAI — AI-Assisted Clinical Diagnostics.

Package structure:
  core.py       — Shared CNN model, mel spectrograms, training loop, export
  image_base.py — Shared image classifier: MobileNetV3, transforms, training
  heart.py      — PhysioNet 2016 heart sound classification
  lung.py       — ICBHI 2017 respiratory sound classification
  ear.py        — Otoscope image ear infection classification
  skin.py       — HAM10000 skin lesion classification
"""

from .image_base import (
    ImageCNN,
    ImageDataset,
    build_image_transforms,
    build_image_loaders,
    make_val_report_fn,
    train_image_model,
    evaluate_image_cnn,
    plot_image_confusion_matrix,
    plot_image_roc_curves,
    build_image_model_spec,
    export_image_model,
    classify_image,
)

from .core import (
    SoundCNN,
    normalize_signal,
    butter_bandpass_filter,
    resample_signal,
    read_wav_raw,
    hz_to_mel,
    mel_to_hz,
    build_mel_filterbank,
    compute_mel_spectrogram,
    spec_augment,
    SoundDataset,
    select_device,
    train_model,
    plot_loss_curves,
    export_model,
    build_model_from_spec,
    build_preprocessor_from_spec,
)

from .heart import (
    download_physionet_data,
    download_circor_data,
    parse_circor_metadata,
    load_reference_local,
    local_dir,
    stethoscope_pipeline,
    generate_diagnostic_report,
    plot_stethoscope_report,
    load_all_spectrograms,
    load_circor_spectrograms,
    load_combined_heart_data,
    stratified_split,
    MaskedSoundDataset,
    MaskedBCEWithLogitsLoss,
    build_heart_loaders,
    heart_val_report,
    validate_cnn,
    cnn_score_record,
    print_validation_report,
    print_multihead_report,
    plot_roc_curve_cnn,
    threshold_tradeoff_table_cnn,
    build_heart_model_spec,
    HEART_HEAD_NAMES,
    HEART_NUM_OUTPUTS,
)

from .yaseen import (
    download_yaseen_data,
    load_yaseen_spectrograms,
    YASEEN_LABEL_MAP,
)

from .mobile_doc import write_mobile_doc

from .lung import (
    verify_icbhi_data,
    parse_icbhi_annotations,
    patient_stratified_split,
    labels_to_multilabel,
    multilabel_to_class,
    extract_lung_cycle,
    load_lung_spectrograms,
    build_lung_loaders,
    lung_val_report,
    evaluate_lung_cnn,
    plot_lung_confusion_matrix,
    build_lung_model_spec,
)

from .ear import (
    download_chile_data,
    download_ocasd_data,
    verify_ear_data,
    load_ear_data,
    ear_stratified_split,
    EarImageDataset,
    EarCNN,
    build_ear_transforms,
    build_ear_loaders,
    ear_val_report,
    train_ear_model,
    evaluate_ear_cnn,
    plot_ear_confusion_matrix,
    plot_ear_roc_curves,
    build_ear_model_spec,
    export_ear_model,
    classify_ear_image,
    EAR_CLASSES,
    EAR_NUM_CLASSES,
)

from .skin import (
    download_skin_data,
    verify_skin_data,
    load_skin_data,
    skin_lesion_split,
    SkinImageDataset,
    SkinCNN,
    build_skin_transforms,
    build_skin_loaders,
    skin_val_report,
    train_skin_model,
    evaluate_skin_cnn,
    plot_skin_confusion_matrix,
    plot_skin_roc_curves,
    build_skin_model_spec,
    export_skin_model,
    classify_skin_image,
    SKIN_CLASSES,
    SKIN_NUM_CLASSES,
)
