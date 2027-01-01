from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.bookings.schemas.journey import ChatMessageView
from app.modules.bookings.schemas.support_case import SupportCaseView
from app.modules.companies.schemas.workspace import (
    AlertSettings, CalendarEvaluator, CompanyAlerts, CompanyBalance, CompanyCalendar, CompanyMessageInput, CompanyReport, CompanySupportInput,
    Conversation, DayOffInput, ImageInput, ImageView, PayoutAccountSave, PayoutAccountView, PublicPageInput, PublicPageView, ReviewReplyInput,
    TeamHoursInput, WithdrawalInput, WithdrawalView,
)
from app.modules.companies.schemas.team_pay import CompanySetup, PayInput, PayTerms, SetupInput, TeamPay
from app.modules.companies.services import alerts, chat, export, payouts, planning, public_page, replies, reports, setup, support, team_pay
from app.modules.companies.services.company import company_access

router = APIRouter(tags=["company workspace"], dependencies=[Depends(auth_ip_budget)])
images = APIRouter(tags=["company workspace"])
COMPANY = "/companies/{company_id}"
EVALUATOR = COMPANY + "/evaluators/{evaluator_id}"
CHAT = COMPANY + "/conversations/{booking_id}"
ReportMonth = Annotated[date | None, Query(ge=date(2020, 1, 1), le=date(2100, 1, 1))]


def reading(permission: str | None = None):
    async def check(company_id: UUID, db: Database, identity: CurrentUser) -> UUID:
        await company_access(db, company_id, identity.user.id, manage=True, permission=permission)
        return identity.user.id
    return Annotated[UUID, Depends(check)]


def writing(permission: str | None = None):
    async def check(company_id: UUID, db: Database, identity: CurrentUser) -> UUID:
        actor = await confirm_current_session(db, identity)
        await company_access(db, company_id, actor.id, manage=True, permission=permission)
        return actor.id
    return Annotated[UUID, Depends(check)]


AnyReader, AnyWriter = reading(), writing()
ViewReader, ViewWriter = reading("view"), writing("view")
AssignReader, AssignWriter = reading("assign"), writing("assign")
MessageReader, MessageWriter = reading("messages"), writing("messages")
MoneyReader = reading("payments")
PayReader, PayWriter = reading("team_pay"), writing("team_pay")
BusinessReader, BusinessWriter = reading("business"), writing("business")
ReviewWriter, OwnerWriter = writing("reviews"), writing("owner")


@images.get("/company-images/{image_id}")
async def company_image(image_id: UUID, db: Database):
    # Each picture has its own address, so a new one never shows the old copy.
    return Response(await public_page.image_bytes(db, image_id), media_type="image/jpeg",
                    headers={"Cache-Control": "public, max-age=604800, immutable", "X-Content-Type-Options": "nosniff"})


@router.get(COMPANY + "/public-page", response_model=PublicPageView)
async def read_public_page(company_id: UUID, db: Database, _: BusinessReader):
    return await public_page.public_page(db, company_id)


@router.put(COMPANY + "/public-page", response_model=PublicPageView)
async def save_public_page(company_id: UUID, data: PublicPageInput, db: Database, actor: BusinessWriter):
    await public_page.save_public_page(db, company_id, actor, data)
    return await public_page.public_page(db, company_id)


@router.post(COMPANY + "/images", status_code=201, response_model=ImageView)
async def add_company_image(company_id: UUID, data: ImageInput, db: Database, actor: BusinessWriter):
    await limit(db, "company_image", str(actor), 40, 3600)
    return await public_page.add_image(db, company_id, actor, data)


@router.delete(COMPANY + "/images/{image_id}", status_code=204)
async def remove_company_image(company_id: UUID, image_id: UUID, db: Database, actor: BusinessWriter):
    await public_page.remove_image(db, company_id, actor, image_id)


@router.get(COMPANY + "/balance", response_model=CompanyBalance)
async def read_balance(company_id: UUID, db: Database, _: MoneyReader, before: datetime | None = None):
    if before is not None and before.utcoffset() is None:
        raise HTTPException(422, detail={"code": "INVALID_BALANCE_CURSOR"})
    return await payouts.company_balance(db, company_id, before)


