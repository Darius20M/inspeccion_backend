from fastapi import APIRouter

from app.modules.auth.routers.authentication import auth, me
from app.modules.companies.routers.company import admin, router as companies

router = APIRouter(prefix="/api/v1")
router.include_router(auth)
router.include_router(me)
router.include_router(companies)
router.include_router(admin)
