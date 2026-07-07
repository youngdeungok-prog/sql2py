"""SQLAlchemy 2.0 기본 모델 정의 / Base models for converted code.

변환된 코드가 참조하는 예시 모델(Employee 등)과 async 엔진 팩토리를 제공한다.
실제 프로젝트에서는 이 파일을 자신의 스키마에 맞게 수정해서 사용한다.
"""

from __future__ import annotations

from datetime import datetime
from typing import AsyncIterator

from sqlalchemy import DateTime, Numeric, String
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

DEFAULT_DATABASE_URL = "postgresql+asyncpg://user:password@localhost:5432/appdb"
NAME_MAX_LENGTH = 100
EMAIL_MAX_LENGTH = 255


class Base(DeclarativeBase):
    """모든 모델의 공통 베이스 / common declarative base."""


class Employee(Base):
    """EMPLOYEES 테이블 매핑 / mapping for the EMPLOYEES table."""

    __tablename__ = "employees"

    emp_id: Mapped[int] = mapped_column(primary_key=True)
    emp_name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH))
    email: Mapped[str | None] = mapped_column(String(EMAIL_MAX_LENGTH))
    salary: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    dept_id: Mapped[int | None] = mapped_column()
    hire_date: Mapped[datetime | None] = mapped_column(DateTime)


class Department(Base):
    """DEPARTMENTS 테이블 매핑 / mapping for the DEPARTMENTS table."""

    __tablename__ = "departments"

    dept_id: Mapped[int] = mapped_column(primary_key=True)
    dept_name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH))
    budget: Mapped[float | None] = mapped_column(Numeric(15, 2))


def create_engine_and_factory(
    database_url: str = DEFAULT_DATABASE_URL,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """비동기 엔진과 세션 팩토리를 생성한다."""
    engine = create_async_engine(database_url, echo=False, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, factory


async def get_session(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """FastAPI 의존성 주입용 세션 제너레이터 / DI-friendly session generator."""
    async with factory() as session:
        yield session
