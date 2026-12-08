"""Bounded, session-owned company-group jobs.

Matching, preparation and approval never write Odoo. An explicitly admitted
native load uses the same queue; the shared dispatcher owns its durable
journal and independent verification. Recovery only verifies those journals.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from threading import Event, RLock
from time import monotonic
from typing import TYPE_CHECKING

from impodo.application.shared.serial_job_runner import SerialJobRunner
from impodo.domain.project.foundation import MigrationConflictError, require_uuid

if TYPE_CHECKING:
    from .company_destination_review import CompanyDestinationReviewKey


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupReviewJob:
    operation_id: str
    owner: CompanyDestinationReviewKey
    request_hash: str
    phase: str = "matching"
    status: str = "QUEUED"
    completed_at: float | None = None


class CompanyGroupReviewJobManager:
    """Allow one active job per workspace; exact repeats reuse their existing receipt."""

    def __init__(self) -> None:
        self._runner = SerialJobRunner(worker_name="impodo-company-group-review")
        self._lock = RLock()
        self._stopping = Event()
        self._jobs: dict[str, CompanyGroupReviewJob] = {}

    def get(
        self, operation_id: str, owner: CompanyDestinationReviewKey
    ) -> CompanyGroupReviewJob | None:
        with self._lock:
            job = self._jobs.get(operation_id)
            return job if job is not None and job.owner == owner else None

    def active(self, owner: CompanyDestinationReviewKey) -> CompanyGroupReviewJob | None:
        """Resume only the active progress owned by this exact browser session."""
        with self._lock:
            return next(
                (job for job in self._jobs.values() if job.owner == owner and job.completed_at is None),
                None,
            )

    def submit(
        self,
        *,
        operation_id: str,
        owner: CompanyDestinationReviewKey,
        request_hash: str,
        execute: Callable[[Callable[[], bool]], None],
        phase: str = "matching",
    ) -> CompanyGroupReviewJob:
        require_uuid(operation_id, "operation_id")
        if phase not in {"matching", "keep", "prepare", "preflight", "approve", "execute", "recover"}:
            raise ValueError("Unknown company group job action")
        with self._lock:
            existing = self._jobs.get(operation_id)
            if existing is not None:
                if existing.owner != owner or existing.request_hash != request_hash or existing.phase != phase:
                    raise MigrationConflictError(
                        "The company review request meaning changed"
                    )
                return existing
            self._jobs = {
                key: job
                for key, job in self._jobs.items()
                if job.completed_at is None or monotonic() - job.completed_at < 900
            }
            if (
                self._stopping.is_set()
                or len(self._jobs) >= 32
                or any(
                    job.completed_at is None
                    and job.owner.workspace_id == owner.workspace_id
                    for job in self._jobs.values()
                )
            ):
                raise MigrationConflictError(
                    "A company review is already running or the queue is full"
                )
            job = CompanyGroupReviewJob(operation_id, owner, request_hash, phase=phase)
            self._jobs[operation_id] = job

            def run() -> None:
                with self._lock:
                    self._jobs[operation_id] = replace(job, status="RUNNING")
                try:
                    execute(self._stopping.is_set)
                except Exception as error:  # noqa: BLE001 - background trust boundary
                    logging.getLogger(__name__).warning(
                        "Company group job failed",
                        extra={"exception_class": type(error).__name__, "phase": phase},
                    )
                    finish("FAILED")
                else:
                    finish("SUCCEEDED")

            def finish(status: str) -> None:
                with self._lock:
                    self._jobs[operation_id] = replace(
                        job, status=status, completed_at=monotonic()
                    )

            try:
                self._runner.submit(
                    operation_id, run, discard=lambda: finish("CANCELLED")
                )
            except Exception:
                self._jobs.pop(operation_id, None)
                raise
            return job

    def shutdown(self) -> None:
        self._stopping.set()
        self._runner.shutdown()
