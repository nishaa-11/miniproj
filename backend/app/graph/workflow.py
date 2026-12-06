"""
BharathCRS — LangGraph Orchestration Workflow v3
──────────────────────────────────────────────────
Exactly 5 agents per PRD flowchart:

  [1] perception  → Neural Perception & Normalization Agent (LLM)
  [2] duplicate   → Duplicate Detection Agent (Haversine + location)
  [3] priority    → Priority Assessment Agent (context lookup + RFM+A + equity)
  [4] routing     → Routing & Department Assignment Agent (rule engine + SLA)
  [5] monitoring  → Monitoring & Reporting Agent (APScheduler, 30m interval)

  store → persist BharathCRS JSON to MongoDB
"""
from datetime import datetime, timezone
from math import asin, cos, radians, sin, sqrt
import re
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents.duplicate_agent import run_duplicate_agent
from app.agents.perception_agent import run_perception_agent
from app.agents.priority_agent import run_priority_agent, resolve_ward_id
from app.agents.routing_agent import lookup_department, run_routing_agent
from app.db.mongodb import audit_logs_col, complaints_col, config_col, get_db
from app.models.complaint import ComplaintStatus


# ─── Graph State ─────────────────────────────────────────────────────────────

class GraphState(TypedDict):
    """Shared data carrier passed between all 5 agent nodes."""
    request: dict                      # Citizen input
    report_id: str                     # bcrs-YYYY-CHN-XXXXXX

    perception_output: dict | None     # Agent 1 output
    duplicate_result: dict | None      # Agent 2 output
    context_indicators: dict | None    # Sub-step inside Agent 3
    domain_classification: dict | None # Extracted from Agent 1
    priority_result: dict | None       # Agent 3 output
    routing_result: dict | None        # Agent 4 output
    rules_triggered: list[str]
    decision_explanation: str

    needs_human_review: bool
    assigned_department: str           # Resolved inside Agent 3
    clip_validation_result: dict | None # Result of image-text verification
    error: str | None


# ─── Ward ID Resolver (sub-step of Agent 3) ───────────────────────────────────

def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6371000
    φ1, φ2 = radians(lat1), radians(lat2)
    Δφ = radians(lat2 - lat1)
    Δλ = radians(lon2 - lon1)
    a = sin(Δφ/2)**2 + cos(φ1) * cos(φ2) * sin(Δλ/2)**2
    return R * 2 * asin(sqrt(a))


def _complaint_directly_affects_vulnerable_people(text: str) -> bool:
    """Require an explicit affected-group clue before proximity escalates priority."""
    return bool(re.search(
        r"\b(?:school|student|child|children|kid|kids|hospital|clinic|patient|elderly|"
        r"senior citizens?|anganwadi|daycare|ambulance)\b",
        text.casefold(),
    ))


async def _resolve_ward_id(lat: float, lng: float) -> int | None:
    """
    Nearest-centroid ward resolution. Compares GPS to all ward centroids
    in ward_metadata and returns the closest ward_id.
    This is a sub-step inside the Priority Agent — not a separate agent.
    """
    try:
        db = get_db()
        wards = await db["ward_metadata"].find(
            {}, {"ward_id": 1, "centroid_lat": 1, "centroid_lon": 1}
        ).to_list(length=250)
        if not wards:
            return None
        nearest = min(
            wards,
            key=lambda w: _haversine(lat, lng, w["centroid_lat"], w["centroid_lon"])
        )
        return nearest["ward_id"]
    except Exception as e:
        print(f"[WardResolver] {e}")
        return None


async def _get_user_trust_score(user_id: str | None) -> float:
    """
    Looks up the user's civic trust reputation score (0.0 to 1.0).
    Defaults to 0.5 for anonymous or unknown users.
    """
    if not user_id:
        return 0.5
    try:
        db = get_db()
        user_doc = await db["users"].find_one({"user_id": user_id})
        if user_doc:
            return float(user_doc.get("trust_score", 0.5))
        
        # Mocking for testing: string flags in ID
        if "supercitizen" in user_id.lower():
            return 0.95
        if "spammer" in user_id.lower():
            return 0.10
            
    except Exception as e:
        print(f"[CivicTrust] Error resolving user {user_id}: {e}")
    return 0.5


async def _get_department_for_domain(primary_domain: str, sub_domain: str, safety_flag: bool) -> str:
    """
    Lightweight department lookup used inside priority node to get E metric.
    Sub-step of Agent 3 — not a separate node.
    """
    config = await config_col().find_one({"_id": "routing_rules"})
    department, _ = lookup_department(config, primary_domain, sub_domain, safety_flag)
    return department


