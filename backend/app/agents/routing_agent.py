"""
BharathCRS — Routing & SLA Agent (Deterministic Rule Engine)
─────────────────────────────────────────────────────────────
Deterministically assigns government departments and SLA deadlines
based on domain classification + priority class.

All routing is rule-based. NO ML. NO LLM. Fully auditable.

Rule Priority Order:
  1. Safety/Emergency override (always → 4h SLA, Emergency response)
  2. Domain + Sub-domain → Department lookup (from MongoDB config)
  3. Priority class → SLA hours (from MongoDB config)
  4. Vulnerable population flag → bump to High if currently Low/Medium
"""
from datetime import datetime, timedelta, timezone

from app.db.mongodb import config_col
from app.models.complaint import GovernanceAndSLA, PriorityClass


# ─── Department + SLA Lookup ───────────────────────────────────────────────────

DOMAIN_DEFAULT_DEPARTMENTS: dict[str, str] = {
    "Core Infrastructure & Public Works": "BBMP Roads Department",
    "Sanitation, Environment & Parks": "BBMP Sanitation",
    "Transportation & Traffic": "Traffic Police",
    "Urban Planning & Real Estate": "BDA",
    "Social Infrastructure & Public Health": "Health Department",
    "Emergency, Safety & Accountability": "Fire & Safety Department",
    "Miscellaneous": "BharatCRS Moderation Queue",
}


async def _load_routing_config() -> dict:
    """Loads the routing rules from MongoDB config collection, or safe defaults if DB config is empty."""
    doc = await config_col().find_one({"_id": "routing_rules"})
    if not doc:
        return {
            "domain_to_department": {},
            "sla_hours": {"Critical": 12, "High": 24, "Medium": 48, "Low": 72},
            "safety_override_sla_hours": 4,
        }
    return doc


def lookup_department(config: dict | None, primary_domain: str, sub_domain: str, public_safety_flag: bool = False) -> tuple[str, str]:
    """
    Single deterministic department lookup used across the platform.
    Returns (department_name, routing_basis).
    Never picks an arbitrary first dict entry.
    """
    if public_safety_flag:
        return "Emergency Response Unit", "public_safety_override"

    domain_map = (config or {}).get("domain_to_department", {})
    sub_map = domain_map.get(primary_domain, {})

    dept = sub_map.get(sub_domain)
    if dept:
        return dept, f"exact_subdomain:{sub_domain}"

    sub_domain_lower = (sub_domain or "").lower()
    for key, value in sub_map.items():
        if key.lower().replace(" ", "_") in sub_domain_lower or sub_domain_lower in key.lower().replace(" ", "_"):
            return value, f"normalized_subdomain:{key}"

    if (
        primary_domain == "Sanitation, Environment & Parks"
        and sub_domain.lower() in {"parks", "parks & lakes", "park maintenance"}
    ):
        return "BBMP Parks", "parks_maintenance_default"

    if primary_domain in DOMAIN_DEFAULT_DEPARTMENTS:
        return DOMAIN_DEFAULT_DEPARTMENTS[primary_domain], f"domain_default:{primary_domain}"

    raise RuntimeError(f"No verified Karnataka department mapping exists for domain '{primary_domain}' / '{sub_domain}'.")


# ─── Main Routing Function ─────────────────────────────────────────────────────

