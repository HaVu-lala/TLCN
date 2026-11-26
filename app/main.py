"""Ứng dụng FastAPI: API quét và các trang báo cáo của hệ thống.

Đây là điểm vào của hệ thống, cung cấp API quét chính (``POST /api/scans``) và các
trang báo cáo (JSON/HTML/Markdown/tiếng Việt). Việc đánh giá độ chính xác dựa trên
các môi trường lab có đáp án ghim sẵn (xem ``app/evaluation.py`` và
``docs/ground_truth.json``).
"""
from pathlib import Path
from time import perf_counter
from html import escape

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.agent import PentestAgent
from app.tools import live_reset, live_done, live_snapshot
from app.schemas import ScanRequest, ScanResult
from app.scope import ScopeError, validate_target
from app.repository import ScanRepository
from app.evaluation import evaluate_lab

app = FastAPI(title="Sentinel Web Pentest Agent", version="0.1.0")
static_dir = Path(__file__).parent / "static"
scan_repository = ScanRepository()
app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    """Trang chủ: trả về giao diện tĩnh index.html."""
    return FileResponse(static_dir / "index.html")


@app.get("/api/health")
def health() -> dict[str, str]:
    """Kiểm tra sức khỏe dịch vụ (health check)."""
    return {"status": "ok", "service": "sentinel-agent"}


@app.get("/api/scans")
def list_scans() -> list[dict[str, object]]:
    """Liệt kê tóm tắt mọi lần quét đã lưu (mục tiêu, số phát hiện, thời gian, F1...)."""
    return [
        {
            "scan_id": result.scan_id,
            "target_url": result.target_url,
            "findings": len(result.findings),
            "pages": len(result.pages),
            "duration_ms": result.duration_ms,
            "f1_score": result.evaluation.get("f1_score"),
            "used_deepseek": result.used_deepseek,
        }
        for result in scan_repository.list()
    ]


