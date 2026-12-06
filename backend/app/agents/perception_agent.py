"""
BharathCRS — Neural Perception Agent (v3 — Lean Prompt + Fuzzy Mapper)
────────────────────────────────────────────────────────────────────────
Changes from v2:
  - Taxonomy REMOVED from system prompt (reduces token cost, removes rigidity)
  - LLM now outputs "issue_type_candidate" as free text
  - Backend fuzzy-maps candidate → valid taxonomy slug (rapidfuzz)
  - Severity unclamped (1-10, no domain clamping — domain_risk_bonus applied at priority stage)
  - classification_reasoning retained for audit trail

Governance boundaries unchanged:
  ❌ Cannot assign departments
  ❌ Cannot compute SLA
  ❌ Cannot set priority scores
"""
import json
import os
import re

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field
from rapidfuzz import process, fuzz

from app.models.complaint import DomainClassification, NormalizedInput, PrimaryDomain
from app.models.services.laya_classifier import LayaClassificationError, classify_complaint_with_laya

MAX_CIVIC_RELEVANCE_TO_REJECT = 0.20


# ─── Valid Taxonomy Slugs + Canonical Labels for Fuzzy Mapping ────────────────

_SLUG_LABELS: dict[str, str] = {
    # Domain 1 — Core Infrastructure & Public Works
    "pothole in road collapse blockage": "road_damage",
    "pipe leak water no supply contaminated": "water_supply_failure",
    "drainage overflow sewer manhole": "drainage_sewage",
    "broken street light no lighting": "street_lighting_failure",
    # Domain 2 — Sanitation, Environment & Parks
    "garbage overflow open dumping no collection uncollected waste": "waste_management",
    "dirty street unclean road litter littering waste accumulation": "waste_management",
    "public park garden playground lake upkeep and maintenance": "park_maintenance",
    "mosquito breeding rats rodent pest": "vector_pest_control",
    "noise air pollution smoke odor": "environmental_pollution",
    "drainage overflow sewer manhole blocked drainage sewage overflow": "drainage_sewage",
    # Domain 3 — Transportation & Traffic
    "traffic signal malfunction broken blinking": "traffic_signal_fault",
    "illegal parking abandoned vehicle": "parking_violation",
    "missing zebra crossing pedestrian": "pedestrian_safety",
    "public transport disruption metro": "public_transport_failure",
    # Domain 4 — Urban Planning & Real Estate
    "illegal building construction": "illegal_construction",
    "encroachment land use violation": "encroachment",
    "unsafe structure building demolition": "unsafe_structure",
    # Domain 5 — Social Infrastructure & Public Health
    "food safety anganwadi hospital service": "public_health_service",
    "school maintenance infrastructure": "school_infrastructure",
    # Domain 6 — Emergency, Safety & Accountability
    "flooding flood emergency waterlogging": "flooding",
    "fire risk electrical hazard danger": "electrical_hazard",
    "building collapse structural risk danger": "structural_collapse_risk",
    "bribery negligence official corruption": "civic_corruption",
}

_VALID_SLUGS = set(_SLUG_LABELS.values())

# Domains — kept lean in prompt
_DOMAINS = [
    "Core Infrastructure & Public Works",
    "Sanitation, Environment & Parks",
    "Transportation & Traffic",
    "Urban Planning & Real Estate",
    "Social Infrastructure & Public Health",
    "Emergency, Safety & Accountability",
    "Miscellaneous",
]

_DOMAIN_SUBDOMAINS = {
    "Core Infrastructure & Public Works": ["Roads", "Water Supply", "Drainage/Sewerage", "Street Lighting"],
    "Sanitation, Environment & Parks": ["Parks & Lakes", "Garbage & Waste", "Drainage/Sewerage", "Vector Control", "Environment"],
    "Transportation & Traffic": ["Traffic Signals", "Parking", "Pedestrian Safety", "Public Transport"],
    "Urban Planning & Real Estate": ["Construction", "Zoning", "Demolition"],
    "Social Infrastructure & Public Health": ["Healthcare & Welfare", "Schools"],
    "Emergency, Safety & Accountability": ["Disaster Management", "Fire & Safety", "Corruption", "Structural Safety"],
    "Miscellaneous": ["Spam or Unrelated Input"],
}

