import os
import re
from datetime import datetime, date, timezone
from decimal import Decimal
from typing import Optional, Dict, Any

import psycopg
from sqlalchemy import (
    create_engine,
    Column,
    Integer,
    String,
    Text,
    Boolean,
    Date,
    DateTime,
    Numeric,
    ForeignKey,
    JSON,
    event,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import declarative_base, sessionmaker, Session
from werkzeug.security import generate_password_hash

MasterBase = declarative_base()
YearBase = declarative_base()

DEFAULT_CATEGORIES = [
    ("JUNIOR", "Junior"),
    ("SENIOR1", "Senior 1"),
    ("SENIOR2", "Senior 2"),
    ("TST", "TST"),
]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def sanitize_year_to_dbname(label: str, prefix: str = "momc_") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", label.strip().lower()).strip("_")
    if not cleaned:
        raise ValueError("Invalid contest year label.")
    return f"{prefix}{cleaned}"


# =====================================================================
# Master Database Models (momc_master)
# =====================================================================

class AppUser(MasterBase):
    __tablename__ = "app_user"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(64), unique=True, nullable=False)
    password_hash = Column(String(256), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class ContestYear(MasterBase):
    __tablename__ = "contest_year"

    id = Column(Integer, primary_key=True, autoincrement=True)
    label = Column(String(64), unique=True, nullable=False)
    db_name = Column(String(128), unique=True, nullable=False)
    status = Column(String(32), default="active", nullable=False)  # active | archived
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "db_name": self.db_name,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


# =====================================================================
# Per-Year Database Models (momc_<year>)
# =====================================================================

class Category(YearBase):
    __tablename__ = "category"

    code = Column(String(32), primary_key=True)
    name = Column(String(64), nullable=False)

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "name": self.name}


class Center(YearBase):
    __tablename__ = "center"

    center_code = Column(String(64), primary_key=True)
    center_name = Column(String(160), nullable=False)
    notes = Column(Text, nullable=True)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "center_code": self.center_code,
            "center_name": self.center_name,
            "notes": self.notes or "",
        }


