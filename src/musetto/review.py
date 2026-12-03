"""Route a flagged alignment or measurement to acceptance or one bounded human review."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .workflow import _record_path


class Review(TypedDict, total=False):
    evidence: dict
    result: dict


def _evaluate(state):
    evidence = state["evidence"]
    if evidence.get("stage") == "alignment":
        return {"result": {"status": "use_native_offsets", "evidence": evidence}}
    return {"result": {"status": evidence["coverage"], "evidence": evidence}}


def _measurement_prompt(evidence):
    allowed = ["hold_measurement"]
    if "alternate" in evidence:
        allowed.insert(0, "compare_saved_alternate")
        question = "Compare the saved fixed-sky measurement or hold this measurement?"
        consequences = {
            "compare_saved_alternate": (
                "Compute the relative shift against the saved fixed-sky measurement once, "
                "retain the refitted baseline cube, and record sky-treatment sensitivity."
            ),
            "hold_measurement": (
                "Keep the measurement on hold in this window without accepting or comparing an alternate."
            ),
        }
    else:
        allowed.insert(0, "deliver_cube_with_coverage_flag")
        question = "Deliver the cube with this window flagged for low coverage, or hold the measurement?"
        consequences = {
            "deliver_cube_with_coverage_flag": (
                "Deliver the retained cube while recording insufficient spectral coverage "
                "in the declared science window."
            ),
            "hold_measurement": (
                "Keep the measurement on hold in this window without delivering it as accepted."
            ),
        }
    low, high = evidence["window_air_angstrom"]
    if ("channels_if_masked" in evidence and "minimum_channels" in evidence
            and evidence["channels_if_masked"] < evidence["minimum_channels"]):
        failed_check = (
            f"channels_if_masked={evidence['channels_if_masked']} "
            f"(required >= {evidence['minimum_channels']}) in {low:g}-{high:g} Å"
        )
    elif "valid_channels" in evidence and "window_channels" in evidence:
        failed_check = (
            f"valid_channels={evidence['valid_channels']}/{evidence['window_channels']} "
            f"(required >= 98%) in {low:g}-{high:g} Å"
        )
    else:
        failed_check = str(evidence.get("coverage", "flagged_measurement"))

    diagnostic = {
        key: evidence[key]
        for key in ("aperture_arcsec", "window_air_angstrom", "valid_channels",
                    "window_channels", "window_median", "channels_if_masked",
                    "minimum_channels", "figure")
        if key in evidence
    }
    prompt = dict(
        stage="measurement",
        question=question,
        exposures=list(evidence.get("exposures") or ()),
        usable_products=[evidence["cube"]] if evidence.get("cube") else [],
        failed_check=failed_check,
        diagnostic=diagnostic,
        choices=allowed,
        consequences=consequences,
        evidence=evidence,
    )
    if "alternate" in evidence and evidence["channels_if_masked"] < evidence["minimum_channels"]:
        prompt["recommendation"] = "Compare the saved alternate. Masking leaves too few channels."
    return prompt


def _alignment_prompt(evidence):
    allowed = ["accept_individual_cubes", "leave_combination_pending"]
    consequences = {
        "accept_individual_cubes": (
            "Accept the retained individual OBJECT cubes as the usable science products "
            "for this run; exposures remain uncombined."
        ),
        "leave_combination_pending": (
            "Keep alignment review pending without accepting uncombined cubes; "
            "retained individual cubes and diagnostics remain on shared storage for a later decision."
        ),
    }
    return dict(
        stage="alignment",
        question="Accept the retained individual OBJECT cubes without combining, or leave combination pending?",
        exposures=list(evidence["exposures"]),
        usable_products=list(evidence["usable_products"]),
        failed_check=evidence["failed_check"],
        diagnostic=evidence["diagnostic"],
        choices=allowed,
        consequences=consequences,
        evidence=evidence,
    )


def _ask(state):
    evidence = state["evidence"]
    stage = evidence.get("stage", "measurement")
    prompt = _alignment_prompt(evidence) if stage == "alignment" else _measurement_prompt(evidence)
    allowed = prompt["choices"]
    choice = interrupt(prompt)
    if choice not in allowed:
        raise ValueError("Select one of the displayed choices")
    if stage == "alignment":
        if choice == "leave_combination_pending":
            return {"result": {"status": "needs_review", "decision": choice, **prompt}}
        return {"result": {
            "status": "individual_cubes",
            "stage": "alignment",
            "decision": choice,
            "exposures": list(evidence["exposures"]),
            "usable_products": list(evidence["usable_products"]),
            "failed_check": evidence["failed_check"],
            "diagnostic": evidence["diagnostic"],
        }}
    result = {"status": choice}
    if choice == "compare_saved_alternate":
        pair = evidence["alternate"]
        change = (pair["fixed"] - pair["refit"]) / abs(pair["refit"])
        result.update(status="keep_baseline", relative_change=change,
                      sensitive_to_sky_treatment=abs(change) > pair["tolerance"])
    return {"result": result}


def _graph(evidence, run_id, choice=None):
    builder = StateGraph(Review)
    builder.add_node("assess", _evaluate)
    builder.add_node("review", _ask)
    builder.add_edge(START, "assess")
    builder.add_conditional_edges("assess", lambda s: "review" if s["evidence"]["flagged"] else END)
    builder.add_edge("review", END)
    graph = builder.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": run_id}}
    state = graph.invoke({"evidence": evidence}, config)
    if state.get("__interrupt__"):
        if choice is None:
            return {"status": "needs_review", **state["__interrupt__"][0].value}
        state = graph.invoke(Command(resume=choice), config)
    return state["result"]


def _remember(path, value):
    # Publish immutable evidence or an answer once, including across two kernels.
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(value, f, allow_nan=False)
    try:
        os.link(f.name, path)
    except FileExistsError:
        if json.loads(path.read_text()) != value:
            raise ValueError("This run already has different review evidence or an answer")
    finally:
        Path(f.name).unlink()


def _check(run_id, evidence):
    if evidence["flagged"]:
        path = _record_path(run_id).with_suffix(".evidence.json")
        _remember(path, evidence)
        return review(run_id=run_id)
    return _graph(evidence, run_id)


def assess(*, run_id, qa, exposures=None, figure=None):
    """Evaluate coverage of the configured aperture and wavelength window.

    Parameters
    ----------
    run_id : str
        Durable observation run ID.
    qa : dict
        Measured cube QA report, with air wavelengths in angstroms.
    exposures : iterable of str, optional
        Selected OBJECT exposure IDs contributing to the reviewed cube.
    figure : str, optional
        Retained QA overview figure path when available.

    Returns
    -------
    dict
        Coverage outcome or a structured pending question about an inadequate measurement.
    """
    evidence = {name: qa[name] for name in ("cube", "aperture_arcsec", "window_air_angstrom",
                                            "valid_channels", "window_channels", "window_median")}
    if exposures is not None:
        evidence["exposures"] = list(exposures)
    if figure is not None:
        evidence["figure"] = figure
    evidence.update(coverage=qa["status"], flagged=qa["status"] != "coverage_passed")
    return _check(run_id, evidence)


def assess_alignment(*, run_id, alignment, exposures=()):
    """Evaluate a retained alignment checkpoint and build its review state.

    Parameters
    ----------
    run_id : str
        Durable observation run ID.
    alignment : dict
        Retained alignment record with individual cube paths, failed check and diagnostics.
    exposures : iterable of str, optional
        Fallback OBJECT exposure IDs from the approved reduction plan.

    Returns
    -------
    dict
        Structured pending alignment question or recorded individual-cube acceptance.
    """
    usable_products = list(alignment.get("cube_paths") or ())
    if not usable_products:
        raise ValueError("Flagged alignment review requires retained individual cube paths")
    selected_exposures = list(alignment.get("exposures") or exposures or ())
    failed_check = (alignment.get("failed_check")
                    or alignment.get("error")
                    or alignment.get("reason")
                    or "alignment_flagged")
    diagnostic = {
        "alignment_decision": alignment.get("alignment_evidence"),
        "offset_table": alignment.get("offset_table"),
        "diagnostic_dir": alignment.get("diagnostic_dir"),
        "report_figure": alignment.get("report_figure"),
        "products": list(alignment.get("products") or ()),
        "alignment_flag": alignment.get("alignment_flag"),
        "minimum_ssim": alignment.get("minimum_ssim"),
        "offset_rows": alignment.get("offset_rows"),
        "finite_offsets": alignment.get("finite_offsets"),
    }
    if alignment.get("error") is not None:
        diagnostic["error"] = alignment["error"]
    evidence = dict(
        stage="alignment",
        flagged=alignment.get("status") != "use_native_offsets",
        exposures=selected_exposures,
        usable_products=usable_products,
        failed_check=failed_check,
        reason=alignment.get("reason") or failed_check,
        diagnostic=diagnostic,
    )
    return _check(run_id, evidence)


def review(*, run_id):
    """Recover a saved question or its answered outcome after a restart.

    Parameters
    ----------
    run_id : str
        Identifier of a flagged alignment or measurement run.

    Returns
    -------
    dict
        Structured question and evidence, or recorded decision.
    """
    path = _record_path(run_id)
    evidence = json.loads(path.with_suffix(".evidence.json").read_text())
    answer = path.with_suffix(".answer.json")
    return _graph(evidence, run_id, json.loads(answer.read_text()) if answer.exists() else None)


def decide(*, run_id, choice):
    """Record one of the displayed answers for a flagged alignment or measurement.

    Parameters
    ----------
    run_id, choice : str
        Persistent run identifier and a choice offered by its review question.

    Returns
    -------
    dict
        Outcome of applying the answer to the saved evidence. Choosing
        ``"leave_combination_pending"`` keeps alignment review pending so an
        acceptance decision can still be recorded later.
    """
    if choice is None or not isinstance(choice, str):
        raise ValueError("Select one of the displayed choices")
    path = _record_path(run_id)
    evidence = json.loads(path.with_suffix(".evidence.json").read_text())
    answer_path = path.with_suffix(".answer.json")
    if answer_path.exists() and json.loads(answer_path.read_text()) != choice:
        raise ValueError("This run already has different review evidence or an answer")
    result = _graph(evidence, run_id, choice)
    if not (evidence.get("stage") == "alignment" and choice == "leave_combination_pending"):
        _remember(answer_path, choice)
    return result