_DOMAIN_ALLOWED_SLUGS = {
    "Core Infrastructure & Public Works": {"road_damage", "water_supply_failure", "drainage_sewage", "street_lighting_failure"},
    "Sanitation, Environment & Parks": {"park_maintenance", "waste_management", "drainage_sewage", "vector_pest_control", "environmental_pollution"},
    "Transportation & Traffic": {"traffic_signal_fault", "parking_violation", "pedestrian_safety", "public_transport_failure"},
    "Urban Planning & Real Estate": {"illegal_construction", "encroachment", "unsafe_structure"},
    "Social Infrastructure & Public Health": {"public_health_service", "school_infrastructure"},
    "Emergency, Safety & Accountability": {"flooding", "electrical_hazard", "structural_collapse_risk", "civic_corruption"},
    "Miscellaneous": {"spam_or_gibberish"},
}

_ISSUE_TYPE_SUBDOMAINS = {
    "Core Infrastructure & Public Works": {
        "road_damage": "Roads", "water_supply_failure": "Water Supply",
        "drainage_sewage": "Drainage/Sewerage", "street_lighting_failure": "Street Lighting",
    },
    "Sanitation, Environment & Parks": {
        "park_maintenance": "Parks & Lakes", "waste_management": "Garbage & Waste",
        "drainage_sewage": "Drainage/Sewerage", "vector_pest_control": "Vector Control",
        "environmental_pollution": "Environment",
    },
    "Transportation & Traffic": {
        "traffic_signal_fault": "Traffic Signals", "parking_violation": "Parking",
        "pedestrian_safety": "Pedestrian Safety", "public_transport_failure": "Public Transport",
    },
    "Urban Planning & Real Estate": {
        "illegal_construction": "Construction", "encroachment": "Zoning",
        "unsafe_structure": "Demolition",
    },
    "Social Infrastructure & Public Health": {
        "public_health_service": "Healthcare & Welfare", "school_infrastructure": "Schools",
    },
    "Emergency, Safety & Accountability": {
        "flooding": "Disaster Management", "electrical_hazard": "Fire & Safety",
        "structural_collapse_risk": "Structural Safety", "civic_corruption": "Corruption",
    },
}


# ─── Perception Output Schema ─────────────────────────────────────────────────

class PerceptionOutput(BaseModel):
    """Structured output — v3: issue_type is a resolved slug, not raw LLM output."""
    raw_text: str
    normalized_text: str
    issue_summary: str
    inferred_language: str = Field(description="ISO 639-1: en | kn | hi")

    primary_domain: str
    sub_domain: str
    issue_type: str          # Resolved by fuzzy mapper, guaranteed valid slug
    issue_type_candidate: str  # Raw LLM text (preserved for audit)
    severity_level: int = Field(ge=1, le=10)  # Unclamped — domain bonus applied at priority stage

    public_safety_flag: bool
    confidence: float = Field(ge=0.0, le=1.0)
    civic_relevance: float = Field(default=0.5, ge=0.0, le=1.0)
    classification_model: str = "laya-indic"
    domain_probabilities: dict[str, float] = Field(default_factory=dict)
    classification_reasoning: str
    candidate_domain: str | None = None
    is_valid_complaint: bool = True
    invalid_reason: str | None = None


# ─── Lean System Prompt ───────────────────────────────────────────────────────

