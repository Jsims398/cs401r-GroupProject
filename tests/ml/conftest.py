"""ml/ code is imported as top-level packages (mlcommon, evaluation, processing, pipeline), as the
SageMaker jobs import it. numpy is needed; torch is not."""
import os
import sys
from pathlib import Path

ML_ROOT = Path(__file__).resolve().parents[2] / "ml"
if str(ML_ROOT) not in sys.path:
    sys.path.insert(0, str(ML_ROOT))

os.environ["AWS_DEFAULT_REGION"] = "us-east-2"
os.environ["AWS_ACCESS_KEY_ID"] = "testing"
os.environ["AWS_SECRET_ACCESS_KEY"] = "testing"
os.environ.pop("AWS_PROFILE", None)
