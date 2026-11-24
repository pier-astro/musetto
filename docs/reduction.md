# Initial reduction blocks

The first scientific increment is deliberately limited to one OBJECT and its SKY
exposure from NGC 4748 OB 4246996. Both preparation and processing run as separate
HTCondor jobs on Ubuntu 24 workers; the access node only stages scripts, submits
jobs and reads small logs. No EDPS server or AI inference is needed for this block.

## Scientific scope and references

The MUSE 2.11.6 manual supplied in the official source kit defines input
classification in section 6.2.2, pre-processing in section 6.4, and the recipe,
products and QC in section 9.8. Use the installed workflow and release notes to
check defaults against that version, rather than relying only on an older tutorial.
See [official references](references.md).

`muse_scibasic` corrects detector effects and flat-field response and assigns
spatial/spectral coordinates, preserving individual detector pixels in pixel
tables. It also corrects wavelength offsets using isolated sky lines. It does
not yet perform the final sky subtraction, flux calibration or cube construction.
Compressed archive RAWs can be read directly by EsoRex; no unpacked copy is needed.

The agreed baseline uses the archive-associated master bias, flat, trace,
wavelength and geometry tables, twilight cube and raw ILLUM. Detector readout
and binning agree; flat/trace/wavelength/twilight/ILLUM match NFM mode. The
archive-associated static geometry is retained separately; its mode label is
not used as a blanket rejection rule. The WFM label of
the master bias does not invalidate it when its detector setup matches.
All master calibration overscan parameters agree with `vpoly`, `dcr`, sigma 30
and ignored edge width 3. Inconsistent overscan methods can cause artefacts even
when a recipe exits successfully (manual section 4).

No master dark is supplied, following the installed ESO workflow's `use_darks=no`
default. No optional BADPIX_TABLE was provided by the archive association. ILLUM
is included as agreed and matches the field/readout within the primary two-hour
window; its auxiliary raw association is uncertified, which remains recorded.
The `SKY_LINES` file flagged `match=extended` is not an input to this block.

Parameters explicitly set for the pilot include `nifu=-1`, `merge=true`,
`saveimage=true`, `resample=false`, `cr=none`, `crop=true` and the standard
5577.339/6300.304 Angstrom wavelength references. The installed EDPS rule disables
that wavelength correction for NFM exposures shorter than 150 s; our OBJECT/SKY
durations are 500/200 s. Other recipe defaults are frozen in the generated config.
`merge` combines reduced detector images; the pixel tables remain 24 files per
exposure (manual section 6.4).

## Prepare, inspect, execute

The concrete prototype is `scripts/scibasic_pilot.py`. It intentionally supports
only the first agreed OB; it is not a general Musetto reduction API.

```sh
# Run inside the preparation HTCondor worker job:
python scibasic_pilot.py --dataset "$DATASET_ROOT" --run "$RUN_ROOT" \
    --esorex "$ESO_ROOT/install/bin/esorex"

# Run inside a separate processing HTCondor worker job, after inspecting the plan:
python scibasic_pilot.py --dataset "$DATASET_ROOT" --run "$RUN_ROOT" \
    --esorex "$ESO_ROOT/install/bin/esorex" --execute
```

The default is our **preflight**, not a simulated numerical execution by EsoRex.
It checks all nine distinct input files against acquired hashes; verifies roles,
24 detector channels, setup and overscan consistency; and writes two SOFs, a
recipe config and `plan.json`. It creates no reduced science FITS. It refuses an
existing run directory so that previous evidence cannot be silently replaced.

Execution consumes the frozen plan and checks script/config/SOF fingerprints and
input sizes/modification times. It requires an HTCondor allocation of at least
8 CPU and 64 GiB requested memory, sets eight OpenMP threads, and processes the
OBJECT then SKY sequentially. A lock and existing-output checks prevent duplicate
execution. No automatic reduction retries or progression to another stage occur.

Preparation initially requests 1 CPU/2 GiB; processing requests 8 CPU/64 GiB,
100 GB scheduler disk and a two-hour runtime bound. The shared-workspace free
space check uses 100 GiB as a conservative pilot budget. HTCondor resource
requests describe the allocation; enforcement depends on pool policy. The
manual's general disk minimum is 1 TB, while about 381 GiB was free on the shared
filesystem at reconnaissance. This scoped budget does not establish sufficient
space for an unrestricted full cascade; measure actual output size first.

