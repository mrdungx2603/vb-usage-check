#!/usr/bin/env python3
"""vb_usage_check — Kiểm tra token usage & chi phí vibe code (Claude Code)."""

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import requests
import tiktoken
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

__version__ = "0.1.0"

LITELLM_PRICES_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/"
    "model_prices_and_context_window.json"
)

CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"

SKIP_DIRS = {
    ".git", "node_modules", "venv", ".venv", ".tox", "__pycache__",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build",
    ".next", ".nuxt", ".svelte-kit",
}

SKIP_EXTENSIONS = {
    ".pyc", ".pyo", ".o", ".so", ".dll", ".dylib", ".exe",
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp",
    ".mp4", ".mp3", ".avi", ".mov", ".wav",
    ".zip", ".tar", ".gz", ".bz2", ".7z", ".rar",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx",
    ".ttf", ".woff", ".woff2", ".eot",
    ".db", ".sqlite", ".sqlite3",
    ".bin", ".dat", ".pkl", ".npy", ".npz",
    ".lock", ".sum",
}

LANGUAGE_MAP = {
    ".py": "Python", ".ts": "TypeScript", ".tsx": "TypeScript React",
    ".js": "JavaScript", ".jsx": "JavaScript React", ".go": "Go",
    ".rs": "Rust", ".java": "Java", ".kt": "Kotlin", ".swift": "Swift",
    ".yaml": "YAML", ".yml": "YAML", ".json": "JSON", ".md": "Markdown",
    ".sql": "SQL", ".html": "HTML", ".css": "CSS", ".toml": "TOML",
    ".cfg": "Config", ".ini": "Config", ".env": "Env",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell",
    ".dockerfile": "Dockerfile", ".Dockerfile": "Dockerfile",
    ".xml": "XML", ".graphql": "GraphQL", ".gql": "GraphQL",
    ".proto": "Protobuf", ".c": "C", ".h": "C Header",
    ".cpp": "C++", ".hpp": "C++ Header", ".cc": "C++",
    ".rb": "Ruby", ".php": "PHP", ".scala": "Scala",
    ".r": "R", ".m": "Objective-C", ".mm": "Objective-C++",
    ".tf": "Terraform", ".vue": "Vue", ".svelte": "Svelte",
    ".prisma": "Prisma", ".envrc": "Env",
}


@dataclass
class FileInfo:
    path: str
    language: str
    lines: int
    tokens: int


@dataclass
class CodebaseStats:
    total_files: int
    total_lines: int
    total_tokens: int
    by_language: dict = field(default_factory=dict)
    files: list = field(default_factory=list)


@dataclass
class TranscriptUsage:
    session_id: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    session_count: int = 1


@dataclass
class CostReport:
    model: str
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int
    cache_read_tokens: int
    session_count: int
    input_cost: float = 0.0
    output_cost: float = 0.0
    cache_write_cost: float = 0.0
    cache_read_cost: float = 0.0
    total_cost: float = 0.0
    pricing_found: bool = True

console = Console()


def project_to_transcript_dir(project_path: str) -> Path:
    """Convert project path to transcript directory name."""
    abs_path = str(Path(project_path).resolve())
    dir_name = abs_path.lstrip("/").replace("/", "-").replace("_", "-")
    # Handle worktree paths: strip --claude-worktrees-- suffix
    if "--claude-worktrees--" in dir_name:
        dir_name = dir_name.split("--claude-worktrees--")[0]
    return CLAUDE_PROJECTS_DIR / f"-{dir_name}"


def format_number(n: int) -> str:
    """Format integer with thousand separators: 45230000 → 45,230,000."""
    return f"{n:,}"


def format_cost(cost: float) -> str:
    """Format cost as USD."""
    if cost < 0.01:
        return f"${cost:.4f}"
    return f"${cost:.2f}"


class TokenUsageError(Exception):
    """Base exception for vb_usage_check."""
    pass


