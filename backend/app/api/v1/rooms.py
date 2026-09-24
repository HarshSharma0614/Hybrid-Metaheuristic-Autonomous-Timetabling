from app.api.v1._crud import make_crud_router
from app.db.models import Room
from app.schemas.room import RoomCreate, RoomRead

router = make_crud_router(
    prefix="/rooms",
    tags=["rooms"],
    model=Room,
    create_schema=RoomCreate,
    read_schema=RoomRead,
)