PERCEPTION_SYSTEM_PROMPT = """You are the Neural Perception Agent in BharathCRS.
You ONLY classify and translate civic complaints.

━━━ STRICT GOVERNANCE — NEVER ━━━
✗ Assign government departments
✗ Set SLA or timelines
✗ Compute priority scores

━━━ YOUR TASKS ━━━
✓ Detect input language (ISO code: en/kn/hi)
✓ Translate and normalize complaint to clear English
✓ Write a concise 2-sentence summary
✓ Choose primary_domain from exactly one of these:
   - "Core Infrastructure & Public Works"
   - "Sanitation, Environment & Parks"
   - "Transportation & Traffic"
   - "Urban Planning & Real Estate"
   - "Social Infrastructure & Public Health"
   - "Emergency, Safety & Accountability"
   - "Miscellaneous" only for spam, gibberish, or input unrelated to civic services
✓ Pick the best sub_domain (e.g. Roads, Water Supply, Child Welfare)
✓ Describe the issue type in plain English (issue_type_candidate) — e.g. "pothole in road", "anganwadi food hygiene problem"
✓ Rate severity 1-10 based on danger to life, health, and infrastructure impact
✓ Set public_safety_flag=true ONLY for immediate risk to human life
✓ Give confidence (0.0-1.0) and one sentence of classification_reasoning

━━━ OUTPUT FORMAT ━━━
Return ONLY valid JSON:
{
  "raw_text": "<original unchanged>",
  "normalized_text": "<English translation>",
  "issue_summary": "<2 sentences>",
  "inferred_language": "<en|ta|hi>",
  "primary_domain": "<exact domain name>",
  "sub_domain": "<sub-domain name>",
  "issue_type_candidate": "<plain English description of issue type>",
  "severity_level": <1-10>,
  "public_safety_flag": <true|false>,
  "confidence": <0.0-1.0>,
  "classification_reasoning": "<one sentence>"
}"""

HUMAN_TEMPLATE = """Classify this civic complaint:

Complaint: {complaint_text}
Location: {city} (Ward: {ward_id})
Channel: {channel}"""


# ─── Fuzzy Mapper ─────────────────────────────────────────────────────────────

def _fuzzy_map_issue_type(candidate: str, domain: str) -> tuple[str, float]:
    """
    Maps LLM free-text issue_type_candidate → nearest valid taxonomy slug
    strictly scoped to the primary_domain predicted by Laya Indic.
    """
    domain_defaults = {
        "Core Infrastructure & Public Works": "road_damage",
        "Sanitation, Environment & Parks": "waste_management",
        "Transportation & Traffic": "traffic_signal_fault",
        "Urban Planning & Real Estate": "illegal_construction",
        "Social Infrastructure & Public Health": "public_health_service",
        "Emergency, Safety & Accountability": "electrical_hazard",
    }
    allowed_slugs = _DOMAIN_ALLOWED_SLUGS.get(domain, _VALID_SLUGS)
    if not candidate:
        return domain_defaults.get(domain, "road_damage"), 0.0

    candidate_lower = candidate.lower().strip()
    if candidate_lower in allowed_slugs:
        return candidate_lower, 100.0

    domain_labels = [lbl for lbl, slug in _SLUG_LABELS.items() if slug in allowed_slugs]
    result = process.extractOne(
        candidate_lower,
        domain_labels,
        scorer=fuzz.token_sort_ratio,
        score_cutoff=65,
    )
    if result:
        label, score, _ = result
        return _SLUG_LABELS[label], float(score)

    return domain_defaults.get(domain, "road_damage"), 0.0


# ─── Governance Fence ─────────────────────────────────────────────────────────

_FORBIDDEN = {
    "assigned_department", "department", "responsible_department",
    "sla_hours", "sla", "sla_deadline",
    "priority_score", "priority_class", "routing",
}

_VALID_DOMAINS = set(_DOMAINS)


