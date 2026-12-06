"""
BharathCRS — MongoDB Async Utility Layer
Uses Motor (async MongoDB driver) for non-blocking DB operations.
Initializes all 5 collections and creates necessary indexes on startup.
"""
import os
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING, GEOSPHERE

REQUIRED_COLLECTIONS: tuple[str, ...] = (
    "complaints",
    "clusters",
    "department_metrics",
    "audit_logs",
    "config",
    "users",
    "ward_metadata",
    "context_cache",
    "ward_context_cache",
    "escalations",
    "notifications",
    "buildings",
)

# ─── Singleton Client ──────────────────────────────────────────────────────────

_client: AsyncIOMotorClient | None = None
_db: AsyncIOMotorDatabase | None = None


def get_client() -> AsyncIOMotorClient:
    if _client is None:
        raise RuntimeError("MongoDB client not initialized. Call init_db() first.")
    return _client


def get_db() -> AsyncIOMotorDatabase:
    if _db is None:
        raise RuntimeError("MongoDB not initialized. Call init_db() first.")
    return _db


# ─── Collection Accessors ─────────────────────────────────────────────────────

def complaints_col():
    return get_db()["complaints"]


def clusters_col():
    return get_db()["clusters"]


def department_metrics_col():
    return get_db()["department_metrics"]


def audit_logs_col():
    return get_db()["audit_logs"]


def config_col():
    return get_db()["config"]


def users_col():
    return get_db()["users"]


# ─── Startup / Shutdown ───────────────────────────────────────────────────────

async def init_db() -> None:
    """
    Called on FastAPI startup (via lifespan).
    Initializes the Motor client, selects the database,
    and creates all required indexes.
    """
    global _client, _db

    uri = (os.getenv("MONGODB_URI") or os.getenv("MONGODB_URL") or "").strip()
    if not uri:
        raise RuntimeError(
            "MONGODB_URI (or MONGODB_URL) is not set. Configure backend/.env before starting the server."
        )
    db_name = (os.getenv("MONGODB_DB") or "bharatcrs").strip().replace(" ", "_")

    try:
        import certifi
        _client = AsyncIOMotorClient(uri, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=8000)
    except ImportError:
        _client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000)

    # Validate connection & auth immediately at startup without exposing credentials
    try:
        await _client.admin.command("ping")
    except Exception as exc:
        _client.close()
        _client = None
        raise RuntimeError(
            f"MongoDB connection/authentication failed ({type(exc).__name__}). "
            "Verify MONGODB_URI credentials and Atlas Network Access IP whitelist in backend/.env."
        ) from exc

    _db = _client[db_name]

    await _create_collections()
    await _create_indexes()
    await _seed_config()

    print(f"[DB] Connected to MongoDB: {db_name} (empty-safe schema & indexes initialized)")


async def close_db() -> None:
    """Called on FastAPI shutdown."""
    global _client
    if _client:
        _client.close()
        print("[DB] MongoDB connection closed.")


async def _create_collections() -> None:
    """Explicitly creates all required collections if they do not already exist."""
    db = get_db()
    existing = set(await db.list_collection_names())
    for name in REQUIRED_COLLECTIONS:
        if name not in existing:
            await db.create_collection(name)


