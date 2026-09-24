from app.api.v1._crud import make_crud_router
from app.db.models import TimeSlot
from app.schemas.timeslot import TimeSlotCreate, TimeSlotRead

router = make_crud_router(
    prefix="/timeslots",
    tags=["timeslots"],
    model=TimeSlot,
    create_schema=TimeSlotCreate,
    read_schema=TimeSlotRead,
    id_type=int,
)
