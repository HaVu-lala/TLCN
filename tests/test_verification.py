import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agent import AttackAgent, AttackProbe, VerificationAgent
from app.evaluation import metrics
from app.main import app
from app.schemas import Finding
from app.tools import WebTools


def test_sql_error_already_in_baseline_is_not_injection():
    assert not VerificationAgent().run([AttackProbe("basic_sqli", "http://localhost/demo", "q", "SQL syntax error", 500, "SQL syntax error", baseline_status=200)])


def test_sql_error_requires_a_successful_baseline():
    assert not VerificationAgent().run([AttackProbe("basic_sqli", "http://localhost/demo", "q", "SQL syntax error", 500, "", baseline_status=0)])
    assert VerificationAgent().run([AttackProbe("basic_sqli", "http://localhost/demo", "q", "SQL syntax error", 500, "normal results", baseline_status=200)])


@pytest.mark.parametrize("body,status,content_type", [
    ("<textarea><script>alert(1)</script></textarea>", 200, "text/html"),
    ("<script>alert(1)</script>", 403, "text/html"),
    ("<script>alert(1)</script>", 200, "application/json"),
    ("&lt;script&gt;alert(1)&lt;/script&gt;", 200, "text/html"),
])
def test_xss_requires_success_and_active_html_context(body, status, content_type):
    assert not VerificationAgent().run([AttackProbe("stored_xss", "http://localhost/demo/notes", "note", body, status, content_type=content_type)])


def test_stored_xss_reads_again_without_submitted_payload(monkeypatch):
    tools = WebTools("http://localhost/demo")
    tools.client.close()
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, text=request.url.params.get("note", ""), headers={"content-type": "text/html"})
    tools.client = httpx.Client(transport=httpx.MockTransport(handler))
    form = {"action": "http://localhost/demo/notes", "inputs": [{"name": "note"}]}
    probes = AttackAgent(tools).run([{"forms": [form]}], ["stored_xss"])
    assert len(requests) == 2
    assert not requests[1].url.query
    assert not VerificationAgent().run(probes)
    tools.client.close()


def test_benign_reflected_tag_without_handler_is_not_xss():
    # An echoed <img> with no event handler proves HTML reflection, not script execution.
    body = '<div><img src="/logo.png"></div>'
    probe = AttackProbe("reflected_xss", "http://localhost/x", "q", body, 200, content_type="text/html", payload='<img src="/logo.png">')
    assert VerificationAgent().run([probe]) == []


def test_reflected_tag_with_event_handler_is_xss():
    marker = "<img src=x onerror=alert('sentinel-active')>"
    probe = AttackProbe("reflected_xss", "http://localhost/x", "q", f"<div>{marker}</div>", 200, content_type="text/html", payload=marker)
    assert [f.category for f in VerificationAgent().run([probe])] == ["Reflected XSS"]


def test_metrics_compute_precision_recall_f1_and_fpr():
    result = metrics(2, 1, 2, 3)
    assert result["precision"] == round(2 / 3, 4)
    assert result["recall"] == 0.5
    assert result["false_positive_rate"] == 0.25
    assert result["fpr_available"]
    # Không có ca âm (fp=tn=0): FPR không khả dụng.
    assert metrics(3, 0, 0, 0)["false_positive_rate"] is None
    assert not metrics(3, 0, 0, 0)["fpr_available"]


def test_attack_skips_out_of_scope_form_without_aborting():
    # One out-of-scope form action raises ScopeError; it must be skipped, not abort the
    # whole attack stage, so the in-scope form is still probed.
    def handler(request):
        return httpx.Response(200, text=f"<div>{request.url.params.get('q','')}</div>",
                              headers={"content-type": "text/html"})
    tools = WebTools("http://localhost:8000/demo")
    tools.client.close()
    tools.client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    pages = [{"forms": [
        {"action": "http://outside.example/f", "method": "GET", "inputs": [{"name": "q"}]},
        {"action": "http://localhost:8000/demo/search", "method": "GET", "inputs": [{"name": "q"}]},
    ], "endpoints": []}]
    probes = AttackAgent(tools).run(pages, ["reflected_xss"])
    tools.client.close()
    assert any(p.url.startswith("http://localhost:8000/demo/search") for p in probes)
    assert not any("outside.example" in (p.url or "") for p in probes)