@router.put(COMPANY + "/payout-account", response_model=PayoutAccountView)
async def save_payout_account(company_id: UUID, data: PayoutAccountSave, db: Database, actor: OwnerWriter):
    return await payouts.save_account(db, company_id, actor, data)


@router.post(COMPANY + "/withdrawals", response_model=WithdrawalView)
async def withdraw(company_id: UUID, data: WithdrawalInput, db: Database, actor: OwnerWriter):
    result = await payouts.withdraw(db, company_id, actor, data)
    await alerts.alert_managers(db, company_id, "payout", "company_payout", result.id, exclude=actor)
    return result


@router.get(COMPANY + "/report", response_model=CompanyReport)
async def read_report(company_id: UUID, db: Database, _: MoneyReader, month: ReportMonth = None):
    return await reports.company_report(db, company_id, month)


@router.get(COMPANY + "/report/file")
async def download_report(company_id: UUID, db: Database, actor: MoneyReader, start: date, end: date, kind: Literal["xlsx", "pdf"] = "xlsx",
                          payments: bool = True, fees: bool = True, withdrawals: bool = False):
    await limit(db, "company_report", str(actor), 30, 3600)
    name, currency, sheets = await export.export_sheets(db, company_id, start, end, payments=payments, fees=fees, withdrawals=withdrawals)
    content = (await run_in_threadpool(export.workbook, sheets) if kind == "xlsx"
               else await run_in_threadpool(export.summary_pdf, name, currency, start, end, sheets))
    media = "application/pdf" if kind == "pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return Response(content, media_type=media, headers={
        "Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="chequeao-{start}-a-{end}.{kind}"'})


@router.get(COMPANY + "/calendar", response_model=CompanyCalendar)
async def read_calendar(company_id: UUID, db: Database, _: ViewReader, week: ReportMonth = None):
    return await planning.company_calendar(db, company_id, week)


@router.get(EVALUATOR + "/schedule", response_model=CalendarEvaluator)
async def read_evaluator_schedule(company_id: UUID, evaluator_id: UUID, db: Database, _: ViewReader):
    return await planning.evaluator_plan(db, company_id, evaluator_id)


@router.put(EVALUATOR + "/schedule", response_model=CalendarEvaluator)
async def save_evaluator_schedule(company_id: UUID, evaluator_id: UUID, data: TeamHoursInput, db: Database, actor: AssignWriter):
    await planning.save_hours(db, company_id, evaluator_id, actor, data.hours)
    return await planning.evaluator_plan(db, company_id, evaluator_id)


@router.post(EVALUATOR + "/days-off", status_code=201, response_model=CalendarEvaluator)
async def add_evaluator_day_off(company_id: UUID, evaluator_id: UUID, data: DayOffInput, db: Database, actor: AssignWriter):
    await planning.add_day_off(db, company_id, evaluator_id, actor, data)
    return await planning.evaluator_plan(db, company_id, evaluator_id)


@router.delete(EVALUATOR + "/days-off/{block_id}", response_model=CalendarEvaluator)
async def remove_evaluator_day_off(company_id: UUID, evaluator_id: UUID, block_id: UUID, db: Database, actor: AssignWriter):
    await planning.remove_day_off(db, company_id, evaluator_id, actor, block_id)
    return await planning.evaluator_plan(db, company_id, evaluator_id)


@router.get(COMPANY + "/conversations", response_model=list[Conversation])
async def list_conversations(company_id: UUID, db: Database, _: MessageReader):
    return await chat.conversations(db, company_id)


@router.get(CHAT + "/messages", response_model=list[ChatMessageView])
async def read_conversation(company_id: UUID, booking_id: UUID, db: Database, _: MessageReader):
    return await chat.latest_messages(db, await chat.chat_booking(db, company_id, booking_id))


