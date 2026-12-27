from __future__ import annotations


class CommerceError(Exception):
    """A refusal from the commerce layer. `code` is a stable machine-readable string that the REST
    API, the MCP server, the agent and the tests all key off."""

    http_status = 400

    def __init__(self, code: str, message: str, http_status: int | None = None, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details
        if http_status is not None:
            self.http_status = http_status

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}

    def __str__(self) -> str:  # what MCP clients / the LLM see
        return f"{self.code}: {self.message}"


class GuardrailViolation(CommerceError):
    """Safety refusals: allergen, diet, closed restaurant, budget/high-value, confirmation."""

    http_status = 422


class NotFound(CommerceError):
    http_status = 404
