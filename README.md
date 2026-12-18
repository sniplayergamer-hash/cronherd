# cronherd

**Zero-dependency offline cron fleet simulator, DST hazard auditor, and thundering-herd stagger optimizer.**

`cronherd` scans every cron schedule across your repository — `crontab`, GitHub Actions workflows, Kubernetes `CronJob` manifests, `vercel.json`, Cloudflare `wrangler.toml`/`wrangler.jsonc`, and `cronherd.json` — simulates them together on a unified UTC timeline using Python's standard-library IANA `zoneinfo` database, detects **14 deterministic scheduling hazards (`CH001`–`CH014`)**, and computes **cadence-preserving minute phase shifts** to flatten thundering-herd bursts before they hit production.

- **Zero runtime dependencies** — pure Python 3.10+ standard library (`zoneinfo`, `tomllib`, `json`, `argparse`).
- **100% offline & read-only** — never executes commands from crontabs, never phones home, and never stores raw shell commands in memory.
- **CI & GitHub Code Scanning ready** — outputs human-readable text + 60-minute ASCII heatmap, JSON, or **SARIF 2.1.0**, plus an included Composite GitHub Action (`action.yml`).

---

## Install

Requires Python 3.10+ (with system IANA tzdata, standard on Linux/macOS).

```bash
pip install git+https://github.com/sniplayergamer-hash/cronherd.git
```

Or run directly from a cloned checkout with zero installation:

```bash
git clone https://github.com/sniplayergamer-hash/cronherd.git
cd cronherd
PYTHONPATH=src python3 -m cronherd check examples --start 2026-03-01T00:00Z --max-concurrent 2
```

---

## Quick Start (Verified Output)

### 1. Audit a multi-format fleet (`check`)

```bash
cronherd check examples --start 2026-03-01T00:00Z --max-concurrent 2 --fail-on none
```

```text
cronherd v0.1.0 — Fleet Simulation & Audit
Window: 2026-03-01 00:00Z -> 2026-03-08 00:00Z (7d)
Jobs: 11 active / 11 total | Runs: 4404 | Peak same-minute: 7 | Peak active concurrency: 2
Findings: 6 error(s), 17 warning(s), 4 info
Peak burst timestamp: 2026-03-01T00:00Z

UTC Minute-of-Hour Heatmap (:00..:59):
  0         1         2         3         4         5
  012345678901234567890123456789012345678901234567890123456789
  @....:....:....*....:....:....*....:....:....@....:....:....
  Hottest minutes: :00 (869 runs), :45 (840 runs), :30 (679 runs), :15 (672 runs), :05 (168 runs)

Findings:
  [ERROR] CH007 cronherd.json:1 (warehouse-etl)
    Thundering herd: 7 jobs fire simultaneously at 2026-03-01T00:00Z (7x in 7d window) (threshold=2): warehouse-etl, search-reindex, billing/invoice-rollup, auth/session-gc, metrics-collector, cache-warmer (+1 more)
    Fix: Run 'cronherd stagger' to compute cadence-preserving minute offsets.
  ...
  [WARNING] CH002 production.crontab:17 (friday-13-audit)
    Both day-of-month and day-of-week are set in '0 9 13 * 5': POSIX/Vixie cron triggers on EITHER condition (OR), not only their intersection.
  [WARNING] CH003 production.crontab:20 (uneven-cleanup)
    Uneven step '*/45' in minute field: 45 does not divide 60, causing alternating gaps.
  [WARNING] CH005 cronherd.json:3 (eu-morning-digest)
    Wall time 2026-03-29 02:30 does not exist in Europe/Berlin (DST spring-forward +60m at 2026-03-29T01:00Z); job may be skipped or coalesced depending on scheduler.
  [WARNING] CH008 k8s-cronjobs.yaml:25 (auth/session-gc)
    Kubernetes CronJob 'auth/session-gc' runs every 5m with concurrencyPolicy=Allow; slow runs can pile up pods.
  [WARNING] CH009 production.crontab:5 (pg-nightly-backup)
    Resource group 'postgres' contention: 2 jobs overlap from 2026-03-01T07:00Z to 07:15Z (pg-nightly-backup, pg-vacuum).
```

### 2. Flatten thundering-herd bursts (`stagger`)

`cronherd stagger` preserves every job's exact interval (e.g., `*/15` becomes `7-59/15` or `11-59/15`, `0 2` becomes `19 2`) while minimizing global UTC peak concurrency and avoiding `:00` GitHub Actions queue spikes:

