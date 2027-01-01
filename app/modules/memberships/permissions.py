"""What each person of a company may see and do. The owner always may do everything."""
from collections.abc import Iterable
from typing import Literal, get_args

from sqlalchemy import and_, or_

from app.modules.memberships.models.membership import CompanyMembership

Permission = Literal["view", "assign", "cancel", "messages", "reviews", "payments", "team_pay", "business", "invite"]
PERMISSIONS: tuple[str, ...] = get_args(Permission)
# A notice only reaches whoever can open what it talks about.
ALERT_PERMISSIONS = {"message": "messages", "review": "reviews", "payout": "payments", "request": "assign"}


def granted(member: CompanyMembership) -> list[str]:
    """Null keeps what the role always had: everything for an administrator, nothing for an evaluator."""
    if member.role == "OWNER" or (member.permissions is None and member.role == "ADMIN"):
        return list(PERMISSIONS)
    return [name for name in PERMISSIONS if name in (member.permissions or [])]


def holds(permission: str):
    """The same rule as `granted`, for a query over memberships."""
    return or_(
        CompanyMembership.role == "OWNER",
        and_(CompanyMembership.role == "ADMIN", CompanyMembership.permissions.is_(None)),
        CompanyMembership.permissions.contains([permission]),
    )


def ordered(names: Iterable[str]) -> list[str]:
    chosen = set(names)
    return [name for name in PERMISSIONS if name in chosen]
