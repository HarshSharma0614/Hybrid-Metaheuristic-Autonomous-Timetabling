"""
Generic CRUD router factory.

Every scheduling-entity route module (courses.py, rooms.py, instructors.py,
timeslots.py, sections.py, enrollments.py) is a thin wrapper that calls
make_crud_router() with its SQLAlchemy model and Pydantic Create/Read
schemas — the GET list / POST / GET one / PUT / DELETE pattern is
identical for all six, so it lives here once.

Tenant scoping: the do_orm_execute event (app/db/session.py) automatically
injects a WHERE tenant_id = <current tenant> clause on every ORM SELECT
once current_tenant_id is set by get_current_user, so list/get queries
never need a manual tenant filter. On create, tenant_id is stamped
explicitly from the context var since a fresh row has no tenant yet.
"""
import uuid
from typing import Any, Type

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db, require_role
from app.db.session import current_tenant_id

WRITE_ROLES = ["dept_admin", "superadmin"]
READ_ROLES = ["viewer", "dept_admin", "superadmin"]


def make_crud_router(
    *,
    prefix: str,
    tags: list[str],
    model: Type[Any],
    create_schema: Type[BaseModel],
    read_schema: Type[BaseModel],
    id_type: Type = uuid.UUID,
) -> APIRouter:
    router = APIRouter(prefix=prefix, tags=tags)
    entity_name = model.__name__

    @router.get("", response_model=list[read_schema])
    async def list_items(
        skip: int = 0,
        limit: int = 50,
        db: AsyncSession = Depends(get_db),
        _user=Depends(require_role(READ_ROLES)),
    ):
        result = await db.execute(select(model).offset(skip).limit(limit))
        return result.scalars().all()

    @router.post("", response_model=read_schema, status_code=status.HTTP_201_CREATED)
    async def create_item(
        body: create_schema,
        db: AsyncSession = Depends(get_db),
        _user=Depends(require_role(WRITE_ROLES)),
    ):
        tenant_id = current_tenant_id.get()
        extra: dict = {}
        if id_type is uuid.UUID:
            # PK default relies on Postgres' gen_random_uuid(); set it
            # explicitly here (as every other write path in the app does)
            # rather than depend on a DB-side default that plain SQLite
            # (used by the test suite) doesn't provide.
            extra["id"] = uuid.uuid4()
        obj = model(**body.model_dump(), tenant_id=tenant_id, **extra)
        db.add(obj)
        await db.commit()
        await db.refresh(obj)
        return obj

    @router.get("/{item_id}", response_model=read_schema)
    async def get_item(
        item_id: id_type,
        db: AsyncSession = Depends(get_db),
        _user=Depends(require_role(READ_ROLES)),
    ):
        result = await db.execute(select(model).where(model.id == item_id))
        obj = result.scalar_one_or_none()
        if obj is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{entity_name} '{item_id}' not found",
            )
        return obj

    @router.put("/{item_id}", response_model=read_schema)
    async def update_item(
        item_id: id_type,
        body: create_schema,
        db: AsyncSession = Depends(get_db),
        _user=Depends(require_role(WRITE_ROLES)),
    ):
        result = await db.execute(select(model).where(model.id == item_id))
        obj = result.scalar_one_or_none()
        if obj is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{entity_name} '{item_id}' not found",
            )
        for field_name, value in body.model_dump().items():
            setattr(obj, field_name, value)
        await db.commit()
        await db.refresh(obj)
        return obj

    @router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_item(
        item_id: id_type,
        db: AsyncSession = Depends(get_db),
        _user=Depends(require_role(WRITE_ROLES)),
    ):
        result = await db.execute(select(model).where(model.id == item_id))
        obj = result.scalar_one_or_none()
        if obj is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{entity_name} '{item_id}' not found",
            )
        await db.delete(obj)
        await db.commit()
        return None

    return router