class CodebaseScanner:
    """Scans project folder and estimates token count for each file."""

    def __init__(self, project_path: Path, max_files: int = 50_000):
        self.project_path = project_path
        self.max_files = max_files
        self._tokenizer: Optional[tiktoken.Encoding] = None

    @property
    def tokenizer(self) -> tiktoken.Encoding:
        if self._tokenizer is None:
            try:
                self._tokenizer = tiktoken.get_encoding("cl100k_base")
            except Exception:
                try:
                    self._tokenizer = tiktoken.get_encoding("o200k_base")
                except Exception:
                    self._tokenizer = tiktoken.get_encoding("p50k_base")
        return self._tokenizer

    def scan(self) -> CodebaseStats:
        stats = CodebaseStats(total_files=0, total_lines=0, total_tokens=0)

        for dirpath, dirnames, filenames in os.walk(self.project_path):
            # Skip unwanted directories
            dirnames[:] = [
                d for d in dirnames
                if d not in SKIP_DIRS
                and not d.startswith(".")
            ]

            for filename in filenames:
                filepath = Path(dirpath) / filename
                rel_path = str(filepath.relative_to(self.project_path))

                ext = filepath.suffix.lower()
                if filename.startswith("Dockerfile"):
                    ext = ".dockerfile"

                if ext in SKIP_EXTENSIONS:
                    continue

                language = LANGUAGE_MAP.get(ext, "Other")

                try:
                    content = filepath.read_text(encoding="utf-8", errors="replace")
                except (OSError, PermissionError):
                    continue

                lines = content.count("\n") + (0 if content.endswith("\n") else 1)

                if not content.strip():
                    tokens = 0
                else:
                    try:
                        tokens = len(self.tokenizer.encode(content))
                    except Exception:
                        tokens = len(content) // 4

                lang_key = language
                if lang_key not in stats.by_language:
                    stats.by_language[lang_key] = {
                        "files": 0, "lines": 0, "tokens": 0
                    }

                stats.by_language[lang_key]["files"] += 1
                stats.by_language[lang_key]["lines"] += lines
                stats.by_language[lang_key]["tokens"] += tokens
                stats.total_files += 1
                stats.total_lines += lines
                stats.total_tokens += tokens

                if len(stats.files) < 5000:
                    stats.files.append(FileInfo(
                        path=rel_path, language=language,
                        lines=lines, tokens=tokens,
                    ))

                if stats.total_files >= self.max_files:
                    break

            if stats.total_files >= self.max_files:
                break

        return stats