```bash
cronherd stagger examples --start 2026-03-01T00:00Z --max-concurrent 1
```

```text
cronherd v0.1.0 — Stagger Optimization Plan (7d window)
Peak same-minute concurrency: 7 -> 1 | Burst windows: 672 -> 0

Proposed cadence-preserving shifts (9):
  - k8s-cronjobs.yaml:25 (auth/session-gc) [UTC]
      */5 * * * *  ==>  3-59/5 * * * *
      Why: Reduce same-minute burst concurrency (was 7 concurrent)
  - k8s-cronjobs.yaml:7 (billing/invoice-rollup) [Europe/Berlin]
      */15 * * * *  ==>  7-59/15 * * * *
      Why: Reduce same-minute burst concurrency (was 6 concurrent)
  - production.crontab:11 (metrics-collector) [America/New_York]
      */15 * * * *  ==>  11-59/15 * * * *
      Why: Reduce same-minute burst concurrency (was 5 concurrent)
  - production.crontab:14 (cache-warmer) [America/New_York]
      */15 * * * *  ==>  2-59/15 * * * *
      Why: Reduce same-minute burst concurrency (was 4 concurrent)
  - cronherd.json:1 (warehouse-etl) [UTC]
      0 0 * * *  ==>  19 0 * * *
      Why: Reduce same-minute burst concurrency (was 3 concurrent)
  - cronherd.json:2 (search-reindex) [UTC]
      0 0 * * *  ==>  29 0 * * *
      Why: Reduce same-minute burst concurrency (was 2 concurrent)
  - production.crontab:5 (pg-nightly-backup) [America/New_York]
      0 2 * * *  ==>  19 2 * * *
      Why: Reduce same-minute burst concurrency (was 3 concurrent)
  - production.crontab:8 (pg-vacuum) [America/New_York]
      0 2 * * *  ==>  29 2 * * *
      Why: Reduce same-minute burst concurrency (was 2 concurrent)
  - production.crontab:17 (friday-13-audit) [America/New_York]
      0 9 13 * 5  ==>  19 9 13 * 5
      Why: Reduce same-minute burst concurrency (was 2 concurrent)
```

Use `--explicit-list` if your scheduler does not support `a-59/step` syntax (emits `3,18,33,48 * * * *`).

### 3. Explain a single expression & inspect DST traps (`explain`)

```bash
cronherd explain "30 2 * * *" --tz America/New_York --start 2026-03-01T00:00Z
```

```text
Expression : 30 2 * * * (normalized: 30 2 * * *)
Timezone   : America/New_York
Summary    : At 2:30
DST Hazard : [spring_gap] Wall time 2026-03-08 02:30 does not exist in America/New_York (DST spring-forward +60m at 2026-03-08T07:00Z); job may be skipped or coalesced depending on scheduler.
Next 5 run(s) (UTC):
  - 2026-03-01T07:30Z
  - 2026-03-02T07:30Z
  - 2026-03-03T07:30Z
  - 2026-03-04T07:30Z
  - 2026-03-05T07:30Z
```

---

## Supported Schedule Sources

| Source | Auto-discovered Files | Timezone Handling |
| :--- | :--- | :--- |
| **Crontab** | `crontab`, `crontab.txt`, `*.cron`, `*.crontab` | Reads `CRON_TZ=` / `TZ=` and `# cronherd: tz=...` |
| **GitHub Actions** | `.github/workflows/*.yml`, `*.yaml` | Pinned to `UTC` (enforces 5-min minimum & `:00` warning) |
| **Kubernetes CronJob** | Any `*.yml` / `*.yaml` with `kind: CronJob` (multi-doc) | Reads `spec.timeZone`, `spec.concurrencyPolicy`, `spec.suspend` |
| **Vercel** | `vercel.json` (`crons[].schedule`) | Pinned to `UTC` |
| **Cloudflare Workers** | `wrangler.toml`, `wrangler.json`, `wrangler.jsonc` | Pinned to `UTC` (`[triggers] crons`) |
| **Generic Fleet Manifest** | `cronherd.json` | Top-level or per-job `timezone`, `duration_minutes`, `group` |

### Optional Inline Metadata Comments

Add an optional `# cronherd:` comment above or inline with any crontab, GitHub Actions, or Kubernetes schedule to enable duration overlap (`CH008`, `CH009`) and shared-resource lock analysis:

```cron
# cronherd: name=pg-nightly-backup duration=20m group=postgres
0 2 * * * /usr/local/bin/pg-backup.sh
```