async def _create_indexes() -> None:
    """
    Creates indexes for efficient querying.

    complaints:
      - 2dsphere index on location for geo queries (duplicate detection)
      - Single-field indexes for filtering by status and timestamp

    clusters:
      - Unique index on hotspot_cluster_id

    audit_logs:
      - Index on complaint_id for fast audit trail lookups

    department_metrics:
      - Index on department_id
    """
    db = get_db()

    # complaints collection indexes
    await db["complaints"].create_index(
        [("spatio_temporal_core.location.latitude", ASCENDING),
         ("spatio_temporal_core.location.longitude", ASCENDING)],
        name="idx_complaints_location"
    )
    await db["complaints"].create_index("common_metadata.status", name="idx_complaints_status")
    await db["complaints"].create_index(
        "common_metadata.submission_timestamp", name="idx_complaints_timestamp"
    )
    await db["complaints"].create_index(
        "domain_classification.issue_type", name="idx_complaints_issue_type"
    )
    await db["complaints"].create_index(
        "governance_and_sla.assigned_department", name="idx_complaints_department"
    )
    await db["complaints"].create_index(
        "common_metadata.report_id", unique=True, name="idx_complaints_report_id"
    )
    await db["complaints"].create_index(
        "common_metadata.user_id", name="idx_complaints_user_id"
    )

    # clusters collection indexes
    await db["clusters"].create_index(
        "hotspot_cluster_id", unique=True, name="idx_clusters_id"
    )

    # audit_logs collection indexes
    await db["audit_logs"].create_index("complaint_id", name="idx_audit_complaint_id")
    await db["audit_logs"].create_index("timestamp", name="idx_audit_timestamp")

    # department_metrics collection indexes
    await db["department_metrics"].create_index(
        "department_id", unique=True, name="idx_dept_metrics_id"
    )

    # context_cache compound index (grid cell lookup)
    await db["context_cache"].create_index(
        [("grid_lat", ASCENDING), ("grid_lon", ASCENDING)],
        unique=True, name="idx_context_cache_grid"
    )
    # ward metadata
    await db["ward_metadata"].create_index("ward_id", unique=True, name="idx_ward_id")
    # escalations
    await db["escalations"].create_index("department", name="idx_escalations_dept")
    await db["escalations"].create_index("acknowledged", name="idx_escalations_ack")
    
    # users
    await db["users"].create_index("username", unique=True, name="idx_users_username")

    # ward_context_cache
    await db["ward_context_cache"].create_index("ward_id", unique=True, name="idx_ward_context_cache_id")

    # notifications
    await db["notifications"].create_index(
        [("target_role", ASCENDING), ("created_at", DESCENDING)],
        name="idx_notifications_role_created",
    )
    await db["notifications"].create_index("target_user", name="idx_notifications_user")

    # buildings (geospatial density queries)
    await db["buildings"].create_index([("loc", GEOSPHERE)], name="idx_buildings_loc")

    print("[DB] Indexes created successfully.")


