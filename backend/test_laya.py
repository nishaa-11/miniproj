"""Manual smoke check for the bundled Karnataka Laya classifier."""
import json
from pathlib import Path

import laya

MODEL_DIR = Path(__file__).resolve().parent / "models" / "laya-bharatcrs-karnataka"


def main() -> None:
    agent = laya.load(str(MODEL_DIR))
    schema = json.loads((MODEL_DIR / "questions.json").read_text(encoding="utf-8"))
    complaint = (
        "There is a major water pipeline leakage near "
        "Jayanagar 4th Block, Bengaluru. Water has been "
        "flowing onto the road for two days."
    )
    result = agent.predict(complaint, schema)
    print("Complaint:", complaint)
    print("Fine-tuned Laya output:", result)


if __name__ == "__main__":
    main()
