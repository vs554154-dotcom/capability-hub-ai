"""Domain errors.

Services raise these instead of HTTP exceptions, so business logic carries no
knowledge of HTTP. `main.py` maps every DomainError to the same `{"error": message}`
JSON body the frontend already reads for HTTP errors.
"""
from __future__ import annotations


class DomainError(Exception):
    status_code = 400
    # More fields for the JSON answer, besides "error".
    extra: dict = {}

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class Invalid(DomainError):
    """The request is well-formed but asks for something the rules do not allow."""
    status_code = 400


class NotFound(DomainError):
    status_code = 404


class Unauthorized(DomainError):
    """A credential was given and it is not right."""
    status_code = 401


class Forbidden(DomainError):
    """The signed-in person may not do this."""
    status_code = 403


class NeedsOverride(DomainError):
    """A rule of the workflow says not yet; a manager may go ahead by giving a reason.
    The answer says so, so the screen can ask for one."""
    status_code = 409
    extra = {"canOverride": True}
