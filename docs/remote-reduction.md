# Remote reduction: first deployment

Musetto's archive discovery and local AI experiments remain independent of the
machine executing the ESO pipeline. A reduction machine needs EsoRex, MUSE
recipes, static calibrations, and optionally EDPS CLI. EsoReflex is not required
for headless execution.

## Storage and environments

Keep these locations separate and configurable:

```text
<software-root>/
├── venv/              # Dedicated Linux Python environment for ESO tools
├── install/           # Native EsoRex, MUSE recipes and scientific libraries
├── src/               # Official source kits, build logs and version records
├── config/edps/       # Initial configuration template, not a shared run database
└── cache/             # Python downloads and plotting cache

<workspace-root>/
├── data/              # Observations, associated calibrations and reference cubes
├── work/              # Processing work areas and bookkeeping
└── setup/             # Installation and diagnostic job scripts/logs
```

The existing shared Python environment is a reference, not an installation
target. Create a new venv for ESO, and install Python packages only through that
environment's `python -m pip`. Native C/C++ components belong under `install/`;
installing Python packages alone does not install the MUSE pipeline.

A source build can use the official ESO pipeline kit with an explicit writable
prefix. Keep the installer, package versions, source checksums and complete build
log. Avoid modifying shell startup files or unrelated user installations.

## HTCondor execution

The first concrete deployment uses Linux x86_64 and a shared filesystem.
Build and validate on a compatible worker OS. A mixed Ubuntu/AlmaLinux pool must
not silently run an Ubuntu-built Python/native environment on arbitrary workers.
Use explicit OS requirements until broader compatibility has been established.

Initial diagnostics should verify the actual worker's:

- Read and write access to the selected workspace and software roots.
- Ability to execute the dedicated venv, EsoRex and MUSE recipe entry points.
- Outbound network access, reporting failure separately from local checks.
- CPU/memory/disk allocation and job exit status.

Do not infer success from a pipeline ending in `head` or `tee`: preserve command
failures with `set -euo pipefail` or explicit status checks. Network access on the
front-end does not establish access from workers. Downloads can be staged before
submitting a processing job.

Request resources explicitly. Bound build concurrency and OpenMP threads by the
allocated CPU count; reduction requests must also account for the chosen number
of concurrent recipes and memory demand. Heavy builds and reductions belong in
scheduler jobs rather than on the access node.

## Runtime and EDPS

A session environment should activate the dedicated venv, select the installed
EsoRex binary and plugin directory, and expose only the matching native libraries.
Check `esorex --recipes` and `esorex --help muse_scibasic` on a worker before
running any scientific input.

EDPS CLI looks for `application.properties` and `logging.yaml` in its current
working directory, otherwise it falls back to user-home configuration and may
prompt for initialization. Use an explicit run working directory and configuration
instead of inheriting that fallback. Configure products and the bookkeeping
database in the workspace; keep independent runs' databases separate. Limits on
EDPS processes/cores and OpenMP threads must match the HTCondor allocation.

The installed configuration is a starting template, not a decision about
calibration association or scientific recipe parameters. No background service
should remain running after a validation job.

## Verified installation, 2026-11-23

The first deployment passed a scheduled worker check on Ubuntu 24, x86_64:

| Component | Installed version |
| --- | --- |
| Dedicated Python venv | 3.12.3 |
| EDPS | 1.8.1 |
| adari_core | 4.3.0 |
| MUSE pipeline and static calibrations | 2.11.6 |
| EsoRex | 3.13.11 |
| CPL | 7.4 |
| CFITSIO / WCSLIB / FFTW | 4.6.2 / 8.4 / 3.3.10 |
| Additional private libcurl | 8.23.0 |