# ─── Agent 1: Neural Perception & Normalization ───────────────────────────────

async def perception_node(state: GraphState) -> GraphState:
    """
    Agent 1: LLM-powered classification and normalization.
    THE ONLY NODE that calls an LLM.
    If Laya fails, save the complaint for human review; never invent a department.
    """
    request = state["request"]
    classification_text = " ".join(
        part.strip() for part in (request.get("title") or "", request["raw_text"]) if part and part.strip()
    )
    try:
        perception_output, needs_human_review = await run_perception_agent(
            complaint_text=classification_text,
            city="Bangalore",
            ward_id=request.get("ward_id"),
            channel=request.get("submission_channel", "Web App"),
        )
        return {
            **state,
            "perception_output": perception_output.model_dump(),
            "needs_human_review": needs_human_review,
            "rules_triggered": state.get("rules_triggered", []) + ["RULE_LAYA_INDIC_CLASSIFIED"],
            "domain_classification": {
                "primary_domain": perception_output.primary_domain,
                "sub_domain": perception_output.sub_domain,
                "issue_type": perception_output.issue_type,
                "issue_type_candidate": perception_output.issue_type_candidate,
                "severity_level": perception_output.severity_level,
                "public_safety_flag": perception_output.public_safety_flag,
                "confidence": perception_output.confidence,
                "civic_relevance": perception_output.civic_relevance,
                "classification_needs_review": needs_human_review,
                "candidate_domain": perception_output.candidate_domain,
                "is_valid_complaint": perception_output.is_valid_complaint,
                "invalid_reason": perception_output.invalid_reason,
                "classification_model": perception_output.classification_model,
                "domain_probabilities": perception_output.domain_probabilities,
                "perception_reasoning": perception_output.classification_reasoning,
            },
        }
    except Exception as e:
        import traceback
        from app.agents.perception_agent import symbolic_fallback_perception
        print(f"[Perception] Laya classification failed, activating symbolic fallback: {e}")
        traceback.print_exc()
        fallback_output, fallback_needs_review = symbolic_fallback_perception(
            request["raw_text"], error_reason=str(e)
        )
        return {
            **state,
            "perception_output": fallback_output.model_dump(),
            "needs_human_review": True,
            "rules_triggered": state.get("rules_triggered", []) + ["RULE_LAYA_FALLBACK_USED"],
            "decision_explanation": f"Laya Indic unavailable ({str(e)[:120]}); saved for human review without routing.",
            "domain_classification": {
                "primary_domain": fallback_output.primary_domain,
                "sub_domain": fallback_output.sub_domain,
                "issue_type": fallback_output.issue_type,
                "issue_type_candidate": fallback_output.issue_type_candidate,
                "severity_level": fallback_output.severity_level,
                "public_safety_flag": fallback_output.public_safety_flag,
                "confidence": fallback_output.confidence,
                "civic_relevance": fallback_output.civic_relevance,
                "classification_needs_review": fallback_needs_review,
                "candidate_domain": fallback_output.candidate_domain,
                "is_valid_complaint": fallback_output.is_valid_complaint,
                "invalid_reason": fallback_output.invalid_reason,
                "classification_model": "symbolic-fallback",
                "domain_probabilities": {},
                "perception_reasoning": fallback_output.classification_reasoning,
            },
        }

# ─── Agent 1.5: CLIP Image Validation ─────────────────────────────────────────

from app.agents.clip_agent import verify_image_context