@app.get("/api/scans/{scan_id}/report")
def download_report(scan_id: str) -> JSONResponse:
    """Tải báo cáo JSON đầy đủ của một lần quét (dạng tệp đính kèm)."""
    result = scan_repository.get(scan_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Scan not found")
    return JSONResponse(content=result.model_dump(), headers={"Content-Disposition": f'attachment; filename="sentinel-{scan_id}.json"'})


@app.get("/api/scans/{scan_id}/report.html", response_class=HTMLResponse)
def html_report(scan_id: str) -> str:
    """Báo cáo HTML (tiếng Anh) dạng bảng cho một lần quét; mọi nội dung đều được escape."""
    result = scan_repository.get(scan_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Scan not found")
    findings = "".join(
        f"<tr><td>{escape(item.category)}</td><td>{escape(item.severity)}</td><td>{escape(item.url)}</td><td>{escape(item.parameter or 'response')}</td><td>{escape(item.evidence)}</td><td>{escape(item.recommendation)}</td></tr>"
        for item in result.findings
    ) or "<tr><td colspan='6'>No confirmed findings</td></tr>"
    trace = "".join(f"<li><b>{escape(step.agent)}</b> [{escape(step.status)}] {escape(step.detail)}</li>" for step in result.agent_trace)
    return f"""<!doctype html><html><head><meta charset='utf-8'><title>Sentinel Report {escape(result.scan_id)}</title>
    <style>body{{font:15px system-ui;max-width:1100px;margin:40px auto;color:#172321}}h1{{color:#ff6b3d}}table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #d8ddd2;padding:10px;text-align:left;vertical-align:top}}th{{background:#c9f36b}}</style></head>
    <body><h1>Sentinel Security Report</h1><p><b>Target:</b> {escape(result.target_url)}<br><b>Duration:</b> {result.duration_ms} ms<br><b>Summary:</b> {escape(result.agent_summary)}</p>
    <h2>Agent trace</h2><ol>{trace}</ol><h2>Findings ({len(result.findings)})</h2><table><thead><tr><th>Category</th><th>Severity</th><th>URL</th><th>Parameter</th><th>Evidence</th><th>Recommendation</th></tr></thead><tbody>{findings}</tbody></table></body></html>"""


@app.get("/lich-su.html", response_class=HTMLResponse)
def history_vi() -> str:
    """Trang lịch sử quét bằng tiếng Việt (bảng liệt kê mọi lần quét kèm link báo cáo)."""
    from app.report_vi import render_history_vi
    return render_history_vi(scan_repository.list())


@app.get("/api/scans/{scan_id}/report.vi.html", response_class=HTMLResponse)
def vietnamese_report(scan_id: str) -> str:
    """Báo cáo kiểm thử bằng tiếng Việt, chuyên nghiệp, dễ hiểu cho cả người ngoài ngành."""
    from app.report_vi import render_vietnamese_report
    result = scan_repository.get(scan_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Scan not found")
    return render_vietnamese_report(result)


@app.get("/api/scans/{scan_id}/report.md")
def markdown_report(scan_id: str):
    """Báo cáo Markdown cho một lần quét (tệp đính kèm); nội dung không tin cậy được escape."""
    from fastapi.responses import Response
    result = scan_repository.get(scan_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Scan not found")
    # Escape nội dung không tin cậy để nếu mở Markdown như HTML cũng không chạy được bằng chứng.
    lines = ["# Sentinel Security Report", "", f"Target: {escape(result.target_url)}", "",
             f"Duration: {result.duration_ms} ms", "", escape(result.agent_summary), ""]
    for item in result.findings:
        lines.extend([f"## {escape(item.category)} ({item.severity})", "",
                      f"URL: {escape(item.url)}", "", f"Parameter: {escape(item.parameter or 'response')}", "",
                      escape(item.evidence), "", escape(item.recommendation), ""])
    lines.extend(["## Check duration (ms)", "", *[f"- {name}: {duration}" for name, duration in result.test_timings_ms.items()], "",
                  "Durations include probes, verification and refinement; exclude recon and planning."])
    return Response("\n".join(lines), media_type="text/markdown", headers={"Content-Disposition": f'attachment; filename="sentinel-{scan_id}.md"'})


@app.get("/api/live-log")
def live_log(after: int = 0) -> dict:
    """Nhật ký yêu cầu theo thời gian thực của lần quét đang chạy (giao diện hỏi liên tục)."""
    return live_snapshot(after)


@app.post("/api/scans", response_model=ScanResult)
def create_scan(request: ScanRequest) -> ScanResult:
    """Tạo và chạy một lần quét: kiểm phạm vi, chạy Agent, chấm điểm, lưu và trả kết quả.

    Luôn đóng client HTTP trong khối ``finally`` để không rò kết nối. Sau khi quét,
    chấm điểm theo bộ đáp án của lab ghim sẵn khi mục tiêu có ground truth.
    """
    try:
        target = validate_target(str(request.target_url), request.authorized)
    except ScopeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    started = perf_counter()
    agent = None
    live_reset()
    try:
        agent = PentestAgent(target, login=request.login)
        scan_id, pages, findings = agent.run()
    except ScopeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    finally:
        live_done()
        if agent:
            agent.recon.tools.client.close()
    duration_ms = round((perf_counter() - started) * 1000, 2)
    evaluation = evaluate_lab(target, pages, findings)
    request_log = list(getattr(agent.recon.tools, "request_log", [])) if agent else []
    result = ScanResult(scan_id=scan_id, target_url=target, pages=pages, findings=findings, agent_summary=agent.summary, used_deepseek=agent.used_deepseek, duration_ms=duration_ms, evaluation=evaluation, agent_trace=agent.trace, llm_usage=agent.llm_usage, llm_calls=agent.llm_calls, llm_latency_ms=agent.llm_latency_ms, llm_cost_usd=agent.llm_cost_usd, test_timings_ms=agent.test_timings_ms, request_log=request_log, autonomy=agent.autonomy)
    scan_repository.save(result)
    return result
