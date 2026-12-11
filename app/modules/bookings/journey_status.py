from typing import Literal

JourneyStatus = Literal["assigned", "en_route", "arrived", "in_progress", "completed", "cancelled"]


def journey_status(
    *, inspection_status: str | None, departed: bool, arrived: bool, cancelled: bool = False,
) -> JourneyStatus:
    if cancelled:
        return "cancelled"
    if inspection_status is not None:
        return "completed" if inspection_status == "submitted" else "in_progress"
    if arrived:
        return "arrived"
    return "en_route" if departed else "assigned"
