"""
BharathCRS — FastAPI Complaint Router
──────────────────────────────────────
Endpoints:
  POST   /api/complaints          — Submit a new complaint
  GET    /api/complaints/{id}     — Track complaint by ID
  GET    /api/complaints          — Admin: list all complaints (with filters)
  PATCH  /api/complaints/{id}/override — Admin: manual override
  POST   /api/monitoring/check    — Trigger SLA breach scan
  GET    /api/stats               — Dashboard KPIs
"""
import os
import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel

from app.agents.monitoring_agent import run_monitoring_agent
from app.agents.priority_agent import run_priority_agent
from app.agents.routing_agent import lookup_department
from app.core.security import get_optional_user, require_roles
from app.db.mongodb import audit_logs_col, complaints_col, config_col, department_metrics_col, get_db, users_col
from app.graph.workflow import _complaint_directly_affects_vulnerable_people, process_complaint
from app.models.complaint import (
    AdminOverrideRequest,
    CitizenFeedbackRequest,
    ClassifyPreviewRequest,
    ComplaintStatus,
    ComplaintSubmitResponse,
    OfficerStatusUpdateRequest,
    PriorityClass,
)

router = APIRouter(prefix="/api", tags=["complaints"])


# ─── ID Generator ─────────────────────────────────────────────────────────────

def generate_report_id() -> str:
    year = datetime.now(timezone.utc).year
    short_id = uuid.uuid4().hex[:6].upper()
    return f"bcrs-{year}-BLR-{short_id}"


# ─── POST /api/complaints/classify — Pre-Submission AI Preview ────────────────

@router.post("/complaints/classify")
async def preview_classification(payload: ClassifyPreviewRequest) -> dict:
    """
    Runs the Perception + Deterministic Routing preview before submission
    so citizens receive suggested category, department, priority, and explainable reasoning.
    """
    combined_text = f"{payload.title}. {payload.raw_text}".strip(". ")
    try:
        from app.agents.perception_agent import run_perception_agent
        from app.agents.routing_agent import run_routing_agent

        perception, needs_review = await run_perception_agent(
            complaint_text=combined_text,
            city="Bangalore",
            ward_id=None,
            channel="Web App",
        )
        if not perception.is_valid_complaint:
            return {
                "primary_domain": perception.primary_domain,
                "candidate_domain": perception.candidate_domain,
                "is_valid_complaint": False,
                "invalid_reason": perception.invalid_reason,
                "sub_domain": perception.sub_domain,
                "issue_type": perception.issue_type,
                "suggested_department": None,
                "severity_level": perception.severity_level,
                "priority_class": None,
                "sla_hours": None,
                "public_safety_flag": False,
                "confidence": perception.confidence,
                "civic_relevance": perception.civic_relevance,
                "is_valid_complaint": perception.is_valid_complaint,
                "invalid_reason": perception.invalid_reason,
                "candidate_domain": perception.candidate_domain,
                "classification_model": perception.classification_model,
                "probabilities": perception.domain_probabilities,
                "needs_human_review": True,
                "reason": perception.classification_reasoning,
                "rules_triggered": [
                    "RULE_LOW_CONFIDENCE_CLASSIFICATION_TO_MODERATION"
                    if perception.invalid_reason == "low_confidence_classification"
                    else "RULE_MISCELLANEOUS_TO_MODERATION"
                ],
                "engine": f"IndiaCRS-NeuroSymbolic ({perception.classification_model})",
            }
        if needs_review:
            return {
                "primary_domain": perception.primary_domain,
                "sub_domain": perception.sub_domain,
                "issue_type": perception.issue_type,
                "suggested_department": None,
                "severity_level": perception.severity_level,
                "priority_class": None,
                "sla_hours": None,
                "public_safety_flag": perception.public_safety_flag,
                "confidence": perception.confidence,
                "civic_relevance": perception.civic_relevance,
                "is_valid_complaint": perception.is_valid_complaint,
                "invalid_reason": perception.invalid_reason,
                "candidate_domain": perception.candidate_domain,
                "classification_model": perception.classification_model,
                "probabilities": perception.domain_probabilities,
                "needs_human_review": True,
                "reason": perception.classification_reasoning,
                "rules_triggered": [
                    "RULE_LOW_CONFIDENCE_CLASSIFICATION_TO_MODERATION"
                    if perception.confidence < 0.60
                    else "RULE_CIVIC_RELEVANCE_UNCERTAIN_TO_REVIEW"
                ],
                "engine": f"IndiaCRS-NeuroSymbolic ({perception.classification_model})",
            }
        now = datetime.now(timezone.utc)
        route_config = await config_col().find_one({"_id": "routing_rules"})
        department, _ = lookup_department(
            route_config,
            perception.primary_domain,
            perception.sub_domain,
            perception.public_safety_flag,
        )
        priority, context, _ = await run_priority_agent(
            submission_timestamp=now,
            duplicate_report_count=0,
            community_upvotes=0,
            assigned_department=department,
            latitude=payload.latitude,
            longitude=payload.longitude,
            primary_domain=perception.primary_domain,
            issue_type=perception.issue_type,
            severity_level=perception.severity_level,
            public_safety_flag=perception.public_safety_flag,
        )
        vulnerable_affected = (
            context.get("vulnerable_population_flag", False)
            and _complaint_directly_affects_vulnerable_people(combined_text)
        )
        routing, rules, explanation = await run_routing_agent(
            primary_domain=perception.primary_domain,
            sub_domain=perception.sub_domain,
            issue_type=perception.issue_type,
            priority_class=priority.priority_class,
            public_safety_flag=perception.public_safety_flag,
            vulnerable_population_flag=vulnerable_affected,
            submission_timestamp=now,
        )
        return {
            "primary_domain": perception.primary_domain,
            "sub_domain": perception.sub_domain,
            "issue_type": perception.issue_type,
            "suggested_department": routing.assigned_department,
            "severity_level": perception.severity_level,
            "priority_score": priority.priority_score,
            "priority_class": routing.sla_category.value,
            "sla_hours": routing.sla_hours,
            "public_safety_flag": perception.public_safety_flag,
            "confidence": perception.confidence,
            "civic_relevance": perception.civic_relevance,
            "is_valid_complaint": perception.is_valid_complaint,
            "invalid_reason": perception.invalid_reason,
            "candidate_domain": perception.candidate_domain,
            "classification_model": perception.classification_model,
            "probabilities": perception.domain_probabilities,
            "needs_human_review": needs_review,
            "reason": f"{perception.classification_reasoning} {explanation}".strip(),
            "rules_triggered": rules,
            "engine": f"IndiaCRS-NeuroSymbolic ({perception.classification_model})",
        }
    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail=f"Classification service unavailable: {e}",
        )


