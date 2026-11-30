# Automated Microservices Deployment Platform

A functional, web-based DevOps platform designed to manage and automatically deploy microservices onto a local Kubernetes (`kind`) cluster.

---

## 1. Project Structure

```
G:\DevOps-Major-Project\
├── backend\                 # FastAPI Control Plane Backend
│   ├── app\                 # Application modules (api, core, models, schemas, services)
│   ├── tests\               # Pytest test suite
│   └── requirements.txt     # Python backend dependencies
├── frontend\                # React + TypeScript + Vite Dashboard
│   ├── src\                 # Components, pages, api clients, types
│   └── package.json         # Frontend dependencies and scripts
├── demo-apps\               # Demonstration Microservices
│   ├── user-service\        # FastAPI User Service
│   └── product-service\     # FastAPI Product Service
├── k8s\                     # Kubernetes static manifests
│   └── monitoring\          # Prometheus and Grafana manifests (Phase 7)
├── data\                    # Persistent SQLite database and build logs
├── builds\                  # Ephemeral workspace for Git checkouts
├── scripts\                 # Environment verification and tunnel helpers
└── docs\                    # Project documentation and specifications
    ├── architecture.md      # Detailed system architecture
    └── service-contract.md  # Custom microservice onboarding contract
```

---

## 2. Prerequisites

- **OS:** Windows 11
- **Docker Desktop:** 4.100.1 with WSL2 backend (storage configured on `G:\DockerData`)
- **kind:** 0.33.0 (cluster `devops-platform` running)
- **kubectl:** 1.36.1
- **Python:** 3.11+
- **Node.js:** v20+

---

## 3. Quick Start (Development Mode)

### Backend Setup
```powershell
# 1. Create and activate Python virtual environment in backend/
cd G:\DevOps-Major-Project\backend
& "C:\Users\Admin\AppData\Local\Python\bin\python.exe" -m venv venv
.\venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run FastAPI backend
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Health check: `http://127.0.0.1:8000/health`

### Frontend Setup
```powershell
# 1. Navigate to frontend directory
cd G:\DevOps-Major-Project\frontend

# 2. Install dependencies and run development server
npm install
npm run dev
```

Dashboard UI: `http://localhost:5173`