def test_cross_origin_redirect_blocked_before_request():
    tools = WebTools("http://localhost:8000/demo")
    tools.client.close()

    seen = []
    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://outside.example/"})
    tools.client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True, event_hooks={"request": [tools._guard_request]})
    with pytest.raises(ValueError, match="outside the target origin"):
        tools.request("http://localhost:8000/demo")
    assert len(seen) == 1
    tools.client.close()


def test_crawler_skips_blocked_redirect_without_sending_it(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "browser_scan_enabled", False)
    tools = WebTools("http://localhost:8000/demo")
    tools.client.close()
    seen = []
    def handler(request):
        seen.append(str(request.url))
        if request.url.path == "/demo":
            return httpx.Response(200, text='<a href="/webwolf">WebWolf</a>', headers={"content-type": "text/html"})
        return httpx.Response(302, headers={"location": "http://localhost:9090/"})
    tools.client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True, event_hooks={"request": [tools._guard_request]})
    pages = tools.crawl()
    assert len(pages) == 2
    assert pages[1]["scope_blocked"]
    assert len(seen) == 2
    tools.client.close()


def test_planner_pipeline_is_deterministic_and_skips_deepseek(monkeypatch):
    # Chế độ pipeline (tất định) không gọi DeepSeek kể cả khi đã cấu hình khóa API:
    # kế hoạch được chọn theo quy tắc/cấu hình có sẵn, llm_calls = 0, tái lập được.
    from app.agent import PlanningAgent
    from app.config import settings
    from app import reasoning
    from app.reasoning import ALLOWED_TESTS
    monkeypatch.setattr(settings, "deepseek_api_key", "fake-test-key")
    def fail_if_called(*args, **kwargs):
        raise AssertionError("Chế độ pipeline không được gọi DeepSeek.")
    monkeypatch.setattr(reasoning.httpx, "post", fail_if_called)
    planner = PlanningAgent("http://localhost/demo?secret=private-value")
    plan = planner.run([{"url": "http://localhost/demo", "forms": [{"action": "http://localhost/demo", "inputs": [{"name": "q", "value": "private-value"}]}]}])
    assert plan == list(ALLOWED_TESTS)
    assert planner.used_deepseek is False
    assert planner.llm_calls == 0
    assert planner.llm_usage == {}


def test_llm_context_builders_omit_secrets():
    # public_url/page_context (dùng ở chế độ gọi hàm) không được để lộ giá trị tham số,
    # fragment hay thông tin đăng nhập khi dựng ngữ cảnh gửi cho mô hình.
    from app.reasoning import public_url, page_context
    assert public_url("http://user:pass@localhost/demo?secret=private-value#frag") == "http://localhost/demo"
    context = page_context([{"url": "http://localhost/demo?secret=private-value",
                             "forms": [{"action": "http://localhost/demo?secret=private-value",
                                        "inputs": [{"name": "q", "value": "private-value"}]}]}])
    assert "private-value" not in json.dumps(context)


def test_markdown_export_escapes_active_evidence(monkeypatch, tmp_path):
    from app import main
    from app.repository import ScanRepository
    from app.schemas import ScanResult
    repository = ScanRepository(str(tmp_path / "scans.sqlite3"))
    repository.save(ScanResult(scan_id="export-test", target_url="http://localhost/demo", pages=[],
        findings=[Finding(category="Stored XSS", severity="high", url="http://localhost/demo/notes", parameter="note",
                          evidence="<script>alert(1)</script>", recommendation="Encode HTML")],
        agent_summary="Test export", used_deepseek=False, duration_ms=1, evaluation={}, test_timings_ms={"stored_xss": 0.5}))
    monkeypatch.setattr(main, "scan_repository", repository)
    response = TestClient(app).get("/api/scans/export-test/report.md")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert "<script>" not in response.text
    assert "&lt;script&gt;" in response.text
    assert "stored_xss: 0.5" in response.text