# ─── POST /api/complaints — Submit Complaint ───────────────────────────────────

@router.post("/complaints", response_model=ComplaintSubmitResponse)
async def submit_complaint(
    raw_text: Annotated[str, Form(min_length=10, description="Complaint description")],
    latitude: Annotated[float, Form(description="GPS latitude")],
    longitude: Annotated[float, Form(description="GPS longitude")],
    language: Annotated[str, Form()] = "en",
    submission_channel: Annotated[str, Form()] = "Web App",
    is_anonymous: Annotated[bool, Form()] = True,
    user_id: Annotated[str | None, Form()] = None,
    title: Annotated[str | None, Form()] = None,
    address: Annotated[str | None, Form()] = None,
    area: Annotated[str | None, Form()] = None,
    landmark: Annotated[str | None, Form()] = None,
    ward_id: Annotated[int | None, Form()] = None,
    photo: Annotated[UploadFile | None, File()] = None,
    current_user: dict | None = Depends(get_optional_user),
):
    """
    Citizen complaint submission endpoint.
    Triggers the full LangGraph pipeline (perception → duplicate → priority → routing → store).
    """
    report_id = generate_report_id()
    effective_user_id = current_user["username"] if current_user else user_id

    request_data = {
        "raw_text": raw_text,
        "title": title,
        "address": address or "",
        "area": area or "",
        "landmark": landmark or "",
        "ward_id": ward_id,
        "latitude": latitude,
        "longitude": longitude,
        "language": language,
        "submission_channel": submission_channel,
        "is_anonymous": is_anonymous if not current_user else False,
        "user_id": effective_user_id,
        "community_upvotes": 0,
        "llm_provider": os.getenv("LLM_PROVIDER", "gemini"),
    }

    # Handle photo upload (save reference — accessible via /uploads)
    if photo:
        import shutil
        upload_dir = os.path.join(os.getcwd(), "uploads")
        os.makedirs(upload_dir, exist_ok=True)
        safe_name = os.path.basename(photo.filename or "evidence.jpg")
        stored_filename = f"{report_id}_{safe_name}"
        photo_path = os.path.join(upload_dir, stored_filename)
        with open(photo_path, "wb") as buffer:
            shutil.copyfileobj(photo.file, buffer)
            
        request_data["has_photo"] = True
        request_data["photo_filename"] = safe_name
        request_data["photo_local_path"] = photo_path
        request_data["photo_url"] = f"/uploads/{stored_filename}"

    # Run the LangGraph pipeline
    try:
        final_state = await process_complaint(request_data, report_id)
    except Exception as e:
        import traceback
        traceback.print_exc()   # Full trace will appear in uvicorn terminal
        raise HTTPException(status_code=500, detail=f"Processing failed: {str(e)}")

    needs_review = final_state.get("needs_human_review", False)
    has_error = final_state.get("error") is not None
    rules_triggered = final_state.get("rules_triggered", [])
    domain_cls = final_state.get("domain_classification") or {}
    routing_res = final_state.get("routing_result") or {}
    priority_res = final_state.get("priority_result") or {}

    account_deactivated = False
    if (
        current_user
        and current_user.get("role") == "citizen"
        and domain_cls.get("primary_domain") == "Miscellaneous"
        and domain_cls.get("invalid_reason") == "spam_or_gibberish"
    ):
        # Count completed miscellaneous submissions against the authenticated account.
        # The fifth report is retained for moderation/audit, then the account is disabled;
        # existing bearer tokens are rejected by get_optional_user on subsequent requests.
        username = current_user["username"]
        try:
            await users_col().update_one(
                {"username": username},
                {"$inc": {"miscellaneous_complaint_count": 1}},
            )
            account = await users_col().find_one(
                {"username": username},
                {"_id": 0, "miscellaneous_complaint_count": 1},
            )
            if (account or {}).get("miscellaneous_complaint_count", 0) >= 5:
                await users_col().update_one(
                    {"username": username},
                    {"$set": {
                        "active": False,
                        "deactivated_reason": "Five miscellaneous or spam complaints",
                        "deactivated_at": datetime.now(timezone.utc),
                    }},
                )
                account_deactivated = True
                await audit_logs_col().insert_one({
                    "complaint_id": report_id,
                    "agent": "miscellaneous_abuse_guard",
                    "decision": "Citizen account deactivated after five miscellaneous complaints.",
                    "rules_triggered": ["RULE_FIVE_MISCELLANEOUS_COMPLAINTS_ACCOUNT_DEACTIVATED"],
                    "timestamp": datetime.now(timezone.utc),
                    "manual_override": False,
                })
        except Exception as exc:
            print(f"[AbuseGuard] Could not update miscellaneous report count for {username}: {exc}")

    if routing_res.get("assigned_department"):
        status = ComplaintStatus.ASSIGNED
        if "RULE_CLIP_IMAGE_MISMATCH" in rules_triggered:
            message = "Your complaint has been routed to the department and flagged for image verification."
        elif needs_review or has_error:
            message = "Your complaint has been routed to the department and queued for human verification."
        else:
            message = "Your complaint has been successfully submitted and routed to the appropriate department."
    else:
        status = ComplaintStatus.HUMAN_REVIEW
        if domain_cls.get("invalid_reason") == "low_confidence_classification":
            message = (
                "This report appears to be a civic complaint, but AI classification confidence was below 60%. "
                "It was saved for manual review and was not assigned to a department."
            )
        elif domain_cls.get("primary_domain") == "Miscellaneous":
            if domain_cls.get("invalid_reason") == "classification_unavailable":
                message = "Automated classification was unavailable. This report was saved for manual review without department assignment."
            else:
                message = "This message was identified as spam or unrelated input and saved for moderation."
        else:
            message = "Your complaint requires manual review."

    if account_deactivated:
        message = (
            "This report was recorded as miscellaneous. Your account was deactivated after "
            "five miscellaneous reports; contact support if you believe this was an error."
        )

    return ComplaintSubmitResponse(
        complaint_id=report_id,
        status=status,
        message=message,
        needs_human_review=needs_review,
        review_status=(
            "Invalid — Pending Review"
            if domain_cls.get("is_valid_complaint") is False
            else "Pending Review" if (needs_review or has_error) else "Verified"
        ),
        primary_domain=domain_cls.get("primary_domain"),
        sub_domain=domain_cls.get("sub_domain"),
        issue_type=domain_cls.get("issue_type"),
        assigned_department=routing_res.get("assigned_department"),
        priority_class=priority_res.get("priority_class"),
        sla_hours=routing_res.get("sla_hours"),
        sla_deadline=routing_res.get("sla_deadline"),
        is_valid_complaint=domain_cls.get("is_valid_complaint", True),
        civic_relevance=domain_cls.get("civic_relevance"),
        invalid_reason=domain_cls.get("invalid_reason"),
        candidate_domain=domain_cls.get("candidate_domain"),
    )


