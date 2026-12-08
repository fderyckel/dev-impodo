from __future__ import annotations

import time
import unittest
from dataclasses import replace
from threading import Event
from types import SimpleNamespace

from impodo.application.odoo_capture_job_service import (
    OdooCaptureJobManager,
    OdooCaptureJobStateError,
)
from impodo.application.workspace.access import WorkspaceAccessContext
from impodo.application.workspace.odoo_capture_jobs import (
    OdooCaptureJobStatus,
    OdooCapturePhase,
    OdooCaptureProgress,
)
from impodo.domain.odoo_source_capture import OdooSourceCaptureCancelled
from impodo.domain.project.foundation import MigrationIdentifierConfusionError
from impodo.domain.shared.access import LOCAL_ACTOR

PROJECT_ID = "10000000-0000-4000-8000-000000000001"
WORKSPACE_ID = "20000000-0000-4000-8000-000000000001"
DATA_VERSION_ID = "30000000-0000-4000-8000-000000000001"
MIGRATION_RUN_ID = "40000000-0000-4000-8000-000000000001"


def _access_context() -> WorkspaceAccessContext:
    return WorkspaceAccessContext(
        project_id=PROJECT_ID,
        workspace_id=WORKSPACE_ID,
        data_version_id=DATA_VERSION_ID,
        migration_run_id=MIGRATION_RUN_ID,
    )


class OdooCaptureJobManagerTests(unittest.TestCase):
    def tearDown(self) -> None:
        self.manager.shutdown()

    def test_rejects_mismatched_access_context_before_queueing(self) -> None:
        self.manager = OdooCaptureJobManager(_Publication())

        with self.assertRaises(MigrationIdentifierConfusionError):
            self.manager.enqueue(
                "50000000-0000-4000-8000-000000000001",
                "Wrong workspace",
                1,
                object(),
                access_context=_access_context(),
                actor=LOCAL_ACTOR,
            )

        self.assertIsNone(self.manager.active(WORKSPACE_ID))

    def test_group_work_serializes_with_ordinary_capture_and_cancels(self) -> None:
        self.manager = OdooCaptureJobManager(_Publication())
        started = Event()

        def group_work(cancellation, progress):
            started.set()
            progress(OdooCaptureProgress(OdooCapturePhase.FINALIZING, 0, 0, 0, 0, 0))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if cancellation():
                    raise OdooSourceCaptureCancelled("cancelled")
                time.sleep(0.005)
            raise AssertionError("Expected cancellation")

        first = self.manager.enqueue_group(WORKSPACE_ID, "Group", group_work, access_context=_access_context())
        self.assertTrue(started.wait(2))
        self.assertTrue(first.group_capture)
        duplicate = self.manager.enqueue_group(WORKSPACE_ID, "Group", group_work, access_context=_access_context())
        self.assertEqual(duplicate.job_id, first.job_id)
        with self.assertRaisesRegex(OdooCaptureJobStateError, "Another capture"):
            self.manager.enqueue(WORKSPACE_ID, "Ordinary", 1, object(), access_context=_access_context(), actor=LOCAL_ACTOR)
        other = replace(_access_context(), workspace_id="50000000-0000-4000-8000-000000000001")
        queued = self.manager.enqueue(other.workspace_id, "Ordinary", 1, object(), access_context=other, actor=LOCAL_ACTOR)
        self.assertEqual(queued.status, OdooCaptureJobStatus.QUEUED)
        self.manager.cancel(WORKSPACE_ID, first.job_id)
        self.assertEqual(_wait_for_terminal(self.manager, WORKSPACE_ID, first.job_id).status, OdooCaptureJobStatus.CANCELLED)
        self.assertEqual(_wait_for_terminal(self.manager, other.workspace_id, queued.job_id).status, OdooCaptureJobStatus.SUCCEEDED)

    def test_reports_stream_counters_and_published_manifest(self) -> None:
        publication = _Publication()
        accepted = []
        self.manager = OdooCaptureJobManager(
            publication,
            accept_publication=lambda workspace_id, result, actor: accepted.append(
                (workspace_id, result.manifest.manifest_id, actor)
            ),
        )

        job = self.manager.enqueue(
            WORKSPACE_ID,
            "Contacts",
            1_000,
            object(),
            access_context=_access_context(),
            actor=LOCAL_ACTOR,
        )
        terminal = _wait_for_terminal(self.manager, job.workspace_id, job.job_id)

        self.assertEqual(terminal.status, OdooCaptureJobStatus.SUCCEEDED)
        self.assertEqual(terminal.completed_rows, 2)
        self.assertEqual(terminal.page_count, 1)
        self.assertEqual(terminal.relationship_check_page_count, 2)
        self.assertEqual(terminal.response_bytes, 102)
        self.assertEqual(terminal.normalized_bytes, 20)
        self.assertEqual(terminal.manifest_id, "manifest-1")
        self.assertEqual(terminal.progress_percent, 100)
        self.assertEqual(
            accepted,
            [(WORKSPACE_ID, "manifest-1", LOCAL_ACTOR)],
        )

    def test_returns_one_active_attempt_and_cancels_at_checkpoint(self) -> None:
        publication = _BlockingPublication()
        self.manager = OdooCaptureJobManager(publication)
        first = self.manager.enqueue(
            WORKSPACE_ID,
            "Contacts",
            1_000,
            object(),
            access_context=_access_context(),
            actor=LOCAL_ACTOR,
        )
        duplicate = self.manager.enqueue(
            WORKSPACE_ID,
            "Contacts",
            1_000,
            object(),
            access_context=_access_context(),
            actor=LOCAL_ACTOR,
        )
        with self.assertRaises(MigrationIdentifierConfusionError):
            self.manager.enqueue(
                WORKSPACE_ID,
                "Contacts",
                1_000,
                object(),
                access_context=replace(
                    _access_context(),
                    migration_run_id="40000000-0000-4000-8000-000000000002",
                ),
                actor=LOCAL_ACTOR,
            )
        self.assertEqual(duplicate.job_id, first.job_id)
        self.assertTrue(publication.started.wait(timeout=1))

        self.manager.cancel(first.workspace_id, first.job_id)
        terminal = _wait_for_terminal(self.manager, first.workspace_id, first.job_id)

        self.assertEqual(terminal.status, OdooCaptureJobStatus.CANCELLED)
        self.assertTrue(terminal.cancel_requested)


