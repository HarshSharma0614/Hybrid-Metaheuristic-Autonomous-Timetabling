from fastapi import APIRouter

from app.api.v1.auth import router as auth_router
from app.api.v1.admin import router as admin_router
from app.api.v1.courses import router as courses_router
from app.api.v1.rooms import router as rooms_router
from app.api.v1.instructors import router as instructors_router
from app.api.v1.timeslots import router as timeslots_router
from app.api.v1.sections import router as sections_router
from app.api.v1.enrollments import router as enrollments_router
from app.api.v1.import_ import router as import_router
from app.api.v1.validate import router as validate_router
from app.api.v1.jobs import router as jobs_router
from app.api.v1.schedules import router as schedules_router
from app.api.v1.export_ import router as export_router
from app.api.v1.audit import router as audit_router
from app.api.v1.benchmarks import router as benchmarks_router
from app.api.v1.analytics import router as analytics_router

router = APIRouter()

# Keep /ping for backwards-compatibility (test_health.py pings /health, not /ping,
# so this is safe to keep or drop — we keep it)
@router.get("/ping")
async def ping():
    return {"ping": "pong"}

router.include_router(auth_router)
router.include_router(admin_router)
router.include_router(courses_router)
router.include_router(rooms_router)
router.include_router(instructors_router)
router.include_router(timeslots_router)
router.include_router(sections_router)
router.include_router(enrollments_router)
router.include_router(import_router)
router.include_router(validate_router)
router.include_router(jobs_router)
router.include_router(schedules_router)
router.include_router(export_router)
router.include_router(audit_router)
router.include_router(benchmarks_router)
router.include_router(analytics_router)
