"""Converge persisted run records when a supervised process cannot finish them."""
import json


def reconcile_execution_result(conn, job, status, now):
    if status not in {"queued", "passed", "failed", "canceled"}:
        return
    payload = job["payload"] if isinstance(job["payload"], dict) else json.loads(job["payload"])
    if job["kind"] in {"basic_run", "automation_run", "buildgraph_run"}:
        run_id = (payload.get("run") or {}).get("id")
        if not run_id:
            return
        row = conn.execute("SELECT payload FROM runtime_tasks WHERE namespace = ? AND id = ?", (job["kind"], run_id)).fetchone()
        if row is None:
            return
        run = json.loads(row["payload"])
        if run.get("status") not in {"queued", "running"}:
            return
        run.update(status=status, finished_at=None if status == "queued" else now)
        if status in {"failed", "canceled"} and job["kind"] == "basic_run":
            run.setdefault("steps", []).append({"name": "execution_recovery", "status": status,
                "detail": job["error"] or "The execution worker stopped before persisting a terminal result"})
        conn.execute("UPDATE runtime_tasks SET payload = ?, updated_at = ? WHERE namespace = ? AND id = ?",
                     (json.dumps(run, ensure_ascii=False), now, job["kind"], run_id))
    elif job["kind"] == "test_case_run" and payload.get("run_id"):
        conn.execute("""UPDATE test_case_runs SET status = ?, finished_at = ?, result_summary = ?
            WHERE id = ? AND status IN ('queued', 'running')""",
            (status, None if status == "queued" else now, job["error"] or "Execution state synchronized with the durable task", payload["run_id"]))
