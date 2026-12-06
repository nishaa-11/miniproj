"""
IndiaCRS — Fine-tuned Laya Classifier Service
──────────────────────────────────────────────
Loads the uploaded local Karnataka fine-tune once and reuses it across requests.
Inference runs in a worker thread so model execution does not block the event loop.
"""
import asyncio
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger("indiacrs.laya")

BACKEND_DIR = Path(__file__).resolve().parents[3]
_configured_model_path = Path(os.getenv("LAYA_MODEL_PATH", "models/laya-bharatcrs-karnataka")).expanduser()
LAYA_MODEL_PATH = (_configured_model_path if _configured_model_path.is_absolute()
                   else BACKEND_DIR / _configured_model_path).resolve()
CLASSIFICATION_SCHEMA: dict[str, Any] | None = None

VALID_PRIMARY_DOMAINS: tuple[str, ...] = (
    "Core Infrastructure & Public Works",
    "Emergency, Safety & Accountability",
    "Sanitation, Environment & Parks",
    "Social Infrastructure & Public Health",
    "Transportation & Traffic",
    "Urban Planning & Real Estate",
    "Miscellaneous",
)

class LayaClassificationError(RuntimeError):
    """Raised when Laya Indic fails to load, times out, or returns invalid output."""


_MODEL_LOCK = threading.Lock()
_LAYA_AGENT: Any = None
_LOAD_ERROR: str | None = None


def _obvious_gibberish_reason(text: str) -> str | None:
    """Catch clear ASCII keyboard-mash inputs before the model guesses a civic class."""
    tokens = re.findall(r"[^\W_]+", text.casefold(), flags=re.UNICODE)
    if len(tokens) != 1:
        return None

    token = tokens[0]
    # Keep Kannada, Hindi, and other scripts on the multilingual model path.
    if not token.isascii() or not token.isalpha():
        return None

    if len(token) >= 8 and len(set(token)) <= 2:
        return "repeated-character input"
    if re.fullmatch(r"(.{1,4})\1{2,}", token):
        return "repeated keyboard pattern"

    if len(token) >= 12:
        vowel_ratio = sum(char in "aeiou" for char in token) / len(token)
        longest_consonant_run = max(
            (len(match.group(0)) for match in re.finditer(r"[^aeiou]+", token)),
            default=0,
        )
        if vowel_ratio <= 0.25 and longest_consonant_run >= 4:
            return "unpronounceable single-token input"

    return None


def _get_laya_agent_sync() -> Any:
    """Load the local fine-tuned bundle and its matching trained question schema."""
    global _LAYA_AGENT, _LOAD_ERROR, CLASSIFICATION_SCHEMA
    if _LAYA_AGENT is not None:
        return _LAYA_AGENT

    with _MODEL_LOCK:
        if _LAYA_AGENT is not None:
            return _LAYA_AGENT
        try:
            schema_path = LAYA_MODEL_PATH / "questions.json"
            if not LAYA_MODEL_PATH.is_dir() or not (LAYA_MODEL_PATH / "model.safetensors").is_file():
                raise FileNotFoundError(
                    f"Fine-tuned Laya bundle not found at {LAYA_MODEL_PATH}. "
                    "Set LAYA_MODEL_PATH to the extracted model directory."
                )
            with schema_path.open("r", encoding="utf-8") as schema_file:
                schema = json.load(schema_file)
            required_questions = {"primary_domain", "issue_type", "severity_level"}
            if not isinstance(schema, dict) or not required_questions.issubset(schema):
                raise ValueError(f"{schema_path} does not contain the trained civic classification questions.")

            import laya

            logger.info("[LayaClassifier] Loading local fine-tuned model from '%s'...", LAYA_MODEL_PATH)
            print(f"[LayaClassifier] Loading local fine-tuned model from '{LAYA_MODEL_PATH}'...")
            CLASSIFICATION_SCHEMA = schema
            _LAYA_AGENT = laya.load(str(LAYA_MODEL_PATH))
            _LOAD_ERROR = None
            logger.info("[LayaClassifier] Fine-tuned model loaded successfully.")
            print("[LayaClassifier] Fine-tuned model loaded successfully.")
            return _LAYA_AGENT
        except Exception as exc:
            _LOAD_ERROR = f"{type(exc).__name__}: {exc}"
            logger.error("[LayaClassifier] Failed to load model: %s", _LOAD_ERROR)
            raise LayaClassificationError(
                f"Failed to load local fine-tuned Laya model: {_LOAD_ERROR}"
            ) from exc