async def clip_validation_node(state: GraphState) -> GraphState:
    """
    Validates if the user-uploaded photo matches the perception-classified text.
    Overrides needs_human_review if mismatch is detected.
    """
    if state.get("error"):
        return state

    request = state["request"]
    photo_path = request.get("photo_local_path")
    domain = state.get("domain_classification") or {}
    
    # ── Context Engine: User Reputation Bypass ────────────────────────────────
    trust_score = await _get_user_trust_score(request.get("user_id"))
    state["request"]["user_trust_score"] = trust_score  # Cache for storage
    
    if trust_score > 0.90:
        print(f"[CivicTrust] Score {trust_score} > 0.90. Bypassing CLIP verification.")
        state["rules_triggered"] = state.get("rules_triggered", []) + ["RULE_HIGH_TRUST_BYPASS"]
        return state
        
    if trust_score < 0.20:
        print(f"[CivicTrust] Score {trust_score} < 0.20. Low Trust. Forcing manual review.")
        state["needs_human_review"] = True
        state["rules_triggered"] = state.get("rules_triggered", []) + ["RULE_LOW_TRUST_HUMAN_REVIEW"]
    
    if not photo_path:
        return state

    issue_type = domain.get("issue_type", "unknown")
    sub_domain = domain.get("sub_domain", "unknown")

    try:
        clip_result = await verify_image_context(photo_path, issue_type, sub_domain)
        state["clip_validation_result"] = clip_result
        
        if not clip_result.get("is_match", True):
            print(f"[CLIP Validation] Image context mismatch! Confidence: {clip_result.get('match_probability')}")
            state["needs_human_review"] = True
            state["rules_triggered"] = state.get("rules_triggered", []) + ["RULE_CLIP_IMAGE_MISMATCH"]
            
        return state
    except Exception as e:
        print(f"[CLIP Node Error] {e}")
        return state



# ─── Agent 2: Duplicate Detection ─────────────────────────────────────────────

async def duplicate_node(state: GraphState) -> GraphState:
    """
    Agent 2: Haversine-based duplicate detection.
    Inputs:  lat, lng, issue_type
    Outputs: duplicate_result (is_duplicate, count, cluster_id)
    DB Read: complaints collection (geo + issue_type query, last 48h)
    """
    if state.get("error"):
        return state

    request = state["request"]
    domain = state.get("domain_classification") or {}

    duplicate_result = await run_duplicate_agent(
        report_id=state["report_id"],
        latitude=request["latitude"],
        longitude=request["longitude"],
        issue_type=domain.get("issue_type", "unknown"),
        submission_timestamp=datetime.now(timezone.utc),
    )
    return {**state, "duplicate_result": duplicate_result}


# ─── Agent 3: Priority Assessment ─────────────────────────────────────────────
# This node encompasses 3 sub-steps (not separate agents):
#   3a. Context lookup  — grid cell → ward aggregate → city defaults
#   3b. Ward resolution — GPS → nearest ward centroid → poverty_index
#   3c. RFM+A scoring   — formula with equity multiplier + domain bonus

async def priority_node(state: GraphState) -> GraphState:
    """
    Agent 3: Priority Assessment Agent.
    Internally handles context lookup (3a), ward resolution (3b), and RFM+A (3c).
    All sub-steps are within priority_agent.py — this node just calls and unpacks.
    """
    if state.get("error"):
        return state

    request = state["request"]
    domain = state.get("domain_classification") or {}
    duplicate_result = state.get("duplicate_result") or {}

    if domain.get("is_valid_complaint") is False or domain.get("primary_domain") == "Miscellaneous":
        return {
            **state,
            "context_indicators": {},
            "assigned_department": None,
            "priority_result": {
                "rfm_metrics": {"recency": 0.0, "frequency": 0.0, "executive_response_mean": 0.0},
                "area_importance_score": None,
                "base_score": 0.0,
                "domain_risk_bonus": 0.0,
                "equity_adjustment": 0.0,
                "priority_score": 0.0,
                "priority_class": "Low",
            },
        }

    # Resolve department for E metric via single source of truth in routing_agent
    safety_flag = domain.get("public_safety_flag", False)
    config = await config_col().find_one({"_id": "routing_rules"})
    department, _ = lookup_department(
        config,
        domain.get("primary_domain", ""),
        domain.get("sub_domain", ""),
        public_safety_flag=safety_flag,
    )

    # Agent 3: runs context lookup, ward resolution, and RFM+A internally
    assessment, context, ward_id = await run_priority_agent(
        submission_timestamp=datetime.now(timezone.utc),
        duplicate_report_count=duplicate_result.get("duplicate_report_count", 0),
        community_upvotes=request.get("community_upvotes", 0),
        assigned_department=department,
        latitude=request.get("latitude", 0.0),
        longitude=request.get("longitude", 0.0),
        ward_id=request.get("ward_id"),
        primary_domain=domain.get("primary_domain", ""),
        issue_type=domain.get("issue_type", ""),
        severity_level=domain.get("severity_level", 5),
        public_safety_flag=safety_flag,
        is_cascading_failure=duplicate_result.get("is_cascading_failure", False),
    )

    updated_request = {**request, "ward_id": ward_id} if ward_id else request

    return {
        **state,
        "request": updated_request,
        "context_indicators": context,
        "assigned_department": department,
        "priority_result": assessment.model_dump(),
    }



