# vb_usage_check — Design Spec

**Date:** 2026-06-04  
**Status:** Draft  
**Author:** Dang Dung

## Overview

A single-file Python CLI script that analyzes a project folder for vibe coding (Claude Code) token usage and cost. Run `vb_usage_check` from any project directory to see a beautifully formatted terminal report (via `rich`) AND get a Markdown file saved alongside.

### Goal

Answer: *"How many tokens + how much $ have I spent vibe-coding this project so far, and is the project viable for continued vibe coding?"*

---

## Usage

```bash
cd my-project/
vb_usage_check
# → Prints rich table to terminal + saves vibe_usage_report_my-project_2026-06-04.md

vb_usage_check -p /path/to/project -o /tmp/report.md
# → Custom output path for the Markdown file
```

---

## Architecture

Single-file script with 4 internal classes, no external framework.

```
vb_usage_check (single Python file, ~500 lines)
├── CodebaseScanner       → Walk folder, estimate tokens via tiktoken
├── TranscriptReader      → Parse ~/.claude/projects/<name>/*.jsonl
├── CostCalculator        → Fetch LiteLLM pricing JSON live, compute $
└── Reporter              → Render to terminal (rich) + save Markdown file
```

### Data Flow

```
project_path (argv or CWD)
    │
    ├──▶ CodebaseScanner ──▶ CodebaseStats
    │
    ├──▶ TranscriptReader ──▶ list[TranscriptUsage]
    │
    ├──▶ CostCalculator ──▶ list[CostReport]  ← fetch live from LiteLLM
    │                       (applied to TranscriptUsage + CodebaseStats)
    │
    └──▶ Reporter ──▶ Terminal (rich table + panel + layout)
                  └──▶ report.md (saved to disk)
```

---

## Module Details

### 1. CodebaseScanner

**Purpose:** Estimate tokens required to load the entire project into LLM context (one-time read).

| Aspect | Detail |
|--------|--------|
| **File types** | `.py`, `.ts`, `.js`, `.tsx`, `.jsx`, `.go`, `.rs`, `.java`, `.kt`, `.swift`, `.yaml`, `.yml`, `.json`, `.md`, `.sql`, `.html`, `.css`, `.toml`, `.cfg`, `.ini`, `.env`, `.sh`, `.dockerfile`, and more |
| **Tokenizers** | `tiktoken` (cl100k_base) for Claude models; same for Deepseek (uses same tokenizer) |
| **Skipped** | Binary files (images, `.pyc`, `.o`), `.git/`, `node_modules/`, `venv/`, `__pycache__/`, `*.lock` files |
| **Output** | `CodebaseStats(total_files, total_lines, total_tokens, by_language: dict, files: list[FileInfo])` |

**Algorithm per file:**
1. Determine language from extension
2. Read file content
3. Encode with tiktoken `cl100k_base`
4. Record `FileInfo(path, language, lines, tokens)`

### 2. TranscriptReader

**Purpose:** Extract actual token usage from Claude Code transcript files.

**Path mapping:**
- Project path `/Users/.../my-project` maps to directory: `-Users-...-my-project` (slashes → dashes, prefixed with `-`)
- Located under `~/.claude/projects/`

**JSONL parsing:**
- Only process lines with `type: "assistant"`
- Extract from `message.usage`: `input_tokens`, `output_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`
- Extract `model` from `message.model`
- Extract `sessionId`, `timestamp`
- Aggregate per-model across all sessions

**Edge cases handled:**

| Situation | Handling |
|-----------|----------|
| No transcript dir exists | Return empty, mark "No transcripts found" in report |
| Corrupt JSONL line | `try/except per-line`, skip + warn counter |
| Duplicate usage lines (thinking + tool_use) | Sum them — each line = 1 real API call |
| Multiple models in 1 session | Group usage by model in output |
| Deepseek has no cache fields | Display `—` for cache columns |
| Subdirectories (memory/, uuid dirs) | Skip, only `*.jsonl` files |

### 3. CostCalculator

**Purpose:** Convert tokens → dollars using live pricing data.

**Pricing source:**
```
https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json
```
Fetched fresh on every run. Response cached only for current execution.

**Supported models (from LiteLLM):**
- `claude-sonnet-4-6` / `claude-sonnet-4-5` / `claude-3.5-sonnet` etc.
- `claude-opus-4-8` / `claude-opus-4-6` etc.
- `claude-haiku-4-5` / `claude-haiku-3.5` etc.
- `deepseek-v4-pro` / `deepseek-v3` etc.

**Pricing fields used:**
- `input_cost_per_token` — per 1 token
- `output_cost_per_token`
- `cache_creation_input_token_cost` (if available)
- `cache_read_input_token_cost` (if available)

**Cost formula:**
```
cost = (input_tokens  × input_cost_per_token)
     + (output_tokens × output_cost_per_token)
     + (cache_write_tokens × cache_creation_input_token_cost)
     + (cache_read_tokens  × cache_read_input_token_cost)
```

**Edge cases:**

| Situation | Handling |
|-----------|----------|
| Model not found in LiteLLM | Skip with `⚠️` warning, mention in report |
| Network error fetching LiteLLM | Warn, suggest running with `--offline` (future) |
| LiteLLM returns empty/bad JSON | Retry once, then warn |
| Model name mismatch (LLM vs transcript) | Normalize: `deepseek-v4-pro` → match `deepseek/*` pattern |

### 4. Reporter (Terminal via Rich + Markdown to file)

**Purpose:** Output results to terminal using `rich` for beautiful formatting, AND save a Markdown copy.

**Terminal output uses Rich components:**