# ─── GET /api/complaints/{id} — Track Complaint ───────────────────────────────

@router.get("/complaints/{report_id}")
async def get_complaint(report_id: str) -> dict:
    """
    Returns the full BharathCRS JSON for a complaint.
    Used by the citizen tracking page.
    """
    complaint = await complaints_col().find_one(
        {"common_metadata.report_id": report_id},
        {"_id": 0},
    )
    if not complaint:
        raise HTTPException(status_code=404, detail=f"Complaint '{report_id}' not found.")

    # Convert datetime objects to ISO strings for JSON
    return _serialize_complaint(complaint)


# ─── GET /api/complaints — Admin List ────────────────────────────────────────

@router.get("/complaints")
async def list_complaints(
    status: Annotated[str | None, Query()] = None,
    department: Annotated[str | None, Query()] = None,
    priority_class: Annotated[str | None, Query()] = None,
    user_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    skip: Annotated[int, Query(ge=0)] = 0,
    current_user: dict | None = Depends(get_optional_user),
) -> list[dict]:
    """
    List complaints with role-based scoping:
      - citizen: scoped to their own complaints (unless viewing public heatmap/feed when user_id is omitted? No: citizen role on portal passes user_id or is scoped if citizen)
      - department: strictly scoped to their assigned department
      - admin: full access with optional filters
    """
    query: dict = {}

    if status:
        query["common_metadata.status"] = status
    if priority_class:
        query["priority_assessment.priority_class"] = priority_class

    if current_user:
        role = current_user.get("role")
        if role == "department":
            dept_name = current_user.get("department_name") or department
            if dept_name:
                query["governance_and_sla.assigned_department"] = dept_name
        elif role == "citizen":
            # Citizens on My Complaints only see their own; allow explicit user_id match for current user
            if user_id or not department:
                uname = current_user["username"]
                query["$or"] = [
                    {"common_metadata.user_id": uname},
                    {"common_metadata.citizen_id": uname},
                ]
        else:
            # Admin can filter freely
            if department:
                query["governance_and_sla.assigned_department"] = department
            if user_id:
                query["$or"] = [
                    {"common_metadata.user_id": user_id},
                    {"common_metadata.citizen_id": user_id},
                ]
    else:
        if department:
            query["governance_and_sla.assigned_department"] = department
        if user_id:
            query["$or"] = [
                {"common_metadata.user_id": user_id},
                {"common_metadata.citizen_id": user_id},
            ]

    complaints = []
    cursor = complaints_col().find(query, {"_id": 0}).sort(
        "common_metadata.submission_timestamp", -1
    ).skip(skip).limit(limit)

    async for complaint in cursor:
        complaints.append(_serialize_complaint(complaint))

    return complaints