class TranscriptReader:
    """Reads and parses Claude Code transcript JSONL files."""

    def read(self, project_path: Path) -> tuple[list[TranscriptUsage], list[str]]:
        """Read all transcripts for a project. Returns (usages, warnings)."""
        warnings: list[str] = []
        transcript_dir = project_to_transcript_dir(str(project_path))

        if not transcript_dir.exists() or not transcript_dir.is_dir():
            return [], warnings

        # Aggregate by model: model -> aggregated usage
        aggregated: dict[str, TranscriptUsage] = {}
        sessions_seen: dict[str, set[str]] = defaultdict(set)

        jsonl_files = sorted(transcript_dir.glob("*.jsonl"))
        corrupt_lines = 0

        for jsonl_file in jsonl_files:
            try:
                with open(jsonl_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            corrupt_lines += 1
                            continue

                        if obj.get("type") != "assistant":
                            continue

                        msg = obj.get("message", {})
                        model = msg.get("model", "unknown")
                        usage = msg.get("usage", {})

                        session_id = obj.get("sessionId", jsonl_file.stem)
                        input_tokens = usage.get("input_tokens", 0)
                        output_tokens = usage.get("output_tokens", 0)
                        cache_write = usage.get("cache_creation_input_tokens", 0)
                        cache_read = usage.get("cache_read_input_tokens", 0)

                        if model not in aggregated:
                            aggregated[model] = TranscriptUsage(
                                session_id=session_id,
                                model=model,
                                session_count=0,
                            )

                        agg = aggregated[model]
                        agg.input_tokens += input_tokens
                        agg.output_tokens += output_tokens
                        agg.cache_write_tokens = max(agg.cache_write_tokens, cache_write)
                        agg.cache_read_tokens = max(agg.cache_read_tokens, cache_read)

                        if session_id not in sessions_seen[model]:
                            sessions_seen[model].add(session_id)
                            agg.session_count += 1

            except (OSError, PermissionError):
                warnings.append(f"Không đọc được file: {jsonl_file}")
                continue

        if corrupt_lines > 0:
            warnings.append(f"Đã bỏ qua {corrupt_lines} dòng JSONL lỗi")

        # Sort by total tokens descending
        result = sorted(
            aggregated.values(),
            key=lambda u: u.input_tokens + u.output_tokens,
            reverse=True,
        )
        return result, warnings


class CostCalculator:
    """Fetches live pricing from LiteLLM and computes costs."""

    EMBEDDED_FALLBACK: dict = {
        "claude-sonnet-4-6": {
            "input_cost_per_token": 3e-06,
            "output_cost_per_token": 1.5e-05,
            "cache_creation_input_token_cost": 3.75e-06,
            "cache_read_input_token_cost": 3e-07,
        },
        "claude-sonnet-4-5": {
            "input_cost_per_token": 3e-06,
            "output_cost_per_token": 1.5e-05,
            "cache_creation_input_token_cost": 3.75e-06,
            "cache_read_input_token_cost": 3e-07,
        },
        "claude-opus-4-8": {
            "input_cost_per_token": 1.5e-05,
            "output_cost_per_token": 7.5e-05,
            "cache_creation_input_token_cost": 3.75e-06,
            "cache_read_input_token_cost": 1.5e-06,
        },
        "claude-opus-4": {
            "input_cost_per_token": 1.5e-05,
            "output_cost_per_token": 7.5e-05,
            "cache_creation_input_token_cost": 3.75e-06,
            "cache_read_input_token_cost": 1.5e-06,
        },
        "claude-haiku-4-5": {
            "input_cost_per_token": 8e-07,
            "output_cost_per_token": 4e-06,
            "cache_creation_input_token_cost": 2e-07,
            "cache_read_input_token_cost": 8e-08,
        },
        "claude-3.5-haiku": {
            "input_cost_per_token": 8e-07,
            "output_cost_per_token": 4e-06,
            "cache_creation_input_token_cost": 2e-07,
            "cache_read_input_token_cost": 8e-08,
        },
        "claude-3.5-sonnet": {
            "input_cost_per_token": 3e-06,
            "output_cost_per_token": 1.5e-05,
            "cache_creation_input_token_cost": 3.75e-06,
            "cache_read_input_token_cost": 3e-07,
        },
        "deepseek-v4-pro": {
            "input_cost_per_token": 5e-07,
            "output_cost_per_token": 2e-06,
        },
        "deepseek-v3": {
            "input_cost_per_token": 2.7e-07,
            "output_cost_per_token": 1.1e-06,
        },
        "deepseek-chat": {
            "input_cost_per_token": 2.7e-07,
            "output_cost_per_token": 1.1e-06,
        },
    }

    def fetch_prices(self, warnings: list[str]) -> tuple[dict, str]:
        """Fetch prices from LiteLLM. Returns (pricing_dict, date_string)."""
        try:
            resp = requests.get(LITELLM_PRICES_URL, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            pricing_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            return data, pricing_date
        except requests.RequestException as e:
            warnings.append(
                f"⚠️  Không fetch được giá từ LiteLLM ({e}), "
                "dùng giá fallback tích hợp"
            )
            return self.EMBEDDED_FALLBACK, "fallback"

    def calculate(
        self,
        transcript_usages: list[TranscriptUsage],
        pricing_data: dict,
        warnings: list[str],
    ) -> list[CostReport]:
        """Compute cost for each model's usage."""
        reports: list[CostReport] = []

        for usage in transcript_usages:
            model = usage.model
            pricing = self._find_model_price(model, pricing_data)

            report = CostReport(
                model=model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                cache_read_tokens=usage.cache_read_tokens,
                session_count=usage.session_count,
            )

            if pricing is None:
                report.pricing_found = False
                warnings.append(f"⚠️  Không tìm thấy giá cho model: {model}")
                reports.append(report)
                continue

            # Cache tokens are subset of input; only apply caching if model supports it
            has_caching = "cache_read_input_token_cost" in pricing
            if has_caching:
                non_cached_input = max(0, usage.input_tokens - usage.cache_read_tokens)
                report.input_cost = non_cached_input * pricing.get(
                    "input_cost_per_token", 0
                )
                report.cache_read_cost = usage.cache_read_tokens * pricing.get(
                    "cache_read_input_token_cost", 0
                )
                report.cache_write_cost = usage.cache_write_tokens * pricing.get(
                    "cache_creation_input_token_cost", 0
                )
            else:
                report.input_cost = usage.input_tokens * pricing.get(
                    "input_cost_per_token", 0
                )
            report.output_cost = usage.output_tokens * pricing.get(
                "output_cost_per_token", 0
            )
            report.total_cost = (
                report.input_cost
                + report.output_cost
                + report.cache_write_cost
                + report.cache_read_cost
            )
            reports.append(report)

        return reports

    def _find_model_price(self, model_name: str, pricing_data: dict) -> dict | None:
        """Find pricing for a model, trying multiple matching strategies."""
        # Strategy 1: Exact match
        if model_name in pricing_data:
            return pricing_data[model_name]

        # Strategy 2: Try with provider prefixes
        candidates = [
            f"anthropic/{model_name}",
            f"deepseek/{model_name}",
            f"anthropic.{model_name}",
            f"us.anthropic.{model_name}",
        ]
        for c in candidates:
            if c in pricing_data:
                return pricing_data[c]

        # Strategy 3: Fuzzy match — find entries containing model name parts
        model_lower = model_name.lower().replace("-", "").replace(".", "").replace("_", "")
        for key in pricing_data:
            key_clean = key.lower().replace("-", "").replace(".", "").replace("/", "").replace("_", "")
            if model_lower in key_clean:
                entry = pricing_data[key]
                if "input_cost_per_token" in entry and entry["input_cost_per_token"] > 0:
                    return entry

        # Strategy 4: Fallback to embedded pricing
        if model_name in self.EMBEDDED_FALLBACK:
            return self.EMBEDDED_FALLBACK[model_name]

        return None

    def estimate_codebase_cost(
        self, tokens: int, pricing_data: dict, model: str = "claude-sonnet-4-6"
    ) -> float:
        """Estimate cost to load entire codebase once."""
        pricing = self._find_model_price(model, pricing_data)
        if pricing is None:
            return 0.0
        return tokens * pricing.get("input_cost_per_token", 3e-06)


class Reporter:
    """Renders results to terminal (rich) and saves Markdown file."""

    def __init__(
        self,
        project_path: Path,
        codebase_stats: CodebaseStats,
        transcript_usages: list[TranscriptUsage],
        pricing_data: dict,
        pricing_date: str,
        warnings: list[str],
        output_path: Optional[str],
    ):
        self.project_path = project_path
        self.codebase_stats = codebase_stats
        self.transcript_usages = transcript_usages
        self.pricing_data = pricing_data
        self.pricing_date = pricing_date
        self.warnings = warnings
        self.output_path = output_path
        self.calculator = CostCalculator()

        # Pre-compute costs
        self.cost_reports = self.calculator.calculate(
            transcript_usages, pricing_data, warnings
        )
        self.total_cost = sum(r.total_cost for r in self.cost_reports)
        self.total_tokens = sum(
            r.input_tokens + r.output_tokens for r in self.cost_reports
        )
        total_sessions = sum(r.session_count for r in self.cost_reports)
        self.avg_cost_per_session = (
            self.total_cost / total_sessions if total_sessions > 0 else 0
        )

        # Estimate codebase load cost
        self.estimated_load_cost = self.calculator.estimate_codebase_cost(
            codebase_stats.total_tokens, pricing_data
        )

    def render(self):
        """Render to terminal and save Markdown."""
        self._print_header()
        self._print_warnings()
        self._print_summary()
        self._print_model_breakdown()
        self._print_codebase()
        self._print_viability()
        self._print_footer()
        self._save_markdown()

    def _print_header(self):
        project_name = self.project_path.name
        pricing_note = (
            f"Nguồn giá: LiteLLM (cập nhật: {self.pricing_date})"
            if self.pricing_date != "fallback"
            else "Nguồn giá: Fallback (tích hợp sẵn)"
        )
        header = Panel(
            f"[bold cyan]🔮 Vibe Code Usage Report — {project_name}[/bold cyan]\n"
            f"[dim]{self.project_path}[/dim]\n"
            f"[dim]{pricing_note}[/dim]",
            expand=True,
        )
        console.print(header)

    def _print_warnings(self):
        if not self.warnings:
            return
        console.print()
        for w in self.warnings:
            console.print(f"[yellow]{w}[/yellow]")

    def _print_summary(self):
        console.print(Rule("📊 TỔNG QUAN", style="bold white"))

        total_session_count = sum(r.session_count for r in self.cost_reports)

        table = Table(show_header=False, expand=True, box=None)
        table.add_column("Metric", style="dim", width=25)
        table.add_column("Value", style="bold white")

        if self.transcript_usages:
            table.add_row("Phiên (sessions)", str(total_session_count))
            table.add_row("Tổng token", format_number(self.total_tokens))
            table.add_row("Tổng chi phí", f"[bold green]{format_cost(self.total_cost)}[/bold green]")
            if total_session_count > 0:
                table.add_row(
                    "Chi phí trung bình",
                    f"{format_cost(self.avg_cost_per_session)} / phiên",
                )
        else:
            table.add_row("Trạng thái", "[yellow]Chưa có transcript[/yellow]")

        console.print(table)

    def _print_model_breakdown(self):
        if not self.cost_reports:
            return
        console.print(Rule("🤖 CHI TIẾT THEO MODEL", style="bold white"))

        table = Table(expand=True)
        table.add_column("Model", style="cyan")
        table.add_column("Phiên", justify="right")
        table.add_column("Input Tokens", justify="right")
        table.add_column("Output Tokens", justify="right")
        table.add_column("Cache Write", justify="right")
        table.add_column("Cache Read", justify="right")
        table.add_column("Chi phí", justify="right", style="green")

        for r in self.cost_reports:
            def dash(val: int) -> str:
                return "—" if val == 0 else format_number(val)

            table.add_row(
                r.model,
                str(r.session_count),
                format_number(r.input_tokens),
                format_number(r.output_tokens),
                dash(r.cache_write_tokens),
                dash(r.cache_read_tokens),
                format_cost(r.total_cost) if r.pricing_found else "[yellow]Chưa có giá[/yellow]",
            )

        # Total row
        total_input = sum(r.input_tokens for r in self.cost_reports)
        total_output = sum(r.output_tokens for r in self.cost_reports)
        total_cache_w = sum(r.cache_write_tokens for r in self.cost_reports)
        total_cache_r = sum(r.cache_read_tokens for r in self.cost_reports)
        total_sessions = sum(r.session_count for r in self.cost_reports)

        table.add_section()
        table.add_row(
            "[bold]TỔNG[/bold]",
            str(total_sessions),
            format_number(total_input),
            format_number(total_output),
            format_number(total_cache_w),
            format_number(total_cache_r),
            f"[bold green]{format_cost(self.total_cost)}[/bold green]",
        )

        console.print(table)

    def _print_codebase(self):
        stats = self.codebase_stats
        console.print(Rule("📁 CODEBASE (Ước lượng nạp 1 lần)", style="bold white"))

        table = Table(expand=True)
        table.add_column("Ngôn ngữ", style="cyan")
        table.add_column("Files", justify="right")
        table.add_column("Dòng", justify="right")
        table.add_column("Tokens (est.)", justify="right")

        # Sort by tokens descending, show top 15
        sorted_langs = sorted(
            stats.by_language.items(),
            key=lambda kv: kv[1]["tokens"],
            reverse=True,
        )[:15]

        for lang, data in sorted_langs:
            table.add_row(
                lang,
                str(data["files"]),
                format_number(data["lines"]),
                format_number(data["tokens"]),
            )

        if len(stats.by_language) > 15:
            console.print(
                f"[dim]... và {len(stats.by_language) - 15} ngôn ngữ khác[/dim]"
            )

        table.add_section()
        table.add_row(
            "[bold]TỔNG[/bold]",
            str(stats.total_files),
            format_number(stats.total_lines),
            format_number(stats.total_tokens),
        )

        console.print(table)

        if stats.total_tokens > 0:
            console.print(
                f"[dim]> Chi phí ước tính 1 lần nạp toàn bộ code: "
                f"{format_cost(self.estimated_load_cost)} "
                f"(claude-sonnet-4-6)[/dim]"
            )
            console.print()

    def _print_viability(self):
        console.print(Rule("📈 ĐÁNH GIÁ KHẢ THI", style="bold white"))

        stats = self.codebase_stats
        table = Table(expand=True)
        table.add_column("Yếu tố", style="cyan")
        table.add_column("Giá trị")
        table.add_column("Kết quả")

        # 1. Codebase size
        if stats.total_tokens == 0:
            size_verdict = "[yellow]⚪ Trống[/yellow]"
            size_score = 0
        elif stats.total_tokens < 500_000:
            size_verdict = "[green]🟢 Nhỏ gọn[/green]"
            size_score = 3
        elif stats.total_tokens < 2_000_000:
            size_verdict = "[yellow]🟡 Vừa phải[/yellow]"
            size_score = 2
        else:
            size_verdict = "[red]🔴 Lớn[/red]"
            size_score = 1

        table.add_row(
            "Codebase",
            f"{format_number(stats.total_lines)} dòng / "
            f"{stats.total_files} files",
            size_verdict,
        )

        # 2. Context window fit
        if stats.total_tokens == 0:
            ctx_verdict = "[yellow]⚪ N/A[/yellow]"
            ctx_score = 0
        elif stats.total_tokens < 200_000:
            ctx_verdict = "[green]🟢 Vừa context window[/green]"
            ctx_score = 3
        elif stats.total_tokens < 500_000:
            ctx_verdict = "[yellow]🟡 Có thể cần chunk[/yellow]"
            ctx_score = 2
        else:
            ctx_verdict = "[red]🔴 Vượt context window[/red]"
            ctx_score = 1

        table.add_row(
            "Context window",
            f"~{format_number(stats.total_tokens)} tokens để nạp toàn bộ",
            ctx_verdict,
        )

        # 3. Per-session cost
        if self.avg_cost_per_session == 0:
            cost_verdict = "[yellow]⚪ Chưa có dữ liệu[/yellow]"
            cost_score = 0
        elif self.avg_cost_per_session < 5.0:
            cost_verdict = "[green]🟢 Thấp[/green]"
            cost_score = 3
        elif self.avg_cost_per_session < 15.0:
            cost_verdict = "[yellow]🟡 Trung bình[/yellow]"
            cost_score = 2
        else:
            cost_verdict = "[red]🔴 Cao[/red]"
            cost_score = 1

        table.add_row(
            "Chi phí / phiên",
            format_cost(self.avg_cost_per_session),
            cost_verdict,
        )

        console.print(table)
        console.print()

        # Final verdict
        if not self.transcript_usages and stats.total_tokens == 0:
            verdict_text = "[yellow]CHƯA CÓ DỮ LIỆU[/yellow]"
            verdict_detail = (
                "Project chưa có transcript và codebase trống — "
                "hãy bắt đầu vibe coding!"
            )
        elif size_score >= 2 and ctx_score >= 2 and (cost_score >= 2 or cost_score == 0):
            verdict_text = "[green]🟢 KHẢ THI CAO[/green]"
            verdict_detail = (
                "Codebase vừa vặn context window, chi phí hợp lý."
            )
        elif size_score == 1 or ctx_score == 1:
            verdict_text = "[red]🔴 KHÓ KHĂN[/red]"
            verdict_detail = (
                "Codebase quá lớn cho 1 context window — "
                "cân nhắc chia nhỏ dự án hoặc dùng subagent."
            )
        else:
            verdict_text = "[yellow]🟡 KHẢ THI[/yellow]"
            verdict_detail = (
                "Khả thi nhưng cần lưu ý chi phí và kích thước codebase."
            )

        verdict_panel = Panel(
            f"KẾT LUẬN: {verdict_text}\n[dim]{verdict_detail}[/dim]",
            expand=True,
        )
        console.print(verdict_panel)

    def _print_footer(self):
        console.print()
        md_path = self._get_output_path()
        console.print(
            f"[dim]📄 Báo cáo Markdown: {md_path}[/dim]"
        )
        console.print(Rule(style="dim"))

    def _get_output_path(self) -> str:
        if self.output_path:
            return self.output_path
        project_name = self.project_path.name or "project"
        date_str = datetime.now().strftime("%Y-%m-%d")
        filename = f"vibe_usage_report_{project_name}_{date_str}.md"
        reports_dir = Path("reports")
        reports_dir.mkdir(parents=True, exist_ok=True)
        return str(reports_dir / filename)

    def _save_markdown(self):
        """Save the report as a Markdown file."""
        md_path = self._get_output_path()
        md = self._build_markdown()
        Path(md_path).write_text(md, encoding="utf-8")

    def _build_markdown(self) -> str:
        """Build complete Markdown report."""
        lines: list[str] = []
        project_name = self.project_path.name

        # Header
        lines.append(f"# 🔮 Vibe Code Usage Report — {project_name}")
        lines.append("")
        lines.append(f"**Ngày tạo:** {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        lines.append(f"**Project:** `{self.project_path}`")
        pricing_note = (
            f"LiteLLM model_prices_and_context_window.json (cập nhật: {self.pricing_date})"
            if self.pricing_date != "fallback"
            else "Fallback (tích hợp sẵn)"
        )
        lines.append(f"**Nguồn giá:** {pricing_note}")
        lines.append("")

        # Warnings
        if self.warnings:
            lines.append("### ⚠️ Cảnh báo")
            for w in self.warnings:
                lines.append(f"- {w}")
            lines.append("")

        # Summary
        lines.append("---")
        lines.append("")
        lines.append("## 📊 Tổng Quan")
        lines.append("")

        total_session_count = sum(r.session_count for r in self.cost_reports)
        if self.transcript_usages:
            lines.append("| | |")
            lines.append("|---|---|")
            lines.append(f"| Phiên (sessions) | {total_session_count} |")
            lines.append(f"| Tổng token | {format_number(self.total_tokens)} |")
            lines.append(f"| Tổng chi phí | {format_cost(self.total_cost)} |")
            if total_session_count > 0:
                lines.append(f"| Chi phí trung bình | {format_cost(self.avg_cost_per_session)} / phiên |")
        else:
            lines.append("*Chưa có transcript nào.*")
        lines.append("")

        # Model breakdown
        if self.cost_reports:
            lines.append("---")
            lines.append("")
            lines.append("## 🤖 Chi Tiết Theo Model")
            lines.append("")

            headers = [
                "Model", "Phiên", "Input Tokens", "Output Tokens",
                "Cache Write", "Cache Read", "Chi phí",
            ]
            lines.append("| " + " | ".join(headers) + " |")
            lines.append("|" + "|".join(["---"] * len(headers)) + "|")

            for r in self.cost_reports:
                def dash(val: int) -> str:
                    return "—" if val == 0 else format_number(val)

                cost_str = (
                    format_cost(r.total_cost)
                    if r.pricing_found
                    else "Chưa có giá"
                )
                lines.append(
                    f"| {r.model} | {r.session_count} | "
                    f"{format_number(r.input_tokens)} | "
                    f"{format_number(r.output_tokens)} | "
                    f"{dash(r.cache_write_tokens)} | "
                    f"{dash(r.cache_read_tokens)} | "
                    f"{cost_str} |"
                )

            # Totals
            total_in = sum(r.input_tokens for r in self.cost_reports)
            total_out = sum(r.output_tokens for r in self.cost_reports)
            total_cw = sum(r.cache_write_tokens for r in self.cost_reports)
            total_cr = sum(r.cache_read_tokens for r in self.cost_reports)
            total_sess = sum(r.session_count for r in self.cost_reports)
            lines.append(
                f"| **TỔNG** | **{total_sess}** | **{format_number(total_in)}** | "
                f"**{format_number(total_out)}** | **{format_number(total_cw)}** | "
                f"**{format_number(total_cr)}** | **{format_cost(self.total_cost)}** |"
            )
            lines.append("")

        # Codebase
        lines.append("---")
        lines.append("")
        lines.append("## 📁 Codebase (Ước lượng nạp 1 lần)")
        lines.append("")

        stats = self.codebase_stats
        lines.append("| Ngôn ngữ | Files | Dòng | Tokens (est.) |")
        lines.append("|---|---|---|---|")

        sorted_langs = sorted(
            stats.by_language.items(),
            key=lambda kv: kv[1]["tokens"],
            reverse=True,
        )
        for lang, data in sorted_langs:
            lines.append(
                f"| {lang} | {data['files']} | "
                f"{format_number(data['lines'])} | "
                f"{format_number(data['tokens'])} |"
            )

        lines.append(
            f"| **TỔNG** | **{stats.total_files}** | "
            f"**{format_number(stats.total_lines)}** | "
            f"**{format_number(stats.total_tokens)}** |"
        )
        lines.append("")

        if stats.total_tokens > 0:
            lines.append(
                f"> **Chi phí ước tính 1 lần nạp:** "
                f"{format_cost(self.estimated_load_cost)} (claude-sonnet-4-6)"
            )
            lines.append("")

        # Viability
        lines.append("---")
        lines.append("")
        lines.append("## 📈 Đánh Giá Khả Thi")
        lines.append("")

        lines.append("| Yếu tố | Giá trị | Kết quả |")
        lines.append("|---|---|---|")

        # Size
        if stats.total_tokens == 0:
            size_v = "⚪ Trống"
        elif stats.total_tokens < 500_000:
            size_v = "🟢 Nhỏ gọn"
        elif stats.total_tokens < 2_000_000:
            size_v = "🟡 Vừa phải"
        else:
            size_v = "🔴 Lớn"
        lines.append(
            f"| Codebase | {format_number(stats.total_lines)} dòng / "
            f"{stats.total_files} files | {size_v} |"
        )

        # Context
        if stats.total_tokens == 0:
            ctx_v = "⚪ N/A"
        elif stats.total_tokens < 200_000:
            ctx_v = "🟢 Vừa context window"
        elif stats.total_tokens < 500_000:
            ctx_v = "🟡 Có thể cần chunk"
        else:
            ctx_v = "🔴 Vượt context window"
        lines.append(
            f"| Context window | ~{format_number(stats.total_tokens)} tokens | {ctx_v} |"
        )

        # Cost
        if self.avg_cost_per_session == 0:
            cost_v = "⚪ Chưa có dữ liệu"
        elif self.avg_cost_per_session < 5.0:
            cost_v = "🟢 Thấp"
        elif self.avg_cost_per_session < 15.0:
            cost_v = "🟡 Trung bình"
        else:
            cost_v = "🔴 Cao"
        lines.append(
            f"| Chi phí / phiên | {format_cost(self.avg_cost_per_session)} | {cost_v} |"
        )
        lines.append("")

        # Final verdict
        if not self.transcript_usages and stats.total_tokens == 0:
            verdict = "CHƯA CÓ DỮ LIỆU"
            detail = "Project chưa có transcript và codebase trống."
        elif size_v.startswith("🟢") or size_v.startswith("🟡"):
            if ctx_v.startswith("🟢"):
                verdict = "🟢 KHẢ THI CAO"
                detail = "Codebase vừa vặn context window, chi phí hợp lý."
            else:
                verdict = "🟡 KHẢ THI"
                detail = "Khả thi nhưng cần lưu ý kích thước."
        else:
            verdict = "🔴 KHÓ KHĂN"
            detail = "Codebase quá lớn — cân nhắc chia nhỏ."

        lines.append(f"**KẾT LUẬN: {verdict}**")
        if detail:
            lines.append(f"*{detail}*")
        lines.append("")

        # Footer
        lines.append("---")
        lines.append("")
        lines.append(f"*Generated by vb_usage_check v{__version__}*")
        lines.append("")

        return "\n".join(lines)


def main():
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        prog="vb_usage_check",
        description="Kiểm tra token usage & chi phí vibe code (Claude Code) cho project",
    )
    parser.add_argument(
        "-p", "--path",
        default=os.getcwd(),
        help="Đường dẫn project (mặc định: thư mục hiện tại)",
    )
    parser.add_argument(
        "-o", "--output",
        default=None,
        help="Đường dẫn file Markdown output (mặc định: tự động tạo tên trong CWD)",
    )
    parser.add_argument(
        "--version", action="version", version=f"vb_usage_check v{__version__}"
    )
    args = parser.parse_args()

    project_path = Path(args.path).resolve()

    if not project_path.exists():
        console.print(f"[red]❌ Không tìm thấy: {project_path}[/red]")
        sys.exit(1)

    if not project_path.is_dir():
        console.print(f"[red]❌ Không phải thư mục: {project_path}[/red]")
        sys.exit(1)

    # Progress data container
    warnings: list[str] = []

    # Phase 1: Scan codebase
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        transient=True,
    ) as progress:
        task_id = progress.add_task("[cyan]Đang quét codebase...", total=None)
        scanner = CodebaseScanner(project_path)
        codebase_stats = scanner.scan()
        progress.remove_task(task_id)

    # Phase 2: Read transcripts
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        transient=True,
    ) as progress:
        task_id = progress.add_task("[cyan]Đang đọc transcript...", total=None)
        reader = TranscriptReader()
        transcript_usages, transcript_warnings = reader.read(project_path)
        warnings.extend(transcript_warnings)
        progress.remove_task(task_id)

    # Phase 3: Fetch pricing
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        transient=True,
    ) as progress:
        task_id = progress.add_task("[cyan]Đang lấy giá từ LiteLLM...", total=None)
        calculator = CostCalculator()
        pricing_data, pricing_date = calculator.fetch_prices(warnings)
        progress.remove_task(task_id)

    # Render report
    reporter = Reporter(
        project_path,
        codebase_stats,
        transcript_usages,
        pricing_data,
        pricing_date,
        warnings,
        args.output,
    )
    reporter.render()


if __name__ == "__main__":
    main()