| Rich Widget | Content |
|-------------|---------|
| `Panel` | Header — project name, path, pricing source |
| `Table` | Summary (sessions, total tokens, total cost) |
| `Table` | Breakdown by model (with color-coded costs) |
| `Table` | Codebase estimation (by language) |
| `Panel` | Viability assessment — verdict with color (green/yellow/red) |
| `Rule` | Section dividers |
| `Live` | Progress spinner while scanning codebase + fetching prices |

**Terminal layout (from top to bottom):**

```
┌──────────────────────────────────────────────────────┐
│  🔮 Vibe Code Usage Report — my-project              │
│  /Users/.../my-project                               │
│  Nguồn giá: LiteLLM (cập nhật: 2026-06-04)           │
└──────────────────────────────────────────────────────┘

───────────────────────────────────────────────────────

📊 TỔNG QUAN
┌──────────────────────┬──────────────┐
│ Sessions             │ 142          │
│ Tổng token           │ 45,230,000   │
│ Tổng chi phí         │ $187.42      │
│ Chi phí trung bình   │ $1.32/session│
└──────────────────────┴──────────────┘

🤖 CHI TIẾT THEO MODEL
┌────────────────────┬──────────┬──────────────┬──────────────┬────────────┬────────────┬──────────┐
│ Model              │ Sessions │ Input Tokens │Output Tokens │ Cache Write│ Cache Read │ Cost     │
├────────────────────┼──────────┼──────────────┼──────────────┼────────────┼────────────┼──────────┤
│ claude-sonnet-4-6  │       98 │   25,000,000 │    3,200,000 │  5,000,000 │  8,000,000 │  $95.30  │
│ deepseek-v4-pro    │       44 │    3,500,000 │      530,000 │          — │          — │   $2.81  │
└────────────────────┴──────────┴──────────────┴──────────────┴────────────┴────────────┴──────────┘

📁 CODEBASE (Ước lượng nạp 1 lần)
┌────────────┬───────┬──────────┬────────────┐
│ Language   │ Files │ Lines    │ Est. Tokens│
├────────────┼───────┼──────────┼────────────┤
│ TypeScript │   120 │   35,000 │    280,000 │
│ Python     │    30 │    8,000 │     95,000 │
│ ...        │   ... │      ... │        ... │
├────────────┼───────┼──────────┼────────────┤
│ TOTAL      │   200 │   55,000 │    500,000 │
└────────────┴───────┴──────────┴────────────┘
> Chi phí ước tính 1 lần nạp: ~$1.50 (claude-sonnet-4-6)

📈 ĐÁNH GIÁ KHẢ THI
┌─────────────────────────────────┬──────────────────────┬──────────┐
│ Yếu tố                          │ Giá trị              │ Kết quả  │
├─────────────────────────────────┼──────────────────────┼──────────┤
│ Codebase size                   │ 55K lines / 200 files│ 🟢 Tốt   │
│ Token to load entire codebase   │ ~500K                │ 🟢 Tốt   │
│ Per-session average             │ ~$1.32               │ 🟢 Tốt   │
└─────────────────────────────────┴──────────────────────┴──────────┘

KẾT LUẬN: 🟢 KHẢ THI CAO
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

📄 Báo cáo Markdown: vibe_usage_report_my-project_2026-06-04.md
```

**Progress flow (with `rich.Live`):**
1. `⠋ Đang quét codebase...` → Done
2. `⠋ Đang đọc transcript...` → Found 142 sessions
3. `⠋ Đang fetch giá từ LiteLLM...` → Done
4. Render full report
5. Save Markdown file

---

## Technical Decisions

### Dependencies
- **`rich`** — Beautiful terminal formatting (tables, panels, progress spinners, colors)
- **`tiktoken`** — OpenAI's tokenizer; used for estimating codebase tokens (cl100k_base encoding matches Claude tokenizer closely)
- **`requests`** — HTTP GET for LiteLLM pricing JSON
- **No other deps** — stdlib for everything else

### Publishable as `pip install vb-usage-check`
- `pyproject.toml` with `[project.scripts]` defining CLI entry `vb_usage_check`
- Minimum Python 3.10+

### Non-goals (v1)
- No database/history tracking
- No configuration file (all options via CLI args)
- No subscription/webhooks
- No streaming/realtime monitoring

---

## Edge Cases — Master List

| Scenario | Behavior |
|----------|----------|
| Project has no Claude Code transcripts | Report shows codebase estimate only, note: "No transcripts found" |
| Project path contains `--claude-worktrees--` | Strip worktree suffix, match parent project dir |
| Very large project (>10K files) | Show warning if scan >5s, limit to 50K files |
| File can't be read (permissions) | Skip + warn counter, don't fail |
| Empty project dir | Report with all zeros |
| LiteLLM fetch fails | Print warning, use embedded fallback prices |
| User has custom Claude Code config path | Support `--transcript-dir` override |

---

## File Structure

```
vibe_code_usage_cal/
├── vb_usage_check.py          # Main script (~500 lines)
├── pyproject.toml              # pip install config
├── requirements.txt            # rich, tiktoken, requests
├── README.md                   # Usage guide
└── docs/
    └── superpowers/
        └── specs/
            └── 2026-06-04-vb-usage-check-design.md   # This file
```

---

## Việt hóa Output

Toàn bộ terminal output và Markdown report hiển thị bằng **tiếng Việt**:
- Bảng: tiêu đề cột tiếng Việt
- Nhãn: "Sessions" → "Phiên", "Total cost" → "Tổng chi phí"
- Viability verdict: "KHẢ THI CAO", "KHẢ THI", "KHÔNG KHẢ THI"
- Progress: "Đang quét codebase...", "Đang đọc transcript..."
- Giá: hiển thị USD ($)
