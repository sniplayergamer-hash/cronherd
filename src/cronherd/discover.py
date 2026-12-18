"""Multi-format zero-dependency schedule discovery across repository config files.

Supported sources:
- Standard crontab files (crontab, *.cron, *.crontab)
- GitHub Actions workflow YAML (.github/workflows/*.yml, *.yaml)
- Kubernetes CronJob YAML manifests (kind: CronJob)
- Vercel vercel.json (crons[].schedule)
- Cloudflare wrangler.toml / wrangler.jsonc ([triggers] crons)
- Generic cronherd.json manifests
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB per config file
MAX_FILES = 500
MAX_JOBS = 2000

SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        "dist",
        "build",
        "target",
        ".next",
    }
)

_ANNOTATION_RE = re.compile(r"#\s*cronherd:\s*(.+)$", re.IGNORECASE)
_KV_RE = re.compile(r"([a-zA-Z_][a-zA-Z0-9_-]*)\s*=\s*([^\s,;]+)")
_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)(m|min|h|hr|s|sec)?$", re.IGNORECASE)
_CRON_ENV_RE = re.compile(r"^(?:CRON_TZ|TZ)\s*=\s*['\"]?([^'\"\s#]+)['\"]?")
_YAML_CRON_RE = re.compile(r"^\s*-\s*cron\s*:\s*(.+?)\s*$")
_YAML_KV_RE = re.compile(r"^(\s*)([A-Za-z0-9_.-]+)\s*:\s*(.*?)\s*$")
_ENV_ASSIGN_TOKEN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


@dataclass(frozen=True)
class ScheduledJob:
    name: str
    schedule: str
    source_path: str
    line_number: int
    source_kind: str  # crontab | github_actions | kubernetes | vercel | cloudflare | cronherd_json
    timezone: str = "UTC"
    timezone_explicit: bool = False
    duration_minutes: float = 0.0
    group: str | None = None
    concurrency_policy: str | None = None
    suspended: bool = False
    command: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class DiscoveryResult:
    jobs: list[ScheduledJob] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files_scanned: int = 0


def _parse_duration_minutes(raw: str) -> float:
    m = _DURATION_RE.match(raw.strip())
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = (m.group(2) or "m").lower()
    if unit in ("h", "hr"):
        return max(0.0, val * 60.0)
    if unit in ("s", "sec"):
        return max(0.0, val / 60.0)
    return max(0.0, val)


def _parse_annotation(line: str) -> dict[str, str]:
    m = _ANNOTATION_RE.search(line)
    if not m:
        return {}
    return {k.lower(): v for k, v in _KV_RE.findall(m.group(1))}


def _unquote_yaml_scalar(raw: str) -> str:
    """Safely unquote YAML single-quoted ('' escape) or double-quoted (\\ escape) scalars."""
    text = raw.strip()
    if not text:
        return ""
    if text[0] == "'":
        out: list[str] = []
        i = 1
        n = len(text)
        while i < n:
            if text[i] == "'":
                if i + 1 < n and text[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                return "".join(out).strip()
            out.append(text[i])
            i += 1
        return "".join(out).strip()
    if text[0] == '"':
        out = []
        i = 1
        n = len(text)
        while i < n:
            ch = text[i]
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                return "".join(out).strip()
            out.append(ch)
            i += 1
        return "".join(out).strip()
    comment_idx = text.find(" #")
    if comment_idx != -1:
        text = text[:comment_idx].strip()
    return text


def _strip_jsonc_comments(text: str) -> str:
    """Strip // and /* */ comments from JSONC while respecting string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    escape = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _safe_command_label(cmd: str, lineno: int) -> str:
    """Derive a non-secret display label from a crontab command, skipping KEY=VALUE prefixes."""
    for tok in cmd.split():
        if _ENV_ASSIGN_TOKEN_RE.match(tok):
            continue
        if tok.startswith("#"):
            break
        return tok
    return f"crontab-line-{lineno}"


