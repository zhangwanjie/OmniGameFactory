from sqlalchemy import JSON, Integer, String, UniqueConstraint, DDL, event
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class DesignSeries(Base):
    __tablename__ = 'game_design_series'
    id: Mapped[str] = mapped_column(String(60), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    latest_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class DesignVersion(Base):
    __tablename__ = 'game_design_versions'
    __table_args__ = (UniqueConstraint('design_id', 'version'),)
    id: Mapped[str] = mapped_column(String(90), primary_key=True)
    design_id: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    document: Mapped[dict] = mapped_column(JSON, nullable=False)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    layout_receipt: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    compatibility_receipt: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    preview_binding: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class FrozenGameDesign(Base):
    __tablename__ = 'frozen_game_designs'
    id: Mapped[str] = mapped_column(String(90), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)


def immutable(*args):
    raise ValueError('Frozen Game Design is append-only')


event.listen(FrozenGameDesign, 'before_update', immutable)
event.listen(FrozenGameDesign, 'before_delete', immutable)
# SQLite enforcement also protects direct UPDATE/DELETE, not just ORM methods.
for verb in ['UPDATE', 'DELETE']:
    event.listen(FrozenGameDesign.__table__, 'after_create', DDL(
        f"CREATE TRIGGER frozen_game_designs_no_{verb.lower()} BEFORE {verb} ON frozen_game_designs "
        "BEGIN SELECT RAISE(ABORT, 'Frozen Game Design is append-only'); END"
    ).execute_if(dialect='sqlite'))