# ─── Agent 4: Routing & Department Assignment ─────────────────────────────────

async def routing_node(state: GraphState) -> GraphState:
    """
    Agent 4: Routing & Department Assignment Agent.
    Deterministic rule engine — no LLM.
    Inputs:  domain_classification, priority_result, context_indicators
    Outputs: routing_result (department, SLA hours, SLA deadline)
    DB Read: config (routing_rules, sla_hours)
    """
    if state.get("error"):
        return state

    domain = state.get("domain_classification") or {}
    priority = state.get("priority_result") or {}
    context = state.get("context_indicators") or {}
    req = state.get("request", {})

    classification_needs_review = domain.get("classification_needs_review", False)
    if domain.get("primary_domain") == "Miscellaneous" or classification_needs_review:
        is_low_confidence = domain.get("invalid_reason") == "low_confidence_classification"
        is_unavailable = domain.get("invalid_reason") == "classification_unavailable"
        is_miscellaneous = (
            domain.get("primary_domain") == "Miscellaneous"
            and not is_low_confidence
            and not is_unavailable
        )
        explanation = (
            "The report appears civic, but Laya Indic confidence was below 60%. "
            "It was held for manual review and not routed to a municipal department."
            if is_low_confidence
            else "Automated classification was unavailable. The report was saved for manual review without department assignment."
            if is_unavailable
            else "Miscellaneous input was stored for moderation and was not routed to a municipal department."
            if is_miscellaneous
            else "Classification could not be matched confidently; the report was held for review without automatic routing."
        )
        rule = (
            "RULE_LOW_CONFIDENCE_CLASSIFICATION_TO_MODERATION"
            if is_low_confidence or not is_miscellaneous
            else "RULE_MISCELLANEOUS_TO_MODERATION"
        )
        return {
            **state,
            "needs_human_review": True,
            "routing_result": {},
            "rules_triggered": state.get("rules_triggered", []) + [rule],
            "decision_explanation": " ".join(
                part for part in [state.get("decision_explanation", ""), explanation] if part
            ).strip(),
            "assigned_department": None,
        }
    
    sub_time_raw = req.get("submission_timestamp")
    try:
        if isinstance(sub_time_raw, dict) and "$date" in sub_time_raw:
            sub_time_raw = sub_time_raw["$date"]
        if isinstance(sub_time_raw, str):
            sub_time = datetime.fromisoformat(sub_time_raw.replace("Z", "+00:00"))
        else:
            sub_time = datetime.now(timezone.utc)
    except Exception:
        sub_time = datetime.now(timezone.utc)

    routing_result, rules, explanation = await run_routing_agent(
        primary_domain=domain.get("primary_domain", ""),
        sub_domain=domain.get("sub_domain", ""),
        issue_type=domain.get("issue_type", "unknown"),
        priority_class=priority.get("priority_class", "Medium"),
        public_safety_flag=domain.get("public_safety_flag", False),
        vulnerable_population_flag=(
            context.get("vulnerable_population_flag", False)
            and _complaint_directly_affects_vulnerable_people(request.get("raw_text", ""))
        ),
        submission_timestamp=sub_time,
    )

    routing_dict = routing_result.model_dump()
    updated_priority = {**priority}
    if routing_result.sla_category:
        updated_priority["priority_class"] = routing_result.sla_category.value

    return {
        **state,
        "priority_result": updated_priority,
        "routing_result": routing_dict,
        "rules_triggered": state.get("rules_triggered", []) + rules,
        "decision_explanation": " ".join(p for p in [state.get("decision_explanation", ""), explanation] if p).strip(),
        "assigned_department": routing_dict.get("assigned_department", state.get("assigned_department", "")),
    }


# ─── Human Review Node (fallback path from Agent 1) ───────────────────────────

async def human_review_node(state: GraphState) -> GraphState:
    """
    Fallback path when perception confidence < 0.70 or fuzzy match < 55.
    Stores complaint with HUMAN_REVIEW status for admin classification.
    """
    print(f"[HumanReview] Report {state['report_id']} flagged — error: {state.get('error')}")
    return state


# ─── Store Node (persist to MongoDB) ─────────────────────────────────────────

