from app.api.v1._crud import make_crud_router
from app.db.models import Enrollment
from app.schemas.enrollment import EnrollmentCreate, EnrollmentRead

router = make_crud_router(
    prefix="/enrollments",
    tags=["enrollments"],
    model=Enrollment,
    create_schema=EnrollmentCreate,
    read_schema=EnrollmentRead,
)