@router.post(CHAT + "/messages", status_code=201, response_model=ChatMessageView)
async def write_conversation(company_id: UUID, booking_id: UUID, data: CompanyMessageInput, db: Database, actor: MessageWriter):
    await limit(db, "booking_message", str(actor), 30, 60)
    return await chat.send_company_message(db, company_id, booking_id, actor, data)


@router.post(CHAT + "/read", status_code=204)
async def read_conversation_messages(company_id: UUID, booking_id: UUID, db: Database, _: MessageWriter):
    await chat.chat_booking(db, company_id, booking_id)
    await chat.mark_read(db, booking_id)


@router.get(CHAT + "/messages/{message_id}/photo")
async def conversation_photo(company_id: UUID, booking_id: UUID, message_id: UUID, db: Database, _: MessageReader):
    await chat.chat_booking(db, company_id, booking_id)
    return await chat.message_photo(db, booking_id, message_id)


@router.put(COMPANY + "/reviews/{booking_id}/reply", status_code=204)
async def reply_review(company_id: UUID, booking_id: UUID, data: ReviewReplyInput, db: Database, actor: ReviewWriter):
    await replies.reply_review(db, company_id, booking_id, actor, data.reply)


@router.get(COMPANY + "/inspection-requests/{request_id}/support-cases", response_model=list[SupportCaseView])
async def list_support_cases(company_id: UUID, request_id: UUID, db: Database, _: ViewReader):
    return await support.company_cases(db, company_id, request_id)


@router.post(COMPANY + "/inspection-requests/{request_id}/support-cases", status_code=201, response_model=SupportCaseView)
async def open_support_case(company_id: UUID, request_id: UUID, data: CompanySupportInput, db: Database, actor: ViewWriter):
    await limit(db, "company_support", str(actor), 10, 3600)
    return await support.open_case(db, company_id, request_id, actor, data)


@router.get(COMPANY + "/alerts", response_model=CompanyAlerts)
async def read_alerts(company_id: UUID, db: Database, actor: AnyReader):
    return await alerts.company_alerts(db, company_id, actor)


@router.post(COMPANY + "/alerts/read", status_code=204)
async def read_all_alerts(company_id: UUID, db: Database, actor: AnyWriter):
    await alerts.save_settings(db, company_id, actor, read_at=now())


@router.put(COMPANY + "/alert-settings", response_model=AlertSettings)
async def save_alert_settings(company_id: UUID, data: AlertSettings, db: Database, actor: AnyWriter):
    muted = sorted(set(data.muted))
    await alerts.save_settings(db, company_id, actor, muted=muted, daily_email=data.daily_email)
    return AlertSettings(muted=muted, daily_email=data.daily_email)


@router.get(COMPANY + "/team-pay", response_model=TeamPay)
async def read_team_pay(company_id: UUID, db: Database, _: PayReader, month: ReportMonth = None):
    return await team_pay.team_pay(db, company_id, month)


@router.put(EVALUATOR + "/pay-terms", status_code=204)
async def save_pay_terms(company_id: UUID, evaluator_id: UUID, data: PayTerms, db: Database, actor: PayWriter):
    await team_pay.save_terms(db, company_id, evaluator_id, actor, data)


@router.post(EVALUATOR + "/payments", status_code=204)
async def record_team_payment(company_id: UUID, evaluator_id: UUID, data: PayInput, db: Database, actor: PayWriter):
    await team_pay.record_payment(db, company_id, evaluator_id, actor, data)


@router.delete(COMPANY + "/team-payments/{payment_id}", status_code=204)
async def remove_team_payment(company_id: UUID, payment_id: UUID, db: Database, actor: PayWriter):
    await team_pay.remove_payment(db, company_id, payment_id, actor)


@router.get(COMPANY + "/setup", response_model=CompanySetup)
async def read_setup(company_id: UUID, db: Database, _: AnyReader):
    return await setup.company_setup(db, company_id)


@router.put(COMPANY + "/setup", response_model=CompanySetup)
async def save_setup(company_id: UUID, data: SetupInput, db: Database, actor: BusinessWriter):
    await setup.save_setup(db, company_id, actor, data.home_only)
    return await setup.company_setup(db, company_id)
