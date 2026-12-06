"""Manual multilingual smoke check for the bundled Karnataka Laya classifier."""
import json
from pathlib import Path

import laya

MODEL_DIR = Path(__file__).resolve().parent / "models" / "laya-bharatcrs-karnataka"


def main() -> None:
    agent = laya.load(str(MODEL_DIR))
    schema = json.loads((MODEL_DIR / "questions.json").read_text(encoding="utf-8"))
    complaints = {
        "Kannada": "ನಮ್ಮ ರಸ್ತೆಯಲ್ಲಿ ಕಳೆದ ಮೂರು ದಿನಗಳಿಂದ ಕುಡಿಯುವ ನೀರಿನ ಪೈಪ್ ಒಡೆದು ನೀರು ರಸ್ತೆಯಲ್ಲಿ ಹರಿಯುತ್ತಿದೆ.",
        "Hindi": "हमारे इलाके में पिछले तीन दिनों से पानी की पाइपलाइन टूट गई है और सड़क पर पानी बह रहा है।",
    }

    for language, complaint in complaints.items():
        result = agent.predict(complaint, schema)
        answers = result["answers"]
        domain = answers["primary_domain"]
        print(f"{language}: {complaint}")
        print("PREDICTED DOMAIN:", domain.get("choice"))
        print("CONFIDENCE:", domain.get("confidence"))
        print("PROBABILITIES:", domain.get("probabilities"))


if __name__ == "__main__":
    main()
