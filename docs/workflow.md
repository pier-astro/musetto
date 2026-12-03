# First workflow proposal

## Reopen and review a verified reduction

Use [the QA replay notebook](../notebooks/02_qa_replay.ipynb) with the `notebook`
dependency group. It opens the completed NGC 4748 native EDPS handoff and
demonstrates the routine and human-review paths using the saved products under
`.local/`. Reopening begins with the exact reviewed manifest and selected
OBJECT IDs. `musetto.runs.reopen` checks a matching handoff against HTCondor
history and returns the retained cube path. Missing or ambiguous handoffs and
failed scheduler jobs stop before QA.

The public `run(plan=plan, execution=cluster)` call can also attach to a
registered HTCondor job and return its current state. Call it again to refresh
the same job. If the scheduler has finished successfully and the registration
still awaits the product handoff, the API reports `awaiting_handoff`.
For a new job, prepare a dedicated directory on the cluster containing the
approved `manifest.json` and executable `worker.sh`, give its path as
`job_dir`, and set `SSH.scheduler` to the requested `HTCondor` resources. A
reservation in that directory protects the job ID across repeated calls.
The worker can publish its completed product paths through `handoff.json`.

Run `scripts/cube_qa.py` on the machine that can see the retained FITS cube and
its white-light image. Provide the aperture centre in degrees, radial bounds in
arcseconds and the science window in the cube's air-wavelength frame. It writes
one QA JSON record and one full-spectrum overview. The lower panel measures
deviations from a local median. The diagnostic can include source features and
atmospheric structure. Science acceptance depends on the declared measurement.

## Workflow blocks

The NGC 4748 NFM run demonstrates one working route from archival observations
to a combined OB cube. Use that run to replay and test the workflow during
refactoring. The ESO archive cube is an independent comparison product. The
first test covers one OB and does not establish performance across MUSE modes.