def parse_crontab_text(text: str, source_path: str, system_crontab: bool = False) -> list[ScheduledJob]:
    """Parse a standard crontab (or /etc/cron.d system crontab) into ScheduledJob entries."""
    jobs: list[ScheduledJob] = []
    current_tz = "UTC"
    tz_explicit = False
    pending_meta: dict[str, str] = {}

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            pending_meta = {}
            continue
        if line.startswith("#"):
            ann = _parse_annotation(line)
            if ann:
                pending_meta.update(ann)
            continue

        env_match = _CRON_ENV_RE.match(line)
        if env_match:
            current_tz = env_match.group(1)
            tz_explicit = True
            pending_meta = {}
            continue

        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*=", line):
            pending_meta = {}
            continue

        inline_meta = _parse_annotation(line)
        meta = {**pending_meta, **inline_meta}
        pending_meta = {}

        if line.startswith("@"):
            parts = line.split(None, 2 if system_crontab else 1)
            expr = parts[0]
            cmd = parts[-1] if len(parts) > 1 else ""
        else:
            tokens = line.split()
            if len(tokens) < 5:
                continue
            expr = " ".join(tokens[:5])
            rest_idx = 6 if system_crontab and len(tokens) >= 7 else 5
            cmd = " ".join(tokens[rest_idx:]) if len(tokens) > rest_idx else ""

        name = meta.get("name") or _safe_command_label(cmd, lineno)
        tz_val = meta.get("tz") or meta.get("timezone") or current_tz
        tz_is_explicit = tz_explicit or ("tz" in meta or "timezone" in meta)
        duration = _parse_duration_minutes(meta.get("duration", "0"))
        group = meta.get("group") or meta.get("resource")

        jobs.append(
            ScheduledJob(
                name=name,
                schedule=expr,
                source_path=source_path,
                line_number=lineno,
                source_kind="crontab",
                timezone=tz_val,
                timezone_explicit=tz_is_explicit,
                duration_minutes=duration,
                group=group,
                command=None,
            )
        )
    return jobs


def parse_github_actions_text(text: str, source_path: str) -> list[ScheduledJob]:
    """Parse `on.schedule[].cron` entries from a GitHub Actions workflow YAML file."""
    jobs: list[ScheduledJob] = []
    workflow_name = Path(source_path).stem
    in_on = False
    on_indent = -1
    in_schedule = False
    schedule_indent = -1
    pending_meta: dict[str, str] = {}
    schedule_idx = 0

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            ann = _parse_annotation(stripped)
            if ann:
                pending_meta.update(ann)
            continue

        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if indent == 0 and stripped.startswith("name:"):
            val = _unquote_yaml_scalar(stripped[5:])
            if val:
                workflow_name = val
            continue

        if indent == 0:
            key_match = _YAML_KV_RE.match(raw_line)
            if key_match:
                key = key_match.group(2).strip("'\"")
                if key == "on":
                    in_on = True
                    on_indent = indent
                    in_schedule = False
                else:
                    in_on = False
                    in_schedule = False
            continue

        if in_on and indent <= on_indent:
            in_on = False
            in_schedule = False

        if in_on:
            key_match = _YAML_KV_RE.match(raw_line)
            if key_match and not stripped.startswith("-"):
                key = key_match.group(2).strip("'\"")
                if key == "schedule":
                    in_schedule = True
                    schedule_indent = indent
                    continue
                if in_schedule and indent <= schedule_indent:
                    in_schedule = False

        if in_schedule:
            cron_match = _YAML_CRON_RE.match(raw_line)
            if cron_match:
                schedule_idx += 1
                expr = _unquote_yaml_scalar(cron_match.group(1))
                inline_meta = _parse_annotation(raw_line)
                meta = {**pending_meta, **inline_meta}
                pending_meta = {}
                name = meta.get("name") or (
                    workflow_name if schedule_idx == 1 else f"{workflow_name}#{schedule_idx}"
                )
                duration = _parse_duration_minutes(meta.get("duration", "0"))
                group = meta.get("group") or meta.get("resource")
                jobs.append(
                    ScheduledJob(
                        name=name,
                        schedule=expr,
                        source_path=source_path,
                        line_number=lineno,
                        source_kind="github_actions",
                        timezone="UTC",
                        timezone_explicit=True,
                        duration_minutes=duration,
                        group=group,
                    )
                )

    return jobs