Keep submission files and scheduler logs alongside the deployment's setup
scripts. The first live run writes products under a distinct processing work
directory, leaving downloaded observations and calibrations unchanged.

## First checkpoint and later decisions

For each exposure, require 24 pixel tables and the combined reduced detector
image. Record exit code, elapsed time and cumulative peak child RSS. Validate
FITS structure and product categories, preserve native QC/warnings and create a
24-panel detector overview. The display samples every 16 pixels and clips each
panel at its own 1st/99th percentiles; scientific products are not altered.
This is an inspection aid, not exhaustive numerical QA of all pixel-table rows.

| Boundary | What can proceed automatically | What needs review |
| --- | --- | --- |
| Preflight | Inventory/hash/setup checks and explicit SOFs | Missing/conflicting input or incompatible calibration |
| scibasic pilot | The two agreed executions and deterministic diagnostics | Recipe failures, warnings, saturation and wavelength-shift QC, detector patterns |
| Post-processing | Only after agreeing the next block | SKY contamination/masking and SKY_LINES flag, response/telluric/astrometry consistency |
| Alignment/combination | After individual-exposure QA | Offsets, possible rotation errors, exposure rejection and chosen output grid |

## Dedicated SKY model

The next approved increment is `muse_create_sky` on the dedicated 200 s SKY
exposure, using its 24 scibasic pixel tables. It does not subtract sky from the
OBJECT or construct an OBJECT cube. The concrete script is `scripts/sky_model.py`;
it is an OB-specific prototype, not a public reduction API.

Preparation and execution are separate HTCondor jobs. Preparation verifies input
hashes/categories, freezes a SOF and config, and compares the archive-associated
`SKY_LINES` table against the installed 2.11.6 static atlas. The archive's
`match=extended` flag is retained; equality of scientific table contents and units
is checked independently of provenance headers. A discrepancy stops preparation
for review rather than silently replacing the calibration.

Inputs are the 24 `PIXTABLE_SKY` files, `EXTINCT_TABLE`, `STD_RESPONSE`,
`LSF_PROFILE` and `SKY_LINES`. As in the installed ESO SKY workflow, no
`STD_TELLURIC` is supplied at this stage. The standard selection parameters are
`fraction=0.75`, `ignore=0.05`, `lambdaref=7000`; wavelength bounds are explicitly
4750–9350 Angstrom for these cropped NFM inputs. The full generated config and
command preserve the remaining defaults (manual section 9.10).

Execution requests 8 CPU/64 GiB and 30 GB scheduler disk, with a two-hour bound;
preparation checks 50 GiB free shared storage. It runs once against frozen inputs
and refuses to overwrite an existing attempt. The five native products are
`SKY_IMAGE`, `SKY_MASK`, `SKY_SPECTRUM`, `SKY_CONTINUUM` and `SKY_LINES`.

Diagnostics keep separate spatial and spectral descriptions: finite/selected
area, median and robust spatial scatter, half-field median differences,
high-contrast spatial candidates, continuum summaries in three wavelength bands,
and the five strongest separated observed spectral peaks above the continuum.
The spatial threshold is median + 5 × 1.4826 MAD; it is a descriptive contrast
threshold, not a calibrated Gaussian significance. The 3 Angstrom peak spacing
only suppresses duplicate presentation of neighboring samples; it identifies
neither individual transitions nor physical blends. Native QC and warnings are
retained alongside two inspection figures.

The native `SKY_SPECTRUM` table uses `lambda/data/stat/dq`, whereas
`SKY_CONTINUUM` uses `lambda/flux`. Nonzero image/spectrum DQ flags are excluded
from diagnostics. Source inspection of 2.11.6 `muse_sky_master.c`, function
`muse_sky_continuum_create`, confirms that continuum values are obtained by
subtracting the fitted line model from spectrum `data` and interpolating, without
rescaling. Their FITS TUNIT labels differ (inherited spectrum versus generic
continuum schema); both are preserved in QA metadata and plots use the native
numerical scale. No absolute surface-brightness conversion or spectrum-mean SNR
is inferred from those labels/native `stat`. This continuum is not an
independent smooth fit; features measured above it depend on the fitted line
model and are not independent line detections.