# ─── PATCH /api/complaints/{id}/override — Admin Override ─────────────────────

@router.patch("/complaints/{report_id}/override")
async def admin_override(
    report_id: str,
    override: AdminOverrideRequest,
    current_user: dict = Depends(require_roles("admin")),
) -> dict:
    """
    Admin manual override: changes department, priority, and SLA.
    Writes an immutable audit log entry and status history.
    """
    complaint = await complaints_col().find_one({"common_metadata.report_id": report_id})
    if not complaint:
        raise HTTPException(status_code=404, detail=f"Complaint '{report_id}' not found.")

    now = datetime.now(timezone.utc)
    from datetime import timedelta
    new_deadline = now + timedelta(hours=override.new_sla_hours)

    # Apply override
    await complaints_col().update_one(
        {"common_metadata.report_id": report_id},
        {
            "$set": {
                "governance_and_sla.assigned_department": override.new_department,
                "governance_and_sla.responsible_department": override.new_department,
                "governance_and_sla.sla_hours": override.new_sla_hours,
                "governance_and_sla.sla_deadline": new_deadline,
                "governance_and_sla.sla_category": override.new_priority_class.value,
                "priority_assessment.priority_class": override.new_priority_class.value,
                "agent_traceability.manual_override_flag": True,
                "common_metadata.status": ComplaintStatus.ASSIGNED.value,
                "common_metadata.last_updated_at": now,
            },
            "$push": {
                "status_history": {
                    "status": ComplaintStatus.ASSIGNED.value,
                    "updated_by": current_user["username"],
                    "role": "admin",
                    "remarks": f"Assigned/overridden to {override.new_department}: {override.override_reason}",
                    "timestamp": now,
                }
            },
        },
    )

    # Immutable audit log
    await audit_logs_col().insert_one({
        "complaint_id": report_id,
        "agent": "admin_override",
        "decision": (
            f"Manual override: dept={override.new_department}, "
            f"priority={override.new_priority_class.value}, "
            f"sla={override.new_sla_hours}h. Reason: {override.override_reason}"
        ),
        "rules_triggered": ["RULE_MANUAL_OVERRIDE"],
        "timestamp": now,
        "manual_override": True,
    })

    return {"success": True, "complaint_id": report_id, "message": "Override applied successfully."}


# ─── POST /api/monitoring/check — Trigger SLA Scan ───────────────────────────

@router.post("/monitoring/check")
async def trigger_monitoring() -> dict:
    """Triggers the monitoring agent to scan for SLA breaches."""
    result = await run_monitoring_agent()
    return {
        "success": True,
        "breached_count": result["breached_count"],
        "checked_count": result["checked_count"],
        "message": f"Scan complete. {result['breached_count']} breach(es) detected.",
    }


# ─── GET /api/stats — Dashboard KPIs ─────────────────────────────────────────