def _validate_and_clean(data: dict) -> dict:
    forbidden_found = set(data.keys()) & _FORBIDDEN
    if forbidden_found:
        print(f"[GOVERNANCE FENCE] Stripped: {forbidden_found}")
    data = {k: v for k, v in data.items() if k not in _FORBIDDEN}

    if data.get("primary_domain") not in _VALID_DOMAINS:
        print(f"[DOMAIN FENCE] Invalid domain '{data.get('primary_domain')}' → defaulting")
        data["primary_domain"] = "Core Infrastructure & Public Works"
        data["confidence"] = min(data.get("confidence", 0.5), 0.45)

    return data


# ─── LLM Provider ─────────────────────────────────────────────────────────────

def _get_llm():
    provider = os.getenv("LLM_PROVIDER", "gemini").lower()
    if provider == "gemini":
        api_key = (os.getenv("GEMINI_API_KEY") or "").strip().strip("<>").strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured in backend/.env")
        from langchain_google_genai import ChatGoogleGenerativeAI
        return ChatGoogleGenerativeAI(
            model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash"),
            google_api_key=api_key,
            temperature=0.1,
        )
    elif provider == "llama":
        from langchain_ollama import ChatOllama
        return ChatOllama(
            model=os.getenv("LLAMA_MODEL", "llama3.2"),
            base_url=os.getenv("LLAMA_BASE_URL", "http://localhost:11434"),
            temperature=0.1,
            format="json",
        )
    elif provider == "local":
        return None # Local engine handles its own loading
    raise ValueError(f"Unknown LLM_PROVIDER: '{provider}'")


def _extract_json(text: str) -> dict:
    # First try markdown blocks
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if match:
        text = match.group(1)
    else:
        # Fallback: find the first { and the last }
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1:
            text = text[start:end+1]
            
    try:
        return json.loads(text.strip())
    except json.JSONDecodeError as e:
        print(f"[Perception] Failed to parse JSON! Raw LLM Output:\n{text}")
        raise e


# ─── Main Perception Function ─────────────────────────────────────────────────

