from datetime import datetime, timedelta

from fastapi import HTTPException

MIN_SCHEDULE_LEAD = timedelta(hours=4)


def validate_scheduled_start(starts_at: datetime, at: datetime) -> None:
    if starts_at < at + MIN_SCHEDULE_LEAD:
        raise HTTPException(422, detail={"code": "SCHEDULE_LEAD_REQUIRED"})
