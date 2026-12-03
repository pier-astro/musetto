# Musetto

Musetto is a prototype for reducing ESO MUSE observations and reviewing the
resulting data cubes. ESO EDPS and EsoRex organize and execute the reduction.
Musetto presents the plan, records the run and its products, and uses LangGraph
to ask for a decision when the available evidence requires scientific review.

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

## Prototype status

The cluster workflow has been validated for one `NFM-AO-N` OB and one
`WFM-NOAO-N` OB, both with dedicated SKY exposures. The local launcher has
been exercised with a stand-in worker. A local ESO reduction remains to be
validated. The [QA replay](notebooks/examples/qa_replay.ipynb) is an optional
example for studying the review decision graph using saved NGC 4748 products.

## License

Musetto is available under the [MIT License](LICENSE).