@router.get("/stats")
async def get_stats(user_id: Annotated[str | None, Query()] = None) -> dict:
    """Returns dashboard KPI metrics."""
    query = {}
    if user_id:
        query["$or"] = [
            {"common_metadata.user_id": user_id},
            {"common_metadata.citizen_id": user_id}
        ]

    total = await complaints_col().count_documents(query)
    resolved = await complaints_col().count_documents(
        {**query, "common_metadata.status": ComplaintStatus.RESOLVED.value}
    )
    breached = await complaints_col().count_documents(
        {**query, "common_metadata.status": ComplaintStatus.SLA_BREACHED.value}
    )
    human_review = await complaints_col().count_documents(
        {**query, "common_metadata.status": ComplaintStatus.HUMAN_REVIEW.value}
    )
    assigned = await complaints_col().count_documents(
        {**query, "common_metadata.status": ComplaintStatus.ASSIGNED.value}
    )
    in_progress = await complaints_col().count_documents(
        {**query, "common_metadata.status": ComplaintStatus.IN_PROGRESS.value}
    )
    in_process = await complaints_col().count_documents(
        {**query, "common_metadata.status": ComplaintStatus.IN_PROCESS.value}
    )

    sla_rate = round((resolved / total * 100), 1) if total > 0 else 0

    # Department breakdown
    dept_metrics = []
    cursor = department_metrics_col().find({}, {"_id": 0})
    async for doc in cursor:
        dept_metrics.append(doc)

    return {
        "total_complaints": total,
        "resolved": resolved,
        "sla_breached": breached,
        "human_review": human_review,
        "assigned": assigned,
        "in_progress": in_progress,
        "in_process": in_process,
        "sla_compliance_rate": sla_rate,
        "department_metrics": dept_metrics,
    }


# ─── Upvote Endpoint ──────────────────────────────────────────────────────────

@router.post("/complaints/{report_id}/upvote")
async def upvote_complaint(report_id: str) -> dict:
    """
    Increments community upvote count AND recalculates priority in real-time.
    If the upvote pushes the Frequency (F) metric enough to cross a priority threshold 
    (e.g., Medium → High), it will dynamically tighten the SLA deadline.
    """
    now = datetime.now(timezone.utc)
    db = complaints_col()
    
    # 1. Fetch current complaint
    complaint = await db.find_one({"common_metadata.report_id": report_id})
    if not complaint:
        raise HTTPException(status_code=404, detail="Complaint not found.")

    # 2. Increment upvote in memory
    old_upvotes = complaint.get("common_metadata", {}).get("community_upvotes", 0)
    new_upvotes = old_upvotes + 1

    # 3. Recalculate Priority (Agent 3 logic inline for real-time update)
    from app.agents.priority_agent import run_priority_agent
    
    # Extract necessary inputs for recreation
    submission_ts = complaint.get("common_metadata", {}).get("submission_timestamp", now)
    if submission_ts.tzinfo is None:
        submission_ts = submission_ts.replace(tzinfo=timezone.utc)
        
    systemic_metrics = complaint.get("systemic_pattern_metrics", {})
    domain_class = complaint.get("domain_classification", {})
    context = complaint.get("context_derived_indicators", {})
    governance = complaint.get("governance_and_sla", {})
    spatio = complaint.get("spatio_temporal_core", {})
    
    old_priority_class = complaint.get("priority_assessment", {}).get("priority_class")
    old_score = complaint.get("priority_assessment", {}).get("priority_score")

    # Re-run priority calculation with +1 upvote
    new_assessment, _, _ = await run_priority_agent(
        submission_timestamp=submission_ts,
        duplicate_report_count=systemic_metrics.get("duplicate_report_count", 0),
        community_upvotes=new_upvotes,
        assigned_department=governance.get("assigned_department", "Unknown"),
        latitude=spatio.get("location", {}).get("latitude", 0.0),
        longitude=spatio.get("location", {}).get("longitude", 0.0),
        ward_id=spatio.get("administrative_unit", {}).get("ward_id"),
        primary_domain=domain_class.get("primary_domain", ""),
        issue_type=domain_class.get("issue_type", ""),
        severity_level=domain_class.get("severity_level", 5),
        public_safety_flag=domain_class.get("public_safety_flag", False),
        context_indicators=context,
    )

    new_priority_doc = new_assessment.model_dump()
    new_priority_class = new_priority_doc["priority_class"]
    
    update_fields = {
        "common_metadata.community_upvotes": new_upvotes,
        "priority_assessment": new_priority_doc
    }

    # 4. Check if SLA needs tightening due to priority bump
    message = "Upvote recorded. Priority updated."
    if new_priority_class != old_priority_class:
        from app.agents.routing_agent import run_routing_agent
        new_routing, rules, _ = await run_routing_agent(
            primary_domain=domain_class.get("primary_domain", ""),
            sub_domain=domain_class.get("sub_domain", ""),
            issue_type=domain_class.get("issue_type", ""),
            priority_class=new_priority_class,
            public_safety_flag=domain_class.get("public_safety_flag", False),
            near_sensitive_institution_flag=context.get("near_sensitive_institution_flag", False),
            vulnerable_population_flag=context.get("vulnerable_population_flag", False),
        )
        
        # Only tighten, never loosen SLA on upvote
        old_sla = governance.get("sla_hours", 72)
        new_sla = new_routing.get("sla_hours", 72)
        if new_sla < old_sla:
            # Calculate new deadline relative to ORIGINAL submission time
            new_deadline = submission_ts + timedelta(hours=new_sla)
            update_fields["governance_and_sla.sla_category"] = new_routing.get("sla_category")
            update_fields["governance_and_sla.sla_hours"] = new_sla
            update_fields["governance_and_sla.sla_deadline"] = new_deadline
            
            message += f" Escalated: {old_priority_class} → {new_priority_class} (SLA updated to {new_sla}h)."
            
            # Log dynamic SLA change
            await audit_logs_col().insert_one({
                "complaint_id": report_id,
                "agent": "priority_agent",
                "decision": f"Community upvote triggered class bump ({old_priority_class} → {new_priority_class}). SLA tightened to {new_sla}h.",
                "rules_triggered": ["RULE_DYNAMIC_PRIORITY_ESCALATION"] + rules,
                "timestamp": now,
                "manual_override": False,
            })

    # 5. Commit to DB
    await db.update_one(
        {"common_metadata.report_id": report_id},
        {"$set": update_fields}
    )

    return {
        "success": True, 
        "message": message,
        "new_priority_score": new_priority_doc["priority_score"],
        "new_priority_class": new_priority_class
    }


