"""Chấm điểm theo kịch bản cho các môi trường lab Sentinel đã nhận diện (không phải URL bất kỳ).

So khớp phát hiện của Agent với "ground truth" khai báo trong docs/ground_truth.json để
tính độ phủ phát hiện (Recall) trong phạm vi các kịch bản đã ghim của từng lab Docker
(:func:`evaluate_lab`). Vì các lab chỉ có ca dương (không kèm tập ca âm chuẩn hóa) nên
Precision/F1/FPR không được tính như một phép đo tổng quát.
"""
from urllib.parse import urlparse
import json
from pathlib import Path

MANIFEST = json.loads((Path(__file__).resolve().parents[1] / "docs" / "ground_truth.json").read_text(encoding="utf-8"))


def _under_route(path: str, route: str) -> bool:
    """True khi path chính là route hoặc nằm dưới route, không tính route anh em cùng tiền tố."""
    path, route = path.rstrip("/"), route.rstrip("/")
    return path == route or path.startswith(route + "/")


def _matches_route(url: str, route: str) -> bool:
    """True khi URL khớp route; route SPA (có '#') so khớp cả phần fragment."""
    parsed = urlparse(url)
    if "#" not in route:
        return _under_route(parsed.path, route)
    # Route SPA như /#/search nằm trong fragment, mà parsed.path bỏ đi.
    return _under_route(f"{parsed.path or '/'}#{parsed.fragment.split('?')[0]}", route)


def metrics(tp: int, fp: int, fn: int, tn: int) -> dict:
    """Tính các chỉ số từ 4 số đếm: precision, recall, F1 và tỉ lệ báo động giả (FPR)."""
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {
        "true_positive": tp, "false_positive": fp, "false_negative": fn, "true_negative": tn,
        "precision": round(precision, 4), "recall": round(recall, 4),
        "f1_score": round(2 * precision * recall / (precision + recall), 4) if precision + recall else 0.0,
        "fpr_available": bool(fp + tn), "false_positive_rate": round(fp / (fp + tn), 4) if fp + tn else None,
    }


def evaluate_lab(target: str, pages: list[dict], findings: list) -> dict:
    """Chấm điểm cho lab Docker ghim sẵn, dùng oracle route/parameter khai báo tường minh.

    Một kịch bản tính TP khi có ít nhất một phát hiện khớp cả category lẫn tiền tố route
    (và parameter). Phát hiện chưa khớp được báo riêng và KHÔNG tính là FP, vì việc một
    route không có oracle không chứng minh route đó an toàn.
    """
    page_labs = {p.get("lab") for p in pages if p.get("lab")}
    page_fixture_ids = {p.get("fixture_id") for p in pages if p.get("fixture_id")}
    fixture = next(
        (f for f in MANIFEST["fixtures"]
         if f.get("ground_truth_available") and f.get("scenarios")
         and (f.get("fixture_id") in page_fixture_ids or f.get("name") in page_labs)),
        None,
    )
    if not fixture:
        return {"ground_truth_available": False, "fpr_available": False}
    scenarios = []
    matched = set()
    for scenario in fixture["scenarios"]:
        route = scenario["route"].split("{")[0]
        hits = [i for i, f in enumerate(findings)
                if f.category in scenario.get("accepted_categories", [scenario["category"]])
                and _matches_route(f.url, route)
                and f.parameter == scenario["parameter"]]
        matched.update(hits)
        scenarios.append({"id": scenario["id"], "category": scenario["category"],
                          "expected_positive": True, "detected": bool(hits),
                          "outcome": "TP" if hits else "FN"})
    outcomes = [s["outcome"] for s in scenarios]
    unexpected = len(set(range(len(findings))) - matched)
    result = metrics(outcomes.count("TP"), 0, outcomes.count("FN"), 0)
    # Các lab này không có oracle cho route không-lỗ, nên FPR để trống (không tính được).
    result["fpr_available"] = False
    result["false_positive_rate"] = None
    return {**result, "ground_truth_available": True, "fixture_id": fixture.get("fixture_id"),
            "manifest_version": MANIFEST["version"], "expected_findings": len(fixture["scenarios"]),
            "scenarios": scenarios, "unmatched_findings": unexpected,
            "measurement_unit": "category + route prefix + parameter; duplicate evidence counts once",
            "note": "Precision/Recall cover only the pinned, oracle-backed scenarios listed here."}