async def _seed_config() -> None:
    """
    Seeds the config collection with routing rules and RFM weights
    if it doesn't already exist. Runs only once.
    """
    db = get_db()
    existing = await db["config"].find_one({"_id": "routing_rules"})
    existing = await db["config"].find_one({"_id": "routing_rules"})

    routing_rules = {
        "_id": "routing_rules",
        "domain_to_department": {
            "Core Infrastructure & Public Works": {
                "Roads": "BBMP Roads Department",
                "Water Supply": "BWSSB",
                "Drainage/Sewerage": "BWSSB",
                "Street Lighting": "BESCOM",
            },
            "Sanitation, Environment & Parks": {
                "Garbage & Waste": "BBMP Sanitation",
                "Parks & Lakes": "BBMP Parks",
                "Drainage/Sewerage": "BWSSB",
                "Environment": "Public Health Department",
                "Vector Control": "Public Health Department",
            },
            "Transportation & Traffic": {
                "Traffic Signals": "Traffic Police",
                "Parking": "Traffic Police",
                "Public Transport": "BMTC/BMRCL",
                "Pedestrian Safety": "BBMP Roads Department",
            },
            "Urban Planning & Real Estate": {
                "Construction": "BDA",
                "Zoning": "BDA",
                "Demolition": "BDA",
            },
            "Social Infrastructure & Public Health": {
                "Healthcare & Welfare": "Health Department",
                "Schools": "Education Department",
            },
            "Emergency, Safety & Accountability": {
                "Fire & Safety": "Fire & Safety Department",
                "Disaster Management": "Disaster Management",
                "Corruption": "Vigilance Department",
                "Structural Safety": "BDA",
            },
        },
        "sla_hours": {
            "Critical": 12,
            "High": 24,
            "Medium": 48,
            "Low": 72,
        },
        "safety_override_sla_hours": 4,
    }

    rfm_weights = {
        "_id": "rfm_weights",
        # v3 RFM+A weights — all adjustable by admin via /api/admin/weights
        "recency_weight": 0.25,
        "frequency_weight": 0.35,
        "exec_response_weight": 0.25,
        "area_importance_weight": 0.15,
        "frequency_normalization_cap": 100,
        "equity_weight": 0.40,    # How much poverty index amplifies area score
    }

    domain_risk_bonus = {
        "_id": "domain_risk_bonus",
        # Added AFTER base RFM+A score. Admin-adjustable. Logged on change.
        "Emergency, Safety & Accountability": 3.0,
        "Social Infrastructure & Public Health": 2.0,
        "Core Infrastructure & Public Works": 0.5,
        "Sanitation, Environment & Parks": 0.5,
        "Transportation & Traffic": 0.3,
        "Urban Planning & Real Estate": 0.2,
    }

    if not existing:
        await db["config"].insert_one(routing_rules)
        await db["config"].insert_one(rfm_weights)
        await db["config"].insert_one(domain_risk_bonus)
    else:
        # Ensure Karnataka/Bangalore routing rules are kept up to date
        await db["config"].update_one(
            {"_id": "routing_rules"},
            {"$set": {"domain_to_department": routing_rules["domain_to_department"]}},
        )

    # Migrate any legacy Chennai/TN department names in existing complaints & metrics
    legacy_dept_map = {
        "GCC Roads Department": "BBMP Roads Department",
        "CMWSSB": "BWSSB",
        "GCC Electrical": "BESCOM",
        "GCC Sanitation": "BBMP Sanitation",
        "GCC Parks": "BBMP Parks",
        "MTC/CMRL": "BMTC/BMRCL",
        "CMDA": "BDA",
        "GCC General": "BBMP General",
    }
    for old_dept, new_dept in legacy_dept_map.items():
        await db["complaints"].update_many(
            {"governance_and_sla.assigned_department": old_dept},
            {"$set": {
                "governance_and_sla.assigned_department": new_dept,
                "governance_and_sla.responsible_department": new_dept,
            }},
        )

    # Seed default department metrics (historical SLA delay avg = 2 days for all depts)
    departments = [
        "BBMP Roads Department", "BWSSB", "BESCOM", "BBMP Sanitation",
        "Public Health Department", "BBMP Parks", "Traffic Police", "BMTC/BMRCL",
        "BDA", "Child Welfare & Health Unit", "Health Department",
        "Education Department", "Fire & Safety Department",
        "Disaster Management", "Vigilance Department",
    ]
    for dept in departments:
        existing_dept = await db["department_metrics"].find_one({"department_id": dept})
        if not existing_dept:
            await db["department_metrics"].insert_one({
                "department_id": dept,
                "avg_resolution_days": 2.0,
                "total_complaints": 0,
                "resolved_on_time": 0,
                "sla_compliance_rate": 1.0,
                "sla_breaches": 0,
            })

    # Seed Chennai ward poverty index data
    # poverty_index: 0.0 (low deprivation) → 1.0 (high deprivation)
    # Source: GCC ward socioeconomic profile (approximate representative values)
    ward_data = [
        {"ward_id": 1,  "name": "Yelahanka",          "poverty_index": 0.35, "centroid_lat": 13.1007, "centroid_lon": 77.5963},
        {"ward_id": 2,  "name": "Hebbal",              "poverty_index": 0.28, "centroid_lat": 13.0355, "centroid_lon": 77.5912},
        {"ward_id": 3,  "name": "Malleshwaram",        "poverty_index": 0.20, "centroid_lat": 13.0033, "centroid_lon": 77.5700},
        {"ward_id": 4,  "name": "Rajajinagar",         "poverty_index": 0.25, "centroid_lat": 12.9918, "centroid_lon": 77.5500},
        {"ward_id": 5,  "name": "Basaveshwara Nagar",  "poverty_index": 0.22, "centroid_lat": 12.9972, "centroid_lon": 77.5479},
        {"ward_id": 6,  "name": "Shivajinagar",        "poverty_index": 0.40, "centroid_lat": 12.9839, "centroid_lon": 77.6005},
        {"ward_id": 7,  "name": "Frazer Town",         "poverty_index": 0.32, "centroid_lat": 12.9872, "centroid_lon": 77.6155},
        {"ward_id": 8,  "name": "Indiranagar",         "poverty_index": 0.12, "centroid_lat": 12.9716, "centroid_lon": 77.6412},
        {"ward_id": 9,  "name": "Koramangala",         "poverty_index": 0.10, "centroid_lat": 12.9352, "centroid_lon": 77.6245},
        {"ward_id": 10, "name": "BTM Layout",          "poverty_index": 0.30, "centroid_lat": 12.9166, "centroid_lon": 77.6101},
        {"ward_id": 11, "name": "Jayanagar",           "poverty_index": 0.15, "centroid_lat": 12.9308, "centroid_lon": 77.5832},
        {"ward_id": 12, "name": "Banashankari",        "poverty_index": 0.28, "centroid_lat": 12.9256, "centroid_lon": 77.5468},
        {"ward_id": 13, "name": "JP Nagar",            "poverty_index": 0.20, "centroid_lat": 12.9077, "centroid_lon": 77.5832},
        {"ward_id": 14, "name": "Electronic City",     "poverty_index": 0.38, "centroid_lat": 12.8399, "centroid_lon": 77.6770},
        {"ward_id": 15, "name": "HSR Layout",          "poverty_index": 0.14, "centroid_lat": 12.9116, "centroid_lon": 77.6474},
        {"ward_id": 16, "name": "Whitefield",          "poverty_index": 0.18, "centroid_lat": 12.9698, "centroid_lon": 77.7499},
        {"ward_id": 17, "name": "KR Puram",            "poverty_index": 0.50, "centroid_lat": 13.0074, "centroid_lon": 77.6960},
        {"ward_id": 18, "name": "Mahadevapura",        "poverty_index": 0.42, "centroid_lat": 12.9857, "centroid_lon": 77.7062},
        {"ward_id": 19, "name": "Yeshwanthpur",        "poverty_index": 0.45, "centroid_lat": 13.0233, "centroid_lon": 77.5494},
        {"ward_id": 20, "name": "Dasarahalli",         "poverty_index": 0.55, "centroid_lat": 13.0444, "centroid_lon": 77.5110},
        {"ward_id": 21, "name": "Bommanahalli",        "poverty_index": 0.48, "centroid_lat": 12.8986, "centroid_lon": 77.6485},
    ]
    for ward in ward_data:
        await db["ward_metadata"].update_one(
            {"ward_id": ward["ward_id"]},
            {"$set": ward},
            upsert=True,
        )

    from app.core.security import hash_password

    # Seed department-scoped logins (passwords are always stored as salted hashes).
    # Refresh existing seeded accounts too, so local demo credentials stay usable.
    for dept in departments:
        username = dept.lower().replace(" ", "").replace("&", "and").replace("/", "")
        await db["users"].update_one(
            {"username": username},
            {"$set": {
                "password": hash_password("12345678"),
                "full_name": f"{dept} Admin",
                "department_name": dept,
                "role": "department",
                "active": True,
            }},
            upsert=True,
        )

    # Admin User
    if not await db["users"].find_one({"username": "admin"}):
        await db["users"].insert_one({
            "username": "admin",
            "password": hash_password("admin123"),
            "full_name": "Municipal Administrator",
            "role": "admin",
            "active": True,
        })

    # Citizen User
    if not await db["users"].find_one({"username": "citizen"}):
        await db["users"].insert_one({
            "username": "citizen",
            "password": hash_password("citizen123"),
            "full_name": "Demo Citizen",
            "role": "citizen",
            "active": True,
        })

    print("[DB] v3 Config, department metrics, users, and ward metadata seeded.")
