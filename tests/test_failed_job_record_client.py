"""The client prints and writes the record of a failed job."""

from __future__ import annotations

import pytest

from bellman_matsya import MatsyaClient
from bellman_matsya import cli
from bellman_matsya.client import _folder_texts, _status_sentence
from bellman_matsya.project import latest_recorded_job

JOB_ID = "f" * 32
CODE = "incomplete_model_response"


def _failed_job(*, files: bool = True) -> dict:
    available = (
        {
            "cycle": 1,
            "files": {"household.bl": "first D′\n"},
            "description": "Model M′.\n",
        }
        if files
        else None
    )
    return {
        "id": JOB_ID,
        "state": "failed",
        "error": CODE,
        "session": None,
        "current": False,
        "updated_at": "2026-12-08T00:00:00+00:00",
        "result": {
            "schema": "matsya-model-iteration/7",
            "description": "Prepared model M.\n",
            "status": "failed",
            "reason": CODE,
            "cycles_run": 2,
            "last_cycle": {"files": None, "judging": None, "comparison": None},
            "available_writing": available,
        },
    }


def test_status_sentence_of_a_failed_job_names_its_failure_code_once() -> None:
    job = _failed_job()
    assert (
        _status_sentence(job, job["result"]) == f"The job failed with the code {CODE}."
    )


def test_job_status_of_a_failed_job_names_the_provisional_files_and_their_cycle() -> (
    None
):
    lines = cli._job_lines(_failed_job())

    assert lines[0] == f"failed ({JOB_ID}), no session"
    assert lines[1] == f"The job failed with the code {CODE}."
    assert lines[2] == (
        "The returned declaration files are provisional; the job did not establish convergence."
    )
    assert lines[3] == "Available provisional files from cycle 1: household.bl"
    assert (
        lines[4]
        == f"Write the model folder and its report with: bellman-matsya job files {JOB_ID} <folder>"
    )


def test_job_files_writes_the_prose_report_and_provisional_files_of_a_failed_job(
    monkeypatch, tmp_path
) -> None:
    job = _failed_job()
    client = MatsyaClient("test-token", "http://127.0.0.1:1")
    monkeypatch.setattr(client, "job", lambda _id, view="products": job)
    folder = tmp_path / "model"

    client.job_files(JOB_ID, folder)

    assert (folder / "economics.md").read_text(encoding="utf-8").endswith("Model M′.\n")
    assert (
        folder / "declaration/stages/household/household.bl"
    ).read_text() == "first D′\n"
    report = (folder / "report.md").read_text(encoding="utf-8")
    assert f"The job failed with the code {CODE}." in report
    assert "The returned declaration files are provisional" in report
    assert "iteration 1" in report


def test_failed_job_that_failed_before_writing_files_returns_its_prose_alone() -> None:
    texts = _folder_texts(_failed_job(files=False))

    assert texts["economics.md"].endswith("Prepared model M.\n")
    assert not any(path.startswith("declaration/") for path in texts)
    assert "provisional" not in texts["report.md"]


def test_failed_job_without_a_record_is_printed_as_before() -> None:
    job = _failed_job()
    job.pop("result")

    assert cli._job_lines(job) == [f"Job {JOB_ID}: failed, error {CODE}"]


@pytest.mark.parametrize("record, chosen", [(True, JOB_ID), (False, "earlier")])
def test_a_pull_takes_a_failed_job_by_default_only_if_the_job_holds_a_record(
    monkeypatch, record: bool, chosen: str
) -> None:
    failed = _failed_job()
    if not record:
        failed.pop("result")
    jobs = {
        JOB_ID: failed,
        "earlier": {**_failed_job(), "id": "earlier", "state": "not_converged"},
    }
    client = MatsyaClient("test-token", "http://127.0.0.1:1")
    monkeypatch.setattr(client, "job", lambda job_id: jobs[job_id])
    session = {
        "jobs": [
            {"id": "earlier", "state": "not_converged"},
            {"id": JOB_ID, "state": "failed"},
        ]
    }

    assert latest_recorded_job(client, session)["id"] == chosen
