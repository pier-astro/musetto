"""Select a staged observation, submit it once, and inspect it after a restart."""

from collections import Counter
from dataclasses import asdict, dataclass, field, replace
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .archive import query
from .bundle import prepare_bundle
from .jobs import status as scheduler_status
from .runs import (HTCondor, SSH, NoMatchingRun, ReductionPlan, _ssh, _staged_handoff, _validate_handoff_identity,
                   prepare_reduction, run as run_job)


def _store():
    return Path(os.environ.get("MUSETTO_WORKFLOW_DIR", Path(__file__).resolve().parents[2] / ".local/workflow"))


def _cluster(profile):
    config = profile["cluster"].copy()
    config["scheduler"] = HTCondor(**config["scheduler"])
    return SSH(**config)


def search(*, target, snapshot=None):
    """List observation blocks and nominal OBJECT and SKY times for a target.

    Parameters
    ----------
    target : str
        Target name sent to ESO.
    snapshot : path-like, optional
        Previously saved query table in pandas table JSON format.

    Returns
    -------
    pandas.DataFrame
        Exposure counts and seconds grouped by programme, mode and OB.
    """
    import pandas as pd
    if snapshot is None:
        files = query(name=target)
    else:
        files = pd.read_json(snapshot, orient="table")
        names = files["target"].str.upper().str.replace(r"\s+", "", regex=True)
        files = files[names.eq("".join(target.upper().split()))]
    files = files.drop_duplicates("dataset_id")
    keys = ["program_id", "mode", "ob_id"]
    groups = files.groupby([*keys, "type"])["exposure_s"]
    observations = groups.agg(exposures="size", seconds=lambda s: s.sum(min_count=len(s))).unstack("type")
    by_ob = files.groupby(keys)
    observations.insert(0, "first_utc", by_ob["date_obs"].min())
    observations.insert(0, "target", by_ob["target"].first())
    return observations


@dataclass
class Plan:
    """Show the observer the approved selection and execution destination."""

    ob_id: int
    objects: int
    sky: int
    destination: str
    run_id: str
    registered_run: str | None
    profile: dict = field(repr=False)
    manifest_sha256: str = field(repr=False)
    request_sha256: str = field(repr=False)

    def __repr__(self):
        previous = self.registered_run or "none"
        return (f"OB {self.ob_id} · {self.objects} OBJECT + {self.sky} SKY · combined cube\n"
                f"Destination: {self.destination}\nRegistered run: {previous}")


def prepare(*, observations, ob_id, execution=None):
    """Select a staged combined cube and allocate a run ID for this approval.

    Parameters
    ----------
    observations : pandas.DataFrame
        Observation groups returned by search.
    ob_id : int
        Observation block with a local staged profile.
    execution : SSH, optional
        Override the site destination and resources for these staged inputs.

    Returns
    -------
    Plan
        Selection and cluster destination for inspection before submission.
    """
    profile = json.loads((_store() / f"{ob_id}.json").read_text())
    if execution is not None:
        profile["cluster"] = asdict(execution)
    manifest_bytes = Path(profile["manifest"]).read_bytes()
    inventory = json.loads(manifest_bytes)
    key = (inventory["programme"], inventory["mode"], ob_id)
    if inventory["ob_id"] != ob_id or key not in observations.index:
        raise ValueError("The displayed selection and staged OB must match")
    rows = inventory["files"]
    manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
    request_hash = hashlib.sha256(Path(profile["request"]).read_bytes()).hexdigest()
    previous = _latest(ob_id, profile, manifest_hash, request_hash)
    if previous is None and profile.get("receipt") and profile.get("receipt_request_sha256") == request_hash:
        handoff = json.loads(Path(profile["receipt"]).read_text())
        if handoff.get("manifest_sha256") == manifest_hash:
            previous = handoff["condor_job_id"]
    return Plan(ob_id, sum(r["category"] == "OBJECT" for r in rows),
                sum(r["category"] == "SKY" for r in rows), f'{profile["cluster"]["host"]}:{profile["cluster"]["work_dir"]}',
                f"ob{ob_id}-{uuid4().hex[:12]}", previous, profile, manifest_hash, request_hash)


def _record_path(run_id):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
        raise ValueError("Invalid run ID")
    return _store() / "runs" / f"{run_id}.json"


