"""What each administrator may open. `areas` is null for somebody with full access."""
import re
from typing import Literal, get_args

Area = Literal["people", "companies", "bookings", "payments", "support", "workshops", "catalog", "messages", "reports", "audit"]
AREAS: frozenset[str] = frozenset(get_args(Area))

# The first match decides and one of its areas is enough. A path that is not listed needs full access.
RULES: tuple[tuple[str, str, frozenset[str]], ...] = tuple((methods, pattern, frozenset(areas.split())) for methods, pattern, areas in (
    ("GET", r"directory/users", "people support"),
    ("*", r"(users|evaluators)/|control/evaluators/", "people"),
    ("*", r"providers/[^/]+/dispatch-profile", "people"),
    ("*", r"providers/[^/]+/simulated-settlements", "payments"),
    ("*", r"(directory/)?companies|control/companies", "companies"),
    ("*", r"control/bookings/[^/]+/refund", "payments"),
    ("GET", r"control/bookings", "bookings payments support"),
    ("*", r"control/bookings", "bookings"),
    ("*", r"control/(cancellations|withdrawals)|checkouts/|inspection-requests/|payment-routing|test-payment|simulated-payments", "payments"),
    ("*", r"booking-support-cases|help-cases|control/reviews", "support"),
    ("*", r"invoices", "payments"),
    ("*", r"workshop", "workshops"),
    ("GET", r"service-types|markets|vehicle-classes", "catalog payments workshops"),
    ("*", r"checkout-policies", "catalog payments"),
    ("*", r"markets|service-types|vehicle-classes", "catalog"),
    ("*", r"control/messages", "messages"),
    ("*", r"control/reports", "reports"),
    ("GET", r"control/audit", "audit"),
))
# Every administrator opens these; their answers are trimmed to the areas of whoever asks.
SHARED = re.compile(r"control/(me|inbox|search|overview)$")


def allowed(method: str, path: str, areas: list[str] | None) -> bool:
    if areas is None:
        return True
    inside = path.partition("/admin/")[2]
    if method == "GET" and SHARED.match(inside):
        return True
    for methods, pattern, wanted in RULES:
        if methods in ("*", method) and re.match(pattern, inside):
            return not wanted.isdisjoint(areas)
    return False