The official MUSE kit checksum matched ESO's published `cksum` record. Its
bundled libraries and EsoRex built successfully, but MUSE's HDRL configure step
required libcurl development files absent from the host. Building
[libcurl from its official source](https://curl.se/download.html) into the same
private prefix resolved this without administrator changes. The MUSE component
was then resumed with `configure`, `make`, and `make install`; static calibrations
were copied from the matching official kit. Preserve both build logs.

CFITSIO was built before adding libcurl and has no optional FITS-over-URL support;
this setup stages FITS locally before processing. The system and existing shared
Python environment were not modified.

Verified checks: `pip check`, EsoRex recipe discovery and help for `muse_scibasic`,
`muse_scipost`, `muse_exp_combine` and `muse_exp_align`; no missing EsoRex shared
libraries; 67 static calibration FITS files; direct loading of `muse.muse_wkf`
(27 tasks, 35 data sources); and imports of all 15 supplied report modules.
The final worker job exited successfully. No EDPS server was started.

Activate the remote installation by sourcing its `environment.sh` in that
machine's shell. This activates the dedicated venv and sets the native binary,
library and plugin paths for that session. It does not activate the Mac's
Musetto environment. The EDPS configuration template lives under `config/edps/`.

These are software readiness checks, not a scientific reduction or report
validation with observations. See [acquisition](acquisition.md) for the subsequent
first-OB inventory and transfer procedure. Recipe parameter choices, scientific
review of associations and resource sizing for actual processing remain separate.

## Boundary with local Musetto

### Classify the staged inputs

Run `scripts/classify.py` on the machine that has the FITS inputs and ESO
software. After sourcing the ESO environment, add the directory containing
the installed `muse` workflow package to `PYTHONPATH`:

```sh
PYTHONPATH="$workflow_dir${PYTHONPATH:+:$PYTHONPATH}" \
    python classify.py "$inventory_path" --root "$dataset_root" > classification.json
```

The report shows the manifest category beside all rule matches from the
installed MUSE workflow. It distinguishes files with no match from files
omitted by the FITS reader. Classification recognises file types. Data
organisation is the subsequent EDPS step that checks which inputs can be
associated for a requested recipe or science product.

This helper calls the same EDPS classifier as the CLI in a single Python
process. The CLI on EDPS 1.8.1 can otherwise start a service automatically.
The Python adapter was checked against that installed version. The actual
dataset classification and data organisation belong to the integration test.

### Inspect the EDPS reduction plan

Stage `organize.py` alongside `classify.py` and use the same ESO environment
and workflow path. Run the following on the execution machine:

```sh
PYTHONPATH="$workflow_dir${PYTHONPATH:+:$PYTHONPATH}" \
    python organize.py "$inventory_path" --root "$dataset_root" \
    --config "$EDPS_CONFIG_DIR/application.properties" > organization.json
```

The default target, `object`, asks EDPS to plan the reduction through an
individual science product. The report includes the jobs EDPS would prepare,
their calibration associations and prerequisites, incomplete groups and files
that did not produce jobs. Start with `summary`, then inspect the relevant
`association_details` for a task. A status of `organized` indicates that EDPS
found a plan for the requested task and reported no incomplete jobs or groups.
Check that the number and identity of target jobs match the intended exposures
before execution.

The script uses EDPS 1.8.1 in organisation mode in a single process. It loads
the installed static calibrations and uses the local `breakpoints.json` beside
the supplied configuration. The configured association preference and the MUSE
`science_parameters` presets determine the plan. The result can differ from the
earlier direct EsoRex run. See the
[ESO tutorial](https://ftp.eso.org/pub/dfs/pipelines/libraries/edps/edps_tutorial_0.9.7.pdf).

For now, keep one concrete job reproducible before designing a general execution
API. Its eventual description needs input file identifiers/paths, set-of-frames,
recipe parameters, software versions, resource requests and expected products.
Return exit status, logs and compact diagnostics to the local machine. Transfer
large cubes only when required for analysis; intermediate pixel tables can remain
on the processing machine.

Qwen remains local and optional. Numerical QA is computed deterministically;
the model can help interpret unexpected failures using selected logs and evidence.

See [official references](references.md) for installation and scheduler details.

The first agreed scientific block is documented in [the scibasic pilot](reduction.md):
separate HTCondor preparation/processing jobs, frozen inputs and a stopping point
before sky subtraction and cube construction.