# ─── PATCH /api/complaints/{id}/status — Officer Status & Notes ───────────────

@router.patch("/complaints/{report_id}/status")
async def update_complaint_status(
    report_id: str,
    payload: OfficerStatusUpdateRequest,
    current_user: dict = Depends(require_roles("department", "admin")),
) -> dict:
    """Allows Municipal Officer or Admin to accept/reject, update status, and record remarks or internal notes."""
    complaint = await complaints_col().find_one({"common_metadata.report_id": report_id})
    if not complaint:
        raise HTTPException(status_code=404, detail=f"Complaint '{report_id}' not found.")

    if current_user["role"] == "department":
        assigned_dept = complaint.get("governance_and_sla", {}).get("assigned_department")
        if current_user.get("department_name") and assigned_dept != current_user.get("department_name"):
            raise HTTPException(status_code=403, detail="You can only update complaints assigned to your department.")

    current_status = complaint.get("common_metadata", {}).get("status", "Pending")
    allowed_transitions = {
        "Submitted": {"Classified", "Assigned", "In Process", "Human Review", "Rejected"},
        "Classified": {"Assigned", "In Process", "Human Review", "Rejected"},
        "Pending": {"Assigned", "In Process", "In Progress", "Human Review", "Rejected", "ESCALATED"},
        "Human Review": {"Assigned", "In Process", "In Progress", "Resolved", "Rejected", "ESCALATED"},
        "Assigned": {"In Process", "In Progress", "Pending", "Resolved", "Rejected", "SLA Breached", "ESCALATED"},
        "In Process": {"In Progress", "Pending", "Resolved", "Rejected", "SLA Breached", "ESCALATED"},
        "In Progress": {"Pending", "Resolved", "Rejected", "SLA Breached", "ESCALATED"},
        "SLA Breached": {"In Progress", "Resolved", "ESCALATED"},
        "ESCALATED": {"In Progress", "Resolved"},
        "Reopened": {"Assigned", "In Process", "In Progress", "Resolved", "Rejected"},
        "Resolved": {"Reopened"},
        "Rejected": {"Reopened"},
    }
    if payload.status.value != current_status and payload.status.value not in allowed_transitions.get(current_status, set()):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid status transition from '{current_status}' to '{payload.status.value}'.",
        )

    now = datetime.now(timezone.utc)
    actor = current_user["username"]
    update_set: dict = {
        "common_metadata.status": payload.status.value,
        "common_metadata.last_updated_at": now,
    }
    if payload.officer_remarks is not None:
        update_set["common_metadata.officer_remarks"] = payload.officer_remarks

    push_ops: dict = {
        "status_history": {
            "status": payload.status.value,
            "updated_by": actor,
            "role": current_user["role"],
            "remarks": payload.officer_remarks or f"Status updated to {payload.status.value}",
            "timestamp": now,
        }
    }
    if payload.internal_notes:
        push_ops["common_metadata.internal_notes"] = {
            "note": payload.internal_notes,
            "author": actor,
            "timestamp": now,
        }

    update_ops: dict = {"$set": update_set, "$push": push_ops}

    await complaints_col().update_one({"common_metadata.report_id": report_id}, update_ops)
    await audit_logs_col().insert_one({
        "complaint_id": report_id,
        "agent": "officer_workflow",
        "decision": f"Status updated to {payload.status.value}. Remarks: {payload.officer_remarks or 'N/A'}",
        "rules_triggered": [f"STATUS_{payload.status.value.upper().replace(' ', '_')}"],
        "timestamp": now,
        "manual_override": False,
        "override_by": payload.updated_by,
    })

    citizen_id = complaint.get("common_metadata", {}).get("user_id")
    if citizen_id:
        await get_db()["notifications"].insert_one({
            "title": f"Complaint {report_id} Updated",
            "message": f"Your complaint status is now {payload.status.value}.{(' Note: ' + payload.officer_remarks) if payload.officer_remarks else ''}",
            "type": "info" if payload.status != ComplaintStatus.REJECTED else "warning",
            "target_role": "citizen",
            "target_user": citizen_id,
            "complaint_id": report_id,
            "read": False,
            "created_at": now,
        })

    return {"success": True, "complaint_id": report_id, "status": payload.status.value}


