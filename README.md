# vb_usage_check 🔮

[![Python](https://img.shields.io/badge/python-3.10%2B-blue?logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Rich](https://img.shields.io/badge/terminal-rich-ff69b4)](https://github.com/Textualize/rich)
[![Claude Code](https://img.shields.io/badge/claude--code-v2.1%2B-orange)](https://claude.ai/code)
[![LiteLLM](https://img.shields.io/badge/pricing-LiteLLM-6366f1)](https://github.com/BerriAI/litellm)

Kiểm tra token usage & chi phí vibe code (Claude Code) cho project của bạn.

## Cài đặt

```bash
pip install -e .
```

## Sử dụng

```bash
cd my-project/
vb_usage_check
```

Sẽ hiển thị báo cáo chi tiết trên terminal và tự động lưu file Markdown vào thư mục `reports/`.

### Options

| Flag | Mô tả |
|------|-------|
| `-p`, `--path` | Đường dẫn project (mặc định: thư mục hiện tại) |
| `-o`, `--output` | Đường dẫn file Markdown output |
| `--version` | Hiển thị phiên bản |

### Ví dụ

```bash
# Kiểm tra project cụ thể
vb_usage_check -p ~/Documents/my-project

# Xuất ra file riêng
vb_usage_check -o /tmp/bao_cao.md
```

## Báo cáo gồm những gì?

1. **📊 Tổng Quan** — Tổng số phiên, token, chi phí
2. **🤖 Chi Tiết Theo Model** — Phân tích token/chi phí theo từng model (Claude Sonnet, Opus, Deepseek...)
3. **📁 Codebase** — Ước lượng token nếu nạp toàn bộ project 1 lần
4. **📈 Đánh Giá Khả Thi** — Kết luận project có phù hợp để vibe code tiếp không

## Nguồn giá

Giá được lấy live từ [LiteLLM model_prices_and_context_window.json](https://github.com/BerriAI/litellm) mỗi lần chạy. Nếu không fetch được, sẽ dùng giá fallback tích hợp sẵn.

## Yêu cầu

- Python 3.10+
- tiktoken, rich, requests (tự động cài khi `pip install`)
