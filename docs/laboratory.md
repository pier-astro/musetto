# Laboratory layout

The agreed layout separates shared project material, private local context,
reusable AI assets, and scientific observations:

```text
/Volumes/Pier-SSD/
├── projects/musetto/
│   ├── AGENTS.md
│   ├── INSTRUCTIONS.md
│   ├── MANIFEST.md
│   ├── docs/
│   ├── src/
│   ├── notebooks/
│   ├── tests/
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── scripts/environment.sh
│   ├── .local/                 # Private, ignored by Git
│   │   ├── state.md
│   │   └── notes.md
│   └── .venv/                  # Recreated with uv, ignored by Git
├── ai/
│   ├── models/                 # Shared model weights
│   └── cache/uv/               # Shared uv cache
└── data/muse/                  # Observations and reduction products
```

The existing `logo/` directory is retained. The first read-only archive workflow
is in `src/musetto/archive.py`, with a notebook in `notebooks/` and offline checks
in `tests/`. See [the archive guide](archive.md) for usage and contracts.
The generic `sci-coder` skill is supplied by the agent environment and is not
duplicated here. Future project-specific skills belong in `.agents/skills/`;
that directory will be created when needed. A public README is deferred until
there is a useful workflow to introduce.

Heavy ESO processing can use a separate Linux machine. See
[remote reduction](remote-reduction.md) for the verified first deployment,
environment separation and scheduler constraints. Local archive discovery and
optional Qwen inference remain independent of that processing installation.

## Local setup

The volume was verified as APFS on 2026-11-23 using the mounted filesystem
information. `diskutil info` was unavailable in the execution environment.
No formatting or volume settings were changed.

From the repository root, source `scripts/environment.sh` before running `uv`. For a
different mount point, set `MUSETTO_SSD_ROOT` before sourcing it. For a new SSD,
create the shared directories once:

```sh
source scripts/environment.sh
mkdir -p "$OLLAMA_MODELS" "$UV_CACHE_DIR" "$MUSE_DATA_DIR"
uv sync --locked --group notebook --python-preference only-system --no-python-downloads
source .venv/bin/activate
```

Python 3.11 is the initial development interpreter. The project does not download
Python automatically with the command above. `.venv/` and the uv cache live on
the SSD; the existing Python executable and uv installation remain on the Mac.
Recreate `.venv/` after moving the checkout or changing machines.
Run `deactivate` to leave the Python environment. Closing the terminal also
discards the session's storage settings. No background service is started.

`pyproject.toml` and the generated `uv.lock` stay at the repository root, where
uv expects to find them. The lockfile records resolved dependencies and belongs
in Git; `.venv/` contains the installed environment and is excluded from Git.

The environment file sets paths only for the current shell and its children.
It does not change shell startup files or running applications. The uv cache
setting follows the official [uv cache documentation](https://docs.astral.sh/uv/concepts/cache/).

## Local ESO pipeline

On Apple Silicon, the local MUSE installation uses the official `eso/pipelines`
Homebrew tap under `/opt/homebrew`. The initial aligned versions are MUSE 2.11.6
(package 2.11.6-1), EsoRex 3.13.11 and CPL 7.4, matching the remote pipeline and
execution-tool versions. Native dependency versions can differ between macOS
and Linux; record them when comparing results rather than assuming bitwise
identical processing.

```sh
/opt/homebrew/bin/esorex --version
/opt/homebrew/bin/esorex --recipes
/opt/homebrew/bin/esorex --help muse_scibasic
```

MUSE recipe plugins and static calibrations are available through
`/opt/homebrew/lib/esopipes-plugins/muse-2.11.6` and
`/opt/homebrew/share/esopipes/datastatic/muse-2.11.6`. This native installation is
independent of Musetto's Python venv. Installing MUSE does not install EDPS or
EsoReflex; remote processing currently supplies EDPS.

The previous ESO-only MacPorts installation was fully removed after validation,
including its unused dependencies, build account, cache, startup registrations
and shell-path references. Verification records are kept in private local context.

ESO discontinued its MacPorts repository in September 2026. Follow the
[official Homebrew installation guide](https://www.eso.org/sci/software/pipe_aem_brew.html)
for future updates. Verify the target MUSE version before upgrading if it must
remain aligned with the reduction server. Avoid an unrelated global package
upgrade as part of a pipeline change.

## Optional local inference

Ollama and model weights are not part of the initial setup. If Ollama is later
installed, start `ollama serve` in a terminal that has sourced `scripts/environment.sh`
so that the server uses the shared model directory. Stop that foreground server
with Ctrl-C before ejecting the SSD.

A macOS Ollama application launched separately does not inherit these terminal
settings. Its configuration is a separate decision; see the official
[Ollama FAQ](https://github.com/ollama/ollama/blob/main/docs/faq.mdx).
Do not download a model until its concrete task and resource budget are chosen.

## Local context and backup

`.local/state.md` records current progress and verified limitations.
`.local/notes.md` contains only user-requested personal notes. Neither is needed
to run the shared project; both are excluded from Git.

Git exclusion provides no backup. Copy `.local/` to a separate physical device
or an existing private backup destination after meaningful work. Keep dated
snapshots so that an accidental edit does not replace the only good copy.
The backup destination and schedule have not been selected, and no backup job
is configured. Scientific observations need their own backup policy too.

## Cleanup and sharing

- `.venv/` can be deleted and recreated with `uv sync --locked` after sourcing
  `scripts/environment.sh`; use the startup command above to avoid Python downloads.
- `uv cache prune` can remove unused cache entries. The cache is shared, so
  cache cleanup affects other projects' ability to reuse cached downloads.
- Keep original observations distinct from generated reductions and reports.
- Review `git status` and staged files before sharing. Models, observations,
  credentials and private context must stay outside shared commits.
- Local Git initialization is separate from publishing: no remote repository,
  public upload, or initial commit is created by this setup.