# ─── PATCH /api/complaints/{id}/resolve — Resolution Feedback Loop ─────────────

@router.patch("/complaints/{report_id}/resolve")
async def resolve_complaint(
    report_id: str,
    resolution_remarks: Annotated[str | None, Form()] = None,
    resolution_photo: Annotated[UploadFile | None, File()] = None,
    current_user: dict = Depends(require_roles("department", "admin")),
) -> dict:
    """
    Marks a complaint as Resolved and closes the E-metric feedback loop.

    Feedback mechanism:
      1. Calculates actual resolution time = (now - submission_timestamp) in days
      2. Updates department_metrics.avg_resolution_days using rolling average
         Formula: new_avg = (old_avg × N + resolution_days) / (N + 1)
         N is capped at 50 to prevent the metric from becoming historically rigid
      3. All changes logged immutably to audit_logs

    This is how the E metric in RFM+A improves over time — a department that
    consistently resolves in 1 day will see E rise toward 9.0, making its
    future complaints score higher in priority (rewards responsive depts).
    A slow department sees E fall, indicating systemic underperformance.
    """
    now = datetime.now(timezone.utc)

    # Fetch complaint
    complaint = await complaints_col().find_one({"common_metadata.report_id": report_id})
    if not complaint:
        raise HTTPException(status_code=404, detail=f"Complaint '{report_id}' not found.")

    if current_user["role"] == "department":
        assigned_dept = complaint.get("governance_and_sla", {}).get("assigned_department")
        if current_user.get("department_name") and assigned_dept != current_user.get("department_name"):
            raise HTTPException(status_code=403, detail="You can only resolve complaints assigned to your department.")

    current_status = complaint.get("common_metadata", {}).get("status", "")
    if current_status == ComplaintStatus.RESOLVED.value:
        return {"success": True, "message": "Already resolved.", "complaint_id": report_id}

    resolution_photo_url = None
    if resolution_photo:
        import shutil
        upload_dir = os.path.join(os.getcwd(), "uploads")
        os.makedirs(upload_dir, exist_ok=True)
        safe_name = os.path.basename(resolution_photo.filename or "resolution.jpg")
        stored_name = f"{report_id}_resolved_{safe_name}"
        photo_path = os.path.join(upload_dir, stored_name)
        with open(photo_path, "wb") as buffer:
            shutil.copyfileobj(resolution_photo.file, buffer)
        resolution_photo_url = f"/uploads/{stored_name}"

    # Calculate resolution time
    submission_ts = complaint.get("common_metadata", {}).get("submission_timestamp")
    if submission_ts and isinstance(submission_ts, datetime):
        if submission_ts.tzinfo is None:
            submission_ts = submission_ts.replace(tzinfo=timezone.utc)
        resolution_days = (now - submission_ts).total_seconds() / 86400
    else:
        resolution_days = None

    department = complaint.get("governance_and_sla", {}).get("assigned_department", "Unknown")

    # Mark as resolved
    set_fields = {
        "common_metadata.status": ComplaintStatus.RESOLVED.value,
        "common_metadata.resolved_at": now,
        "resolved_at": now,
        "resolution_days": round(resolution_days, 2) if resolution_days else None,
    }
    if resolution_remarks:
        set_fields["common_metadata.resolution_remarks"] = resolution_remarks
        set_fields["common_metadata.resolution_text"] = resolution_remarks
    if resolution_photo_url:
        set_fields["common_metadata.resolution_photo_url"] = resolution_photo_url

    await complaints_col().update_one(
        {"common_metadata.report_id": report_id},
        {
            "$set": set_fields,
            "$push": {
                "status_history": {
                    "status": ComplaintStatus.RESOLVED.value,
                    "updated_by": current_user["username"],
                    "role": current_user["role"],
                    "remarks": resolution_remarks or "Marked as resolved",
                    "timestamp": now,
                }
            },
        },
    )

    # ── E-metric Feedback Loop ────────────────────────────────────────────────
    # Update department rolling average resolution time
    # E = 10 - avg_resolution_days → faster dept = better E → higher priority
    if resolution_days is not None:
        dept_doc = await department_metrics_col().find_one({"department_id": department})
        if dept_doc:
            old_avg = dept_doc.get("avg_resolution_days", 2.0)
            old_total = dept_doc.get("total_complaints", 0)
            # Cap N at 50 to prevent historic inertia (prevents metric from ossifying)
            N = min(old_total, 50)
            new_avg = (old_avg * N + resolution_days) / (N + 1)
            new_total = old_total + 1
            new_resolved = dept_doc.get("resolved_on_time", 0)

            # Count on-time resolutions (resolved before SLA deadline)
            sla_deadline = complaint.get("governance_and_sla", {}).get("sla_deadline")
            if sla_deadline and isinstance(sla_deadline, datetime):
                if sla_deadline.tzinfo is None:
                    sla_deadline = sla_deadline.replace(tzinfo=timezone.utc)
                if now <= sla_deadline:
                    new_resolved += 1

            sla_rate = round(new_resolved / new_total, 3) if new_total > 0 else 1.0

            await department_metrics_col().update_one(
                {"department_id": department},
                {
                    "$set": {
                        "avg_resolution_days": round(new_avg, 2),
                        "total_complaints": new_total,
                        "resolved_on_time": new_resolved,
                        "sla_compliance_rate": sla_rate,
                    }
                },
                upsert=True,
            )

            # Audit the metric change
            await audit_logs_col().insert_one({
                "complaint_id": report_id,
                "agent": "resolution_feedback_loop",
                "decision": (
                    f"{department} avg_resolution_days updated: "
                    f"{old_avg:.2f}d → {new_avg:.2f}d "
                    f"(this resolution: {resolution_days:.2f}d, N={N})"
                ),
                "rules_triggered": ["RULE_E_METRIC_FEEDBACK"],
                "old_values": {"avg_resolution_days": old_avg},
                "new_values": {"avg_resolution_days": round(new_avg, 2)},
                "timestamp": now,
                "manual_override": False,
            })

    return {
        "success": True,
        "complaint_id": report_id,
        "department": department,
        "resolution_days": round(resolution_days, 2) if resolution_days else None,
        "resolution_photo_url": resolution_photo_url,
        "message": f"Marked as Resolved. Department E-metric updated.",
    }