class Student(YearBase):
    __tablename__ = "student"

    student_code = Column(String(64), primary_key=True)
    student_name = Column(String(160), nullable=False)
    category_code = Column(
        String(32),
        ForeignKey("category.code", onupdate="CASCADE", ondelete="RESTRICT"),
        nullable=False,
    )
    registered_center_code = Column(
        String(64),
        ForeignKey("center.center_code", onupdate="CASCADE", ondelete="RESTRICT"),
        nullable=False,
    )
    id_card = Column(String(128), nullable=True)
    dob = Column(Date, nullable=True)

    def to_dict(self, center_map: Optional[Dict[str, str]] = None, category_map: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        return {
            "student_code": self.student_code,
            "student_name": self.student_name,
            "category_code": self.category_code,
            "category_name": category_map.get(self.category_code, self.category_code) if category_map else self.category_code,
            "registered_center_code": self.registered_center_code,
            "registered_center_name": center_map.get(self.registered_center_code, "") if center_map else "",
            "id_card": self.id_card or "",
            "dob": self.dob.isoformat() if isinstance(self.dob, date) else None,
        }


class Exam(YearBase):
    __tablename__ = "exam"

    exam_code = Column(String(64), primary_key=True)
    exam_name = Column(String(160), nullable=False)
    exam_date = Column(Date, nullable=True)
    exam_end_date = Column(Date, nullable=True)
    max_mark = Column(Numeric(10, 2), nullable=False, default=100)
    cutoff_mark = Column(Numeric(10, 2), nullable=True)
    pass_operator = Column(String(4), nullable=False, default=">=")  # >= or >
    pass_confirmed = Column(Boolean, nullable=False, default=False)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    confirmed_by = Column(String(64), nullable=True)
    is_locked = Column(Boolean, nullable=False, default=False)

    def to_dict(self, categories=None, qualifiers=None) -> Dict[str, Any]:
        return {
            "exam_code": self.exam_code,
            "exam_name": self.exam_name,
            "exam_date": self.exam_date.isoformat() if isinstance(self.exam_date, date) else None,
            "exam_end_date": self.exam_end_date.isoformat() if isinstance(self.exam_end_date, date) else None,
            "max_mark": float(self.max_mark) if isinstance(self.max_mark, Decimal) else self.max_mark,
            "cutoff_mark": float(self.cutoff_mark) if isinstance(self.cutoff_mark, Decimal) else self.cutoff_mark,
            "pass_operator": self.pass_operator or ">=",
            "pass_confirmed": bool(self.pass_confirmed),
            "confirmed_at": self.confirmed_at.isoformat() if self.confirmed_at else None,
            "confirmed_by": self.confirmed_by,
            "is_locked": bool(self.is_locked),
            "categories": categories if categories is not None else [],
            "qualifiers": qualifiers if qualifiers is not None else [],
        }


class ExamCategory(YearBase):
    __tablename__ = "exam_category"

    exam_code = Column(
        String(64),
        ForeignKey("exam.exam_code", onupdate="CASCADE", ondelete="CASCADE"),
        primary_key=True,
    )
    category_code = Column(
        String(32),
        ForeignKey("category.code", onupdate="CASCADE", ondelete="RESTRICT"),
        primary_key=True,
    )


class ExamQualifier(YearBase):
    __tablename__ = "exam_qualifier"

    target_exam_code = Column(
        String(64),
        ForeignKey("exam.exam_code", onupdate="CASCADE", ondelete="CASCADE"),
        primary_key=True,
    )
    source_exam_code = Column(
        String(64),
        ForeignKey("exam.exam_code", onupdate="CASCADE", ondelete="RESTRICT"),
        primary_key=True,
    )


class ExamRegistration(YearBase):
    __tablename__ = "exam_registration"

    exam_code = Column(
        String(64),
        ForeignKey("exam.exam_code", onupdate="CASCADE", ondelete="CASCADE"),
        primary_key=True,
    )
    student_code = Column(
        String(64),
        ForeignKey("student.student_code", onupdate="CASCADE", ondelete="RESTRICT"),
        primary_key=True,
    )
    sitting_center_code = Column(
        String(64),
        ForeignKey("center.center_code", onupdate="CASCADE", ondelete="RESTRICT"),
        nullable=False,
    )
    selection_type = Column(String(32), nullable=False, default="qualified")  # qualified | override
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class ExamResult(YearBase):
    __tablename__ = "exam_result"

    exam_code = Column(
        String(64),
        ForeignKey("exam.exam_code", onupdate="CASCADE", ondelete="CASCADE"),
        primary_key=True,
    )
    student_code = Column(
        String(64),
        ForeignKey("student.student_code", onupdate="CASCADE", ondelete="RESTRICT"),
        primary_key=True,
    )
    score = Column(Numeric(10, 2), nullable=True)
    is_pass = Column(Boolean, nullable=True)  # Null until confirmation step runs
    entered_by = Column(String(64), nullable=True)
    entered_at = Column(DateTime(timezone=True), default=utcnow, nullable=True)


class AuditLog(YearBase):
    __tablename__ = "audit_log"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(64), nullable=False)
    action = Column(String(64), nullable=False)
    entity = Column(String(64), nullable=False)
    entity_id = Column(String(128), nullable=False)
    old_value = Column(JSON, nullable=True)
    new_value = Column(JSON, nullable=True)
    ts = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username,
            "action": self.action,
            "entity": self.entity,
            "entity_id": self.entity_id,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "ts": self.ts.isoformat() if self.ts else None,
        }


def record_audit(
    session: Session,
    username: str,
    action: str,
    entity: str,
    entity_id: str,
    old_value: Any = None,
    new_value: Any = None,
) -> None:
    entry = AuditLog(
        username=username or "admin",
        action=action,
        entity=entity,
        entity_id=str(entity_id),
        old_value=old_value,
        new_value=new_value,
        ts=utcnow(),
    )
    session.add(entry)


# =====================================================================
# Multi-Database Manager (PostgreSQL primary + SQLite test/fallback mode)
# =====================================================================