The completed run invoked ESO recipes through EsoRex on HTCondor. EDPS is a
candidate backend for the standard reduction block and already handles data
organisation and recipe dependencies in ESO workflows. Evaluate whether it
can use the available inputs and produce the required checkpoints on this
cluster before adopting it. Keep the science graph at the block level.
See [ESO EDPS](https://www.eso.org/sci/software/edps.html).

| Block | Input | Output | Evidence needed to continue |
| --- | --- | --- | --- |
| Search archive | Target name or coordinates and search radius | Candidate observations and a grouped recap | Review pointings, programme, mode, OB and OBJECT exposure times before choosing an observation set. |
| Select observations | Candidate observations, or a local inventory supplied by the user | Selected OBJECT IDs and their programme, mode and OB | The user chooses what to reduce. Record the selection explicitly. |
| Prepare dataset | Selected observations and storage location | Verified exposure and calibration manifest | Resolve associated SKY and calibrations, check compatibility, reuse verified files and report missing inputs. Show the transfer plan before a new download. |
| Reduce exposures | Verified manifest and explicit recipe settings | Reduced OBJECT pixel tables, inspection images and diagnostics | Run `muse_scibasic` and `muse_scipost`. Use the dedicated SKY calibration when applicable, built with `muse_create_sky`. Check product integrity and coverage. |
| Align exposures | Inspection images and WCS | Offset table and alignment evidence | Measure relative offsets. Compare independent anchors or masks where useful, using the common footprint. Escalate if plausible solutions disagree enough to affect the intended measurement. A single exposure skips this block and combination. |
| Combine exposures | Validated pixel tables and offset table | Combined cube and propagated variance | Run `muse_exp_combine`; verify provenance, spectral/spatial WCS and footprints. |
| Review product | Scientific cube, variance, logs and optional reference | Short report with metrics, figures and open issues | Inspect global background, local spectral excursions in relevant windows, and coherent spatial structure separately. Compare on common coverage if a reference is available. |

The alignment block should consume evidence from the references available in
each field. NGC 4748 tests centroid and extended-emission registration. In a
field with several suitable compact sources, matched positions and their
residuals can constrain translation and help assess rotation. A field with
diffuse structure can instead use registration over a common valid footprint.
Mode informs the expected sampling and coverage. The observed field determines
which references are usable. A lone compact source constrains translation
around its position and leaves rotation unconstrained independently.

Keep the common result small: exposure and reference IDs, transform and
coordinate convention, method, supporting measurements and their limitations,
and a reasoned outcome. Method-specific diagnostics can accompany the result.
The first test uses the observed NGC 4748 measurements. A second field with
multiple usable sources can test whether this contract works with a different
method before broader generalization.

For the first graph, each block has a plain Python entry point with explicit
inputs and outputs. Keep existing ESO commands and numerical checks callable
from Python. LangGraph carries the run ID, artifact paths, job IDs and
decisions. FITS arrays stay in the artifacts. A run can resume by looking up
the saved job or completed product instead of submitting it twice.

For routine cases use the configured ESO baseline. Missing or conflicting
inputs stop before execution. Technical failures carry the original error.
Scientifically ambiguous alignment or a residual that threatens an intended
measurement can pause for review. The reviewer sees the plots and metrics
that triggered the pause. Qwen can help interpret unexpected results later.
MCP can expose stable operations once their inputs and outputs have settled.
See the [LangGraph interrupt documentation](https://docs.langchain.com/oss/python/langgraph/interrupts).

## First implementation slice

Start at the archive entry point. Review the existing `query` and `recap`
functions and the archive notebook with the NGC 4748 case. The first result
for the user is a readable list of candidate observations and an explicit
selection, such as NFM-AO-N OB 4246996. The query is read-only.

Next turn the selection into a dataset plan. Use the acquisition artifacts for
OB 4246996 to trace each selected OBJECT through its SKY and calibration
associations, then identify verified local inputs, missing files and unresolved
associations. The exploratory inventory and downloader already exist. The
general selection-to-plan step remains to be designed. The user can inspect the
plan before downloading or submitting a reduction. For each block, show its
input, resulting artifact, current status, and the evidence or decision needed
to advance. Resume from a saved selection or verified manifest when available.

After these entry blocks, connect the reduction, alignment, combination and
product checks in that order. Use the saved NGC 4748 artifacts to replay the
routine route with zero model calls. An injected disagreement between alignment
estimates is a later test of the exception route. Ask for one concise
interpretation and one discriminating check, with the measured offsets and
the corresponding plots. Record usefulness, manual interventions, model calls
and tokens. Use a simulated job lookup to test resume behavior.

[`scripts/recipe.py`](../scripts/recipe.py) prepares one EsoRex command from a
recipe name, a reviewed input list, and explicit parameters. The input plan
has an `inputs` list of `path` and `category` pairs and a `parameters` mapping.
It can also specify `esorex` and a recipe `configuration` file. Run it on the
machine that can see the inputs.

```sh
python scripts/recipe.py muse_create_sky sky-plan.json runs/sky-preview
```

The preview writes `input.sof` and `result.json` without invoking EsoRex.
To execute, pass `--execute` and a fresh run directory. The result records
the exit code, logs and product paths reported by EsoRex. For HTCondor, the
worker runs the same command with `--execute` and access to the reviewed
input paths. The stage still owns calibration selection, recipe settings
and scientific acceptance.

For preprocessing with staged masters, [`scripts/scibasic.py`](../scripts/scibasic.py)
prepares one OBJECT or SKY plan. It checks the raw exposure, associated
calibrations and overscan settings. When the input plan contains an EDPS
`job_id`, the runner records it in `result.json` with the status and products.

For the dedicated SKY route, [`scripts/sky.py`](../scripts/sky.py) reads that
receipt directly. It follows the recorded dependency and requires a
successful preprocessing task, all 24 SKY pixel tables, and four associated
calibrations.

```sh
python scripts/scibasic.py organization.json "$preprocess_job_id" > scibasic-plan.json
python scripts/recipe.py muse_scibasic scibasic-plan.json runs/scibasic --execute
python scripts/sky.py organization.json "$sky_job_id" runs/scibasic/result.json > sky-plan.json
python scripts/recipe.py muse_create_sky sky-plan.json runs/sky --execute
```

These commands can run on the same HTCondor worker. The input plan carries
EDPS provenance, while the runner result records execution and output paths.

For an individual NFM-AO-N OBJECT with dedicated SKY,
[`scripts/scipost.py`](../scripts/scipost.py) reads the OBJECT preprocessing
and SKY model receipts. It checks that both jobs are the ones selected by
EDPS, then keeps the six associated calibrations, the 24 OBJECT pixel tables,
and the SKY continuum and fitted line table. The plan retains the reviewed
NFM sampling and saves the SKY diagnostics for QA.

```sh
python scripts/scipost.py organization.json "$object_job_id" \
    runs/object-basic/result.json runs/sky/result.json > scipost-plan.json
python scripts/recipe.py muse_scipost scipost-plan.json runs/object-preview
```

Also exercise a missing calibration as a deterministic stop. Check production
resume using the recorded HTCondor job ID before relying on it. Exercise
another case before claiming broad coverage, including a field without
dedicated SKY and a WFM field with multiple alignment sources.

The background methods remain documented choices. The archive comparison
uses different pipeline versions and parameter choices. It neither requires
replicating the archive configuration nor identifies a universal sky method.

## Observer notebook for local execution

[The local observer notebook](../notebooks/observer_notebook_local.ipynb)
runs the same EDPS worker synchronously. Supply a local staged inventory,
a reviewed native request with absolute local FITS paths, an ESO environment
script, and a work directory. Start with the organization preview.
Each invocation creates a separate local directory for the logs and products.
Scratch lives on the same filesystem and is removed when the worker exits.
The current preflight requires 185 GiB free for NFM or 235 GiB for WFM with
per-exposure retention on that filesystem. Launch and handoff were checked
with a stand-in worker. Local ESO recipe execution remains unverified.

## Observer notebook for SSH and HTCondor

[The generic observer notebook](../notebooks/03_reduce.ipynb) uses four calls.
The [IRAS notebook](../notebooks/observer_notebook_iras13224.ipynb) shows the configured WFM example.
`search(target=...)` groups live ESO records by observation block.
`prepare(observations=..., ob_id=...)` displays the staged selection and
destination. `run(plan=...)` reuses, attaches or submits and returns a run ID.
For an independent reduction, use `run(plan=plan, reopen=False)` once.
Repeating that call on the same plan follows its existing job.

After closing the notebook, import `status` from `musetto.workflow` and call
`status(run_id="...")` with the printed ID. The cluster owns the job and the
FITS products, and `status` is strictly read-only with respect to cluster
execution. On routine completion it reports which product and measurement
passed and displays the QA figure. On execution failure it reports the known
failing step, last confirmed successful step when available, actual error text
and available log paths, distinguishing recipe failures from diagnostic
inspection failures while leaving unavailable causes unknown.

Flagged alignment or spectral QA presents one structured question with the
relevant exposures, usable retained products, specific failed check, supporting
diagnostics and allowed choices with consequences. `musetto.review.decide`
accepts the run ID and one displayed choice. For alignment review,
`accept_individual_cubes` persists individual-cube acceptance across restarts,
while `leave_combination_pending` keeps the question open and actionable later.
Immutable local JSON records allow LangGraph to reconstruct a pending question
and replay an accepted decision. For a saved comparison of two sky treatments,
see the [scientific QA exercise](../notebooks/02_qa_replay.ipynb).

### Configure a staged OB once

The notebook reads `.local/workflow/<ob_id>.json`. Set `MUSETTO_WORKFLOW_DIR`
to use a different local directory. Keep this directory to reopen runs after
a kernel restart. The checked-out repository supplies the worker scripts.

| Profile field | Contents |
| --- | --- |
| `manifest`, `request` | Absolute local paths to the reviewed staged inventory and the native EDPS request for those same FITS inputs |
| `receipt`, `receipt_request_sha256` | Optional completed handoff path and SHA-256 of its reviewed native request |
| `dataset_root` | Absolute cluster directory containing the staged FITS inputs |
| `center_deg` | Two-element ICRS RA and Dec in degrees for the QA extraction |
| `cluster` | SSH host, existing absolute work_dir, ESO environment script, and scheduler settings (cpus, memory, disk, optional requirements) |

The registered NGC 4748 profile uses four NFM-AO-N OBJECT exposures, a
dedicated SKY and a 32-CPU HTCondor worker. EDPS organizes and executes the
recipe chain. Routine alignment releases combination automatically. When
alignment is flagged (or its `OFFSET_LIST` diagnostic is missing or
unreadable), the worker retains the four individual `DATACUBE_FINAL` cubes,
`OFFSET_LIST.fits` if present, native alignment diagnostics and the specific
failed check on shared storage, publishes the pending review only after those
retained products exist, and exits so no cluster resources are held while a
decision is pending.

### Requirements for deferred combination

In the validated `object_combination` (`muse_exp_combine`) run, the recipe
input inventory consists of:

- four `PIXTABLE_REDUCED` FITS tables (`PIXTABLE_REDUCED_0001.fits`, one per
  reduced `OBJECT` task from `muse_scipost`, ~9.0 GB / 8.4 GiB each, ~36.2 GB
  total), emitted in worker scratch;
- one `OFFSET_LIST` FITS table (`OFFSET_LIST.fits` from `muse_exp_align`,
  ~147 KB), emitted in worker scratch and copied to `alignment/` when present;
- one `FILTER_LIST` calibration FITS in the persistent staged dataset; and
- the reviewed `muse_exp_combine` parameters (`format`, `lambdamin`,
  `lambdamax`, `save`, `filter`, `resample`, `dx`, `dy`, `dlambda`, `weight`,
  with optional `OUTPUT_WCS` unused).

Because `muse_exp_combine` combines `PIXTABLE_REDUCED` tables rather than
resampled `DATACUBE_FINAL` cubes, and because both the `PIXTABLE_REDUCED`
intermediates and the loopback EDPS job repository (`db.json` and scratch
`products/`) are removed when HTCondor cleans up worker scratch, a later
"combine later" action would have to retain all four `PIXTABLE_REDUCED` tables
(~36 GB additional shared storage, increasing the shared free-space preflight
beyond the ~11.7 GB needed for four individual cubes), preserve or supply a
reviewed `OFFSET_LIST` plus the `FILTER_LIST` reference and `muse_exp_combine`
parameters, and invoke a standalone combination and `cube_qa` job. That action
remains deferred until a separately authorized combination-only test verifies
it.