def _run_inference_sync(text: str) -> dict[str, Any]:
    """Blocking inference call executed inside a worker thread."""
    agent = _get_laya_agent_sync()
    if CLASSIFICATION_SCHEMA is None:
        raise LayaClassificationError("Fine-tuned Laya question schema was not loaded.")
    result = agent.predict(text, CLASSIFICATION_SCHEMA)
    if not isinstance(result, dict):
        raise LayaClassificationError("Unexpected non-dict output from Laya Indic.")

    answers = result.get("answers")
    if not isinstance(answers, dict) or "primary_domain" not in answers:
        raise LayaClassificationError("Missing 'answers.primary_domain' in fine-tuned Laya output.")

    domain_answer = answers["primary_domain"]
    if not isinstance(domain_answer, dict):
        raise LayaClassificationError("Invalid 'answers.primary_domain' structure from fine-tuned Laya.")

    predicted_domain = domain_answer.get("choice")
    if predicted_domain not in VALID_PRIMARY_DOMAINS:
        raise LayaClassificationError(
            f"Predicted domain '{predicted_domain}' is not in the supported domains."
        )

    raw_probs = domain_answer.get("probabilities") or {}
    probabilities = {}
    if isinstance(raw_probs, dict):
        for key, value in raw_probs.items():
            try:
                probabilities[str(key)] = round(float(value), 4)
            except (TypeError, ValueError):
                continue

    raw_confidence = domain_answer.get("confidence", probabilities.get(predicted_domain, 0.0))
    try:
        confidence = max(0.0, min(1.0, float(raw_confidence)))
    except (TypeError, ValueError):
        confidence = 0.0

    issue_answer = answers.get("issue_type") or {}
    issue_type = issue_answer.get("choice") if isinstance(issue_answer, dict) else None
    severity_answer = answers.get("severity_level") or {}
    try:
        severity_level = float(severity_answer.get("score")) if isinstance(severity_answer, dict) else None
    except (TypeError, ValueError):
        severity_level = None

    return {
        "model": "laya-karnataka-finetuned",
        "domain": predicted_domain,
        "issue_type": issue_type,
        "severity_level": severity_level,
        # This fine-tune has no civic_relevance question; keep the neutral default.
        "civic_relevance": 0.5,
        "confidence": round(confidence, 4),
        "probabilities": probabilities,
        "status": "success",
    }


async def preload_laya_model() -> bool:
    """
    Preloads the local fine-tuned Laya model on startup so the first
    request does not incur model initialization latency.
    Returns True if loaded, False if loading failed (logged without crashing startup).
    """
    try:
        await asyncio.to_thread(_get_laya_agent_sync)
        return True
    except Exception as exc:
        logger.warning("[LayaClassifier] Startup preload failed: %s", exc)
        print(f"[LayaClassifier] Startup preload warning: {exc}")
        return False


async def classify_complaint_with_laya(text: str, timeout_seconds: float = 25.0) -> dict[str, Any]:
    """
    Screens obvious keyboard-mash input, then classifies with the local fine-tune.
    Model inference runs in a worker thread with timeout protection.
    """
    if not isinstance(text, str) or not text.strip():
        raise LayaClassificationError("Complaint text must be a non-empty string.")

    cleaned_text = text.strip()
    gibberish_reason = _obvious_gibberish_reason(cleaned_text)
    if gibberish_reason:
        logger.info("[LayaClassifier] Text quality guard classified input as Miscellaneous (%s).", gibberish_reason)
        return {
            "model": "laya-input-quality-guard",
            "domain": "Miscellaneous",
            "civic_relevance": 0.0,
            "confidence": 0.99,
            "probabilities": {"Miscellaneous": 0.99},
            "status": "filtered",
            "reason": f"Obvious gibberish detected: {gibberish_reason}.",
        }

    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_run_inference_sync, cleaned_text),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError as exc:
        logger.error("[LayaClassifier] Inference timed out after %.1fs.", timeout_seconds)
        raise LayaClassificationError(
            f"Laya Indic classification timed out after {timeout_seconds:.0f}s."
        ) from exc
    except LayaClassificationError:
        raise
    except Exception as exc:
        logger.error("[LayaClassifier] Inference error: %s", type(exc).__name__)
        raise LayaClassificationError(
            f"Laya Indic inference error ({type(exc).__name__}): {exc}"
        ) from exc
