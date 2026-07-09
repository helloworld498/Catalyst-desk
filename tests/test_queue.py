from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from desk.pipeline.queue import claim, enqueue, fail


def test_two_claimers_never_receive_same_job(conn):
    job_id = enqueue("noop", {})
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, ["worker-a", "worker-b"]))
    claimed = [job for job in results if job is not None]
    assert [job.id for job in claimed] == [job_id]


def test_failure_backoff_dead_path(conn):
    job_id = enqueue("noop", {})
    conn.execute("UPDATE jobs SET max_attempts = 2 WHERE id = %s", (job_id,))
    conn.commit()

    job = claim("worker-a")
    assert job is not None
    fail(job.id, "boom")
    row = conn.execute(
        "SELECT state, attempts, run_after > now() AS future FROM jobs WHERE id = %s",
        (job_id,),
    ).fetchone()
    assert row["state"] == "queued"
    assert row["attempts"] == 1
    assert row["future"] is True

    conn.execute("UPDATE jobs SET run_after = now() WHERE id = %s", (job_id,))
    conn.commit()
    job = claim("worker-a")
    assert job is not None
    fail(job.id, "boom again")
    row = conn.execute(
        "SELECT state, attempts, last_error FROM jobs WHERE id = %s",
        (job_id,),
    ).fetchone()
    assert row["state"] == "dead"
    assert row["attempts"] == 2
    assert row["last_error"] == "boom again"
