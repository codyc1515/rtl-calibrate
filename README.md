# RTL calibrate

A receive-only, headless Linux service that calibrates RTL-SDR oscillator error against LTE downlink synchronisation and reference signals. It discovers receivers by USB serial, actively warms each receiver, searches a 100 kHz carrier raster, repeats measurements of decoded cells, rejects weak detections and outliers, and tests the recommended integer correction against fresh RF observations. No GSM, desktop, modem, SIM, network registration, or transmit hardware is used.

The Python supervisor uses the existing [Evrytania LTE Cell Scanner](https://github.com/Evrytania/LTE-Cell-Scanner) DSP. A narrowly scoped patch adds full-precision structured measurements, serial-based selection, active warmup, and direct `rtlsdr_set_freq_correction` verification. The container compiles only CellSearch, not the graphical tracker. The Python application has no third-party runtime dependencies.

**Validation status:** Python unit/integration tests have been run locally. Docker and an RTL-SDR were unavailable in the development environment. Native builds, ARM64 execution, real-IQ replay, USB hotplug, and live RF accuracy must pass the supplied container CI and hardware procedure before production use. No live calibration result is claimed.

## Portainer deployment with prebuilt images

Use [compose.portainer.yaml](compose.portainer.yaml) in Portainer's **Web editor** on the Linux **Docker Standalone** host connected to the receivers. This file pulls `ghcr.io/codyc1515/rtl-calibrate:latest`; it has no build step, environment file, or group setup. Docker selects ARM64 on a 64-bit Raspberry Pi and AMD64 on an x86 Linux host. The image must be published successfully before this file can deploy.

### First image publication

1. Merge the image-publishing workflow into `main`. The **Build and publish container images** workflow runs on pushes to `main`, version tags beginning with `v`, and manual runs. Pull requests run the same native build/tests without publishing.
2. In GitHub **Actions**, wait for both architecture jobs and **Publish multi-architecture tags** to succeed. A manual run on `main` can retry publication. Manual runs on other branches build/test only.
3. Open your GitHub profile's **Packages → rtl-calibrate → Package settings** and make the package **Public** if it is private. GitHub initially creates container packages as private; public packages allow anonymous pulls. Alternatively, add a GHCR registry credential with `read:packages` access in Portainer.
4. If publishing reports a permissions error, check that repository/organisation Actions policy permits the workflow's `packages: write` permission. The workflow uses `GITHUB_TOKEN`; no manually supplied publishing token is required for the normal repository-linked package.

The workflow runs on native `ubuntu-24.04` AMD64 and `ubuntu-24.04-arm` ARM64 runners, caches the builds, runs Python tests and the real recorded-IQ replay, smoke-checks the production image, and publishes a combined manifest only after both architectures pass. Its job summaries record uncompressed production image sizes. PRs never log in or publish, and release tags do not move `latest`.

### Deploy in Portainer

1. Stop the previous calibration stack so it releases the receivers. If updating an existing stack, keep its name and the `calibration-history` volume declaration to reuse its history. Do not delete the persistent volume.
2. Select the Docker Standalone environment with the attached SDRs. Open **Stacks → Add stack → Web editor** and name the stack `rtl-calibrate`, or replace the Compose content in your existing Web editor stack.
3. Paste the complete contents of [compose.portainer.yaml](compose.portainer.yaml). Change the inline environment settings as needed; no `.env` or `stack.env` file is used.
4. Click **Deploy the stack**. When updating an existing stack, enable the option to re-pull the image so Docker fetches the new `latest` manifest. This downloads the runtime image instead of compiling on the Pi.
5. Open the container's **Logs** to see warmup, scanning and calibration reports. In **Console**, choose `/bin/sh` and run `python3 -m rtl_calibrate.cli devices` to list receivers. Each receiver must have a unique nonempty serial. Up to two receivers calibrate concurrently by default.
6. Inspect completed UUID-named reports under `/data` using `python3 -m json.tool /data/<run-uuid>.json`. A healthy container only confirms supervisor liveness; report `status: verified` confirms a successful calibration.

The Portainer file explicitly runs as root (`user: "0:0"`) on standard rootful Docker, with Docker\'s normal capability defaults, a read-only root filesystem, and no privileged mode. The normal root capability set lets the service access USB device nodes and write history owned by the image default UID 10001. The SDR group and udev permission setup in the non-root instructions below is unnecessary for this deployment. The bus mount and character-device rule preserve USB access across reconnects. Host DVB driver ownership, other radio applications, rootless/user-remapped Docker or host security policy can still prevent access.

If an older Portainer stack repeatedly fails with `sqlite3.OperationalError: unable to open database file`, remove the entire `cap_drop: [ALL]` block and keep `user: "0:0"`. No `cap_add` block is needed. Redeploy with the existing writable `calibration-history:/data` volume. The image creates `/data` as UID 10001, and dropping every capability prevents root from bypassing those owner permissions. Restoring Docker's normal capability defaults fixes this without an image update or deleting history. If it still fails, check the volume is writable, `DATA_DIR=/data`, free space, and that `history.sqlite3` is a regular file.

The registry publishes `latest` for successful `main` builds, `sha-<full-commit-sha>` for each published build, and the exact `v*` tag for version-tag builds. Pin the `image:` value to a SHA tag or manifest digest when you want controlled upgrades. For example, inspect the published architectures with:

```sh
docker buildx imagetools inspect ghcr.io/codyc1515/rtl-calibrate:latest
```

If deploying under a different stack name, Docker creates a different stack-prefixed volume. To use an existing history volume, set its actual name explicitly in the Compose top-level volume definition:

```yaml
volumes:
  calibration-history:
    external: true
    name: YOUR_EXISTING_HISTORY_VOLUME
```

The production image contains a stripped native binary and a compressed corresponding-source archive at `/usr/local/share/rtl-calibrate/corresponding-source.tar.xz`. Git metadata and captured-IQ `.it` files are excluded; replay IQ is copied only into the test image. The archive retains the patched scanner, Python source, licenses and rebuild scripts. To extract it on your host, copy it with `docker cp <container-name>:/usr/local/share/rtl-calibrate/corresponding-source.tar.xz .` and use `tar -xJf corresponding-source.tar.xz`. No measured size reduction is claimed until the workflow has built both images.

## Linux deployment (non-root, local build)

Use a Linux AMD64 machine or Raspberry Pi with a **64-bit ARM64 OS**, Docker Engine and Compose v2. Docker Desktop on macOS/Windows does not provide this Linux USB passthrough path. Connect a suitable antenna. Other SDR applications must release the receiver while calibration runs.

1. Create a host group for USB access, or use an existing SDR group:

   ```sh
   sudo groupadd -f sdr
   getent group sdr
   ```

2. Add a host udev rule granting that group access to your receiver. Obtain the VID/PID with `lsusb`. For the common `0bda:2838` ID, `/etc/udev/rules.d/60-rtl-calibrate.rules` contains:

   ```udev
   SUBSYSTEM=="usb", ATTR{idVendor}=="0bda", ATTR{idProduct}=="2838", GROUP="sdr", MODE="0660"
   ```

   Add separate rules for other actual IDs; do not grant access to every USB device. Run `sudo udevadm control --reload-rules` and reconnect the receivers. If the host DVB driver claims them, blacklist `dvb_usb_rtl28xxu` on the host and reboot, or unbind the specific receiver. This affects DVB TV use on that receiver.

3. Configure and build:

   ```sh
   cp .env.example .env
   # Set SDR_GID in .env to the numeric GID shown by getent.
   docker compose build
   docker compose run --rm calibrate devices
   docker compose up -d
   docker compose logs -f calibrate
   ```

   Every attached receiver needs a unique, nonempty serial. Factory serial duplicates are refused; assign unique serials using the host's `rtl_eeprom` tool before deployment. Model/vendor come from USB descriptors; this identifies the reported product, not an independently authenticated hardware revision. A serial filter is optional.

The service runs as UID 10001 with the host SDR group, drops all capabilities, uses a read-only root filesystem, and requires no privileged mode. `/dev/bus/usb` is bind-mounted so reconnects with new USB device numbers remain visible; the cgroup grants character major 189 read/write access. Host udev permissions still restrict access to the chosen SDR group. Rootless Docker and additional host LSM policies may need explicit USB configuration; use rootful Docker with the non-root container user as the baseline. A fixed `devices: /dev/bus/usb/001/002` mapping does not survive re-enumeration.

The named `calibration-history` volume persists JSON reports and SQLite history, and Docker initializes its ownership from the image's `/data`. For an existing volume or host bind mount, give UID 10001 write access. Keep one service per history directory; a file lock prevents competing writers/radio supervisors. No EEPROM correction is written and no persistent driver setting is changed.

## One-off and periodic operation

```sh
# Stop the daemon first: receivers must have one owner.
docker compose stop calibrate
docker compose run --rm calibrate once
# Periodic operation, initially immediate, then INTERVAL_SECONDS after success:
docker compose up -d
# Inspect liveness:
docker compose exec calibrate python3 -m rtl_calibrate.cli health
# Show effective, validated configuration:
docker compose run --rm calibrate config
```

`once` processes every selected, attached receiver, prints one JSON report per receiver, and exits 0 only if all were verified; 1 means an unsuccessful calibration, 2 means configuration/device discovery failure or no selected receivers. `daemon` polls indefinitely, retries failed calibrations, and recalibrates successful receivers on schedule. Receiver jobs run concurrently, bounded by `MAX_PARALLEL_DEVICES` (default 2). Each serial has at most one active job and its own warmup, timeout, correction, native session and SQLite connection. Additional receivers wait for a worker slot. Set the limit to 1 on an overloaded host. Removal seen during polling invalidates its schedule; a returning serial gets a new warmup. A disconnect during a scan produces a persisted `device_error` and a bounded retry.

Each native subprocess has a hard deadline; CPU overload, a hung USB read, and backend errors fail the run rather than generating a correction. Discovery and repeated measurements share `TIMEOUT_SECONDS`, beginning after the configured warmup allowance. The backend captures fixed 80 ms IQ blocks, with at least 1.5 s of AGC settling when a native scanner session opens. The persistent backend (default) keeps one process and USB handle per active receiver and reuses AGC/FFT state across probes. It releases the receiver before an rtl_power survey and at the end of calibration. Each retune has a configurable 50 ms settling pause followed by a USB buffer reset; increase it if your tuner needs more settling time. Set `PERSISTENT_BACKEND=0` for legacy one-process-per-probe operation. `MEASUREMENT_SECONDS` sets the minimum elapsed observation span per accepted cell, not the size of one IQ capture. The measurement/discovery timeout starts after warmup completes. Every native request remains bounded and cancellable; crashes, disconnects or protocol failures close that receiver's session before retry.

## Configuration

For local builds, copy `.env.example` to `.env`; for Portainer, edit the inline `environment` values in `compose.portainer.yaml`. All application settings are environment variables; unknown environment names are ignored. Durations are seconds and frequency values are integer Hz.

| Variable | Default | Meaning |
|---|---:|---|
| `BANDS` | `28,8,3,1` | Ordered FDD LTE band presets. Also supports 5, 7, 20. Band 28 first. |
| `SCAN_RANGES` | empty | Overrides bands; comma-separated single Hz values or inclusive `start:end` ranges, on a 100 kHz raster. |
| `MAX_FREQUENCY_HZ` | 1766000000 | Configured tuner ceiling; unsupported higher raster points are omitted. Set for your actual tuner. |
| `SERIALS` | empty | Comma-separated exact serial allowlist; empty selects all unambiguous devices. |
| `WARMUP_SECONDS` | 300 | Active tuned USB sampling before measurements. |
| `MEASUREMENT_SECONDS` | 60 | Minimum elapsed sample span for each accepted cell. |
| `TIMEOUT_SECONDS` | 3600 | Discovery, measurement and verification time budget after warmup allowance. |
| `SCAN_TIMEOUT_SECONDS` | 30 | Maximum one-frequency backend execution time, plus warmup on first call. |
| `INTERVAL_SECONDS` | 86400 | Delay after a successful calibration before recalibration. |
| `POLL_SECONDS` | 10 | Device discovery polling and retry delay after failure. |
| `TARGET_PPM` | 0.5 | Maximum accepted uncertainty envelope; fractional PPM. |
| `REFERENCE_FLOOR_PPM` | 0.1 | Systematic uncertainty floor; engineering assumption, not measured station certification. |
| `OUTLIER_FLOOR_PPM` | 0.5 | Minimum distance for robust outlier rejection. |
| `MAX_DRIFT_PPM_MIN` | 0.1 | Maximum absolute per-cell fitted drift slope. |
| `MIN_MARGIN_DB` | 3 | Minimum PSS correlation margin above the scanner detection threshold. |
| `MAX_ERROR_PPM` | 150 | Full acquisition fallback range and absolute oscillator error acceptance limit. |
| `QUICK_SCAN_PPM` | 10 | Initial acquisition and corrected-residual search range, clipped to `MAX_ERROR_PPM`. |
| `SURVEY_ENABLED` | 1 | Enable spectrum-assisted acquisition; set 0 to disable. |
| `SURVEY_SECONDS` | 2 | rtl_power integration interval per contiguous range; a full sweep may take longer. |
| `SURVEY_TIMEOUT_SECONDS` | 30 | Total hard time limit for all survey ranges on one receiver. |
| `SURVEY_MARGIN_DB` | 6 | Broadband power margin above the estimated noise floor. |
| `SURVEY_MAX_CANDIDATES` | 64 | Maximum candidate centers promoted ahead of the full raster. |
| `SURVEY_GAIN` | 20 | Requested survey tuner gain in dB; `auto` permits automatic gain. |
| `RTL_POWER` | /usr/bin/rtl_power | Spectrum-survey executable included in the image. |
| `MAX_PARALLEL_DEVICES` | 2 | Maximum concurrent receiver calibrations. Set 1 for sequential operation. |
| `PERSISTENT_BACKEND` | 1 | Reuse native scanner/USB state between probes; 0 enables the legacy backend. |
| `TUNE_SETTLE_SECONDS` | 0.05 | PLL/AGC settling pause after each retune, before discarding queued USB data. |
| `STABILITY_WINDOW_SECONDS` | 180 | Rolling interval for stability statistics; must cover `MEASUREMENT_SECONDS`. |
| `REFERENCE_MAX_AGE_SECONDS` | 45 | Maximum age of a cell's latest observation for reference diversity. |
| `MAX_REFERENCE_MISSES` | 3 | Consecutive failed re-acquisitions before dropping a carrier and resuming discovery. |
| `HINT_MAX_AGE_SECONDS` | 86400 | Age limit for same-receiver frequency/error acquisition guesses from partial history. |
| `MIN_SAMPLES` | 5 | Minimum repeated observations per inlier cell, at least 2. |
| `MIN_CELLS` | 2 | Minimum distinct frequency/PCI identities. |
| `MIN_CARRIERS` | 2 | Minimum distinct carrier frequencies, reduces same-carrier sector dependence. |
| `DATA_DIR` | `/data` | SQLite, per-run JSON, service lock and health heartbeat directory. |
| `CELLSEARCH` | `/usr/local/bin/CellSearch` | Patched backend executable, primarily for development. |
| `LOG_LEVEL` | `INFO` | Standard Python logging level. |
| `SDR_GID` | 1001 | Compose-only host USB group ID; set to your host group. |

Example targeted acquisition after discovery: `SCAN_RANGES=778000000,943400000`. These are examples, not asserted operator channels. For an unlisted FDD band, configure its downlink endpoints explicitly. Presets follow [3GPP TS 36.101 tables 5.7.3-1](https://www.etsi.org/deliver/etsi_ts/136100_136199/136101/17.14.00_60/ts_136101v171400p.pdf), using the 100 kHz EARFCN raster; they do not contain tower locations or operator assignments.

Standard R820T/R820T2-class receivers generally cannot reach Band 3 at 1800 MHz, Band 1 at 2100 MHz, or Band 7 at 2600 MHz. They are therefore clipped by default. A higher numerical ceiling cannot add hardware capability. Consult your receiver's supported tuning range. The backend is the original FDD scanner; TDD-only bands such as 40 are **not supported** by this implementation. No 2G fallback is used. Broad raster searches can still be slow on a Pi. Acquisition first searches a narrow oscillator range (`QUICK_SCAN_PPM`, default 10), then falls back to `MAX_ERROR_PPM` (default 150) after a full pass if more references are needed. Preset bands prioritize whole-MHz and half-MHz centers across the selected bands before remaining 100 kHz points; every point remains in the search, and explicit `SCAN_RANGES` preserves its supplied order. The overall timeout can expire before the broad pass finishes; set `QUICK_SCAN_PPM=150` to start directly with the full range for a known high-error receiver.

Before broad LTE acquisition, the service runs a short, single-shot `rtl_power` spectrum survey for each receiver over contiguous selected ranges. It ranks broadband regions above the estimated noise floor, ignores narrow spikes, and proposes centers using the occupied widths of standard LTE resource-block allocations. Candidate centers and nearby 100 kHz raster points are tried first. These are acquisition hints: the survey cannot identify LTE, determine oscillator PPM, or establish a frequency reference. Every accepted cell must still pass PSS/SSS and CRC-valid MIB decoding.

The survey uses fixed `SURVEY_GAIN` (20 dB by default, rounded by rtl_power to an available gain) so automatic gain changes do not dominate cross-hop power comparisons. Its powers are relative, not calibrated dBm/RSRP/SINR. One loud region cannot consume the entire candidate budget. Adjacent carriers, full-band occupancy, fading and overload can confuse ranking, so no original raster points are discarded. Missing tools, malformed output, timeouts or unverifiable receiver identity produce a warning and preserve LTE raster acquisition. rtl_power's small numeric device-index aliases are checked to avoid selecting another receiver; an ambiguous serial disables only the optional survey.

Surveys run after warmup, within the calibration time budget, and are skipped for narrow explicit ranges or when confirmed frequency hints are already available. JSON reports retain bins, occupied regions and ranked candidates under `spectrum_survey`; survey powers never enter the PPM estimator. Both receiver workers can survey their own antennas concurrently.

Confirmed carrier frequencies are shared as acquisition hints between workers. Recent accepted measurements from the same receiver, including interrupted or timed-out runs, also supply cached frequency/error guesses to accelerate reacquisition. Cache guesses are age-limited, restricted to the selected raster and error bounds, and never become recommendations or stability samples. Every new run obtains fresh observations and verifies the correction. Each receiver must independently decode the hinted cell; PPM values are never copied between receivers. Known carriers are revisited with that receiver's own measured integer correction and a narrow residual search, with an uncorrected full-range retry if acquisition is lost. Discovery pauses once the required carrier/cell diversity is available, so stability measurements do not wait for unrelated raster points. Verification still obtains fresh matched-cell uncorrected and corrected RF observations. Progress logs distinguish the active acquisition range, per-pass raster progress, confirmed carriers and elapsed time.

Lowering `MIN_CELLS` and `MIN_CARRIERS` to 1 allows single-cell calibration but cannot establish cross-transmitter agreement. Requests below the uncertainty floor are rejected. A stable candidate must satisfy thresholds for three consecutive rounds before verification. Statistics use a rolling window so early thermal drift can age out; stale cells cannot satisfy reference diversity. Repeatedly lost carriers are removed and discovery resumes. Progress logs list the unmet thresholds under `waiting=`, rather than only reporting `stable: False`. The application withholds recommended values on timeout, weak signals, excessive drift or verification failure; diagnostic candidate estimates remain in the report.

## Measurement and sign convention

A detection must pass PSS correlation, SSS decoding and CRC-valid PBCH/MIB decoding. Frequency estimation uses PSS/SSS and common reference signals, not spectrum peaks. We retain full precision from the DSP. The patch removes an old E4000-specific PLL model and unexplained 58 Hz adjustment; all tuners use requested center frequency. Consequently, tuner synthesizer quantization/bias remains a possible systematic error, especially at very tight targets. Live verification and measurements on multiple carriers are necessary.

Let `f` be nominal carrier Hz, `d` the scanner's final physical-Hz frequency offset, `p` the integer correction already applied through librtlsdr, and `e` the oscillator error in PPM. CellSearch estimates its common clock scale as `(f-d)/f`. Therefore:

```text
e = p - (1 + p/1e6) * d/f * 1e6
p = 0: e = -d/f * 1e6
```

A 780 MHz carrier with `d = -15600 Hz` implies a fast crystal and **+20 PPM** librtlsdr correction. This agrees with converting CellSearch's multiplicative factor `c=f/(f-d)` using `(1/c-1)*1e6`. Do not pass CellSearch's `c` directly as PPM. Do not use this formula for an unscaled raw FFT-bin offset: CellSearch estimates and compensates sample-clock error internally.

[librtlsdr](https://github.com/osmocom/rtl-sdr/blob/master/src/librtlsdr.c) gives the tuner its nominal crystal frequency multiplied by `(1+ppm/1e6)` and corrects the sample clock. Positive correction thus describes a fast crystal. Tests independently derive LO behavior from that API convention, compare the upstream factor conversion, cover both signs and verify correction reduces modeled residuals. Live verification uses the actual integer API, never the scanner's separate `-c` correction path.

The fractional recommendation is computed in floating point. Integer PPM rounds halves away from zero. Verification interleaves three fresh uncorrected/corrected observation pairs per matched cell, reducing time/thermal bias. Both sets must reconstruct an oscillator error consistent with the candidate estimate, and nonzero corrections must improve the residual by more than the reference uncertainty floor. Every matched cell must show reduced median absolute residual and residual within `0.5 + TARGET_PPM`; required cell/carrier diversity must survive. An integer-zero correction is reported as equivalence within tolerance, explicitly **not a demonstrated sign test**. Fractional correction is a calculated recommendation: librtlsdr's integer API cannot directly validate its fractional portion.

Statistical rejection uses median/MAD with a configurable floor, first within each cell and then across equally weighted cell centers. Each carrier/PCI gets equal weight, preventing one frequently measured strong cell from dominating. The uncertainty envelope is the largest of the systematic floor, twice the largest within-cell standard deviation, and twice the between-cell standard deviation. It does not shrink with sample count and is not advertised as a certified 95% confidence interval. Weak detections use a correlation-to-detection-threshold margin; `pss_power_db` is the scanner's relative power, **not calibrated dBm, RSRP, or SINR**. The service does not invent an RF SNR value.

Different PCIs and carriers do not prove separate sites or independent oscillator references; colocated cells may share timing. The MIB does not identify a physical site or full global cell identity. Reports explicitly label this limitation. Base station oscillator bias, propagation/Doppler, tuner error, common clock assumptions, and thermal environment limit absolute accuracy. A tight setting cannot certify an uncharacterised reference or independent tuner/ADC clocks.

## Reports and history

JSON lines go to stdout; readable logs go to stderr. Each calibration report contains:

- UUID, UTC timestamp, run duration, effective configuration, status and failure reason.
- USB model, vendor and serial; individual carrier/PCI, timestamp, offsets, PPM, signal quality, rejection reasons.
- Candidate estimate, fractional and integer recommendations, conservative uncertainty, conditional confidence, fitted per-cell worst drift in PPM/min.
- Matched before/after residuals, pass/equivalence decisions, change from the last verified calibration for that serial.

SQLite stores all raw observations immediately, including warmup and verification observations with phase labels. Reports include calibration observations; raw database records preserve original quality decisions, while the report also marks statistical outliers. Files `<run-uuid>.json` are written atomically, with nonfinite candidate uncertainty/drift represented as JSON `null`. Recommendations are `null` unless status is `verified`.

Inspect or export history with Python's built-in SQLite module, or SQLite on the host. For example, after copying the volume data to a host directory:

```sql
SELECT serial, datetime(timestamp,'unixepoch'), status,
       json_extract(json,'$.estimate.ppm') AS candidate_ppm,
       json_extract(json,'$.historical_change_ppm') AS change_ppm
FROM runs ORDER BY serial,timestamp;
```

For a consistent live backup, use SQLite's backup API or stop the container before copying the entire volume, including WAL files. There is no automatic history retention deletion. Rotate/archive the volume according to operational needs. Docker logs are size-limited independently.

Health checks test a fresh heartbeat and a live supervisor PID, not RF calibration success. A running service waiting for a receiver or finding no LTE cells remains healthy. Alert separately on report `status`, stale verified calibration timestamps or repeated device errors. Heartbeat does not certify antenna connectivity or USB progress; individual scan deadlines bound backend hangs.

## Live status and saved results

In the Portainer container console, use:

```sh
python3 -m rtl_calibrate.cli --version
python3 -m rtl_calibrate.cli status
python3 -m rtl_calibrate.cli results
# Full latest report for each receiver:
python3 -m rtl_calibrate.cli results --full
```

Startup logs, live status and reports identify the image's build revision so an old running container is distinguishable from a newly published image. `status` reads an atomically updated `/data/status.json` without opening a receiver. It shows per-serial stage, frequency, elapsed time, provisional candidate, unmet stability requirements, last result and next calibration delay. `results` reads the latest saved report per receiver from SQLite and includes its JSON report path. These commands can be used during calibration; they do not compete for USB access.

A worker failure is isolated to that receiver and reported as `internal_error` with its reason, so another receiver can complete. An observed disconnect invalidates the old schedule and forces fresh warmup/reacquisition on reconnect. History is preserved; no EEPROM writes or transmit operation are introduced.

## Tests and acceptance

```sh
python3 -m unittest discover -s tests -v
# Compiles DSP and runs Python tests plus recorded-IQ replay:
docker build --target test -t rtl-calibrate-test .
# Compile/test the two architectures, with QEMU/binfmt configured if cross-building:
docker buildx build --platform linux/amd64 --target test .
docker buildx build --platform linux/arm64 --target test .
```

GitHub Actions contains unit and AMD64/ARM64 container jobs. Native replay uses upstream's real 739 MHz IQ fixture and requires a CRC-valid PCI 271 with finite structured measurements. Outside the container that one test is explicitly skipped. Replay validates the DSP/JSON integration; it does not validate a USB driver or prove that a live transmitter is an accurate reference.

Before relying on corrections:

1. Build the `test` target on both target architectures and check the recorded-IQ test passes.
2. Run `devices` with one and multiple uniquely serialized receivers; test duplicate serial refusal.
3. Calibrate against at least two usable carrier/PCI references; inspect quality, uncertainty, drift and before/after residuals. Compare with an independently disciplined reference for absolute accuracy validation.
4. Unplug during warmup and during scanning, reconnect with a changed USB device number, and confirm a persisted failure followed by fresh warmup and a new run.
5. Restart the container and confirm history survives. Check health during waiting and scanning. Test a weak/no-signal antenna configuration and ensure it produces no recommendation.
6. Repeat across operating temperatures and days; compare historical changes. For small true errors that round to zero, observe the explicit equivalence status rather than claiming a sign experiment.

`rtl_test -p` is intentionally not used: its sample-count versus host-clock estimate is not an external RF reference and must not be mixed into LTE estimates.

## Maintenance and license

The audited LTE commit is specified as an overridable `LTE_REF` build argument; `LTE_REPOSITORY` and `DEBIAN_IMAGE` are also build arguments. Pinning a known revision provides reproducibility; dependency updates should pass both architecture builds, IQ replay and hardware acceptance. Distribution dependencies come from Debian security repositories. Modern CMake uses pkg-config and native multiarch library discovery. The patch also makes signed 8-bit types explicit for ARM portability. The patcher refuses unexpected source layouts rather than silently applying incompatible changes.

The project is AGPL-3.0-or-later; see `LICENSE`. Original upstream notices are preserved. The production image ships the corresponding patched scanner source, license, upstream revision, Python source and rebuild scripts in `/usr/local/share/rtl-calibrate/corresponding-source.tar.xz`, with the runnable Python application in `/app`. Recorded-IQ fixtures are shipped only in the test target. This repository supplies the build and patch scripts. Follow the included license obligations when distributing modified images or offering modified network services.