def _resolve_domain_details(complaint_text: str, primary_domain: str) -> dict:
    """
    Resolves sub_domain, issue_type, severity_level, and public_safety_flag
    strictly within the primary_domain predicted by Laya Indic.
    Never overrides primary_domain.
    """
    t = complaint_text.lower()
    if primary_domain == "Miscellaneous":
        return {
            "sub_domain": "Spam or Unrelated Input",
            "issue_type": "spam_or_gibberish",
            "severity_level": 1,
            "public_safety_flag": False,
        }
    domain_sub_rules = {
        "Core Infrastructure & Public Works": [
            (["water", "pipe", "leak", "drinking", "tap", "borewell", "supply", "ನೀರು", "ಪೈಪ್", "पानी", "पाइप"],
             "Water Supply", "water_supply_failure", 7, False),
            (["drain", "sewage", "sewer", "stormwater", "clog", "waterlog", "gutter", "ಚರಂಡಿ", "नाली", "सीवर"],
             "Drainage/Sewerage", "drainage_sewage", 7, False),
            (["light", "lamp", "pole", "wire", "spark", "transformer", "electric", "blackout", "bescom", "ಬೀದಿ ದೀಪ", "बिजली"],
             "Street Lighting", "street_lighting_failure", 6, "spark" in t or "wire" in t),
            (["pothole", "road", "asphalt", "speed breaker", "bridge", "footpath", "manhole", "ರಸ್ತೆ", "ಗುಂಡಿ", "सड़क", "गड्ढा"],
             "Roads", "road_damage", 7, False),
        ],
        "Sanitation, Environment & Parks": [
            (["drain", "sewage", "sewer", "stormwater", "clog", "waterlog", "gutter", "ಚರಂಡಿ", "नाली", "सीवर"],
             "Drainage/Sewerage", "drainage_sewage", 7, False),
            (["mosquito", "dengue", "pest", "rat", "stray", "breeding", "ಸೊಳ್ಳೆ", "मच्छर"],
             "Vector Control", "vector_pest_control", 6, False),
            (["smoke", "noise", "air", "pollution", "smell", "odor", "stink", "foul", "ಪ್ರದೂಷಣೆ", "प्रदूषण"],
             "Environment", "environmental_pollution", 6, False),
            (["garbage", "trash", "waste", "dump", "bin", "sanitation", "sweeping", "dirty", "unclean",
              "litter", "littering", "filth", "mess", "uncollected", "scattered", "cleanliness", "rubbish",
              "debris", "ಕಸ", "कचरा", "गंदगी"],
             "Garbage & Waste", "waste_management", 6, False),
        ],
        "Transportation & Traffic": [
            (["parking", "parked", "vehicle", "ಪಾರ್ಕಿಂಗ್", "पार्किंग"],
             "Parking", "parking_violation", 5, False),
            (["bus", "metro", "bmtc", "bmrcl", "transport", "ಬಸ್", "ಮೆಟ್ರೋ", "बस", "मेट्रो"],
             "Public Transport", "public_transport_failure", 6, False),
            (["zebra", "pedestrian", "footpath", "crossing", "ಪಾದಚಾರಿ", "पैदल"],
             "Pedestrian Safety", "pedestrian_safety", 7, False),
            (["signal", "traffic", "junction", "congestion", "ಟ್ರಾಫಿಕ್", "ಸಿಗ್ನಲ್", "ट्रैफिक"],
             "Traffic Signals", "traffic_signal_fault", 6, False),
        ],
        "Urban Planning & Real Estate": [
            (["unsafe", "demolition", "collapse", "dilapidated"],
             "Demolition", "unsafe_structure", 8, True),
            (["zoning", "encroachment", "land", "footpath grab", "ಒತ್ತುವರಿ", "अतिक्रमण"],
             "Zoning", "encroachment", 6, False),
            (["construction", "building", "deviation", "permit", "ಕಟ್ಟಡ", "निर्माण"],
             "Construction", "illegal_construction", 6, False),
        ],
        "Social Infrastructure & Public Health": [
            (["school", "classroom", "teacher", "ಶಾಲೆ", "स्कूल"],
             "Schools", "school_infrastructure", 7, False),
            (["hospital", "clinic", "anganwadi", "food", "health", "ಆಸ್ಪತ್ರೆ", "ಅಂಗನವಾಡಿ", "अस्पताल"],
             "Healthcare & Welfare", "public_health_service", 8, False),
        ],
        "Emergency, Safety & Accountability": [
            (["flood", "waterlogging", "inundated", "ಪ್ರವಾಹ", "बाढ़"],
             "Disaster Management", "flooding", 9, True),
            (["bribe", "corruption", "negligence", "ಲಂಚ", "भ्रष्टाचार"],
             "Corruption", "civic_corruption", 7, False),
            (["collapse", "crack", "structural", "ಕುಸಿತ"],
             "Structural Safety", "structural_collapse_risk", 9, True),
            (["fire", "shock", "spark", "electric", "hazard", "danger", "emergency", "ಬೆಂಕಿ", "आग"],
             "Fire & Safety", "electrical_hazard", 9, True),
        ],
    }

    rules = domain_sub_rules.get(primary_domain, [])
    for keywords, sub, issue, sev, safety in rules:
        if any(k in t for k in keywords):
            if any(k in t for k in ["school", "hospital", "children", "elderly", "ambulance"]):
                sev = min(10, sev + 1)
            return {
                "sub_domain": sub,
                "issue_type": issue,
                "severity_level": sev,
                "public_safety_flag": safety,
            }

    defaults = {
        "Core Infrastructure & Public Works": ("Roads", "road_damage", 6, False),
        "Sanitation, Environment & Parks": ("Garbage & Waste", "waste_management", 6, False),
        "Transportation & Traffic": ("Traffic Signals", "traffic_signal_fault", 6, False),
        "Urban Planning & Real Estate": ("Construction", "illegal_construction", 6, False),
        "Social Infrastructure & Public Health": ("Healthcare & Welfare", "public_health_service", 7, False),
        "Emergency, Safety & Accountability": ("Emergency Triage", "public_safety_concern", 5, False),
    }
    sub, issue, sev, safety = defaults.get(primary_domain, ("Roads", "road_damage", 5, False))
    return {
        "sub_domain": sub,
        "issue_type": issue,
        "severity_level": sev,
        "public_safety_flag": safety,
    }