These observed peaks are atmospheric-line **signal**, not sky-subtraction
residuals. Residual metrics require the subsequent OBJECT subtraction. No single
quality score, catalogue-wide collision warning list, or automatic veto based on
isolated peaks is introduced. Ordinary imperfections can be acceptable; review
should identify problems that could materially compromise the intended science.
Mask coverage is not independent evidence of uncontaminated sky, and a spatially
uniform diffuse contaminant may evade these checks. Mask-sensitivity experiments
and target-line overlap checks remain deferred.

The scibasic pilot's stopping point was `pilot_complete_review_pending`, not scientific
acceptance. Keep large pixel tables on the worker filesystem; return compact
QA, logs and plots to the local machine. The separately approved SKY increment
above extends that boundary to `sky_model_complete_review_pending`. Stop before
`muse_scipost` or combining exposures. The remaining three OBJECT exposures in
the OB and the other two OBs are outside these increments.

## First live checkpoint, 2026-11-23

Both native recipe calls exited 0. Each produced 24 pixel tables and a combined
reduced detector image; total scientific FITS size was 27.79 GB. The recipe calls
took 150.5 s (OBJECT) and 146.0 s (SKY); the scheduled processing job, including
diagnostic generation, took 358 s. HTCondor reported 9766 MiB memory usage;
cumulative peak child RSS was 8.39 GiB. Resource requests are not measured usage.

Native QC counted 14 saturated pixels for OBJECT and 6 for SKY. Applied wavelength
offsets across IFUs ranged from -0.07875 to +0.10164 Angstrom for OBJECT and
-0.13938 to +0.04144 Angstrom for SKY. These measurements are recorded for review,
not used as invented scientific acceptance thresholds.

Each call logged 24 repeats of one warning about missing RTC tables in the
auxiliary ILLUM. Inspection of `muse/muse_basicproc.c`, function
`muse_basicproc_process_rtcdata`, shows that the skip affects computation of AO
performance indicators for that image. It does not discard illumination
correction; both recipe logs explicitly record ILLUM application. The original
warnings are preserved. No parameters were changed or reductions repeated in
response to that warning.

## Dedicated SKY checkpoint, 2026-11-24

The native `muse_create_sky` run succeeded once in 266.1 s, producing all five
products. Peak child RSS was 14.79 GiB with 8 CPU/64 GiB requested. A wrapper QA
schema error was repaired in separate QA-only worker jobs; the scientific recipe
was not repeated. Frozen original and corrected source snapshots accompany the
run evidence. All five FITS products passed structural/category checks.

The ESO mask selected 65,368 of 91,746 valid image pixels (71.25%). The overview
shows coherent spatial bands: row-median 10th/90th percentiles are 1.9782/3.5709
on the native scale, with their span equal to 63.7% of the image median.
This is an observed structure to track, not a calibrated rejection threshold or
an identified contamination source. Small half-field differences alone would
miss it. Its origin and effect on subsequent OBJECT subtraction remain unresolved.
The next scientific checkpoint must assess whether it causes materially harmful
background or residual structure; successful recipe execution does not settle
that question. No OBJECT subtraction or combined cube has yet been produced.

## First OBJECT post-processing baseline

The next approved stage runs `muse_scipost` on the first 500 s OBJECT only,
`MUSE.2025-04-27T01:56:26.818`. The concrete script is
`scripts/scipost_first.py`, with separate preparation, native execution and QA
worker jobs. It uses the 24 OBJECT pixel tables, archive-associated extinction,
response, telluric, LSF, NFM astrometry and filter calibrations, plus the dedicated
SKY line model and continuum. Hash checks and frozen SOF/config/source snapshots
protect this concrete baseline; previous products are not overwritten.

The sky method is `model`: subtract the external SKY continuum and refit line
groups on the OBJECT. The selected fraction is 0.2, ignored fraction 0.05,
matching the installed workflow's model-mode helper. No claim is made that this
region is empty of galaxy emission. ILLUM was already applied in scibasic.
`autocalib=none` retains the default; no deepfield self-calibration is inferred
safe for this galaxy-filled NFM field. `RAMAN_LINES` is omitted consistently with
the installed workflow default `use_raman=no`.

