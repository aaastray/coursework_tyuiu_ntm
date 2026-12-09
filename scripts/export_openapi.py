"""Export the runtime FastAPI contract to docs/openapi.json."""
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parents[1]))
from app.main import app

target = Path(__file__).parents[1] / "docs" / "openapi.json"
target.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(target)