async def run_perception_agent(
    complaint_text: str,
    city: str = "Bangalore",
    ward_id: int | None = None,
    channel: str = "Web App",
) -> tuple[PerceptionOutput, bool]:
    """
    Runs the Perception Agent with the local Karnataka fine-tuned Laya classifier.

    Laya Indic supplies the domain prediction, confidence, and probabilities.
    Other steps enrich issue details but do not overwrite its primary domain.

    Returns:
        (PerceptionOutput, needs_human_review)
    """
    laya_result = await classify_complaint_with_laya(complaint_text)
    candidate_domain = laya_result["domain"]
    confidence = laya_result["confidence"]
    civic_relevance = laya_result.get("civic_relevance", 0.5)
    probabilities = laya_result.get("probabilities", {})
    if civic_relevance <= MAX_CIVIC_RELEVANCE_TO_REJECT:
        primary_domain = "Miscellaneous"
        invalid_reason = "spam_or_gibberish"
    else:
        # If civic relevance is positive but Miscellaneous won the domain choice,
        # use Laya's strongest civic-domain probability as the review candidate.
        civic_domain_probs = {
            name: score for name, score in probabilities.items()
            if name != "Miscellaneous"
        }
        if candidate_domain == "Miscellaneous":
            if civic_domain_probs:
                candidate_domain = max(civic_domain_probs, key=civic_domain_probs.get)
                confidence = civic_domain_probs[candidate_domain]
            else:
                confidence = 0.0
        primary_domain = candidate_domain
        # Keep Laya's raw confidence for transparency, but do not block routing
        # on a percentage threshold while the classifier is being tuned.
        invalid_reason = None

    details = _resolve_domain_details(complaint_text, primary_domain)
    model_issue_type = laya_result.get("issue_type")
    model_issue_is_valid = model_issue_type in _DOMAIN_ALLOWED_SLUGS.get(primary_domain, set())
    if model_issue_is_valid:
        details["issue_type"] = model_issue_type
        details["sub_domain"] = _ISSUE_TYPE_SUBDOMAINS.get(primary_domain, {}).get(
            model_issue_type, details["sub_domain"]
        )
    normalized_text = complaint_text
    issue_summary = complaint_text[:180].strip()
    inferred_language = "en"
    match_score = 100.0
    if invalid_reason == "spam_or_gibberish":
        reasoning = laya_result.get("reason") or "Classified as spam, gibberish, or unrelated input; held for moderation."
    else:
        reasoning = (
            f"Classified by Laya Indic ({laya_result['model']}) as '{primary_domain}' "
            f"with confidence {confidence:.4f}."
        )

    # Optional LLM enrichment for translation/summary/sub_domain ONLY — never overrides primary_domain
    provider = os.getenv("LLM_PROVIDER", "laya").lower()
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip().strip("<>").strip()
    if primary_domain != "Miscellaneous" and provider == "gemini" and api_key:
        try:
            llm = _get_llm()
            messages = [
                SystemMessage(content=PERCEPTION_SYSTEM_PROMPT),
                HumanMessage(content=HUMAN_TEMPLATE.format(
                    complaint_text=complaint_text,
                    city=city,
                    ward_id=ward_id or "Unknown",
                    channel=channel,
                )),
            ]
            response = await llm.ainvoke(messages)
            llm_data = _validate_and_clean(_extract_json(response.content))
            normalized_text = llm_data.get("normalized_text") or normalized_text
            issue_summary = llm_data.get("issue_summary") or issue_summary
            inferred_language = llm_data.get("inferred_language") or inferred_language

            # Allow LLM to refine sub_domain only if it belongs to Laya's primary_domain
            llm_sub = llm_data.get("sub_domain")
            if not model_issue_is_valid and llm_sub in _DOMAIN_SUBDOMAINS.get(primary_domain, []):
                details["sub_domain"] = llm_sub
            candidate = llm_data.get("issue_type_candidate", "")
            if candidate and not model_issue_is_valid:
                slug, m_score = _fuzzy_map_issue_type(candidate, primary_domain)
                if m_score >= 55:
                    details["issue_type"] = slug
                    match_score = m_score
            # Severity and safety remain grounded in deterministic complaint rules.
            # Free-form model enrichment must not promote an ordinary issue to Critical.
        except Exception as llm_exc:
            print(f"[Perception] Optional LLM enrichment skipped ({llm_exc}); using Laya Indic + domain rules.")

    perception = PerceptionOutput(
        raw_text=complaint_text,
        normalized_text=normalized_text,
        issue_summary=issue_summary,
        inferred_language=inferred_language if inferred_language in {"en", "kn", "hi"} else "en",
        primary_domain=primary_domain,
        sub_domain=details["sub_domain"],
        issue_type=details["issue_type"],
        issue_type_candidate=details["sub_domain"],
        severity_level=details["severity_level"],
        public_safety_flag=details["public_safety_flag"],
        confidence=confidence,
        civic_relevance=civic_relevance,
        classification_model=laya_result["model"],
        domain_probabilities=probabilities,
        classification_reasoning=reasoning,
        candidate_domain=candidate_domain,
        # Weak model confidence means manual review, not that a civic report is invalid.
        is_valid_complaint=invalid_reason != "spam_or_gibberish",
        invalid_reason=invalid_reason,
    )

    # Confidence and civic-relevance percentages are informational only for now.
    # Preserve the explicit low-relevance moderation path for obvious junk.
    needs_human_review = not perception.is_valid_complaint
    return perception, needs_human_review


