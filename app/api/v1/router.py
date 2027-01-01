from fastapi import APIRouter

from app.modules.auth.routers.authentication import auth, me
from app.modules.auth.routers.legal import router as legal
from app.modules.auth.routers.social import router as social
from app.modules.availability.routers.availability import router as availability
from app.modules.bookings.routers.booking import router as bookings
from app.modules.bookings.routers.journey import router as journeys
from app.modules.bookings.routers.visit import photos as evaluator_photos, router as visits
from app.modules.bookings.routers.scheduled import router as scheduled_requests
from app.modules.bookings.routers.support_case import router as booking_support
from app.modules.calendar.routers.calendar_block import router as calendar
from app.modules.catalog.routers.service_type import router as catalog
from app.modules.centers.routers.center import router as centers
from app.modules.checkout.routers.checkout import router as checkout
from app.modules.companies.routers.company import admin
from app.modules.companies.routers.company import router as companies
from app.modules.companies.routers.workspace import images as company_images, router as company_workspace
from app.modules.customers.routers.customer import router as customer_space
from app.modules.dispatch.routers.invitation import router as dispatch
from app.modules.eligibility.routers.coverage import router as coverage
from app.modules.inspections.routers.inspection import router as inspections
from app.modules.inspections.routers.rating import router as ratings
from app.modules.inspections.routers.care import router as inspection_care
from app.modules.markets.routers.market import router as markets
from app.modules.notifications.routers.push import router as push_devices
from app.modules.payments.routers.payment import router as payments
from app.modules.payments.routers.cardnet_qa import router as cardnet_qa
from app.modules.payments.routers.cardnet_vault import router as cardnet_vault
from app.modules.payments.routers.paypal_sandbox import router as paypal_sandbox
from app.modules.payments.routers.dlocal_go_sandbox import router as dlocal_go_sandbox
from app.modules.payments.routers.dlocal_cards import router as dlocal_cards
from app.modules.payments.routers.payment_operations import router as payment_operations
from app.modules.platform.booking_actions import router as platform_bookings
from app.modules.platform.messages import router as platform_messages
from app.modules.platform.operations import router as platform_operations
from app.modules.platform.profiles import router as platform_profiles
from app.modules.platform.reports import router as platform_reports
from app.modules.platform.reviews import router as platform_reviews
from app.modules.platform.router import router as platform
from app.modules.platform.withdrawals import router as platform_withdrawals
from app.modules.pricing.routers.rate import router as pricing
from app.modules.proposals.routers.proposal import router as proposals
from app.modules.providers.routers.provider import router as providers
from app.modules.requests.routers.independent import router as independent_requests
from app.modules.requests.routers.inspection_request import (
    router as inspection_requests,
)
from app.modules.rewards.routers.reward import router as rewards
from app.modules.storage.routers.evidence import router as evidence
from app.modules.vehicles.routers.catalog import router as vehicle_catalog
from app.modules.vehicles.routers.vehicle import router as vehicles
from app.modules.workshops.routers.admin import router as workshop_admin
from app.modules.workshops.routers.workshop import images as workshop_images, router as workshops
from app.roles.customer.router import router as customer_workspace
from app.roles.customer.profile import router as customer_profile
from app.roles.evaluator.profile import router as evaluator_profile
from app.roles.evaluator.router import router as evaluator_workspace
from app.roles.evaluator.verification import router as evaluator_verification
from app.roles.evaluator.wallet import router as evaluator_wallet
from app.modules.wallet.routers.wallet import public as wallet_public, router as wallet
from app.roles.evaluator.work import router as evaluator_work

router = APIRouter(prefix="/api/v1")
router.include_router(auth)
router.include_router(me)
router.include_router(legal)
router.include_router(social)
router.include_router(companies)
router.include_router(company_workspace)
router.include_router(company_images)
router.include_router(admin)
router.include_router(platform)
router.include_router(platform_operations)
router.include_router(platform_bookings)
router.include_router(platform_withdrawals)
router.include_router(platform_reviews)
router.include_router(platform_profiles)
router.include_router(platform_messages)
router.include_router(platform_reports)
router.include_router(catalog)
router.include_router(markets)
router.include_router(providers)
router.include_router(centers)
router.include_router(coverage)
router.include_router(availability)
router.include_router(calendar)
router.include_router(pricing)
router.include_router(inspection_requests)
router.include_router(bookings)
router.include_router(booking_support)
router.include_router(journeys)
router.include_router(visits)
router.include_router(evaluator_photos)
router.include_router(scheduled_requests)
router.include_router(independent_requests)
router.include_router(dispatch)
router.include_router(proposals)
router.include_router(inspections)
router.include_router(ratings)
router.include_router(inspection_care)
router.include_router(workshops)
router.include_router(workshop_images)
router.include_router(workshop_admin)
router.include_router(evidence)
router.include_router(checkout)
router.include_router(payments)
router.include_router(cardnet_qa)
router.include_router(cardnet_vault)
router.include_router(paypal_sandbox)
router.include_router(dlocal_go_sandbox)
router.include_router(dlocal_cards)
router.include_router(payment_operations)
router.include_router(vehicles)
router.include_router(vehicle_catalog)
router.include_router(customer_workspace)
router.include_router(customer_profile)
router.include_router(customer_space)
router.include_router(rewards)
router.include_router(wallet)
router.include_router(wallet_public)
router.include_router(push_devices)
router.include_router(evaluator_workspace)
router.include_router(evaluator_profile)
router.include_router(evaluator_verification)
router.include_router(evaluator_wallet)
router.include_router(evaluator_work)
