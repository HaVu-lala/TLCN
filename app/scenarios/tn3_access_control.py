"""[Kịch bản 3 - TN3] A01:2025 Broken Access Control.

Forced-browsing cấp chức năng (BFLA): truy cập các endpoint quản trị bằng phiên
hiện tại. Oracle trong app/access_control.py (check_access_control). BOLA/IDOR được
xác nhận bằng oracle ghim theo lab (app/labs.py), không qua cơ chế hai phiên.
"""
from app.access_control import check_access_control
from app.detectors import DetectorContext, register


@register("A01 broken access control (forced browsing)")
def forced_browsing(ctx: DetectorContext):
    """Forced-browsing các endpoint quản trị bằng phiên hiện tại (A01, cấp chức năng)."""
    return check_access_control(ctx.tools, ctx.pages)
