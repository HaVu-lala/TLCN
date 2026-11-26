from fastapi.testclient import TestClient

from app.main import app
from app.schemas import ScanRequest, ScanResult


def test_health():
    response = TestClient(app).get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_missing_report_is_not_found():
    response = TestClient(app).get("/api/scans/missing/report")
    assert response.status_code == 404


def test_missing_markdown_report_is_not_found():
    assert TestClient(app).get("/api/scans/missing/report.md").status_code == 404


def test_scan_result_does_not_echo_request_login_credentials():
    request = ScanRequest(
        target_url="http://localhost:8000/app",
        authorized=True,
    )
    result = ScanResult(
        scan_id="session-test",
        target_url=str(request.target_url),
        pages=[],
        findings=[],
        agent_summary="done",
        used_deepseek=False,
        duration_ms=0,
        evaluation={"ground_truth_available": False},
    )
    assert "session_headers" not in result.model_dump()
    assert "login" not in result.model_dump()
