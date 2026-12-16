"""Typed domain exceptions mapped deterministically to HTTP status codes in FastAPI routers."""

from __future__ import annotations

from typing import NoReturn

from fastapi import HTTPException


class DomainError(ValueError):
    """Base domain error (inherits ValueError for backwards compatibility with callers/tests)."""

    http_status_code: int = 400


class NotFoundError(DomainError):
    """Requested domain entity does not exist."""

    http_status_code: int = 404


class ConflictError(DomainError):
    """Operation violates current state-machine invariants or R5 capacity constraints."""

    http_status_code: int = 409


class DomainValidationError(DomainError):
    """Invalid input parameters or business validation failure."""

    http_status_code: int = 400


def raise_http_for_domain_error(exc: DomainError) -> NoReturn:
    """Translate any typed DomainError into its exact HTTPException status code."""
    raise HTTPException(status_code=exc.http_status_code, detail=str(exc)) from exc
