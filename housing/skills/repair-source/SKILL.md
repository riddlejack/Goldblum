---
name: repair-source
description: Diagnose and fix one failing apartment source adapter with a sanitized fixture and an end-to-end parser-to-store test.
---

Read the failing source status (`goldblum status --json`) and `docs/collection.md`.

1. **Reproduce offline with a minimal sanitized fixture.** Distinguish changed HTML selectors, explicit empty inventory, invalid field types (for example, non-boolean `pets` or `parking`), blocked access, and transient network errors.
2. **Fix the shared adapter.** Keep unknown facts `null` and ensure `pets` and `parking` are strictly `True`, `False`, or `None` (place ambiguous card snippets in `notes`).
3. **Always test parser -> store end-to-end.** Add a unit test that feeds the fixture through `collectors.parse(...)` AND directly into `Store(tmp_path).import_rows(rows)` so schema mismatches can never pass parser tests and fail at runtime.
4. **Verify politely.** Run `uv run pytest`, perform at most one bounded live probe if permitted, and report parser correctness separately from live access. Never bypass logins, CAPTCHAs, or blocks.

Use `--workspace PATH` before the subcommand when needed.