async def store_node(state: GraphState) -> GraphState:
    """Builds and inserts the full BharathCRS document into MongoDB."""
    request = state["request"]
    report_id = state["report_id"]
    context_indicators = state.get("context_indicators") or {}
    perception = state.get("perception_output") or {}
    domain = state.get("domain_classification") or {}
    duplicate = state.get("duplicate_result") or {}
    priority = state.get("priority_result") or {}
    routing = state.get("routing_result") or {}
    needs_human = state.get("needs_human_review", False)
    error = state.get("error")

    now = datetime.now(timezone.utc)

    # Low-confidence classifications have no route and remain in Human Review.
    # Other review flags, such as an image mismatch, may retain their valid route.
    if routing and routing.get("assigned_department"):
        status = ComplaintStatus.ASSIGNED
    elif error or needs_human:
        status = ComplaintStatus.HUMAN_REVIEW
    else:
        status = ComplaintStatus.IN_PROCESS
    review_status = "Pending Review" if (needs_human or error) else "Verified"

    # Parse language + channel safely
    from app.models.complaint import Language, SubmissionChannel
    try:
        lang = Language(request.get("language", "en"))
    except ValueError:
        lang = Language.ENGLISH
    try:
        channel = SubmissionChannel(request.get("submission_channel", "Web App"))
    except ValueError:
        channel = SubmissionChannel.WEB_APP

    complaint_doc = {
        "common_metadata": {
            "report_id": report_id,
            "title": request.get("title") or perception.get("issue_summary") or request["raw_text"][:80],
            "submission_timestamp": now,
            "submission_channel": channel.value,
            "language": lang.value,
            "status": status.value,
            "community_upvotes": request.get("community_upvotes", 0),
            "community_comments_count": 0,
            "is_anonymous_flag": request.get("is_anonymous", True),
            "user_id": request.get("user_id"),
            "has_photo": request.get("has_photo", False),
            "photo_url": request.get("photo_url"),
            "officer_remarks": None,
            "internal_notes": [],
            "resolution_remarks": None,
            "resolution_photo_url": None,
            "citizen_feedback": None,
        },
        "spatio_temporal_core": {
            "location": {
                "latitude": request["latitude"],
                "longitude": request["longitude"],
                "address": request.get("address", ""),
                "area": request.get("area", ""),
                "landmark": request.get("landmark", ""),
            },
            "administrative_unit": {
                "ward_id": request.get("ward_id"),    # Now populated by Agent 3
                "zone_id": None,
                "city": "Bangalore",
            },
        },
        "normalized_input": {
            "raw_text": perception.get("raw_text", request["raw_text"]),
            "normalized_text": perception.get("normalized_text", request["raw_text"]),
            "issue_summary": perception.get("issue_summary", ""),
        },
        "context_derived_indicators": {
            "nearby_schools_count": context_indicators.get("nearby_schools_count"),
            "nearby_hospitals_count": context_indicators.get("nearby_hospitals_count"),
            "land_use_density": context_indicators.get("land_use_density"),
            "road_importance_score": context_indicators.get("road_importance_score"),
            "near_sensitive_institution_flag": context_indicators.get("near_sensitive_institution_flag", False),
            "vulnerable_population_flag": context_indicators.get("vulnerable_population_flag", False),
            "area_importance_score": context_indicators.get("area_importance_score"),
            "context_source": context_indicators.get("context_source"),
            "weather_condition": context_indicators.get("weather_condition"),
            "temporal_context": context_indicators.get("temporal_context"),
            "active_event_proximity": context_indicators.get("active_event_proximity", False),
            "nearby_buildings_count": context_indicators.get("nearby_buildings_count", 0),
        },
        "systemic_pattern_metrics": {
            "recurring_issue_flag": duplicate.get("is_duplicate", False),
            "systemic_issue_flag": False,
            "hotspot_cluster_id": duplicate.get("hotspot_cluster_id"),
            "duplicate_report_count": duplicate.get("duplicate_report_count", 0),
        },
        "domain_classification": domain or {
            "primary_domain": "Core Infrastructure & Public Works",
            "sub_domain": "General",
            "issue_type": "unknown",
            "severity_level": domain.get("severity_level", 5),
            "public_safety_flag": domain.get("public_safety_flag", False),
            "confidence": domain.get("confidence", 1.0),
            "perception_reasoning": domain.get("perception_reasoning"),
        },
        "clip_validation": state.get("clip_validation_result"),
        "priority_assessment": priority,
        "governance_and_sla": routing,
        "agent_traceability": {
            "perception_agent": f"IndiaCRS-Perception-{domain.get('classification_model', 'laya-indic')}",
            "context_agent": f"Priority3a-Grid-{context_indicators.get('context_source', 'city_default')}",
            "routing_agent": "Symbolic-Router-PHD-CHN-v1",
            "priority_agent": "RFM+A-Equity-v3",
            "rules_triggered": state.get("rules_triggered", []),
            "decision_explanation": state.get("decision_explanation", ""),
            "manual_override_flag": False,
            "user_trust_score": request.get("user_trust_score", 0.5),
        },
        "needs_human_review": needs_human,
        "review_status": review_status,
        "assigned_at": now if routing.get("assigned_department") else None,
        "error": error,
        "status_history": [
            {
                "status": status.value,
                "updated_by": request.get("user_id") or "Citizen",
                "role": "citizen",
                "remarks": (
                    f"Submitted and routed to {routing.get('assigned_department', 'Manual Review')}"
                    if routing.get("assigned_department")
                    else "Submitted for manual review"
                ),
                "timestamp": now,
            }
        ],
    }

    await complaints_col().insert_one(complaint_doc)
    try:
        await audit_logs_col().insert_one({
        "complaint_id": report_id,
        "agent": "5_agent_pipeline_v3",
        "decision": f"Complaint processed → {status.value} | dept={routing.get('assigned_department', 'N/A')} | priority={priority.get('priority_class', 'N/A')}",
        "rules_triggered": state.get("rules_triggered", []),
        "timestamp": now,
        "manual_override": False,
        })
    except Exception as exc:
        print(f"[Store] Complaint {report_id} saved; audit log write failed: {exc}")
    if routing.get("assigned_department"):
        try:
            await get_db()["notifications"].insert_one({
            "title": f"New {priority.get('priority_class', 'Medium')} Complaint Assigned",
            "message": f"{report_id} assigned to {routing['assigned_department']}: {complaint_doc['common_metadata']['title']}",
            "type": "warning" if priority.get("priority_class") in ("Critical", "High") else "info",
            "target_role": "department",
            "target_user": None,
            "department_name": routing["assigned_department"],
            "complaint_id": report_id,
            "read": False,
            "created_at": now,
            })
        except Exception as exc:
            print(f"[Store] Complaint {report_id} saved; assignment notification write failed: {exc}")

    return state


