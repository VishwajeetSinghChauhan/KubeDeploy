from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)

def test_health_check():
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert "service" in data
    assert data["cluster"] == "devops-platform"

def test_root():
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert "health" in data
