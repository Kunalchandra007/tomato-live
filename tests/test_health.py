from fastapi.testclient import TestClient
from app.main import app


def test_health_and_errors():
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/health").json() == {"ok": True}
        assert client.get("/docs").status_code == 200
        for response, status in [(client.post("/health"), 405), (client.get("/missing"), 404)]:
            assert response.status_code == status
            assert set(response.json()["error"]) == {"code", "message", "details", "request_id"}