def test_sqli_status_diff_oracle_flags_hidden_error():
    # Dấu nháy gây HTTP 500 trong khi input lành tính trả 200, dù lỗi SQL bị ẩn body.
    probe = AttackProbe("basic_sqli", "http://localhost/api/login", "username",
                        body="{\"error\":\"Login failed\"}", status=500,
                        baseline_body="{\"error\":\"Invalid\"}", baseline_status=200, payload="'")
    cats = [f.category for f in VerificationAgent().run([probe])]
    assert cats == ["Potential SQL Injection"]


def test_sqli_status_diff_not_flagged_when_baseline_also_errors():
    probe = AttackProbe("basic_sqli", "http://localhost/x", "q",
                        body="err", status=500, baseline_body="err", baseline_status=500, payload="'")
    assert VerificationAgent().run([probe]) == []


def test_crawl_extracts_query_params_as_endpoints(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "browser_scan_enabled", False)
    import httpx
    tools = WebTools("http://localhost:9000/catalog?category=x&sort=new")
    tools.client.close()
    tools.client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text="<html><body>ok</body></html>", headers={"content-type": "text/html"})),
        follow_redirects=True, event_hooks={"request": [tools._guard_request]})
    pages = tools.crawl()
    tools.client.close()
    qp = [e for p in pages for e in p.get("endpoints", []) if e.get("source") == "query-param"]
    assert qp and set(qp[0]["parameters"]) == {"category", "sort"} and qp[0]["method"] == "GET"


def test_json_body_sqli_probe_detected(monkeypatch):
    # The attack stage can inject into a JSON body field; a quote that breaks a legacy
    # concatenated query yields 500 while the benign baseline fails auth with 401,
    # which the status-diff oracle flags. Only the vulnerable field is reported.
    import json as _json
    from app.config import settings
    monkeypatch.setattr(settings, "browser_scan_enabled", False)
    def handler(request):
        body = _json.loads(request.content.decode() or "{}")
        if body.get("currentPassword") == "'":
            return httpx.Response(500, text="server error", headers={"content-type": "application/json"})
        return httpx.Response(401, text='{"error":"invalid"}', headers={"content-type": "application/json"})
    tools = WebTools("http://localhost/api")
    tools.client.close()
    tools.client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    page = {"forms": [], "endpoints": [{"url": "http://localhost/api/profile/password", "method": "POST",
            "parameters": [], "json_fields": ["currentPassword", "newPassword", "confirmPassword"]}]}
    probes = AttackAgent(tools).run([page], ["basic_sqli"])
    findings = VerificationAgent().run(probes)
    tools.client.close()
    assert [f.category for f in findings] == ["Potential SQL Injection"]
    assert findings[0].parameter == "currentPassword"


def test_sqli_status_diff_fires_when_baseline_is_4xx():
    # Login endpoint: benign input -> 401, single quote -> 500 (hidden SQL error).
    probe = AttackProbe("basic_sqli", "http://localhost/api/login", "username",
                        body="{\"error\":\"fail\"}", status=500,
                        baseline_body="{\"error\":\"Invalid credentials\"}", baseline_status=401, payload="'")
    assert [f.category for f in VerificationAgent().run([probe])] == ["Potential SQL Injection"]


def test_crawl_resolves_spa_login_form_to_api_endpoint(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "browser_scan_enabled", False)
    import httpx
    html = ("<html><body><form id='loginForm'>"
            "<input name='username' type='text'><input name='password' type='password'>"
            "</form><script>fetch(contextPath + '/api/login', {method:'POST'})</script>"
            "</body></html>")
    tools = WebTools("http://localhost:9100/login.jsp")
    tools.client.close()
    tools.client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text=html, headers={"content-type": "text/html"})),
        follow_redirects=True, event_hooks={"request": [tools._guard_request]})
    pages = tools.crawl()
    tools.client.close()
    forms = [f for p in pages for f in p.get("forms", [])]
    assert forms and forms[0]["action"].endswith("/api/login") and forms[0]["method"] == "POST"
    assert forms[0].get("source") == "js-resolved-endpoint"