Save the individual reduced pixel table, sky diagnostics and single-exposure cube
(`cube,individual,skymodel`). Use `sdpCube`, drizzle, 0.025 arcsec spatial pixels,
1.25 Angstrom spectral pixels, 4750–9350 Angstrom bounds, barycentric velocity
correction, telluric correction and NFM astrometry. There is no exposure alignment
or combination at this stage. Preparation checks 80 GiB free; execution requests
8 CPU/64 GiB and 80 GB scheduler disk, bounded to three hours; QA requests
1 CPU/8 GiB, bounded to one hour.

Inspect native QC, warnings, finite data/positive variance coverage and sampled
white/blue/red maps. Monitor the geometrically outermost quarter of the available
field, explicitly allowing galaxy emission. Keep band medians/MADs separate from
the strongest signed local excursions relative to a 31-sample running median.
The running median modifies diagnostic curves only. Wavelengths are in the output
cube frame; no observer-frame catalogue matching is performed. Median
flux/sqrt(pixel variance) is descriptive, not a significance of the median;
resampling correlations are not removed. No isolated spike, band structure or
single score triggers automatic scientific rejection or tuning.

The user identifies slice/illumination structure as a plausible explanation for
the dedicated-SKY bands. Treat this as an interpretation to follow through in
the final product, not a confirmed cause or a reason to retune the intermediate
image immediately. Review the first cube before further exposures or correction
strategies are introduced.

## Alignment design boundary

The user requests a distinct alignment/combination checkpoint: reject or penalize
sources close to the usable footprint boundary, prioritize bright compact
unsaturated sources, and show grayscale images with clear colored source/match
circles. Agentic review may assess those overlays; measured offsets, matching
residuals and stability must remain deterministic. Few-source NFM fields may
require the AGN nucleus rather than multiple field stars; one source cannot
independently constrain rotation/distortion. A maximum source count alone is not
an alignment-quality criterion.

Prefer existing ESO tools before writing a likelihood or detection algorithm.
Inspection of the installed 2.11.6 workflow shows `muse_detection` and
`muse_alignment`: the NFM helper sets border distance 5 pixels, initial threshold
3 sigma and 1–45 detected sources; the alignment helper keeps 15 brightest
sources, enables weights and uses staged search radii. These are existing
workflow choices to evaluate, not thresholds newly validated for NGC 4748 or
hard-coded requirements for Musetto. Boundary handling should eventually follow
the actual coverage mask, not just rectangular array edges. No alignment script,
new likelihood, agent loop or combination is implemented/authorized in the
single-OBJECT stage. The user-cited tutorial motivates the visual review; its
contents have not been independently reviewed here.

## First single-OBJECT cube checkpoint, 2026-11-24

The first native `muse_scipost` run exited 0 in 488.39 s, child peak RSS
23.94 GiB; the separate QA job exited 0 in 20 s. All seven native FITS products
passed structural/category checks. The external SKY continuum is reused, not
written again as a new output. This completed the first single-exposure chain;
the other OBJECTs and full-OB combination remain pending.

The cube has DATA/STAT shape (3681,311,319), barycentric air wavelengths
4749.8457–9349.8457 Angstrom. The finite-data and positive finite variance coverage
are both 89.488%, including spatial footprint and spectral masking. The outer
monitor lacks data over 5781.10–6048.60 Angstrom, consistent with the NFM AO notch
region (native source bounds 5780–6050 Angstrom before velocity correction).
Coverage fractions must not be interpreted as detector-failure rates.

The nucleus and surrounding galaxy are clear in the white/blue/red overview;
the prominent bands of the dedicated SKY no longer dominate those views.
This does not exclude faint slice residuals under a source-dominated stretch.
Outer-field spectra retain a nonzero continuum and localized positive/negative
features, which may contain galaxy, atmospheric or subtraction contributions.
No extra correction or parameter tuning was introduced solely to flatten them.

Eight native warnings concern QC header types/unused fields; the recipe log
explicitly confirms external continuum application. QC SKY_CONT_FLUX=-999 is a
metadata sentinel, and FWHM median=0 with two detections is not a zero-width PSF
(manual 9.12.5). The two detections remain candidates for later inspection,
not automatically accepted astrometric references. All 31 project tests passed.