def parse_kubernetes_cronjobs_text(text: str, source_path: str) -> list[ScheduledJob]:
    """Parse one or more Kubernetes `kind: CronJob` YAML documents (any consistent indentation)."""
    jobs: list[ScheduledJob] = []
    docs: list[tuple[int, list[str]]] = []
    cur_start = 1
    cur_lines: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if line.strip() == "---":
            if cur_lines:
                docs.append((cur_start, cur_lines))
            cur_lines = []
            cur_start = lineno + 1
        else:
            cur_lines.append(line)
    if cur_lines:
        docs.append((cur_start, cur_lines))

    for start_line, lines in docs:
        is_cronjob = False
        name = ""
        namespace = ""
        schedule = ""
        schedule_line = start_line
        tz_val = "UTC"
        tz_explicit = False
        concurrency_policy: str | None = None
        suspended = False
        section = ""
        section_indent = -1
        spec_child_indent: int | None = None
        meta_child_indent: int | None = None
        meta: dict[str, str] = {}

        for idx, raw_line in enumerate(lines):
            lineno = start_line + idx
            stripped = raw_line.strip()
            if not stripped:
                continue
            if stripped.startswith("#"):
                ann = _parse_annotation(stripped)
                if ann:
                    meta.update(ann)
                continue

            indent = len(raw_line) - len(raw_line.lstrip(" "))
            m = _YAML_KV_RE.match(raw_line)
            if not m:
                continue
            key = m.group(2)
            val = _unquote_yaml_scalar(m.group(3))

            if indent == 0:
                if key == "kind" and val == "CronJob":
                    is_cronjob = True
                elif key in ("metadata", "spec"):
                    section = key
                    section_indent = indent
                    spec_child_indent = None
                    meta_child_indent = None
                else:
                    section = ""
                continue

            if section == "metadata" and indent > section_indent:
                if meta_child_indent is None:
                    meta_child_indent = indent
                if indent == meta_child_indent:
                    if key == "name" and not name:
                        name = val
                    elif key == "namespace" and not namespace:
                        namespace = val
            elif section == "spec" and indent > section_indent:
                if spec_child_indent is None:
                    spec_child_indent = indent
                if indent == spec_child_indent:
                    if key == "schedule":
                        schedule = val
                        schedule_line = lineno
                        inline = _parse_annotation(raw_line)
                        if inline:
                            meta.update(inline)
                    elif key == "timeZone":
                        if val:
                            tz_val = val
                            tz_explicit = True
                    elif key == "concurrencyPolicy":
                        concurrency_policy = val
                    elif key == "suspend":
                        suspended = val.lower() == "true"

        if is_cronjob and schedule:
            full_name = meta.get("name") or (
                f"{namespace}/{name}" if namespace and name else name or f"cronjob-line-{schedule_line}"
            )
            jobs.append(
                ScheduledJob(
                    name=full_name,
                    schedule=schedule,
                    source_path=source_path,
                    line_number=schedule_line,
                    source_kind="kubernetes",
                    timezone=tz_val,
                    timezone_explicit=tz_explicit,
                    duration_minutes=_parse_duration_minutes(meta.get("duration", "0")),
                    group=meta.get("group") or meta.get("resource"),
                    concurrency_policy=concurrency_policy,
                    suspended=suspended,
                )
            )

    return jobs


