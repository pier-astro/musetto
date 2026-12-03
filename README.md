# Musetto

*Your little MUSE reduction assistant.*

Musetto is a small Python project for reducing observations from MUSE, the
integral-field spectrograph on ESO's Very Large Telescope. I started it to
simplify my own reductions and spend less time managing the process before
moving on to the scientific analysis.

It uses the official ESO reduction software, helps organize and track runs,
and checks the resulting data products. When something needs a closer look,
Musetto presents the relevant evidence and asks for a decision. You can use
it from a notebook, on your own or with the help of an AI agent.

## Start here

From the repository root, install the Python environment with
[uv](https://docs.astral.sh/uv/):

```sh
uv sync --locked --group notebook
```

Open one observer notebook with the project's `.venv/bin/python` kernel:

- [SSH and HTCondor](notebooks/observer_notebook_ssh.ipynb) for cluster
  execution. Save the run ID to check progress after closing the notebook.
  Finished FITS products stay on the cluster until you copy them.
- [Local execution](notebooks/observer_notebook_local.ipynb) for a synchronous
  run on a machine with an ESO environment and sufficient resources. Start
  with the organization preview.

You can search the ESO archive from either notebook. A reduction also needs
a staged FITS inventory, a reviewed EDPS request, and a working ESO
installation on the execution machine. See [data acquisition](docs/acquisition.md)
and [workflow setup](docs/workflow.md#configure-a-staged-ob-once).

## How it works

ESO EDPS and EsoRex handle the actual reduction. Musetto keeps track of the
runs and their products, performs quantitative quality checks (QA), and uses
a small LangGraph workflow to handle scientific review.

If a check passes, no further decision is needed for that check. Otherwise,
Musetto shows what went wrong, which products are available, and what the
options are. Evidence and decisions are saved so you can close the notebook
and come back later.

![Musetto reduction and scientific review workflow](docs/images/reduction-workflow.svg)

## Using Musetto with an AI agent

A capable AI agent can already help with a MUSE reduction. What I find useful
about Musetto is that the agent does not need to work out the same routine
steps every time. It can use the existing workflow and focus on unexpected
failures or scientific diagnostics that need interpretation.

![Continuous LLM orchestration versus selective reasoning with Musetto](docs/images/selective-ai-reasoning.svg)

This should help reduce repeated reasoning and token consumption, although
I have not benchmarked the savings. Musetto itself does not require or
automatically call an LLM.

Example prompt for an agent with access to the installed project:

> Use Musetto to reduce my MUSE observations following its documented workflow.
> Reuse existing runs and products, and let the software handle routine
> processing and quantitative QA. Focus your reasoning on flagged diagnostics
> or unexpected failures. Ask for approval before changing scientific
> parameters or accepting a scientifically questionable result. Report the
> available products, QA outcomes, and unresolved limitations.

## Current status

Musetto has been extensively tested on remote computing infrastructure and validated on MUSE observations in both Narrow Field Mode (`NFM-AO-N`) and Wide Field Mode (`WFM-NOAO-N`), using dedicated SKY exposures.
A local execution workflow is also available, although full validation with the ESO pipeline is currently limited to remote execution.
The [QA replay notebook](notebooks/examples/qa_replay.ipynb) provides an optional example for exploring the scientific review and decision-making workflow.

## Looking ahead

An LLM could eventually take a more direct role in the review workflow.
Small models that fit on a laptop with 16 GB of RAM can be useful, but I
would not always trust their scientific judgment. More capable cloud models
are another option, though direct integration introduces API costs.

For my current projects, I mostly reduce individual observations. Reviewing
flagged cases myself or asking an external AI agent through an existing
subscription works well without a separate API integration. I can see direct
LLM integration becoming more useful for large batches of observations, but
for now I do not see much need to add that complexity.

## License

Musetto is available under the [MIT License](LICENSE).