class _Publication:
    def publish(self, workspace_id, gateway, *, actor, cancellation, progress):
        progress(
            OdooCaptureProgress(
                phase=OdooCapturePhase.READING,
                completed_rows=2,
                total_rows=1_000,
                page_count=1,
                response_bytes=100,
                normalized_bytes=20,
            )
        )
        progress(
            OdooCaptureProgress(
                phase=OdooCapturePhase.RECHECKING_RELATIONSHIPS,
                completed_rows=2,
                total_rows=1_000,
                page_count=1,
                response_bytes=100,
                normalized_bytes=20,
                relationship_check_page_count=2,
            )
        )
        progress(
            OdooCaptureProgress(
                phase=OdooCapturePhase.PUBLISHING,
                completed_rows=2,
                total_rows=1_000,
                page_count=1,
                response_bytes=102,
                normalized_bytes=20,
            )
        )
        return SimpleNamespace(manifest=SimpleNamespace(manifest_id="manifest-1"))


class _BlockingPublication:
    def __init__(self) -> None:
        self.started = Event()

    def publish(self, workspace_id, gateway, *, actor, cancellation, progress):
        self.started.set()
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            if cancellation():
                raise OdooSourceCaptureCancelled("cancelled")
            time.sleep(0.005)
        raise AssertionError("Expected cancellation")


def _wait_for_terminal(manager, workspace_id: str, job_id: str):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        job = manager.get(workspace_id, job_id)
        if job.terminal:
            return job
        time.sleep(0.01)
    raise AssertionError("Odoo capture job did not finish")


if __name__ == "__main__":
    unittest.main()