# ─── PATCH /api/complaints/{id}/feedback — Citizen Verification ──────────────

@router.patch("/complaints/{report_id}/feedback")
async def submit_feedback(
    report_id: str,
    payload: CitizenFeedbackRequest,
    current_user: dict = Depends(require_roles("citizen", "admin")),
) -> dict:
    """Citizen verifies resolution and submits satisfaction rating."""
    complaint = await complaints_col().find_one({"common_metadata.report_id": report_id})
    if not complaint:
        raise HTTPException(status_code=404, detail=f"Complaint '{report_id}' not found.")

    if current_user["role"] == "citizen":
        owner = complaint.get("common_metadata", {}).get("user_id")
        if owner and owner != current_user["username"]:
            raise HTTPException(status_code=403, detail="You can only submit feedback on your own complaints.")

    now = datetime.now(timezone.utc)
    feedback = {
        "verified": payload.verified,
        "rating": payload.rating,
        "comment": payload.comment,
        "submitted_at": now,
    }
    updates: dict = {"common_metadata.citizen_feedback": feedback}
    if not payload.verified:
        updates["common_metadata.status"] = ComplaintStatus.IN_PROGRESS.value

    await complaints_col().update_one(
        {"common_metadata.report_id": report_id},
        {
            "$set": updates,
            "$push": {
                "status_history": {
                    "status": ComplaintStatus.IN_PROGRESS.value if not payload.verified else ComplaintStatus.RESOLVED.value,
                    "updated_by": current_user["username"],
                    "role": current_user["role"],
                    "remarks": f"Citizen verification: verified={payload.verified}, rating={payload.rating}/5",
                    "timestamp": now,
                }
            },
        },
    )
    await audit_logs_col().insert_one({
        "complaint_id": report_id,
        "agent": "citizen_verification",
        "decision": f"Citizen verification: verified={payload.verified}, rating={payload.rating}/5",
        "rules_triggered": ["CITIZEN_FEEDBACK_SUBMITTED" if payload.verified else "CITIZEN_REOPENED_ISSUE"],
        "timestamp": now,
        "manual_override": False,
    })
    return {"success": True, "complaint_id": report_id, "feedback": _serialize_complaint(feedback)}


# ─── GET /api/wards & /api/audit-logs ─────────────────────────────────────────

@router.get("/wards")
async def list_wards() -> list[dict]:
    wards = await get_db()["ward_metadata"].find({}, {"_id": 0}).sort("ward_id", 1).to_list(length=250)
    return wards


@router.get("/audit-logs")
async def list_audit_logs(
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    current_user: dict = Depends(require_roles("admin")),
) -> list[dict]:
    logs = await audit_logs_col().find({}, {"_id": 0}).sort("timestamp", -1).limit(limit).to_list(length=limit)
    return [_serialize_complaint(log) for log in logs]


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _serialize_complaint(doc: dict) -> dict:
    """Converts MongoDB document (with datetime objects) to JSON-safe dict."""
    def convert(obj):
        if isinstance(obj, datetime):
            return obj.isoformat()
        if isinstance(obj, dict):
            return {k: convert(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [convert(i) for i in obj]
        return obj
    return convert(doc)
