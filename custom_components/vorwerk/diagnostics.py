"""Privacy-safe diagnostics for blocking Vorwerk cloud calls."""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextvars import ContextVar
from hashlib import sha256
from time import monotonic
from typing import Any, TypeVar

from pybotvac.robot import Robot

_T = TypeVar("_T")
_IN_VORWERK_CALL = ContextVar("in_vorwerk_call", default=False)


def _allow_library_log(record: logging.LogRecord) -> bool:
    """Keep pybotvac logging intact outside Vorwerk calls."""
    return not _IN_VORWERK_CALL.get()


# Ancestor logger filters do not apply to propagated records. These are the
# two loggers in pybotvac 0.0.29 that can emit credentials or response bodies.
for _name in ("pybotvac.robot", "pybotvac.account"):
    logging.getLogger(_name).addFilter(_allow_library_log)


def call_pybotvac(call: Callable[..., _T], *args: Any) -> _T:
    """Suppress raw library logs only in the worker executing this call."""
    token = _IN_VORWERK_CALL.set(True)
    try:
        return call(*args)
    finally:
        _IN_VORWERK_CALL.reset(token)


def http_status_from_exception(err: BaseException) -> int | None:
    """Return an HTTP status from an exception chain without exposing its data."""
    current: BaseException | None = err
    seen: set[int] = set()

    while current is not None and id(current) not in seen:
        seen.add(id(current))
        response = getattr(current, "response", None)
        status_code = getattr(response, "status_code", None)
        if isinstance(status_code, int):
            return status_code
        current = current.__cause__ or current.__context__

    return None


def exception_summary(err: BaseException) -> str:
    """Describe a failure without including exception or response contents."""
    status = http_status_from_exception(err)
    return type(err).__name__ + (f", HTTP status {status}" if status is not None else "")


def timed_cloud_call(
    logger: logging.Logger,
    operation: str,
    call: Callable[..., _T],
    *args: Any,
    context: str | None = None,
    failures: set[str] | None = None,
) -> _T:
    """Run a blocking cloud call and log only safe operational metadata."""
    target = f" for {context}" if context else ""
    started_at = monotonic()
    logger.debug("Starting Vorwerk %s%s", operation, target)

    try:
        result = call_pybotvac(call, *args)
    except Exception as err:
        elapsed = monotonic() - started_at
        summary = exception_summary(err)
        repeated = failures is not None and operation in failures

        if not repeated:
            logger.warning(
                "Vorwerk %s%s failed (%s)",
                operation,
                target,
                summary,
            )
        logger.debug(
            "Vorwerk %s%s failed after %.1f seconds (%s)",
            operation,
            target,
            elapsed,
            summary,
        )
        if failures is not None:
            failures.add(operation)
        raise

    if failures is not None:
        failures.discard(operation)
    logger.debug(
        "Finished Vorwerk %s%s in %.1f seconds",
        operation,
        target,
        monotonic() - started_at,
    )
    return result


def robot_log_id(robot: Robot) -> str:
    """Return a stable pseudonym without exposing names or serial characters."""
    digest = sha256(str(robot.serial).encode()).hexdigest()[:12]
    return f"robot-{digest}"


def timed_robot_call(
    logger: logging.Logger,
    robot: Robot,
    operation: str,
    call: Callable[..., _T],
    *args: Any,
    failures: set[str] | None = None,
) -> _T:
    """Run a blocking robot call and log its runtime and outcome."""
    return timed_cloud_call(
        logger,
        operation,
        call,
        *args,
        context=robot_log_id(robot),
        failures=failures,
    )
