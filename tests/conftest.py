"""The tests describe the APO copy; they keep working after orchestra.toml is pointed elsewhere."""
import os
from pathlib import Path

os.environ["CM_ORCHESTRA"] = str(Path(__file__).parent / "fixtures" / "apo.toml")