async def run_routing_agent(
    primary_domain: str,
    sub_domain: str,
    issue_type: str,
    priority_class: PriorityClass | str,
    public_safety_flag: bool,
    vulnerable_population_flag: bool,
    submission_timestamp: datetime,
) -> tuple[GovernanceAndSLA, list[str], str]:
    """
    Assigns department and SLA deadline using pure rule logic.

    Returns:
        (GovernanceAndSLA, rules_triggered, decision_explanation)
    """
    config = await _load_routing_config()
    rules_triggered: list[str] = []
    explanation_parts: list[str] = []

    if isinstance(priority_class, str):
        try:
            priority_class = PriorityClass(priority_class)
        except ValueError:
            priority_class = PriorityClass.MEDIUM

    # ── Rule 1: Safety / Emergency Override ──────────────────────────────────
    if public_safety_flag:
        department, _ = lookup_department(config, primary_domain, sub_domain, public_safety_flag=True)
        sla_hours = config.get("safety_override_sla_hours", 4)
        priority_class = PriorityClass.CRITICAL
        rules_triggered.append("RULE_SAFETY_OVERRIDE_4H")
        explanation_parts.append(
            "Public safety flag triggered → Emergency Response Unit override with 4h SLA."
        )
    else:
        # ── Rule 2: Domain + Sub-domain → Department ──────────────────────
        department, basis = lookup_department(config, primary_domain, sub_domain, public_safety_flag=False)
        rules_triggered.append(
            f"RULE_DOMAIN_{primary_domain.upper().replace(' ', '_').replace('&', 'AND')[:20]}"
        )
        explanation_parts.append(
            f"Domain '{primary_domain}' / Sub-domain '{sub_domain}' ({basis}) → {department}."
        )

        # ── Rule 3: Priority class → SLA hours ────────────────────────────
        sla_map = config.get("sla_hours", {"Critical": 12, "High": 24, "Medium": 48, "Low": 72})
        sla_hours = sla_map.get(priority_class.value, 48)
        rules_triggered.append(f"RULE_SLA_{priority_class.value.upper()}")
        explanation_parts.append(
            f"Priority class '{priority_class.value}' → {sla_hours}h SLA."
        )

    # ── Rule 4: Vulnerable population escalation ──────────────────────────
    if vulnerable_population_flag and priority_class in (PriorityClass.LOW, PriorityClass.MEDIUM):
        priority_class = PriorityClass.HIGH
        sla_hours = min(sla_hours, 24)   # Escalate priority to High and cap SLA at 24h
        rules_triggered.append("RULE_VULNERABLE_POPULATION_ESCALATION")
        explanation_parts.append(
            "Vulnerable population proximity → Priority escalated to High and SLA capped at 24h."
        )

    # ── Rule 5: Dynamic SLA adjustment based on historical breaches ───────
    from app.db.mongodb import department_metrics_col, complaints_col
    dept_metrics = await department_metrics_col().find_one({"department_id": department})
    if dept_metrics:
        compliance_rate = dept_metrics.get("sla_compliance_rate", 1.0)
        
        # Calculate LIVE open tickets for this department
        open_tickets = await complaints_col().count_documents({
            "governance_and_sla.assigned_department": department,
            "common_metadata.status": {"$in": ["Pending", "In Process", "Assigned", "In Progress"]}
        })
        
        # ── Context Engine: Departmental Fluidity ─────────────────────────
        if compliance_rate < 0.50 and open_tickets > 200 and priority_class == PriorityClass.LOW:
            old_dept = department
            department = "Overflow / General Municipal"
            rules_triggered.append("RULE_DEPARTMENTAL_OVERLOAD_REROUTE")
            explanation_parts.append(
                f"Dept '{old_dept}' overload (compliance <50%, active tickets={open_tickets}) → Re-routed LOW priority issue to Overflow queue."
            )
        elif compliance_rate < 0.80:
            # Department is struggling -> tighten SLA by 25% to force faster escalation
            sla_hours = int(sla_hours * 0.75)
            rules_triggered.append("RULE_DYNAMIC_SLA_TIGHTENING")
            explanation_parts.append(
                f"Dept compliance ({compliance_rate*100:.0f}%) < 80% → SLA tightened to {sla_hours}h to force faster escalation."
            )

    # ── Compute SLA Deadline ──────────────────────────────────────────────
    if submission_timestamp.tzinfo is None:
        submission_timestamp = submission_timestamp.replace(tzinfo=timezone.utc)

    sla_deadline = submission_timestamp + timedelta(hours=sla_hours)

    # ── Resource Intensity Estimate ───────────────────────────────────────
    if priority_class == PriorityClass.CRITICAL:
        resource_intensity = "High"
    elif priority_class == PriorityClass.HIGH:
        resource_intensity = "Medium"
    else:
        resource_intensity = "Low"

    governance = GovernanceAndSLA(
        responsible_department=department,
        assigned_department=department,
        sla_category=priority_class,
        sla_hours=sla_hours,
        sla_deadline=sla_deadline,
        estimated_resource_intensity=resource_intensity,
        jurisdiction_validated=True,
    )

    decision_explanation = " ".join(explanation_parts)
    return governance, rules_triggered, decision_explanation
