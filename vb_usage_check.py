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

console = Console()


def project_to_transcript_dir(project_path: str) -> Path:
    """Convert project path to transcript directory name."""
    abs_path = str(Path(project_path).resolve())
    dir_name = abs_path.lstrip("/").replace("/", "-")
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

    # Placeholder classes will be implemented in subsequent tasks
    # For now, just print a message
    console.print(f"[cyan]🔍 Đang phân tích project: {project_path}[/cyan]")
    console.print("[yellow]Các module phân tích đang được xây dựng...[/yellow]")


if __name__ == "__main__":
    main()