# ─── Conditional Edge ─────────────────────────────────────────────────────────

def should_human_review(state: GraphState) -> str:
    if state.get("needs_human_review") or state.get("error"):
        return "human_review"
    return "routing"


# ─── Graph Assembly — 5 Agent Nodes ───────────────────────────────────────────

def build_workflow() -> StateGraph:
    """
    Builds the 5-agent LangGraph pipeline matching the BharathCRS PRD flowchart.

    perception → duplicate → priority → [routing | human_review] → store
    """
    graph = StateGraph(GraphState)

    graph.add_node("perception", perception_node)   # Agent 1
    graph.add_node("clip_validation", clip_validation_node) # Agent 1.5
    graph.add_node("duplicate",  duplicate_node)    # Agent 2
    graph.add_node("priority",   priority_node)     # Agent 3 (includes context + ward)
    graph.add_node("routing",    routing_node)      # Agent 4
    graph.add_node("human_review", human_review_node)
    graph.add_node("store",      store_node)

    graph.add_edge(START, "perception")
    graph.add_edge("perception", "clip_validation")
    graph.add_edge("clip_validation", "duplicate")
    graph.add_edge("duplicate", "priority")

    # Always run routing so department & SLA are assigned independently of human review
    graph.add_edge("priority", "routing")
    graph.add_edge("routing", "store")
    graph.add_edge("store", END)

    return graph.compile()


# ─── Entry Point ──────────────────────────────────────────────────────────────

_workflow = None

def get_workflow():
    global _workflow
    if _workflow is None:
        _workflow = build_workflow()
    return _workflow


async def process_complaint(request_data: dict, report_id: str) -> GraphState:
    """
    Main entry point. Called by the FastAPI complaints router.
    Runs the full 5-agent pipeline and returns the final GraphState.
    """
    initial_state: GraphState = {
        "request": request_data,
        "report_id": report_id,
        "perception_output": None,
        "duplicate_result": None,
        "context_indicators": None,
        "domain_classification": None,
        "priority_result": None,
        "routing_result": None,
        "clip_validation_result": None,
        "rules_triggered": [],
        "decision_explanation": "",
        "needs_human_review": False,
        "assigned_department": "BBMP General",
        "error": None,
    }
    workflow = get_workflow()
    return await workflow.ainvoke(initial_state)