---

## Audit Rules (`CH001`–`CH014`)

| Rule | Severity | What It Catches |
| :--- | :--- | :--- |
| `CH001` | error / info | Invalid 5-field cron syntax or unsupported event macro (`@reboot`) |
| `CH002` | warning | Day-of-month + day-of-week POSIX `OR`-semantics trap (e.g. `0 9 13 * 5`) |
| `CH003` | warning | Uneven step divisor (`*/45` min or `*/7` hr causing alternating gaps) |
| `CH004` | error / warning | Impossible date (`Feb 30`), leap-day-only (`Feb 29`), or day `29-31` silently skipping shorter months |
| `CH005` | warning | DST spring-forward non-existent wall time (skipped/coalesced run) |
| `CH006` | warning | DST fall-back ambiguous wall time (duplicate execution / 1-hour drift risk) |
| `CH007` | error / warning | Fleet-wide thundering-herd burst (simultaneous UTC starts >= threshold) |
| `CH008` | warning | Self-overlap (`duration >= min_interval`) or K8s `concurrencyPolicy: Allow` on <=5m cadence |
| `CH009` | warning | Cross-job duration overlap on a shared `group` / resource tag (sweep-line exact) |
| `CH010` | info | GitHub Actions workflow scheduled on congested `:00` UTC minute |
| `CH011` | error | GitHub Actions schedule faster than 5-minute platform minimum |
| `CH012` | warning / info | Unpinned / implicit timezone (e.g. Kubernetes `CronJob` missing `spec.timeZone`) |
| `CH013` | info | Duplicate identical schedule + timezone across multiple jobs |
| `CH014` | error | Invalid or unknown IANA timezone identifier |

---

## GitHub Actions Integration

```yaml
- uses: actions/checkout@v4
- uses: sniplayergamer-hash/cronherd@main
  with:
    path: '.'
    max-concurrent: '3'
    fail-on: 'error'
    sarif-file: 'cronherd.sarif'
```

Upload `cronherd.sarif` with `github/codeql-action/upload-sarif@v3` to surface findings directly in GitHub Code Scanning.

---

## Honest Comparison

| Capability | **cronherd** | **Cronitor / Healthchecks.io** | **crontab.guru** | **chkcrontab** | **croniter** |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Offline pre-deploy repo audit | Yes | No (runtime SaaS) | Manual web UI | Single crontab | Library only |
| Multi-format (K8s, GHA, Vercel, Wrangler, crontab) | Yes | Runtime pings | No | No | No |
| Unified multi-TZ UTC collision simulation | Yes | No | No | No | Single expr |
| DST spring-gap & fall-fold auditor | Yes | No | No | No | No |
| Cadence-preserving stagger optimizer | Yes | No | No | No | No |
| Runtime dead-man's-switch alerting | No | **Yes** | No | No | No |
| Runtime dependencies | **0 (stdlib)** | SaaS / agent | Web | Python | `python-dateutil`, `pytz` |

## When to Use — and When NOT to Use

**Use `cronherd` when:**
- You manage multiple cron schedules across `crontab`, Kubernetes `CronJob`, GitHub Actions, Vercel, or Cloudflare Workers and want to catch thundering-herd spikes, DST gaps/folds, and POSIX DOM+DOW traps in CI before merging.
- You want deterministic, cadence-preserving minute offsets (`cronherd stagger`) without installing heavy runtime dependencies.

**Do NOT use `cronherd` when:**
- You need **runtime dead-man's-switch alerting** to detect whether a job crashed or failed to report in production — use Healthchecks.io or Cronitor for that.
- Your schedules rely on **6/7-field Quartz/seconds syntax**, **`@reboot`**, or **systemd `OnCalendar=` timers** (not supported in v0.1).
- You need automatic in-place file rewriting — `cronherd stagger` intentionally outputs reviewable diffs/proposals rather than mutating infrastructure YAML automatically.

---

## Security & Privacy

- **Zero code execution:** `cronherd` never executes commands from crontabs or workflows and discards raw shell command strings during parsing (skipping inline `KEY=SECRET` prefixes when deriving job labels).
- **Traversal & DoS guards:** Rejects symlinks escaping the scan root, rejects path-traversal timezone strings (`..`, `/`, null bytes), bounds file size (2 MiB), file count (500), job count (2,000), and CLI numeric flags.
- **No network access:** Runs 100% offline.

## License

MIT — see [LICENSE](LICENSE).
