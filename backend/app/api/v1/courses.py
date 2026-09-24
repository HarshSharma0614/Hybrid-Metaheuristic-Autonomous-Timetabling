from app.api.v1._crud import make_crud_router
from app.db.models import Course
from app.schemas.course import CourseCreate, CourseRead

router = make_crud_router(
    prefix="/courses",
    tags=["courses"],
    model=Course,
    create_schema=CourseCreate,
    read_schema=CourseRead,
)
