# BharatCRS — Multilingual Civic Grievance Redressal Platform

**BharatCRS** is a multilingual civic issue reporting and grievance redressal platform built for **Bengaluru and Karnataka, India**. It combines **Laya Indic (`LatentAILabs/laya-indic`)** for multilingual complaint classification (English, Kannada, and Hindi) with a deterministic rule-based **LangGraph** workflow for priority scoring, Karnataka/BBMP department routing, SLA tracking, and MongoDB persistence.

---

## Key Features

### Citizen Portal
- **Multilingual Complaint Submission:** Submit civic issues in **English**, **Kannada (ಕನ್ನಡ)**, or **Hindi (हिंदी)** with browser voice dictation, photo evidence upload, and interactive map location pinning.
- **Pre-Submission AI Preview:** Real-time classification preview showing primary domain, subdomain, suggested department, priority, and SLA before submission.
- **Live Tracking & Timeline:** Track complaint status (`Assigned`, `In Progress`, `Human Review`, `Resolved`, `Rejected`, `ESCALATED`), SLA deadlines, routing explanations, and resolution photo evidence.
- **Ward Heatmap & Public Tracker:** Explore Bengaluru ward-level complaint density and track any complaint publicly by report ID.

### Municipal Department Portal
- **Department-Scoped Queue:** Officers see only complaints routed to their department (e.g., `BBMP Roads Department`, `BWSSB`, `BESCOM`, `BBMP Sanitation`, `Traffic Police`, `BMTC/BMRCL`, `BDA`).
- **Operational Workflow:** Accept complaints (`In Progress`), update status with citizen-visible remarks and internal notes, and resolve issues with resolution photo evidence.
- **SLA & Performance Analytics:** Track overdue/breached tickets, weekly SLA compliance, and rolling department resolution metrics.

### Administrator Portal
- **System-Wide Oversight:** Monitor all complaints across departments, manually override/reassign departments and SLAs, and acknowledge Tier-2 escalations.
- **Department & Officer Management:** Create, edit, and manage Karnataka municipal departments and officer accounts with role-based permissions.
- **Configurable Scoring & Routing:** Adjust RFM+A priority weights, domain risk bonuses, SLA thresholds, broadcast notifications, and inspect immutable `audit_logs`.

---

## Architecture

### 1. Frontend (`frontend/`)
- **Stack:** React 18, Vite, React Router, Lucide React, Recharts, `@vis.gl/react-google-maps`
- **Auth & API Layer:** Bearer token authentication (`localStorage` + `/api/auth/me` session hydration) via `frontend/src/utils/api.js` and `frontend/src/services/*`.

### 2. Backend (`backend/`)
- **Framework:** FastAPI (async Python) + APScheduler (30-minute SLA breach monitoring & nightly 02:00 context grid refresh)
- **Database:** MongoDB Atlas / MongoDB via `motor` async driver (`complaints`, `users`, `department_metrics`, `ward_metadata`, `config`, `audit_logs`, `clusters`, `escalations`, `notifications`, `context_cache`, `ward_context_cache`)
- **Security:** Salted `PBKDF2-HMAC-SHA256` password hashing and `HS256` signed bearer tokens with role-based access control (`citizen`, `department`, `admin`).

### 3. Neuro-Symbolic AI Pipeline (`backend/app/graph/workflow.py`)
1. **Laya Indic Primary Classification (`app/models/services/laya_classifier.py`):** Singleton `LatentAILabs/laya-indic` model classifies multilingual text into 6 primary domains:
   - `Core Infrastructure & Public Works`
   - `Emergency, Safety & Accountability`
   - `Sanitation, Environment & Parks`
   - `Social Infrastructure & Public Health`
   - `Transportation & Traffic`
   - `Urban Planning & Real Estate`
2. **Perception & Issue Identification (`app/agents/perception_agent.py`):** Resolves domain-consistent `sub_domain`, `issue_type`, `severity_level`, and `public_safety_flag`.
3. **CLIP Image Validation (`app/agents/clip_agent.py`):** Flags mismatched photo evidence for human review.
4. **Duplicate Detection (`app/agents/duplicate_agent.py`):** Geo-spatial Haversine clustering for nearby repeat reports.
5. **Priority Assessment (`app/agents/priority_agent.py`):** RFM+A scoring with Bengaluru ward equity adjustment, building density, and dynamic context bonuses.
6. **Deterministic Routing & SLA (`app/agents/routing_agent.py`):** Maps domain/subdomain to Karnataka/BBMP departments, applies 4h safety override and vulnerable-population escalation, and calculates SLA deadlines.

---

## Project Structure

```text
├── backend/
│   ├── app/
│   │   ├── agents/          # Perception, Duplicate, Priority, Routing, Monitoring, CLIP
│   │   ├── core/            # Password hashing, bearer tokens, RBAC dependencies
│   │   ├── db/              # Motor MongoDB client, indexes, and startup seeding
│   │   ├── graph/           # LangGraph 5-agent workflow orchestration
│   │   ├── models/          # Pydantic schemas & services/laya_classifier.py
│   │   ├── routers/         # /api/auth, /api/complaints, /api/departments, /api/officers, /api/admin
│   │   ├── scheduler/       # Nightly Bengaluru 250m grid context refresh
│   │   └── main.py          # FastAPI entrypoint & lifespan hooks
│   ├── .env.example         # Environment variable template (no secrets)
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── components/      # Shared UI, Sidebar, TopBar, MapComponent
│   │   ├── context/         # AppContext (auth session, toasts, UI state)
│   │   ├── pages/           # citizen/, department/, admin/, Landing, Login, Track
│   │   ├── services/        # authService, complaintService, adminService, statsService
│   │   └── utils/           # api.js, helpers.js (Bengaluru wards & departments), usePolling.js
│   └── package.json
└── ml/                      # Training scripts, datasets, and ONNX export artifacts
```

---

## Getting Started

### Prerequisites
- **Python 3.10+** (with `backend/venv`)
- **Node.js 18+**
- **MongoDB** (MongoDB Atlas URI or local MongoDB instance)

### 1. Backend Setup
```powershell
cd backend

# Copy environment template and fill in your MongoDB credentials
copy .env.example .env

# Install dependencies (if not already installed in venv)
.\venv\Scripts\python.exe -m pip install -r requirements.txt

# Start the FastAPI server
.\venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```
- API Root: `http://localhost:8000`
- Swagger Docs: `http://localhost:8000/docs`
- Health Check: `http://localhost:8000/health`

### 2. Frontend Setup
```powershell
cd frontend
npm install
npm run dev
```
- Frontend URL: `http://localhost:5173`

### Default Seeded Accounts
- **Admin:** `admin` / `admin123`
- **Citizen:** `citizen` / `citizen123`
- **Department Officer:** `<department_slug>` / `password123` (e.g., `bbmpsanitation`, `bbmproadsdepartment`, `bwssb`, `bescom`, `trafficpolice`)
