from app.api.v1._crud import make_crud_router
from app.db.models import Section
from app.schemas.section import SectionCreate, SectionRead

router = make_crud_router(
    prefix="/sections",
    tags=["sections"],
    model=Section,
    create_schema=SectionCreate,
    read_schema=SectionRead,
)
