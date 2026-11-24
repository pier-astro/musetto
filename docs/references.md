# Scientific and archive references

Consult the owning ESO documentation when making reduction decisions. Record
the pipeline version actually used and check the matching manual and release
notes. A tutorial illustrates a workflow; it does not override current manuals.

## MUSE reduction and quality assessment

- [Weilbacher et al. 2020, MUSE pipeline algorithms](https://arxiv.org/abs/2006.08638):
  especially sections 3.9.1–3.9.3 for atmospheric-line groups, offset-sky models
  and subtraction. Check algorithm details against the installed pipeline version.
- [MUSE pipeline documentation and release notes](https://www.eso.org/sci/software/pipelines/muse/):
  entry point for releases, known issues and installation requirements.
- [MUSE Pipeline User Manual distributed with 2.11.6](https://ftp.eso.org/pub/dfs/pipelines/muse/muse-pipeline-manual-2.11.6.pdf):
  especially section 4 (known issues), 6.2 (classification and association),
  6.5 (post-processing), and 6.6 (combining exposures). Check section 3.1
  before choosing the machine for full reductions.
- [MUSE instrument manuals](https://www.eso.org/sci/facilities/paranal/instruments/muse/doc.html):
  observing modes and instrument documentation.
- [ESO MUSE data-processing FAQ](https://support.eso.org/en-US/kb/articles/data-processing-of-muse-data-faqs):
  includes reduced-product discovery and rotation-offset troubleshooting.
- [MUSE instrument news](https://www.eso.org/sci/facilities/paranal/instruments/muse/news.html):
  check date-dependent instrument limitations against observation dates.
- [LPO Users Workshop 2020: MUSE Reflex tutorial](https://www.youtube.com/watch?v=qEKo2LJhAVo):
  user-selected ESO tutorial. Title and publisher were verified on 2026-11-23;
  the video content/transcript has not yet been reviewed in this project.

## Archive discovery and associations

- [ESO programmatic access](https://archive.eso.org/cms/eso-data/programmatic-access.html):
  raw observations, reduced products, DataLink provenance and calibration selection.
- [ESO programmatic examples](https://archive.eso.org/programmatic/).
- [Astroquery ESO documentation](https://docs.astropy.org/projects/astroquery/en/latest/eso/eso.html):
  an existing project-independent client for name-based queries and header access.
- [ESO Phase 3 data streams](https://www.eso.org/sci/observing/phase3/data_streams.html):
  verify each collection's coverage before expecting a pre-reduced counterpart.

## Headless and remote reduction

- [ESO Homebrew installation](https://www.eso.org/sci/software/pipe_aem_brew.html):
  current macOS pipeline packages and the official ESO tap.
- [ESO MacPorts retirement and migration](https://www.eso.org/sci/software/pipelines/installation/macports.html):
  discontinued repository, migration order and removal of legacy ESO packages.
- [ESO source installations without EsoReflex](https://www.eso.org/sci/software/pipe_aem_source.html):
  isolated installation prefixes and pipeline-kit installation.
- [ESO source-build prerequisites](https://www.eso.org/sci/software/pipelines/installation/software_prerequisites.html):
  distinguish base development tools from dependencies supplied by a source kit.
- [EDPS documentation](https://www.eso.org/sci/software/edps.html):
  command-line operation, dedicated Python environments and supported pipeline
  installation methods. Check current compatibility before mixing EDPS with
  containerized pipeline installations.
- [HTCondor 23 job submission](https://htcondor.readthedocs.io/en/23.0/users-manual/submitting-a-job.html):
  explicit resources, environment, input/output paths and execution requirements.
- [ESO pipeline containers](https://www.eso.org/sci/software/apptainer.html):
  an alternative for isolated EsoRex execution; runtime availability alone does
  not establish permission to build or execute images at a particular site.

Raw category (`DPR.CATG`) and exposure type (`DPR.TYPE`) are distinct:
both OBJECT and SKY exposures can have category SCIENCE. Preserve both fields.
Keep programme IDs, observation-block IDs, execution times, template sequences,
and individual archive dataset IDs distinct when grouping observations.
