"""Safe structured application logging."""

from __future__ import annotations

import logging

from research_engine.core.observability import safe_reason


def get_logger(name: str) -> logging.Logger:
    """
    Create a logger that does not emit provider payloads or configuration values.
    param: name: The name of the logger to create.
    return: A configured logger instance.
    """
    logger = logging.getLogger(name)
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    logger.setLevel(logging.INFO)
    return logger


def safe_error_context(reason: str, **context: object) -> dict[str, object]:
    """
    Return stable log fields and an allowlisted failure reason.
    param: reason: The failure reason to be sanitized and included in the log.
    param: context: Additional context to include in the log.
    return: A dictionary containing the sanitized reason and context.
    """
    return {"reason": safe_reason(reason), **context}