# ─── Converters ───────────────────────────────────────────────────────────────

def symbolic_fallback_perception(complaint_text: str, error_reason: str = "") -> tuple[PerceptionOutput, bool]:
    """Fail safely when Laya is unavailable; never guess a civic domain by keywords."""
    perception = PerceptionOutput(
        raw_text=complaint_text,
        normalized_text=complaint_text,
        issue_summary=complaint_text[:180].strip(),
        inferred_language="en",
        primary_domain="Miscellaneous",
        sub_domain="Classification unavailable",
        issue_type="classification_unavailable",
        issue_type_candidate="",
        severity_level=1,
        public_safety_flag=False,
        confidence=0.0,
        civic_relevance=0.5,
        classification_model="classification-unavailable",
        classification_reasoning=(
            "Automated classification was unavailable. The report was saved for manual review "
            "without assigning it to a department. " + error_reason[:200]
        ).strip(),
        candidate_domain=None,
        is_valid_complaint=True,
        invalid_reason="classification_unavailable",
    )
    return perception, True


def perception_to_normalized_input(p: PerceptionOutput) -> NormalizedInput:
    return NormalizedInput(
        raw_text=p.raw_text,
        normalized_text=p.normalized_text,
        issue_summary=p.issue_summary,
    )


def perception_to_domain_classification(p: PerceptionOutput) -> DomainClassification:
    try:
        domain_enum = PrimaryDomain(p.primary_domain)
    except ValueError:
        domain_enum = PrimaryDomain.INFRASTRUCTURE
    return DomainClassification(
        primary_domain=domain_enum,
        sub_domain=p.sub_domain,
        issue_type=p.issue_type,
        severity_level=p.severity_level,
        public_safety_flag=p.public_safety_flag,
        confidence=p.confidence,
        classification_model=p.classification_model,
        domain_probabilities=p.domain_probabilities,
        perception_reasoning=p.classification_reasoning,
    )