def parse_vercel_json_text(
    text: str,
    source_path: str,
    warnings: list[str] | None = None,
) -> list[ScheduledJob]:
    """Parse `crons` array from `vercel.json`."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        if warnings is not None:
            warnings.append(f"Invalid JSON in '{source_path}': {exc}")
        return []
    if not isinstance(data, dict):
        return []
    crons = data.get("crons")
    if not isinstance(crons, list):
        return []

    jobs: list[ScheduledJob] = []
    for idx, item in enumerate(crons, start=1):
        if not isinstance(item, dict):
            continue
        schedule = item.get("schedule")
        path = item.get("path") or f"vercel-cron-{idx}"
        if isinstance(schedule, str) and schedule.strip():
            jobs.append(
                ScheduledJob(
                    name=str(path),
                    schedule=schedule.strip(),
                    source_path=source_path,
                    line_number=1,
                    source_kind="vercel",
                    timezone="UTC",
                    timezone_explicit=True,
                )
            )
    return jobs


def parse_wrangler_text(
    text: str,
    source_path: str,
    warnings: list[str] | None = None,
) -> list[ScheduledJob]:
    """Parse Cloudflare Workers `[triggers] crons = [...]` from wrangler.toml or wrangler.jsonc."""
    lower = source_path.lower()
    crons: list[str] = []
    worker_name = Path(source_path).stem

    if lower.endswith(".json") or lower.endswith(".jsonc"):
        try:
            data = json.loads(_strip_jsonc_comments(text))
            if isinstance(data, dict):
                if isinstance(data.get("name"), str):
                    worker_name = data["name"]
                triggers = data.get("triggers")
                if isinstance(triggers, dict) and isinstance(triggers.get("crons"), list):
                    crons = [c for c in triggers["crons"] if isinstance(c, str)]
        except json.JSONDecodeError as exc:
            if warnings is not None:
                warnings.append(f"Invalid JSON/JSONC in '{source_path}': {exc}")
            return []
    else:
        if tomllib is not None:
            try:
                data = tomllib.loads(text)
                if isinstance(data.get("name"), str):
                    worker_name = data["name"]
                triggers = data.get("triggers")
                if isinstance(triggers, dict) and isinstance(triggers.get("crons"), list):
                    crons = [c for c in triggers["crons"] if isinstance(c, str)]
            except Exception as exc:
                if warnings is not None:
                    warnings.append(f"Invalid TOML in '{source_path}': {exc}")
                return []
        else:
            in_triggers = False
            buf: list[str] = []
            collecting = False
            for line in text.splitlines():
                s = line.strip()
                if s.startswith("["):
                    in_triggers = s.startswith("[triggers]")
                    collecting = False
                    continue
                if not in_triggers and s.startswith("name") and "=" in s:
                    worker_name = s.split("=", 1)[1].strip().strip("\"'")
                if in_triggers and s.startswith("crons") and "=" in s:
                    rhs = s.split("=", 1)[1].strip()
                    buf.append(rhs)
                    collecting = "]" not in rhs
                elif collecting:
                    buf.append(s)
                    if "]" in s:
                        collecting = False
            if buf:
                crons = re.findall(r'["\']([^"\']+)["\']', " ".join(buf))

    jobs: list[ScheduledJob] = []
    for idx, expr in enumerate(crons, start=1):
        jobs.append(
            ScheduledJob(
                name=f"{worker_name}#{idx}" if len(crons) > 1 else worker_name,
                schedule=expr.strip(),
                source_path=source_path,
                line_number=1,
                source_kind="cloudflare",
                timezone="UTC",
                timezone_explicit=True,
            )
        )
    return jobs


def parse_cronherd_json_text(
    text: str,
    source_path: str,
    warnings: list[str] | None = None,
) -> list[ScheduledJob]:
    """Parse generic `cronherd.json` fleet manifest."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        if warnings is not None:
            warnings.append(f"Invalid JSON in '{source_path}': {exc}")
        return []
    if isinstance(data, list):
        items = data
        default_tz = "UTC"
        default_tz_explicit = False
    elif isinstance(data, dict) and isinstance(data.get("jobs"), list):
        items = data["jobs"]
        default_tz = str(data.get("timezone") or "UTC")
        default_tz_explicit = "timezone" in data
    else:
        return []

    jobs: list[ScheduledJob] = []
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        schedule = item.get("schedule") or item.get("cron")
        if not isinstance(schedule, str) or not schedule.strip():
            continue
        name = str(item.get("name") or f"job-{idx}")
        tz_explicit = "timezone" in item or default_tz_explicit
        tz_val = str(item.get("timezone") or default_tz)
        raw_dur = item.get("duration_minutes", item.get("duration", 0))
        if isinstance(raw_dur, (int, float)):
            duration = max(0.0, float(raw_dur))
        elif isinstance(raw_dur, str):
            duration = _parse_duration_minutes(raw_dur)
        else:
            duration = 0.0
        group = item.get("group") or item.get("resource")
        jobs.append(
            ScheduledJob(
                name=name,
                schedule=schedule.strip(),
                source_path=source_path,
                line_number=idx,
                source_kind="cronherd_json",
                timezone=tz_val,
                timezone_explicit=tz_explicit,
                duration_minutes=duration,
                group=str(group) if group is not None else None,
            )
        )
    return jobs


