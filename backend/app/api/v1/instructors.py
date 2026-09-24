from app.api.v1._crud import make_crud_router
from app.db.models import Instructor
from app.schemas.instructor import InstructorCreate, InstructorRead

router = make_crud_router(
    prefix="/instructors",
    tags=["instructors"],
    model=Instructor,
    create_schema=InstructorCreate,
    read_schema=InstructorRead,
)