def _latest(ob_id, profile, manifest_hash, request_hash):
    records = (_store() / "runs").glob(f"ob{ob_id}-*.json")
    for path in sorted(records, key=lambda p: p.stat().st_mtime_ns, reverse=True):
        if path.stem.endswith((".evidence", ".answer")):
            continue
        record = json.loads(path.read_text())
        old = record["profile"]
        if (old["cluster"] == profile["cluster"] and old["center_deg"] == profile["center_deg"]
                and old["dataset_root"] == profile["dataset_root"] and record["sha256"] == manifest_hash
                and record.get("request_sha256") == request_hash):
            return path.stem
    return None


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(data, f)
    Path(f.name).replace(path)


def _selection(record):
    profile = record["profile"]
    if hashlib.sha256(Path(profile["manifest"]).read_bytes()).hexdigest() != record["sha256"]:
        raise ValueError("The approved staged manifest changed")
    return prepare_reduction(manifest=profile["manifest"], ob_id=record["ob_id"],
                             product="combined_cube", job_dir=record["job_dir"])


def run(*, plan, reopen=True):
    """Submit asynchronously or reopen the matching registered reduction.

    Parameters
    ----------
    plan : Plan
        Approved staged observation block.
    reopen : bool, optional
        Default True reuses an existing handoff. False requests a fresh
        reduction once for this plan. Repeated calls use the same run ID.

    Returns
    -------
    dict
        Stable run ID, scheduler ID, action and current state.
    """
    store = _store()
    with (store / f".{plan.ob_id}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _run(plan, reopen)


def _run(plan, reopen):
    profile = plan.profile
    cluster = _cluster(profile)
    path = _record_path(plan.run_id)
    if not path.exists() and reopen:
        previous = _latest(plan.ob_id, profile, plan.manifest_sha256, plan.request_sha256)
        if previous is not None:
            plan = replace(plan, run_id=previous)
            path = _record_path(previous)
    if path.exists():
        record = json.loads(path.read_text())
        if record.get("job_id"):
            return status(run_id=plan.run_id, show_qa=False)
    else:
        record = dict(profile=profile, ob_id=plan.ob_id, reopen=reopen,
                      sha256=plan.manifest_sha256, request_sha256=plan.request_sha256,
                      job_dir=f"{cluster.work_dir}/{plan.run_id}")
        _save(path, record)
    if hashlib.sha256(Path(profile["request"]).read_bytes()).hexdigest() != plan.request_sha256:
        raise ValueError("The approved EDPS request changed")
    selection = _selection(record)
    record["object_ids"] = selection.object_ids
    _save(path, record)
    result = None
    if (record["reopen"] and profile.get("receipt")
            and profile.get("receipt_request_sha256") == plan.request_sha256):
        try:
            result = run_job(plan=replace(selection, receipts=(Path(profile["receipt"]),), job_dir=None),
                             execution=cluster)
        except NoMatchingRun:
            pass
    if result is None:
        prepare_bundle(plan=selection, execution=cluster, request=profile["request"],
                       dataset_root=profile["dataset_root"], center_deg=profile["center_deg"])
        result = run_job(plan=selection, execution=cluster)
    record.update(job_id=result.job_id, retained=result.cube_path and vars(result))
    _save(path, record)
    return dict(run_id=plan.run_id, job_id=result.job_id, action=result.action, status=result.status)


_STEP_ORDER = ("preprocess_sky", "preprocess_science", "sky", "object",
               "source_detection", "alignment", "object_combination")

_INSPECT_REMOTE = """
import json, pathlib, sys
mode, job_str, *sched = sys.argv[1:]
job = pathlib.Path(job_str) if job_str else None
out = {"logs": [], "json": {}, "errors": {}, "tails": {}, "existing": [], "qa_exists": False}
names = ("handoff.json", "alignment-decision.json", "alignment-products.json")
if mode == "failure":
    names = (*names, "preview.json", "submission.json", "statuses.json", "jobs.json")
if job and job.is_dir():
    for name in names:
        p = job / name
        if p.is_file():
            try:
                out["json"][name] = json.loads(p.read_text())
            except (OSError, ValueError) as exc:
                out["errors"][name] = str(exc)
    out["qa_exists"] = (job / "combined-qa/qa.json").is_file()
    if mode == "alignment":
        cands = {x for doc in out["json"].values() if isinstance(doc, dict)
                 for k in ("cube_paths", "offset_table", "report_figure", "figure")
                 for x in (doc.get(k) if isinstance(doc.get(k), list) else [doc.get(k)]) if isinstance(x, str)}
        out["existing"] = [x for x in sorted(cands) if pathlib.Path(x).is_file() and pathlib.Path(x).stat().st_size > 0]
    else:
        cands = [job / "server-console.log", job / "alignment/esorex.log"]
        native = job / "native-logs"
        if native.is_dir():
            for pat in ("*/esorex.stderr", "*/esorex.log", "*/esorex.stdout"):
                cands.extend(p for p in sorted(native.glob(pat)) if p.name != "esorex.stderr" or p.stat().st_size > 0)
        cands.extend(pathlib.Path(p) for p in sched if p)
        seen = set()
        for p in cands:
            s = str(p)
            if s not in seen and p.is_file():
                seen.add(s)
                out["logs"].append(s)
                if p.name.endswith((".err", ".out", "server-console.log", "esorex.stderr", "esorex.log")):
                    try:
                        txt = p.read_bytes()[-6144:].decode("utf-8", errors="replace")
                        if txt:
                            out["tails"][s] = txt
                    except OSError:
                        pass
print(json.dumps(out))
"""


def _clean_stderr_error(text):
    if not text:
        return None
    filtered, skipping = [], False
    for line in (ln.rstrip() for ln in text.splitlines() if ln.strip()):
        if line.startswith("WARNING:") or "FITSFixedWarning" in line or "VerifyWarning" in line:
            skipping = True
            continue
        if skipping and line.startswith((" ", "\t", "'")):
            continue
        skipping = False
        filtered.append(line)
    if not filtered:
        return None
    if any(line.startswith("Traceback (most recent call last):") for line in filtered):
        for line in reversed(filtered):
            if not line.startswith((" ", "\t", "File ")):
                return line.strip()
    return filtered[-1].strip()


def _classify_failure(scheduler, remote):
    """Classify an execution failure from saved scheduler and worker evidence."""
    jsons = (remote or {}).get("json") or {}
    tails = (remote or {}).get("tails") or {}
    submission = jsons.get("submission.json") or {}
    jobs_detail = jsons.get("jobs.json") or {}
    task_by_id, recipe_by_id = {}, {}
    for item in submission.get("jobs") or ():
        if jid := item.get("job_id"):
            if item.get("task_name"):
                task_by_id[jid] = item["task_name"]
            if item.get("command"):
                recipe_by_id[jid] = item["command"]
    for jid, detail in jobs_detail.items():
        cfg = (detail or {}).get("configuration") or {}
        if cfg.get("task_name"):
            task_by_id.setdefault(jid, cfg["task_name"])
        if cfg.get("command"):
            recipe_by_id.setdefault(jid, cfg["command"])

    states_by_id = dict(jsons.get("statuses.json") or {})
    for jid, detail in jobs_detail.items():
        if isinstance(detail, dict) and detail.get("status"):
            states_by_id.setdefault(jid, detail["status"])

    completed = dict(Counter(task_by_id.get(jid, jid) for jid, st in states_by_id.items() if st == "COMPLETED"))
    last_step = "cube_qa" if (remote or {}).get("qa_exists") else None
    if last_step is None:
        for step in _STEP_ORDER:
            if completed.get(step):
                last_step = step
        if last_step is None:
            if "submission.json" in jsons:
                last_step = "submit_workflow"
            elif "preview.json" in jsons:
                last_step = "organize"
            elif any("EDPS_VERSION" in t for p, t in tails.items() if p.endswith(".out")):
                last_step = "edps_startup"

    stderr_tail = tails.get(scheduler.get("stderr") or "") or next(
        (t for p, t in tails.items() if p.endswith(".err")), None)
    server_tail = next((t for p, t in tails.items() if p.endswith("server-console.log")), None)
    failed_ids = [jid for jid, st in states_by_id.items() if st == "FAILED"]
    stderr_error = _clean_stderr_error(stderr_tail)
    server_lines = [ln.strip() for ln in (server_tail or "").splitlines()
                    if any(tok in ln for tok in ("ERROR", "ValidationError", "Exception", "500 Internal Server Error"))]
    server_error = server_lines[-1] if server_lines else None
    esorex_error = None
    for path, text in tails.items():
        if failed_ids and not any(jid in path for jid in failed_ids):
            continue
        if path.endswith("esorex.stderr") and (cleaned := _clean_stderr_error(text)):
            esorex_error = cleaned
            break
        if path.endswith("esorex.log"):
            errs = [ln.strip() for ln in text.splitlines() if "[ ERROR ]" in ln or "[ERROR]" in ln]
            if errs:
                esorex_error = errs[-1]
                break

    diag_text = "\n".join(filter(None, (stderr_tail, server_tail)))


    if failed_ids:
        kind = "recipe_failure"
        labels = list(dict.fromkeys(
            f"{task_by_id.get(j, j)} ({recipe_by_id[j]})" if j in recipe_by_id else task_by_id.get(j, j)
            for j in failed_ids
        ))
        failing_step = ", ".join(labels)
        error = esorex_error or stderr_error or scheduler.get("reason")
    elif stderr_error and any(call in (stderr_tail or "") for call in ("inspect_breakpoint(", "_inspect_alignment(")):
        kind = "diagnostic_inspection_failure"
        failing_step = ("alignment_breakpoint_inspection (EDPS inspect_breakpoint)"
                        if "inspect_breakpoint" in diag_text else "alignment_breakpoint_inspection")
        error = stderr_error or server_error or scheduler.get("reason")
        if error and server_error and server_error not in error and "inspect_breakpoint" in diag_text:
            error = f"{error} | EDPS server: {server_error}"
    elif scheduler.get("state") == "removed":
        kind, failing_step, error = "scheduler_failure", "scheduler_removed", scheduler.get("reason") or stderr_error
    elif stderr_error:
        kind, error, lower = "worker_failure", stderr_error, stderr_error.lower()
        failing_step = ("edps_startup" if "edps server" in lower
                        else "organize" if any(k in lower for k in ("organize", "manifest", "request"))
                        else "preflight_disk_check" if "scratch space" in lower or "shared space" in lower
                        else "unknown")
    else:
        kind, failing_step, error = "unknown", "unknown", scheduler.get("reason")

    logs = list((remote or {}).get("logs") or ())
    if not logs and not remote:
        logs = [scheduler[k] for k in ("stderr", "stdout", "log") if scheduler.get(k)]
    else:
        front = [p for p in logs if (kind == "recipe_failure" and any(j in p for j in failed_ids))
                 or (kind == "diagnostic_inspection_failure" and p.endswith((".err", "server-console.log")))]
        logs = front + [p for p in logs if p not in front]

    return dict(kind=kind, failing_step=failing_step, last_completed_step=last_step,
                completed_tasks=completed, error=error, exit_code=scheduler.get("exit_code"),
                exit_signal=scheduler.get("exit_signal"), logs=logs)


def _inspect_remote(cluster, mode, job_dir, *extra):
    try:
        raw = _ssh(cluster, ["python3", "-c", _INSPECT_REMOTE, mode, job_dir or "", *extra])
        return json.loads(raw) if raw.strip() else {}
    except (RuntimeError, ValueError):
        return {}


def _inside_job_dir(job_dir, path):
    root, candidate = PurePosixPath(job_dir), PurePosixPath(path)
    return ".." not in candidate.parts and candidate != root and candidate.is_relative_to(root)


def _render_review(run_id, job, prompt):
    exposures = ", ".join(f"`{exp}`" for exp in prompt.get("exposures") or ()) or "not recorded"
    usable = "\n".join(f"  - `{path}`" for path in prompt.get("usable_products") or ()) or "  - none"
    diag = prompt.get("diagnostic") or {}
    if prompt.get("stage") == "alignment":
        offset = f"`{diag['offset_table']}`" if diag.get("offset_table") else "not emitted / unavailable"
        metrics = [f"`{k}={diag[k]}`" for k in ("alignment_flag", "minimum_ssim", "offset_rows", "finite_offsets")
                   if diag.get(k) is not None]
        if diag.get("error"):
            metrics.append(f"error: `{diag['error']}`")
        diag_text = (f"offset table: {offset}; metrics: {', '.join(metrics) or 'no readable FITS metrics'}; "
                     f"diagnostics: `{diag.get('diagnostic_dir') or 'unavailable'}`")
    else:
        parts = []
        if w := diag.get("window_air_angstrom"):
            parts.append(f"window `{w[0]:g}–{w[1]:g} Å`")
        if a := diag.get("aperture_arcsec"):
            parts.append(f"annulus `{a[0]:g}–{a[1]:g} arcsec`")
        if "valid_channels" in diag and "window_channels" in diag:
            parts.append(f"valid channels `{diag['valid_channels']}/{diag['window_channels']}`")
        if "channels_if_masked" in diag and "minimum_channels" in diag:
            parts.append(f"masked `{diag['channels_if_masked']}` vs minimum `{diag['minimum_channels']}`")
        diag_text = "; ".join(parts) or "saved QA record"
    choices = "\n".join(f"  - `{c}`: {prompt['consequences'][c]}" for c in prompt["choices"])
    rec = f"\n- **Recommendation**: {prompt['recommendation']}" if prompt.get("recommendation") else ""
    return (
        f"**Needs review (`{prompt['stage']}`)** · Run `{run_id}` · HTCondor `{job}`\n\n"
        f"- **Question**: {prompt['question']}\n"
        f"- **Exposures**: {exposures}\n"
        f"- **Failed check**: `{prompt['failed_check']}`\n"
        f"- **Supporting diagnostic**: {diag_text}\n"
        f"- **Usable products**:\n{usable}\n"
        f"- **Allowed choices (`decide(run_id=..., choice=...)`)**:\n{choices}{rec}"
    )


def _render_failure(run_id, job, state, failure):
    last_step = f"`{failure['last_completed_step'] or 'unknown'}`"
    if failure.get("completed_tasks"):
        last_step += f" ({', '.join(f'{k}: {v}' for k, v in sorted(failure['completed_tasks'].items()))})"
    error = f"`{failure['error']}`" if failure.get("error") else "unknown (no error message available)"
    logs = "\n".join(f"  - `{p}`" for p in failure.get("logs") or ()) or "  - none available"
    return (
        f"**Execution failed (`{state}` · `{failure['kind']}`)** · Run `{run_id}` · HTCondor `{job}`\n\n"
        f"- **Failing step**: `{failure['failing_step']}`\n"
        f"- **Last confirmed successful step**: {last_step}\n"
        f"- **Error**: {error}\n"
        f"- **Available logs**:\n{logs}"
    )


def status(*, run_id, show_qa=True):
    """Read scheduler state, alignment or failure evidence, and cube QA read-only.

    Parameters
    ----------
    run_id : str
        Durable identifier printed by run.
    show_qa : bool, optional
        Display the formatted summary and QA figure in a notebook, default True.

    Returns
    -------
    dict
        Read-only job state, product and measurement details on success,
        structured question on review, or failure step and logs on error.
    """
    record = json.loads(_record_path(run_id).read_text())
    cluster = _cluster(record["profile"])
    job = record.get("job_id")
    if not job:
        remote_id = shlex.quote(record["job_dir"] + "/.musetto-submit/job-id")
        receipt = _ssh(cluster, ["sh", "-c", f"if test -s {remote_id}; then cat {remote_id}; fi"])
        if not receipt.strip():
            return dict(run_id=run_id, job_id=None, status="submission_unconfirmed")
        job = receipt.split()[0]
    scheduler = scheduler_status(job, host=cluster.host)
    output = dict(run_id=run_id, job_id=job, status=scheduler["state"])

    if scheduler["state"] in {"failed", "removed"}:
        remote = _inspect_remote(cluster, "failure", record.get("job_dir"),
                                 scheduler.get("stderr") or "", scheduler.get("stdout") or "", scheduler.get("log") or "")
        failure = _classify_failure(scheduler, remote)
        result = output | {"action": "attached", "reason": scheduler["reason"], "failure": failure}
        if show_qa:
            from IPython.display import Markdown, display
            display(Markdown(_render_failure(run_id, job, scheduler["state"], failure)))
        return result

    if scheduler["state"] != "succeeded":
        return output | {"action": "attached", "reason": scheduler["reason"]}

    if not record.get("retained") and record.get("job_dir"):
        inspected = _inspect_remote(cluster, "alignment", record["job_dir"])
        jsons, errors = inspected.get("json") or {}, inspected.get("errors") or {}
        existing = set(inspected.get("existing") or ())
        handoff, decision = jsons.get("handoff.json"), jsons.get("alignment-decision.json")
        if ((isinstance(handoff, dict) and handoff.get("status") == "needs_review")
                or (isinstance(decision, dict) and decision.get("status") in {"review_alignment", "individual_cubes"})
                or ("alignment-decision.json" in errors and not (isinstance(handoff, dict) and handoff.get("status") == "succeeded"))):
            from .review import assess_alignment
            job_dir = record["job_dir"]
            expected_exposures = record.get("object_ids") or _selection(record).object_ids
            handoff = handoff or {}
            cube_paths = handoff.get("cube_paths") or []
            try:
                _validate_handoff_identity(handoff, job, expected_exposures)
                exposures = handoff["object_exposure_ids"]
                expected_paths = [str(Path(job_dir) / "retained" / f"{eid}-DATACUBE_FINAL.fits")
                                  for eid in exposures]
                if (handoff.get("status") != "needs_review" or cube_paths != expected_paths
                        or any(p not in existing for p in expected_paths)):
                    raise ValueError("Expected one retained cube for each approved exposure")
                if isinstance(decision, dict) and (decision.get("cube_paths") != cube_paths
                                                   or decision.get("exposures") != exposures):
                    raise ValueError("Alignment decision disagrees with the validated handoff")
            except ValueError as exc:
                err = str(exc)
                failure = dict(kind="diagnostic_inspection_failure", failing_step="alignment_retention",
                               last_completed_step="alignment", completed_tasks={}, error=err,
                               exit_code=scheduler.get("exit_code"), exit_signal=scheduler.get("exit_signal"),
                               logs=[scheduler[k] for k in ("stderr", "stdout", "log") if scheduler.get(k)])
                if show_qa:
                    from IPython.display import Markdown, display
                    display(Markdown(_render_failure(run_id, job, "failed", failure)))
                return output | {"status": "failed", "action": "attached", "reason": err, "failure": failure}

            if not isinstance(decision, dict):
                err_msg = errors.get("alignment-decision.json") or "Missing or unreadable alignment-decision.json"
                off, fig = (handoff or {}).get("offset_table"), (handoff or {}).get("figure")
                alignment = {
                    "status": "review_alignment", "failed_check": "unreadable_alignment_diagnostic",
                    "reason": f"Alignment diagnostic record is unreadable: {err_msg}", "error": err_msg,
                    "exposures": (handoff or {}).get("object_exposure_ids") or record.get("object_ids") or [],
                    "cube_paths": cube_paths, "offset_table": off if off in existing and _inside_job_dir(job_dir, off) else None,
                    "diagnostic_dir": (handoff or {}).get("diagnostic_dir") or f"{job_dir}/alignment",
                    "report_figure": fig if fig in existing and _inside_job_dir(job_dir, fig) else None,
                    "products": jsons.get("alignment-products.json") if isinstance(jsons.get("alignment-products.json"), list) else [],
                }
            else:
                alignment = dict(decision, cube_paths=cube_paths)
                off = alignment.get("offset_table") or (handoff or {}).get("offset_table")
                fig = alignment.get("report_figure") or (handoff or {}).get("figure")
                alignment["offset_table"] = off if off and _inside_job_dir(job_dir, off) and off in existing else None
                alignment["report_figure"] = fig if fig and _inside_job_dir(job_dir, fig) and fig in existing else None
                alignment.setdefault("diagnostic_dir", f"{job_dir}/alignment")
                if "products" not in alignment and isinstance(jsons.get("alignment-products.json"), list):
                    alignment["products"] = jsons["alignment-products.json"]
            alignment["alignment_evidence"] = f"{job_dir}/alignment-decision.json"

            review_out = assess_alignment(run_id=run_id, alignment=alignment, exposures=expected_exposures)
            if review_out["status"] == "individual_cubes":
                accepted_out = output | {
                    "status": "individual_cubes", "action": "reused",
                    "product": {"kind": "individual_cubes", "paths": list(cube_paths)},
                    "usable_products": list(cube_paths), "alignment": alignment, "review": review_out,
                }
                if show_qa:
                    from IPython.display import Markdown, display
                    cubes = "\n".join(f"  - `{p}`" for p in cube_paths)
                    exps = ", ".join(f"`{e}`" for e in review_out.get("exposures") or ()) or "n/a"
                    display(Markdown(
                        f"**Accepted individual cubes (`individual_cubes`)** · Run `{run_id}` · HTCondor `{job}`\n\n"
                        f"- **Exposures**: {exps}\n"
                        f"- **Recorded decision**: `{review_out['decision']}` (after `{review_out['failed_check']}`)\n"
                        f"- **Usable products**:\n{cubes}"
                    ))
                return accepted_out

            pending_out = output | {
                "status": "needs_review", "action": "attached",
                "usable_products": review_out["usable_products"], "alignment": alignment, "review": review_out,
            }
            if show_qa:
                import base64
                from IPython.display import Image, Markdown, display
                display(Markdown(_render_review(run_id, job, review_out)))
                if alignment.get("report_figure"):
                    fig_cmd = f"base64 < {shlex.quote(alignment['report_figure'])}"
                    display(Image(data=base64.b64decode(_ssh(cluster, ["sh", "-c", fig_cmd]))))
            return pending_out

    result = record.get("retained")
    if not result:
        # Handoff verification after restart uses the approved exposure IDs.
        selection = (ReductionPlan(Path(record["profile"]["manifest"]), record["ob_id"],
                                   tuple(record["object_ids"]), (), record["job_dir"])
                     if "object_ids" in record else _selection(record))
        result = vars(_staged_handoff(selection, cluster, job))
    output.update(result)
    if result.get("cube_path"):
        output["product"] = dict(kind="combined_cube", path=result["cube_path"])
    if result.get("qa_path"):
        import base64
        from IPython.display import Image, Markdown, display
        from .review import assess
        qa = json.loads(_ssh(cluster, ["cat", "--", result["qa_path"]]))
        if qa["cube"] != result["cube_path"]:
            raise ValueError("The QA report refers to a different cube")
        qa_out = assess(run_id=run_id, qa=qa, exposures=record.get("object_ids"), figure=result.get("figure"))
        output["qa"] = qa_out
        m = output["measurement"] = dict(
            status=qa_out["status"], aperture_arcsec=qa["aperture_arcsec"],
            window_air_angstrom=qa["window_air_angstrom"], valid_channels=qa["valid_channels"],
            window_channels=qa["window_channels"], window_median=qa["window_median"],
            unit_per_spaxel=qa.get("flux_density_unit_per_spaxel"), spectral_frame=qa.get("spectral_frame"),
        )
        if qa_out["status"] == "needs_review":
            output["status"] = "needs_review"
            output["review"] = qa_out
        elif qa_out["status"] != "coverage_passed":
            output["status"] = qa_out["status"]
        if not show_qa:
            return output
        if qa_out["status"] == "needs_review":
            display(Markdown(_render_review(run_id, job, qa_out)))
        elif qa_out["status"] == "coverage_passed":
            lo, hi = m["window_air_angstrom"]
            ri, ro = m["aperture_arcsec"]
            med = f"{m['window_median']:.4g}" if isinstance(m["window_median"], (int, float)) else "n/a"
            display(Markdown(
                f"**Ready (`succeeded`)** · Run `{run_id}` · HTCondor `{job}`\n\n"
                f"- **Product passed**: `{output['product']['kind']}` — `{output['product']['path']}`\n"
                f"- **Measurement passed**: `{m['status']}` in `{lo:g}–{hi:g} Å` ({m.get('spectral_frame') or 'air'}) "
                f"over `{ri:g}–{ro:g} arcsec` annulus · `{m['valid_channels']}/{m['window_channels']}` valid channels · "
                f"median `{med}` `{m.get('unit_per_spaxel') or 'cube flux-density units'}` per spaxel"
            ))
        else:
            label = {"hold_measurement": "Measurement held",
                     "deliver_cube_with_coverage_flag": "Cube delivered with coverage flag"}
            display(Markdown(f"**{label.get(m['status'], m['status'])}** · Run `{run_id}`\n\n"
                             f"Combined cube: `{result['cube_path']}` · "
                             f"{m['valid_channels']}/{m['window_channels']} valid channels"))
        if result.get("figure"):
            fig_cmd = f"base64 < {shlex.quote(result['figure'])}"
            display(Image(data=base64.b64decode(_ssh(cluster, ["sh", "-c", fig_cmd]))))
    return output
