"""Error types for Bloodflow introspection."""

from __future__ import annotations

__all__ = [
    "IntrospectionError",
    "UnsupportedConnectionError",
    "CatalogReadError",
    "InvalidSchemaError",
    "RenderError",
]


class IntrospectionError(Exception):
    """Base class for every failure raised by :mod:`introspect`."""


class UnsupportedConnectionError(IntrospectionError):
    """The supplied connection is not a SQLite or PostgreSQL connection."""


class CatalogReadError(IntrospectionError):
    """A catalog query failed or returned rows that could not be mapped."""


class InvalidSchemaError(IntrospectionError):
    """An introspected schema violates the introspection contract."""


class RenderError(IntrospectionError):
    """A schema cannot be rendered to DDL with the available catalog data."""
