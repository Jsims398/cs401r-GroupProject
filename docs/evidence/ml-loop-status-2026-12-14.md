# ML loop status on real AWS (read-only), 2026-12-15T04:01Z

Output of `scripts/e2e-ml-status.sh <modality>` with AWS_PROFILE=401rgroup; account ID redacted.

```
== heart  (2026-12-15T04:01:21Z)

1. Feedback snapshots with a started run (datasets/heart/app_feedback/*.started.json)
   none (no run was started from app labels yet)

2. Pipeline ai-for-life-dev-heart: latest executions
   2026-12-11T09:44  Succeeded  full-cad587cfabfa  qrt3oa7d7if5
      Prepare   Succeeded
      Train     Succeeded
      Evaluate  Succeeded
      Register  Succeeded
   2026-12-09T14:59  Stopped  quick-0c9e2fa47f25  cjoe1z33cmha
      Prepare   Succeeded
      Train     Stopped
   2026-12-09T14:59  Succeeded  quick-0c9e2fa47f25  balx0kmesdnc
      Prepare   Succeeded
      Train     Succeeded
      Evaluate  Succeeded
      Register  Succeeded

3. Gate decision of the latest run (models/heart/runs/qrt3oa7d7if5/evaluation/evaluation.json)
   candidate {'sensitivity': 0.8, 'specificity': 0.8713, 'roc_auc': 0.9114, 'refer_sensitivity': 0.8, 'refer_specificity': 0.8686}
   champion  {'sensitivity': 0.6595, 'specificity': 0.8861, 'roc_auc': 0.8716, 'refer_sensitivity': 0.6649, 'refer_specificity': 0.8619} baseline-1
   passed    True 
      OK   ONNX and PyTorch outputs agree
      OK   sensitivity: 95% CI of (candidate - champion) = [0.0800, 0.2079], lower end must be > 0.0
      OK   specificity: candidate - champion = -0.0147, may not drop more than 0.02
      OK   roc_auc: candidate - champion = +0.0398, may not drop more than 0.02

4. Registry ai-for-life-dev-heart
   v2	PendingManualApproval	2026-12-11T10:25:47.132000-07:00
   v1	Approved	2026-12-07T11:05:52.484000-07:00

5. Published pointers (what model-dist serves)
   current 2026-12-04 publishedAt (ms) sha256 0268b6612c03
   shadow: none
```

```
== lung  (2026-12-15T04:01:33Z)

1. Feedback snapshots with a started run (datasets/lung/app_feedback/*.started.json)
   none (no run was started from app labels yet)

2. Pipeline ai-for-life-dev-lung: latest executions
   2026-12-10T14:32  Failed  full-cad587cfabfa  d5h5qrtjq797
      Prepare   Succeeded
      Train     Succeeded
      Evaluate  Succeeded
      Register  Failed  ClientError: AlgorithmError: , exit code: 1
   2026-12-10T13:12  Stopped  full-a525bedc24a9  k54nsv2ipld1
      Prepare   Stopped
   2026-12-09T16:39  Stopped  quick-0c9e2fa47f25-dirty  fvcyhp6ltjnw
      Prepare   Succeeded
      Train     Stopped

3. Gate decision of the latest run (models/lung/runs/d5h5qrtjq797/evaluation/evaluation.json)
   candidate {'icbhi_score': 0.5514, 'macro_f1': 0.405, 'accuracy': 0.5575}
   champion  {'icbhi_score': 0.5338, 'macro_f1': 0.3941, 'accuracy': 0.5664} baseline-1
   passed    False 
      OK   ONNX and PyTorch outputs agree
      FAIL icbhi_score: 95% CI of (candidate - champion) = [-0.0393, 0.0937], lower end must be > 0.0
      OK   macro_f1: candidate - champion = +0.0109, may not drop more than 0.02

4. Registry ai-for-life-dev-lung
   v1	Approved	2026-12-07T11:05:58.411000-07:00

5. Published pointers (what model-dist serves)
   current 2026-12-04 publishedAt (ms) sha256 6e67203c5802
   shadow: none
```

```
== ear  (2026-12-15T04:01:46Z)

1. Feedback snapshots with a started run (datasets/ear/app_feedback/*.started.json)
   none (no run was started from app labels yet)

2. Pipeline ai-for-life-dev-ear: latest executions
   2026-12-11T08:14  Failed  full-cad587cfabfa  uj7mtfjlf3ub
      Prepare   Succeeded
      Train     Succeeded
      Evaluate  Succeeded
      Register  Failed  ClientError: AlgorithmError: , exit code: 1
   2026-12-09T15:20  Succeeded  quick-0c9e2fa47f25  ocxsonan4k3e
      Prepare   Succeeded
      Train     Succeeded
      Evaluate  Succeeded
      Register  Succeeded
   2026-12-09T15:20  Stopped  quick-0c9e2fa47f25  glqjb9gl87ah
      Prepare   Succeeded
      Train     Stopped

3. Gate decision of the latest run (models/ear/runs/uj7mtfjlf3ub/evaluation/evaluation.json)
   candidate {'macro_f1': 0.9917, 'accuracy': 0.9903}
   champion  {'macro_f1': 0.9875, 'accuracy': 0.9855} baseline-1
   passed    False 
      OK   ONNX and PyTorch outputs agree
      FAIL macro_f1: 95% CI of (candidate - champion) = [-0.0092, 0.0193], lower end must be > 0.0
      OK   accuracy: candidate - champion = +0.0048, may not drop more than 0.02

4. Registry ai-for-life-dev-ear
   v1	Approved	2026-12-07T11:06:07.143000-07:00

5. Published pointers (what model-dist serves)
   current 2026-12-04 publishedAt (ms) sha256 935f51757b23
   shadow: none
```

```
== skin  (2026-12-15T04:01:58Z)

1. Feedback snapshots with a started run (datasets/skin/app_feedback/*.started.json)
   none (no run was started from app labels yet)

2. Pipeline ai-for-life-dev-skin: latest executions
   2026-12-11T08:43  Failed  full-cad587cfabfa  y1z1v0blz079
      Prepare   Succeeded
      Train     Succeeded
      Evaluate  Succeeded
      Register  Failed  ClientError: AlgorithmError: , exit code: 1
   2026-12-09T15:42  Succeeded  quick-0c9e2fa47f25  cuqg4zxjmim4
      Prepare   Succeeded
      Train     Succeeded
      Evaluate  Succeeded
      Register  Succeeded
   2026-12-09T15:42  Stopped  quick-0c9e2fa47f25  4bgxjqtfktza
      Prepare   Succeeded
      Train     Stopped

3. Gate decision of the latest run (models/skin/runs/y1z1v0blz079/evaluation/evaluation.json)
   candidate {'macro_f1': 0.6444, 'accuracy': 0.7649, 'mel_recall': 0.5375}
   champion  {'macro_f1': 0.6164, 'accuracy': 0.7522, 'mel_recall': 0.5} baseline-1
   passed    False 
      OK   ONNX and PyTorch outputs agree
      FAIL macro_f1: 95% CI of (candidate - champion) = [-0.0077, 0.0656], lower end must be > 0.0
      OK   accuracy: candidate - champion = +0.0127, may not drop more than 0.02
      OK   mel_recall: candidate - champion = +0.0375, may not drop more than 0.02

4. Registry ai-for-life-dev-skin
   v1	Approved	2026-12-07T11:06:15.660000-07:00

5. Published pointers (what model-dist serves)
   current 2026-12-04 publishedAt (ms) sha256 bd0d2156edb4
   shadow: none
```