class DatabaseManager:
    def __init__(
        self,
        mode: Optional[str] = None,
        pg_host: Optional[str] = None,
        pg_port: Optional[str] = None,
        pg_user: Optional[str] = None,
        pg_password: Optional[str] = None,
        master_db_name: Optional[str] = None,
        sqlite_dir: Optional[str] = None,
    ):
        self.mode = (mode or os.environ.get("MOMC_DB_MODE", "postgres")).lower()
        self.pg_host = pg_host if pg_host is not None else os.environ.get("PGHOST", "")
        self.pg_port = pg_port if pg_port is not None else os.environ.get("PGPORT", "5432")
        self.pg_user = pg_user if pg_user is not None else os.environ.get("PGUSER", "")
        self.pg_password = pg_password if pg_password is not None else os.environ.get("PGPASSWORD", "")
        self.master_db_name = master_db_name or os.environ.get("MOMC_MASTER_DB", "momc_master")
        self.sqlite_dir = sqlite_dir or os.environ.get(
            "MOMC_SQLITE_DIR",
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"),
        )
        self._engines: Dict[str, Engine] = {}
        self._sessionmakers: Dict[str, sessionmaker] = {}

    def _validate_identifier(self, db_name: str) -> str:
        if not re.match(r"^[a-zA-Z0-9_]+$", db_name):
            raise ValueError(f"Unsafe database name: {db_name}")
        return db_name

    def _build_pg_url(self, db_name: str) -> str:
        self._validate_identifier(db_name)
        auth = ""
        if self.pg_user:
            auth = self.pg_user
            if self.pg_password:
                auth += f":{self.pg_password}"
            auth += "@"
        host_part = ""
        if self.pg_host:
            host_part = f"{self.pg_host}:{self.pg_port}" if self.pg_port else self.pg_host
        return f"postgresql+psycopg://{auth}{host_part}/{db_name}"

    def _ensure_postgres_db_exists(self, db_name: str) -> None:
        self._validate_identifier(db_name)
        conn_kwargs: Dict[str, Any] = {"dbname": "postgres", "autocommit": True}
        if self.pg_host:
            conn_kwargs["host"] = self.pg_host
        if self.pg_port:
            conn_kwargs["port"] = int(self.pg_port)
        if self.pg_user:
            conn_kwargs["user"] = self.pg_user
        if self.pg_password:
            conn_kwargs["password"] = self.pg_password

        with psycopg.connect(**conn_kwargs) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,))
                exists = cur.fetchone() is not None
                if not exists:
                    cur.execute(f'CREATE DATABASE "{db_name}" ENCODING \'UTF8\'')

    def get_engine(self, db_name: str) -> Engine:
        self._validate_identifier(db_name)
        if db_name in self._engines:
            return self._engines[db_name]

        if self.mode == "sqlite":
            os.makedirs(self.sqlite_dir, exist_ok=True)
            db_path = os.path.join(self.sqlite_dir, f"{db_name}.sqlite")
            engine = create_engine(f"sqlite:///{db_path}", future=True)

            @event.listens_for(engine, "connect")
            def _set_sqlite_pragma(dbapi_conn, connection_record):
                cursor = dbapi_conn.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()
        else:
            self._ensure_postgres_db_exists(db_name)
            url = self._build_pg_url(db_name)
            engine = create_engine(url, pool_pre_ping=True, future=True)

        self._engines[db_name] = engine
        self._sessionmakers[db_name] = sessionmaker(bind=engine, expire_on_commit=False, future=True)
        return engine

    def get_session(self, db_name: str) -> Session:
        if db_name not in self._sessionmakers:
            self.get_engine(db_name)
        return self._sessionmakers[db_name]()

    def get_master_session(self) -> Session:
        return self.get_session(self.master_db_name)

    def init_master_db(
        self,
        default_admin_user: str = "admin",
        default_admin_password: str = "momc2026",
        default_year_label: str = "2026-2027",
    ) -> None:
        engine = self.get_engine(self.master_db_name)
        MasterBase.metadata.create_all(engine)

        with self.get_master_session() as session:
            existing_user = session.execute(
                select(AppUser).where(AppUser.username == default_admin_user)
            ).scalar_one_or_none()
            if not existing_user:
                session.add(
                    AppUser(
                        username=default_admin_user,
                        password_hash=generate_password_hash(default_admin_password),
                    )
                )

            existing_years = session.execute(select(ContestYear)).scalars().all()
            if not existing_years:
                db_name = sanitize_year_to_dbname(default_year_label)
                year_row = ContestYear(
                    label=default_year_label,
                    db_name=db_name,
                    status="active",
                )
                session.add(year_row)
                session.commit()
                self.init_year_db(db_name)
            else:
                session.commit()
                for yr in existing_years:
                    self.init_year_db(yr.db_name)

    def init_year_db(self, db_name: str, clone_centers_from_db: Optional[str] = None) -> None:
        engine = self.get_engine(db_name)
        YearBase.metadata.create_all(engine)

        with self.get_session(db_name) as session:
            for code, name in DEFAULT_CATEGORIES:
                existing = session.get(Category, code)
                if not existing:
                    session.add(Category(code=code, name=name))
            session.commit()

            if clone_centers_from_db:
                with self.get_session(clone_centers_from_db) as src_session:
                    src_centers = src_session.execute(select(Center)).scalars().all()
                    for c in src_centers:
                        if not session.get(Center, c.center_code):
                            session.add(
                                Center(
                                    center_code=c.center_code,
                                    center_name=c.center_name,
                                    notes=c.notes,
                                )
                            )
                    session.commit()
