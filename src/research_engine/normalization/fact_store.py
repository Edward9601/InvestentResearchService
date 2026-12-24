"""Database-independent interfaces for normalized SEC facts."""

from __future__ import annotations

from typing import Protocol, TypeVar

QueryT_contra = TypeVar("QueryT_contra", contravariant=True)
ResultT_co = TypeVar("ResultT_co", covariant=True)
WriteT_contra = TypeVar("WriteT_contra", contravariant=True)
WriteResultT_co = TypeVar("WriteResultT_co", covariant=True)


class FactReader(Protocol[QueryT_contra, ResultT_co]):
    """Read fact results without exposing PostgreSQL connections or driver errors."""

    def read(self, query: QueryT_contra) -> ResultT_co:
        """Return results for a domain query, raising service-level read errors."""
        ...


class FactWriter(Protocol[WriteT_contra, WriteResultT_co]):
    """Persist a normalization batch without exposing database implementation details."""

    def write(self, batch: WriteT_contra) -> WriteResultT_co:
        """Persist a domain batch atomically, raising service-level write errors."""
        ...