def _is_within_root(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _read_bounded_text(path: Path) -> tuple[str | None, str | None]:
    try:
        size = path.stat().st_size
    except OSError as exc:
        return None, f"Cannot stat '{path}': {exc}"
    if size > MAX_FILE_BYTES:
        return None, f"Skipping '{path}': exceeds {MAX_FILE_BYTES} bytes limit"
    try:
        return path.read_text(encoding="utf-8", errors="replace"), None
    except OSError as exc:
        return None, f"Cannot read '{path}': {exc}"


def _classify_and_parse(path: Path, display_path: str, explicit_file: bool = False) -> tuple[list[ScheduledJob], list[str]]:
    name_low = path.name.lower()
    parts_low = [p.lower() for p in path.parts]
    parse_warnings: list[str] = []

    if name_low.endswith((".yml", ".yaml")) and (
        (".github" in parts_low and "workflows" in parts_low) or explicit_file
    ):
        text, err = _read_bounded_text(path)
        if err or text is None:
            return [], [err] if err else []
        if ".github" in parts_low and "workflows" in parts_low:
            return parse_github_actions_text(text, display_path), parse_warnings
        if "kind:" in text and "CronJob" in text:
            k8s_jobs = parse_kubernetes_cronjobs_text(text, display_path)
            if k8s_jobs:
                return k8s_jobs, parse_warnings
        gha_jobs = parse_github_actions_text(text, display_path)
        if gha_jobs:
            return gha_jobs, parse_warnings
        return [], parse_warnings

    if name_low.endswith((".yml", ".yaml")):
        text, err = _read_bounded_text(path)
        if err or text is None:
            return [], [err] if err else []
        if "CronJob" in text:
            return parse_kubernetes_cronjobs_text(text, display_path), parse_warnings
        return [], parse_warnings

    if name_low == "vercel.json":
        text, err = _read_bounded_text(path)
        if err or text is None:
            return [], [err] if err else []
        return parse_vercel_json_text(text, display_path, warnings=parse_warnings), parse_warnings

    if name_low in ("wrangler.toml", "wrangler.json", "wrangler.jsonc"):
        text, err = _read_bounded_text(path)
        if err or text is None:
            return [], [err] if err else []
        return parse_wrangler_text(text, display_path, warnings=parse_warnings), parse_warnings

    if name_low == "cronherd.json" or (explicit_file and name_low.endswith(".json")):
        text, err = _read_bounded_text(path)
        if err or text is None:
            return [], [err] if err else []
        jobs = parse_cronherd_json_text(text, display_path, warnings=parse_warnings)
        if jobs or parse_warnings:
            return jobs, parse_warnings
        return parse_vercel_json_text(text, display_path, warnings=parse_warnings), parse_warnings

    if name_low in ("crontab", "crontab.txt") or name_low.endswith((".cron", ".crontab")) or explicit_file:
        text, err = _read_bounded_text(path)
        if err or text is None:
            return [], [err] if err else []
        return parse_crontab_text(text, display_path), parse_warnings

    return [], parse_warnings


def discover_path(target: str | Path) -> DiscoveryResult:
    """Discover all scheduled jobs under a file or directory."""
    result = DiscoveryResult()
    root = Path(target)
    if not root.exists():
        result.warnings.append(f"Path does not exist: {target}")
        return result

    if root.is_file():
        result.files_scanned = 1
        jobs, warns = _classify_and_parse(root, str(root), explicit_file=True)
        result.warnings.extend(warns)
        result.jobs.extend(jobs[:MAX_JOBS])
        return result

    root_resolved = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames if d not in SKIP_DIRS and (d == ".github" or not d.startswith("."))
        )
        for fname in sorted(filenames):
            if result.files_scanned >= MAX_FILES:
                result.warnings.append(f"Reached max file scan limit ({MAX_FILES}); stopping discovery.")
                return result
            fpath = Path(dirpath) / fname
            if fpath.is_symlink() and not _is_within_root(fpath, root_resolved):
                result.warnings.append(f"Skipping symlink escaping root: {fpath}")
                continue

            low = fname.lower()
            is_candidate = (
                low in ("crontab", "crontab.txt", "vercel.json", "wrangler.toml", "wrangler.json", "wrangler.jsonc", "cronherd.json")
                or low.endswith((".cron", ".crontab", ".yml", ".yaml"))
            )
            if not is_candidate:
                continue

            result.files_scanned += 1
            try:
                rel = str(fpath.relative_to(root))
            except ValueError:
                rel = str(fpath)
            jobs, warns = _classify_and_parse(fpath, rel, explicit_file=False)
            result.warnings.extend(warns)
            for job in jobs:
                if len(result.jobs) >= MAX_JOBS:
                    result.warnings.append(f"Reached max job limit ({MAX_JOBS}); truncating remaining jobs.")
                    return result
                result.jobs.append(job)

    return result


def discover_paths(targets: list[str | Path]) -> DiscoveryResult:
    """Discover scheduled jobs across multiple files or directories."""
    combined = DiscoveryResult()
    for t in targets:
        res = discover_path(t)
        combined.files_scanned += res.files_scanned
        combined.warnings.extend(res.warnings)
        combined.jobs.extend(res.jobs)
        if len(combined.jobs) >= MAX_JOBS:
            combined.jobs = combined.jobs[:MAX_JOBS]
            combined.warnings.append(f"Reached max job limit ({MAX_JOBS}).")
            break
    return combined
