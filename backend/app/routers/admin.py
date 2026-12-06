from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Query
from bson import ObjectId

from app.core.security import get_current_user, hash_password, require_roles

from app.db.mongodb import (
    audit_logs_col,
    complaints_col,
    config_col,
    department_metrics_col,
    get_db,
    users_col,
)
from app.models.complaint import (
    DepartmentUpsertRequest,
    NotificationCreateRequest,
    OfficerUpsertRequest,
)

router = APIRouter(prefix="/api", tags=["admin"])


def _serialize(doc: dict) -> dict:
    def convert(obj):
        if isinstance(obj, datetime):
            return obj.isoformat()
        if isinstance(obj, ObjectId):
            return str(obj)
        if isinstance(obj, dict):
            return {k: convert(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [convert(i) for i in obj]
        return obj

    return convert(doc)


# ─── Department Management ────────────────────────────────────────────────────

@router.get("/departments")
async def list_departments() -> list[dict]:
    """List all departments with live open workload & resolution metrics."""
    depts = await department_metrics_col().find({}, {"_id": 0}).to_list(length=200)
    enriched = []
    for d in depts:
        dept_id = d.get("department_id")
        open_count = await complaints_col().count_documents({
            "governance_and_sla.assigned_department": dept_id,
            "common_metadata.status": {"$in": ["Pending", "In Process", "Assigned", "In Progress", "Human Review", "SLA Breached", "ESCALATED"]},
        })
        officer_count = await users_col().count_documents({
            "role": "department",
            "department_name": dept_id,
        })
        enriched.append({
            **d,
            "open_complaints": open_count,
            "officer_count": officer_count,
        })
    return enriched


@router.post("/departments")
async def create_department(
    payload: DepartmentUpsertRequest,
    _admin: dict = Depends(require_roles("admin")),
) -> dict:
    existing = await department_metrics_col().find_one({"department_id": payload.department_id})
    if existing:
        raise HTTPException(status_code=409, detail="Department already exists")

    doc = {
        "department_id": payload.department_id,
        "description": payload.description,
        "head_officer": payload.head_officer,
        "contact_email": payload.contact_email,
        "sla_target_hours": payload.sla_target_hours,
        "avg_resolution_days": 2.0,
        "total_complaints": 0,
        "resolved_on_time": 0,
        "sla_compliance_rate": 1.0,
        "sla_breaches": 0,
    }
    await department_metrics_col().insert_one(doc)
    await audit_logs_col().insert_one({
        "complaint_id": "SYSTEM",
        "agent": "admin_department_mgmt",
        "decision": f"Created department '{payload.department_id}'",
        "rules_triggered": ["ADMIN_DEPT_CREATED"],
        "timestamp": datetime.now(timezone.utc),
        "manual_override": True,
    })
    return {"success": True, "department": _serialize(doc)}


@router.patch("/departments/{department_id}")
async def update_department(
    department_id: str,
    payload: DepartmentUpsertRequest,
    _admin: dict = Depends(require_roles("admin")),
) -> dict:
    res = await department_metrics_col().update_one(
        {"department_id": department_id},
        {
            "$set": {
                "description": payload.description,
                "head_officer": payload.head_officer,
                "contact_email": payload.contact_email,
                "sla_target_hours": payload.sla_target_hours,
            }
        },
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Department not found")
    await audit_logs_col().insert_one({
        "complaint_id": "SYSTEM",
        "agent": "admin_department_mgmt",
        "decision": f"Updated department '{department_id}'",
        "rules_triggered": ["ADMIN_DEPT_UPDATED"],
        "timestamp": datetime.now(timezone.utc),
        "manual_override": True,
    })
    return {"success": True, "department_id": department_id}


@router.delete("/departments/{department_id}")
async def delete_department(
    department_id: str,
    _admin: dict = Depends(require_roles("admin")),
) -> dict:
    res = await department_metrics_col().delete_one({"department_id": department_id})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Department not found")
    await audit_logs_col().insert_one({
        "complaint_id": "SYSTEM",
        "agent": "admin_department_mgmt",
        "decision": f"Removed department '{department_id}'",
        "rules_triggered": ["ADMIN_DEPT_DELETED"],
        "timestamp": datetime.now(timezone.utc),
        "manual_override": True,
    })
    return {"success": True, "department_id": department_id}


# ─── Officer & User Management ────────────────────────────────────────────────

@router.get("/officers")
async def list_officers(_admin: dict = Depends(require_roles("admin"))) -> list[dict]:
    officers = await users_col().find({"role": "department"}, {"_id": 0, "password": 0}).to_list(length=500)
    enriched = []
    for o in officers:
        dept = o.get("department_name")
        workload = await complaints_col().count_documents({
            "governance_and_sla.assigned_department": dept,
            "common_metadata.status": {"$in": ["Assigned", "In Progress", "In Process", "SLA Breached"]},
        }) if dept else 0
        enriched.append({**o, "assigned_workload": workload})
    return enriched


@router.post("/officers")
async def create_officer(
    payload: OfficerUpsertRequest,
    _admin: dict = Depends(require_roles("admin")),
) -> dict:
    existing = await users_col().find_one({"username": payload.username})
    if existing:
        raise HTTPException(status_code=409, detail="Username already exists")

    doc = {
        "username": payload.username,
        "password": hash_password(payload.password or "password123"),
        "role": "department",
        "full_name": payload.full_name or payload.username,
        "email": payload.email,
        "phone": payload.phone,
        "department_name": payload.department_name,
        "designation": payload.designation,
        "permissions": payload.permissions,
        "active": payload.active,
        "created_at": datetime.now(timezone.utc),
    }
    await users_col().insert_one(doc)
    await audit_logs_col().insert_one({
        "complaint_id": "SYSTEM",
        "agent": "admin_officer_mgmt",
        "decision": f"Added officer '{payload.username}' to '{payload.department_name}'",
        "rules_triggered": ["ADMIN_OFFICER_CREATED"],
        "timestamp": datetime.now(timezone.utc),
        "manual_override": True,
    })
    doc.pop("password", None)
    return {"success": True, "officer": _serialize(doc)}


@router.patch("/officers/{username}")
async def update_officer(
    username: str,
    payload: OfficerUpsertRequest,
    _admin: dict = Depends(require_roles("admin")),
) -> dict:
    updates = {
        "full_name": payload.full_name,
        "email": payload.email,
        "phone": payload.phone,
        "department_name": payload.department_name,
        "designation": payload.designation,
        "permissions": payload.permissions,
        "active": payload.active,
    }
    if payload.password:
        updates["password"] = hash_password(payload.password)

    res = await users_col().update_one({"username": username, "role": "department"}, {"$set": updates})
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Officer not found")
    await audit_logs_col().insert_one({
        "complaint_id": "SYSTEM",
        "agent": "admin_officer_mgmt",
        "decision": f"Updated officer '{username}' (dept={payload.department_name})",
        "rules_triggered": ["ADMIN_OFFICER_UPDATED"],
        "timestamp": datetime.now(timezone.utc),
        "manual_override": True,
    })
    return {"success": True, "username": username}


@router.delete("/officers/{username}")
async def delete_officer(
    username: str,
    _admin: dict = Depends(require_roles("admin")),
) -> dict:
    res = await users_col().delete_one({"username": username, "role": "department"})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Officer not found")
    await audit_logs_col().insert_one({
        "complaint_id": "SYSTEM",
        "agent": "admin_officer_mgmt",
        "decision": f"Removed officer '{username}'",
        "rules_triggered": ["ADMIN_OFFICER_DELETED"],
        "timestamp": datetime.now(timezone.utc),
        "manual_override": True,
    })
    return {"success": True, "username": username}


@router.get("/users")
async def list_users(_admin: dict = Depends(require_roles("admin"))) -> list[dict]:
    users = await users_col().find({}, {"_id": 0, "password": 0}).to_list(length=500)
    return [_serialize(u) for u in users]


@router.patch("/users/{username}/profile")
async def update_user_profile(
    username: str,
    updates: dict,
    current_user: dict = Depends(get_current_user),
) -> dict:
    if current_user["username"] != username and current_user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Cannot update another user's profile")
    allowed = {k: v for k, v in updates.items() if k in {"full_name", "email", "phone", "ward_id", "address", "language"}}
    if not allowed:
        raise HTTPException(status_code=400, detail="No valid profile fields provided")
    res = await users_col().update_one({"username": username}, {"$set": allowed})
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="User not found")
    return {"success": True, "username": username, "updated": allowed}


# ─── Notifications ────────────────────────────────────────────────────────────

@router.get("/notifications")
async def list_notifications(
    role: str | None = Query(default=None),
    user_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
) -> list[dict]:
    db = get_db()
    current_role = current_user.get("role")
    if current_role == "admin":
        # Admins can see every issue notification across departments.
        query: dict = {}
    elif current_role == "department":
        department_name = current_user.get("department_name")
        ors = [{"target_role": "all"}]
        if department_name:
            ors.append({"target_role": "department", "department_name": department_name})
        ors.append({"target_user": current_user.get("username")})
        query = {"$or": ors}
    else:
        # Keep role-wide and user-specific notifications for citizen accounts.
        ors = []
        if role:
            ors.extend(({"target_role": role}, {"target_role": "all"}))
        if user_id:
            ors.append({"target_user": user_id})
        query = {"$or": ors} if ors else {}

    items = await db["notifications"].find(query).sort("created_at", -1).limit(limit).to_list(length=limit)
    return [_serialize(item) for item in items]


@router.post("/notifications")
async def create_notification(payload: NotificationCreateRequest) -> dict:
    db = get_db()
    doc = {
        "title": payload.title,
        "message": payload.message,
        "type": payload.type,
        "target_role": payload.target_role,
        "target_user": payload.target_user,
        "complaint_id": payload.complaint_id,
        "read": False,
        "created_at": datetime.now(timezone.utc),
    }
    res = await db["notifications"].insert_one(doc)
    doc["_id"] = str(res.inserted_id)
    return {"success": True, "notification": _serialize(doc)}


@router.patch("/notifications/{notif_id}/read")
async def mark_notification_read(notif_id: str) -> dict:
    db = get_db()
    await db["notifications"].update_one({"_id": ObjectId(notif_id)}, {"$set": {"read": True}})
    return {"success": True}


# ─── Platform Settings ────────────────────────────────────────────────────────

@router.get("/admin/settings")
async def get_platform_settings(_admin: dict = Depends(require_roles("admin"))) -> dict:
    routing = await config_col().find_one({"_id": "routing_rules"}, {"_id": 0}) or {}
    rfm = await config_col().find_one({"_id": "rfm_weights"}, {"_id": 0}) or {}
    bonus = await config_col().find_one({"_id": "domain_risk_bonus"}, {"_id": 0}) or {}
    return {
        "routing_rules": routing,
        "rfm_weights": rfm,
        "domain_risk_bonus": bonus,
    }


@router.patch("/admin/settings")
async def update_platform_settings(
    updates: dict,
    _admin: dict = Depends(require_roles("admin")),
) -> dict:
    now = datetime.now(timezone.utc)
    if "sla_hours" in updates:
        await config_col().update_one(
            {"_id": "routing_rules"},
            {"$set": {"sla_hours": updates["sla_hours"]}},
            upsert=True,
        )
    if "safety_override_sla_hours" in updates:
        await config_col().update_one(
            {"_id": "routing_rules"},
            {"$set": {"safety_override_sla_hours": updates["safety_override_sla_hours"]}},
            upsert=True,
        )
    await audit_logs_col().insert_one({
        "complaint_id": "SYSTEM",
        "agent": "admin_settings",
        "decision": f"Updated platform SLA/routing settings: {updates}",
        "rules_triggered": ["ADMIN_SETTINGS_UPDATED"],
        "timestamp": now,
        "manual_override": True,
    })
    return {"success": True, "updated": updates}
