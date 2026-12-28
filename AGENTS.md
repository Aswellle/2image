# Repository Guidelines

## Project Overview

Desktop text-to-image generation tool (文字生图工具, app name: **2image**) — a Python + Tkinter application that aggregates 21 AI image generation APIs (free, paid, and commercial tiers) into a unified local GUI. Supports batch variants, AI prompt optimization via LLM (DeepSeek V3), phrase snippet library, translation (any language → English), and full history management with SQLite backend. Runs entirely locally with no server dependencies.

- **Language**: Python 3.11+
- **GUI**: tkinter + ttk (stdlib, no external GUI framework)
- **Packaging**: PyInstaller → Inno Setup → Windows `.exe` installer
- **Version**: 2.15.0 (managed via `version.json`)
- **Platform**: Windows-only (uses `ctypes.windll` for DPI awareness)
- **Dependencies**: `requirements.txt` — runtime: `Pillow>=10,<11`, `requests>=2.31,<3`; dev: `pytest`, `pytest-cov`, `ruff`. Everything else is stdlib (`tkinter`, `sqlite3`, `threading`, `json`, `ctypes`, `pathlib`, `concurrent.futures`, …)
- **Package management**: `requirements.txt` (pip) + `pyproject.toml` (ruff: target py311, line-length 120, isort/pyflakes rules; pytest `--tb=short`; coverage `fail_under = 68`). No poetry/uv/setup.py
- **CI/CD**: GitHub Actions (`.github/workflows/ci.yml`) — ruff gates (F821/E9 → F401/F841/E402 → format check), non-blocking mypy + pip-audit, blocking i18n gates (`--missing-keys`, `--unused`, `--hardcoded` ratchet), pytest matrix (3.11/3.12, `--cov-fail-under=68`) + tag-driven build & release with optional code signing, update.json/update 协议门禁 and an explicit release order (draft upload → asset check → publish → published-channel check, `tools/release_gate.py`). Only the F821/E9 lint, the i18n gates and the tests are blocking; extended lint, format, mypy and pip-audit run with `continue-on-error` (13 pre-existing F401/F841/E402 findings as of 2026-12 — do not add to them)

---

## Architecture & Data Flow

```
main.py  (entry: DPI → fonts → legacy-data migration → DB init → tk.Tk → App → StartupGate 启动自检)
   │
   └── ui/app.py  (App class — owns tk.Tk root, self.cfg dict, panel lifecycle)
          │
          ├── config/settings.py    ← load/save JSON config
          ├── config/fonts.py       ← font loading, F dict
          ├── config/theme.py       ← DARK_THEME (single dark theme), tag_color()
          ├── config/i18n.py        ← _(key) translation function, 2 locales
          ├── data/repository.py    ← SQLite CRUD (thread-local connections)
          ├── services/
          │   ├── image_service.py  ← dispatch to providers
          │   ├── smart_router.py   ← 兼容层（生产实现见 generation/router.py）
          │   ├── application/      ← Generation/Menu/Settings controllers (App delegates here)
          │   ├── providers/*.py    ← individual API clients (auto-discovered)
          │   ├── generation/       ← orchestrator, router, budget, cancellation, downloader
          │   ├── updater/          ← in-app self-update: manifest / downloader / installer / state / readiness（新版本启动自检）
          │   ├── prompt_assistant.py ← AI prompt generation (DeepSeek V3)
          │   ├── phrase_library.py ← built-in + custom phrase snippets
          │   ├── translation/      ← any language → English (MyMemory Autodetect) + cache
          │   └── logger/           ← file + UI callback logger (async_logger)
          └── ui/
              ├── sidebar.py         ← left panel: history list, search, tags
              ├── main_content.py    ← right panel: prompt input, preview, variants
              ├── app_protocol.py    ← SidebarProtocol, MainContentProtocol
              ├── batch_panel.py     ← 6-cell variant grid
              ├── queue_panel.py     ← sequential generation queue
              ├── viewer.py          ← zoom/pan/crop image viewer
              ├── icons.py           ← Segoe Fluent/MDL2 icon font glyphs (glyph()/icon_font())
              ├── prompt_wizard.py   ← AI prompt engineering UI
              ├── phrase_panel.py    ← phrase snippet browser
              ├── wizard_free.py     ← free API key config
              ├── wizard_llm.py      ← LLM credentials for prompt assistant (separate from image wizards)
              ├── wizard_paid.py     ← paid API key config
              ├── about_dialog.py    ← About window + state-machine update flow
              ├── components/        ← toast notifications, shared widgets (wizard parts, key rows, dropdowns, links)
              ├── history/           ← sidebar thumbnail pipeline
              └── stats_dashboard.py ← yearly heatmap and statistics（查询在后台线程）
```

**Data flow**: Config loaded once at startup (`App.cfg` dict), passed through every call chain. Services never read config from disk — they receive `cfg` as a parameter. UI panels access `parent_app.cfg` directly. All disk writes go through `save_config()` or `repository.py`.

**Four-layer separation**: Config (settings.py, fonts.py, theme.py, i18n.py, ui_geometry.py) → Data (repository.py) → Services (image_service, providers, assistants) → UI (app.py, panels). Each layer depends only on the layer below it.

**Layer exceptions (explicit)**: `services/application/` is the App controller layer — it may use tkinter **interaction primitives** (`messagebox`, `Menu`) but must not build windows; full Toplevel windows live in `ui/` (e.g. `ui/settings_windows.py`), with the controller keeping only a delegating method. Menu building lives in `MenuController` by design.

**v5.2 Architecture**: App class has been split into modular panels:
- `SidebarProtocol` / `MainContentProtocol` (`ui/app_protocol.py`) define the interfaces panels depend on — decoupling `ui/sidebar.py` and `ui/main_content.py` from `App`'s full surface
- `App` implements both protocols via method forwarding
- `App` delegates to three controllers in `services/application/` — `GenerationController` (single-image generation), `MenuController`, `SettingsController`. Put new business logic there, not in `ui/app.py`

**End-to-end generation flow**:
1. Read prompt from `self.pt` Text widget, provider from dropdown, size from controls
2. Spawn daemon thread: `needs_translation(prompt)?` → `translate_to_en()` (MyMemory `Autodetect|en`) → `generate_image()` → `save_image_file()` → `add_entry()` → `root.after(0, _ok(data, path, used))`
3. `_ok()`: stop progress bar, set preview image, push to viewer if open, refresh history sidebar

---

## Key Directories

|Directory|Purpose|
|---|---|
|`config/`|Path constants, default config dict, font management, theme colors, i18n translations|
|`data/`|SQLite repository — history CRUD, migration from JSON, stats, heatmap|
|`services/`|Business logic — generation dispatch & orchestration, application controllers, AI assistants, updater, translation|
|`services/providers/`|One file per API provider, each exporting a `try_xxx()` function; auto-discovered at import|
|`ui/`|All Tkinter UI — App controller + panel/window modules + shared components (`components/`, `history/`) + Protocol interfaces|
|`tools/`|Build/installer CLI scripts, release gates (`verify_release_version.py`, `generate_update_manifest.py`, `generate_sbom.py`, `release_gate.py`), optional code signing (`codesign.py` — inactive unless `CODESIGN_PFX_BASE64`/`CODESIGN_PFX_FILE` credentials are set), i18n baseline check (`check_i18n.py`; missing-keys / unused / hardcoded ratchet), font fetcher + `tools/updater/`（独立更新器源与 spec，standalone, not imported by app）|
|`installer/`|Inno Setup template + rendered ISS files + vendored setup languages (`languages/`) + output `.exe`|
|`release-notes/`|发行说明：每版一个 `v<version>.md`，CI 以它作为 Release 正文；版本号规则与结构见 `TEMPLATE.md`|
|`tests/`|pytest test suite with fixtures for in-memory DB, mock app, and tk root（`tests/e2e/` 真实 Tk 旅程、`tests/updater/` 更新器）|
|`docs/`|Architecture analysis and code review documentation|
|`开发日志/`|Development logs — refactoring phases, security audits, code review reports|

---

## Development Commands

```bash
# Install dependencies (Python 3.11+)
pip install -r requirements.txt

# Run the application
python main.py

# Run all tests (full suite ≈ 15 min per interpreter on a dev machine; CI runs 3.11 and 3.12)
pytest tests/ -v --tb=short

# Run specific test file
pytest tests/test_repository.py -v

# Lint — mirror the CI gates (only F821/E9 and the three i18n gates block CI)
ruff check main.py config/ data/ services/ ui/ tools/ tests/ --select F821,E9
ruff check main.py config/ data/ services/ ui/ tools/ tests/ --select F401,F841,E402
ruff format --check main.py config/ data/ services/ ui/ tools/ tests/
python tools/check_i18n.py --missing-keys
python tools/check_i18n.py --unused --baseline tools/i18n_dynamic_keys.json
python tools/check_i18n.py --hardcoded --baseline tools/i18n_baseline.json

# Build Windows installer (requires PyInstaller + Inno Setup ISCC on PATH).
# WARNING: deletes dist/, build/ and installer/Output/ first — see Build Process.
python auto_build.py

# Or build installer with custom parameters
python tools/build_inno_installer.py \
  --app-name "2image" --version 2.15.0 \
  --src-dir . --out-dir dist --iscc-path ISCC
```

**Note**: `requirements.txt` pins runtime deps (`Pillow`, `requests`) plus dev tools; `pyproject.toml` carries ruff/pytest/coverage config. `tkinter` is stdlib.

**Before committing**:

- 文本文件一律 LF（`.gitattributes` 只对 `installer/languages/*` 关闭换行转换）。Windows 上的编辑工具可能写出 CRLF：用 `git ls-files --eol <files>` 检查触碰到的文件，必要时归一为 LF。
- 构建脚本有副作用：`auto_build.py` 开头会删除 `dist/`、`build/`、`installer/Output/`；`tools/build_inno_installer.py` 会用 `--version` 改写 `version.json`（`update_version`）。只想验证打包时先把输出目录指到临时位置，或确认这些目录里没有需要保留的文件。

---

## Code Conventions & Common Patterns

### Provider Function Contract

Every file in `services/providers/` MUST export exactly one function following the standard contract. Providers are auto-discovered by `services/providers/__init__.py` via `pkgutil.iter_modules` — no manual registration needed.

Each provider module MUST define a `PROVIDER_INFO` dict at module level:

```python
PROVIDER_INFO = {
    "name": "Display Name",
    "category": "free",       # one of: free, paid, commercial
    "config_key": "sf_key",   # config key for API credentials (NOT key_name)
    "description": "Brief description"
}
```

The exported function signature:

```python
def try_<name>(
    prompt: str,       # English prompt
    w: int,            # target width
    h: int,            # target height
    seed: int,         # guaranteed non-None by image_service
    cfg: dict,         # global config (read API keys from cfg["config_key"])
    log: Callable[[str], None]  # logging callback
) -> Tuple[bytes, str]:
    # Returns: (image_bytes, provider_display_name)
    # Raises: ValueError  (missing key / config error — try next provider)
    #         RuntimeError (fatal after retries — try next provider)
    #         TimeoutError (request timed out — try next provider)
```

**Rules**:
- Raise typed errors via `services/providers/_net.py`: `raise_for_response(resp, name)` for HTTP failures and `raise_provider_error(name, kind=...)` for explicit kinds（config/quota/rate_limit/invalid_response/transient）——错误是 `ProviderError` 家族（ValueError 子类），orchestrator 按 `.code` 决策重试/回退，App 按 code 取文案；不要用裸 RuntimeError 表达失败语义
- Missing API key / configuration → `ProviderConfigError`（ValueError 子类，旧 except ValueError 链继续兼容）
- 发出可能计费的请求前调用 `mark_billed()`：`image_service` 据此预占预算，编排层对「已计费但结果不明」（超时、断连、5xx、取图失败）不再重试；HTTP 429 表示请求未被受理，仍可退避重试
- `image_service.py` catches `(ValueError, RuntimeError, TimeoutError)` — all fall through to next provider
- Import shared HTTP utilities from `services/providers/_net.py` (do NOT duplicate):

```python
from services.providers._net import (
    get_session,        # per-thread Session with connection pooling — never build your own
    validate_image_url, # SSRF guard — call before downloading any URL from the API response
    safe_get_image,     # bounded image download (25 MB cap, content-type allowlist, per-hop SSRF + DNS pinning)
)
```

### Retry Policy (orchestrator-level)

Provider-level retries are owned by `services/generation/orchestrator.py` +
`services/generation/retry_policy.py` (attempt loop, backoff, cancellation-aware
sleep). Providers themselves only implement inline rate limiting via the
serial-lock pattern below — the former `services/providers/retry.py`
`@with_retries` decorator was removed (zero adopters).

- `max_retries`: maximum retry attempts (default 3)
- `base_delay`: initial wait in seconds (default 3.0)
- `rate_limit_wait`: wait on HTTP 429 (default 30.0)
- `min_interval`: minimum seconds between calls (default 2.0)

### Threading Pattern

All image generation runs in daemon threads. All UI updates **MUST** be dispatched via `root.after(0, callback)` — never mutate tkinter widgets from worker threads.

```python
# Standard pattern
threading.Thread(target=self._gen_worker, daemon=True).start()

# Inside worker: schedule UI updates on main thread
self.root.after(0, lambda: self._status_label.config(text="Done"))
```

### Thread-Local SQLite Connections

`data/repository.py` uses `threading.local()` for per-thread connections to avoid cross-thread sharing:

```python
_thread_local = threading.local()

def _conn() -> sqlite3.Connection:
    if not hasattr(_thread_local, "conn"):
        _thread_local.conn = sqlite3.connect(DB_FILE)
        _thread_local.conn.row_factory = sqlite3.Row
        _thread_local.conn.execute("PRAGMA journal_mode=WAL")
    return _thread_local.conn
```

### Generation Counter (Anti-Race-Condition)

`App._hist_gen` (int) increments on every history refresh. Background thumbnail threads capture `gen` at spawn time and discard results if `gen != self._hist_gen` — prevents stale threads writing to destroyed/recycled tkinter widgets.

### Serial Lock Pattern (Rate Limiting)

Free-tier providers that enforce rate limits use a module-level lock:

```python
_LOCK = threading.Lock()
_LAST_DONE = [0.0]          # mutable list for closure mutation
_MIN_INTV = 2.0             # seconds between calls

with _LOCK:
    gap = time.time() - _LAST_DONE[0]
    if gap < _MIN_INTV:
        time.sleep(_MIN_INTV - gap)
    # ... HTTP request ...
    _LAST_DONE[0] = time.time()
```

Each provider and `services/translation/` has its own lock — calls to different providers do not block each other.

### Config Flow

```
load_config() → merges DEFAULT_CONFIG + ~/2image/config.json
   │
   └── App.__init__: self.cfg = load_config()
          │
          └── All panels access parent_app.cfg directly
          └── Wizards: receive cfg.copy() + on_save callback → save_config(cfg)
```

Never read config from disk mid-session — always read from the `cfg` dict in memory. Write through `config.settings.save_config(cfg)`.

Config supports migration via `_migrate_config_v1_to_v2()` called automatically during `load_config()`.

### Logging Pattern

```python
from services.logger import log_to_file, make_log_callback

# File-only logging (default in image_service)
log_cb = log_to_file

# File + UI logging (used in UI code)
log_cb = make_log_callback(lambda msg: self._log_text.insert(tk.END, msg))
```

The `log` callback is a `Callable[[str], None]` threaded through every function in the call chain.

### Naming Conventions

- Provider files: lowercase `snake_case` (`siliconflow.py`, `xai_grok.py`)
- Provider functions: `try_<lowercase_name>` (`try_gemini`, `try_openrouter`)
- UI classes: `PascalCase` (`BatchPanel`, `QueuePanel`, `ConfigWizard`)
- Private helpers: `_underscore_prefixed` (`_gen`, `_refresh_hist`, `_Cell`)
- Config keys: `snake_case` (`sf_key`, `bria_key`, `variant_quality`)
- Module-level constants: `UPPER_SNAKE` (`DEFAULT_CONFIG`, `FREE_PROVIDERS`, `_MIN_INTV`)

### Font System

Centralized in `config/fonts.py`. Access via `F` dict after `init_fonts()` is called:

```python
from config.fonts import F
label.config(font=F['body'])       # 13pt sans
title.config(font=F['title'])      # 28pt bold
code.config(font=F['mono'])        # 11pt monospace
```

Font keys: `_sans`, `disp`, `title`, `h1`, `h2`, `btn`, `body`, `body_b`, `body_i`, `small`, `small_b`, `mono`, `mono_tiny`, `mono_sm_b`, `label`, `input`, `tiny`, `tiny_b`, `badge`, `display`.

### Icon System

`ui/icons.py` maps semantic names to **Segoe Fluent Icons / Segoe MDL2 Assets** glyphs (system icon fonts on Windows 10/11; falls back to `Segoe UI Emoji` if both missing). Icon-only widgets use `text=glyph("trash"), font=icon_font(11)` — PUA codepoints render as tofu in text fonts, so never mix glyphs into a label whose font is not `icon_font()`. Rules:

- Icon-only buttons/labels/canvas items take Fluent glyphs colored via `fg` theme tokens (replaces the former color-emoji icons; codepoints were visually verified via screenshot grid).
- Emoji + text mixed labels and log-line prefixes intentionally keep their emoji (single-font Label constraint; terminal-style logs) — do not "fix" them by swapping font.
- New icon needs: add the codepoint to `_GLYPHS` in `ui/icons.py` after rendering a verification grid, not inline in panel code.

### Theme / Color System

`config/theme.py` defines a single dark palette (`DARK_THEME`) plus helper utilities. Core palette keys:

- `bg` — `#1a1a2e` (background)
- `panel` — `#16213e` (surface)
- `acc` — `#0f3460` (accent)
- `hl` — `#e94560` (highlight)
- `text` — `#eaeaea` (primary text)
- `sub` — `#c0cfe0` (subdued)
- `ok` — `#4ecca3` (success)
- `warn` — `#f0a500` (warning)

Extended semantic keys (added as the single source of truth for recurring UI patterns — `inset` deep wells, `purple_soft`/`purple_deep`, `ok_fg`, `chip_ok_*`/`chip_info_*`/`chip_bad_*`/`chip_alt_*` status chips); see `config/theme.py` for the full list. **UI code must reference colors via `C["token"]` — raw hex literals in `ui/` are frozen by `tests/test_ui_palette.py`** (only data-viz ramps, category/brand colors and algorithmic black/white poles are allowlisted).

**Theme access pattern**:
- Most UI files import `DARK_THEME` as a local `C` dict at module level (`from config.theme import DARK_THEME; C = DARK_THEME`)
- `config/theme.py` also exports a global `C` (module-level alias of `DARK_THEME`) for semantic-token access; `config/design_tokens.py` derives `TOKENS` from the theme dict
- Button press/disabled states derive automatically from normal colors via `ui/button_states.py` (`install_button_state_defaults(root)` class-binding) — do not hand-write `activebackground` shades
- `tag_color(tag)` — deterministic hash-based color for tag labels

### i18n System

`config/i18n.py` provides a `_(key, **kwargs)` function backed by the `STRINGS` dict (2 locales: `zh-CN`, `en`). Initialize at startup with `init_language(cfg)`. Three blocking gates live in `tools/check_i18n.py`: `--missing-keys` (locale parity + every `_("literal")` key exists), `--unused` (every key is referenced by a string literal somewhere in production code, or is declared with a reason in `tools/i18n_dynamic_keys.json`), and `--hardcoded --baseline tools/i18n_baseline.json` (ratchet). Usage:

```python
from config.i18n import _
label.config(text=_("generate_btn"))
# With formatting: _("gen_count", count=5)
```

Current language is module-global (`_current_lang`). Log messages and provider names are not yet internationalized (known gap).

- `--hardcoded` AST-scans `ui/` and `services/application/`: any Chinese **docstring** or plain string literal there counts as a new violation — write `#` comments instead, and keep Chinese only inside `self.app._log(...)` / `log_fn(...)` calls (log lines are intentionally not translated).
- A key assembled at runtime (`_(f"phrase_cat_{cid}")`, `_(key)` from a lookup table) has no literal for the `--unused` scanner: declare it in `tools/i18n_dynamic_keys.json`. When the last reference to a key disappears, delete the key in the same change — tests tie the declared families to `_DIALOG_CODES`, `PHRASE_CATEGORY_IDS` and `CATEGORY_IDS`.
- Never bind a local variable or parameter named `_` in `ui/` code: it shadows the translation function, and Tk swallows the resulting callback exception, so the control silently does nothing.

### Smart Router Pattern

`get_provider_order(prompt, cfg, template_id, fallback_order, require_img2img)` (`services/generation/router.py`；`services/smart_router.py` 为兼容层) returns a priority-ordered provider list based on:
1. Template ID → scene mapping (`_TEMPLATE_SCENE`)
2. Keyword detection → scene mapping (`_KEYWORD_RULES`; `social_media` 也有中英关键词)
3. Scene → provider priority list (`_ROUTES`)
4. Availability: `pollinations_enabled`、可选 Key、`MULTI_KEY_PROVIDERS` 全凭证、付费 opt-in、付费日预算、免费档超额日预算（`free_overage_daily_budget_usd`，默认 0 = 不启用）；免费档 Gemini 选了 Nano Banana Pro 时先解析为付费档入口（`dispatch_provider_id`）
5. Health-aware demotion (`_demote_unhealthy`)

Callers: `GenerationController`（单图 + 批量变体）与 `QueuePanel._order_for_item`（队列自动档在执行时路由）。PromptWizard 通过 `MainContent.set_template_id()` 登记模板 ID，提示词文本与登记快照不一致时自动清除。`require_img2img=True` 时只保留 `IMG2IMG_PROVIDERS`，图生图兜底不会落到纯文生图接口。

Fallback order is `DEFAULT_ORDER`, test-locked to `FREE_PROVIDERS`; paid/commercial providers are appended only when `paid_auto_opt_in` is on. All filtered → empty list (the caller handles the failure).

### UI Panel Communication

- All panels store `self.app` (reference to `App` controller) accessed through typed protocols
- `SidebarProtocol` for `ui/sidebar.py`, `MainContentProtocol` for `ui/main_content.py`
- Toplevel windows (ImageViewerWindow, PromptWizard, PhrasePanel) use lazy singleton pattern: `if self._viewer_win is None: create; else: lift()`
- Config wizards receive `(parent, cfg, on_save)` — edit a copy, call `on_save(new_cfg)` on commit
- All three wizards (`wizard_free.py`, `wizard_paid.py`, `wizard_llm.py`) are assembled from `ui/components/wizard_kit.py` (`header_bar` / `scroll_area` / `section_header` / `info_card` / `hint` / `divider` / `action_bar`) plus `key_field.py`, `choice_row.py` and `link_button.py` — build new sections from these instead of hand-rolling rows (`tests/test_wizard_state.py`, `tests/test_wizard_layout.py`, `tests/test_external_link.py` guard it). Numbered sections are providers; settings sections pass `num=None`
- Panels write to `self.app.pt` (main Text widget) for prompt insertion
- Panels read from `self.app.cfg` for API keys and settings

---

## Important Files

|File|Role|
|---|---|
|`main.py`|Entry point: DPI → fonts → DB init → `tk.Tk` → `App`|
|`config/settings.py`|Path constants (`APP_DIR`, `IMAGES_DIR`, `DB_FILE`), `DEFAULT_CONFIG` dict (all API keys + defaults), `load_config()`/`save_config()`, config v1→v2 migration|
|`config/fonts.py`|Font loading/caching, `F` dict, `init_fonts()`|
|`config/theme.py`|`DARK_THEME` (single dark theme), `tag_color()`, global `C`|
|`config/i18n.py`|`_(key)` translation function, `STRINGS` dict (2 locales), `init_language()`|
|`config/model_catalog.py`|每族图像模型「可选值+默认值+可读名称」唯一来源（OpenAI/Gemini/MiniMax/Ark/BFL/xAI/DashScope），被 settings 默认值、provider 兜底与向导下拉共同引用；一致性由 `tests/test_model_catalog_consistency.py` 锁定。显示名是中性的官方英文名（provider 会把它写进历史记录与日志），「推荐」标记由 `ui/model_choice.py` 按当前语言追加到各族默认型号上，型号定位写在向导说明卡里（`tests/test_model_choice_labels.py`）|
|`data/repository.py`|SQLite schema (`history` table: id, timestamp, prompt, translated, image_path, provider, nickname, favorited), tags via junction table (`entry_tags`), full CRUD API, stats, heatmap（`idx_history_day` / `idx_history_provider` / `idx_history_year` / `idx_history_favorited` 覆盖索引）, JSON→SQLite migration, `_set_test_db()` for in-memory testing|
|`services/image_service.py`|`generate_image()` — iterates providers in order, catches `ValueError`, falls back; `save_image_file()` — saves bytes to disk|
|`services/generation/router.py`|`get_provider_order()` — 生产路由入口：场景/模板优先、可用性与预算过滤、付费 opt-in、健康降级、图生图能力过滤|
|`services/smart_router.py`|兼容层，仅保留旧导入路径；生产路由实现见 `services/generation/router.py`|
|`services/providers/__init__.py`|Auto-discovers all `try_*` functions via `pkgutil.iter_modules`, populates `FREE_PROVIDERS`, `PAID_PROVIDERS`, `COMMERCIAL_PROVIDERS`, `ALL_PROVIDERS`, `DEFAULT_ORDER`|
|`services/generation/orchestrator.py`|Task-level generation orchestration — cancellation/deadline/health/retry/fallback|
|`services/application/`|`GenerationController` / `MenuController` / `SettingsController` — business logic behind `App`'s forwarding methods|
|`services/updater/`|应用内自更新协议包 — `version.py` SemVer 比较与当前版本源、`manifest.py` update.json 清单校验（唯一更新通道，域名白名单）、`downloader.py` 流式下载 partial→原子改名+大小/SHA256 门禁、`installer.py` Inno 静默原位升级参数、`state.py` 更新状态机/pending 确认标记/24h 节流/备份回滚/审计日志、`errors.py` UPDATE_* 错误码、`readiness.py` 新版本启动自检（窗口/面板/数据库/配置/接口注册就绪并稳定后才写完成标记，否则更新器回滚）|
|`services/prompt_assistant.py`|`generate_prompt()` — calls DeepSeek V3 via SiliconFlow API; `apply_template()` — template-based prompt; `TEMPLATES` dict (~600 lines)|
|`services/phrase_library.py`|Built-in + custom phrase management, `BUILTIN_PHRASES` (45 phrases, 7 categories)|
|`services/translation/`|`needs_translation()` (any non-ASCII script), `translate_to_en()` via MyMemory `Autodetect\|en`（官方文档未记载但实测可用；匿名额度 5000 字符/天）, 500-byte chunking, response cache|
|`services/logger/`|`log_to_file()`, `make_log_callback()`, async logger|
|`ui/app.py`|`App` class — main window controller, owns tk.Tk root, sidebar history, generation orchestration, tag/favorite management|
|`ui/app_protocol.py`|`SidebarProtocol`, `MainContentProtocol` (ABC-like via `typing.Protocol`)|
|`ui/sidebar.py`|`HistorySidebar` — left panel: search, history list with thumbnails, tag editor, favorite toggle|
|`ui/main_content.py`|`MainContent` — right panel: prompt input, preview pane, variant grid container, queue panel, log output, status bar|
|`ui/batch_panel.py`|6-cell variant grid for multi-parameter exploration|
|`ui/queue_panel.py`|Sequential job queue for batch generation|
|`ui/viewer.py`|`ImageViewerWindow` — zoom, pan, crop, save, copy image|
|`ui/about_dialog.py`|About 窗口 — 状态机驱动的检查更新/下载/安装流程，任务运行守卫与便携版分支（懒单例）|
|`main.spec`|PyInstaller spec (console=False, icon + fonts in `datas`, provider modules auto-populated as `hiddenimports`)|
|`auto_build.py`|Build orchestrator: version read → PyInstaller → Inno Setup → .exe installer|
|`version.json`|`{"version": "2.15.0"}`|
|`release-notes/TEMPLATE.md`|发行说明规范：SemVer 版本号规则、文档结构模板、写作风格要求；每次发版按它写 `release-notes/v<version>.md`|
|`services/generation/provider_manifest.py`|供应商稳定身份（`ProviderManifest`：id / 展示名 / category / config_key / img2img）与名称→id 映射；路由只认 id，展示名仅用于界面——改 provider 名称或模型时同步|
|`tests/conftest.py`|pytest fixtures: `tk_root` (real Tk), `in_memory_db` (SQLite :memory:), `mock_app` (hand-rolled AppProtocol mock), `emulate_ui_scale` (high-DPI emulation)|

---

## Runtime/Tooling Preferences

- **Python**: 3.11+ (uses `ctypes.windll` for DPI awareness — Windows-only)
- **Package manager**: pip (no poetry/pipenv/uv)
- **GUI**: tkinter + ttk (stdlib) — no Qt, wx, or web-based UI
- **Database**: SQLite via stdlib `sqlite3` (no ORM, raw SQL, WAL mode)
- **Packaging**: PyInstaller → single `.exe` → Inno Setup → Windows installer (`2image-setup-v<ver>.exe`; v2.14.0: 安装包 ≈ 28 MiB、便携版 ≈ 17 MiB)
- **Configuration**: JSON file at `~/2image/config.json`
- **Image storage**: `~/2image/images/` (generated images saved as PNG files)
- **Logs**: `~/2image/debug.log`
- **Version**: Managed via `version.json` — read by `auto_build.py` and `tools/build_inno_installer.py`; not auto-incremented; no VCS integration
- **Theme**: Dark by default; `DARK_THEME` is the primary color set; runtime switching supported but requires app restart for full effect

---

## Testing & QA

- **Framework**: pytest（CI 矩阵 3.11/3.12 双版本 + coverage 上报）
- **Test count**: 1500+ items（`pytest tests/` 全量每个解释器约 15 分钟；CI 在 3.11 / 3.12 各跑一轮）。精确数字以 `pytest tests/ --collect-only -q` 的末行为准
- **GUI**: 真实 Tk 会话级共享 root（`tk_session_root`），App 以 Toplevel 承载——规避 Windows 下反复创建/销毁解释器的 Tcl 崩溃

### Test Layout

|Area|Files|What it covers|
|---|---|---|
|Data|`test_repository.py`, `test_search.py`, `test_file_ownership.py`|CRUD、FTS5 搜索、标签、路径穿越防护|
|Generation|`test_orchestrator.py`, `test_router.py`, `test_budget.py`, `test_budget_reservation.py`, `test_deadline_inside_provider.py`, `test_health_probe.py`, `test_metrics.py`, `test_integration_orchestrator_e2e.py`|编排状态机、场景路由、预算（付费桶 + 免费档超额桶 + 发出前预占）、接口内截止时间、半开探针名额、取消/超时/重试|
|Updater|`tests/updater/test_version.py`, `test_manifest.py`, `test_downloader.py`, `test_state.py`, `test_installer.py`, `test_updater_script.py`, `test_readiness.py`|SemVer 矩阵、清单校验、下载完整性门禁、状态机/确认标记、静默安装参数、独立更新器回滚、新版本启动自检|
|Providers|`test_providers.py`, `test_provider_contract.py`, `test_provider_contract2.py`, `test_new_providers.py`, `test_adapter.py`, `test_net_pinning.py`, `test_registry_consistency.py`, `test_model_catalog_consistency.py`, `test_provider_copy_claims.py`|契约签名、Key 守卫、SSRF/DNS pinning、错误映射、注册表/清单/向导一致、模型目录一致、过时额度文案|
|UI|`test_protocol_compliance.py`, `test_sidebar_ux.py`, `test_app_layout.py`, `test_language.py`, `test_thumbnail.py`, `test_toast.py`, `test_ui_clipping.py`, `test_ui_palette.py`, `test_external_link.py` 等|协议一致性 AST 护栏、交互回归、缩略图管线、i18n、窄窗口/高 DPI 裁切、调色板令牌、外链打开|
|Infra|`test_config.py`, `test_design_tokens.py`, `test_gap_fixes.py`, `test_fault_injection.py`, `test_performance.py`|配置、令牌、故障注入、性能门槛|
|Translation|`test_translation.py`|任意语言→英语门禁、Autodetect 参数、500 字节分段、缓存与隐私日志（全部 mock HTTP）|
|Build/Release|`test_build_tools.py`, `test_auto_build.py`, `test_codesign.py`, `test_i18n_unused.py`|更新清单 / SBOM / 安装脚本、工作流发版顺序与退出码检查、签名门禁、i18n 死键门禁|
|Journey|`tests/e2e/test_journey_*.py`|真实 Tk 界面上的端到端旅程（生成 / 历史 / 词库 / 设置 / 启动 / 统计 / 向导，假 provider）|

### Fixtures (`tests/conftest.py`)

|Fixture|Scope|Provides|
|---|---|---|
|`isolate_real_config`|**autouse**|所有磁盘写入重定向到 tmp_path（config/db/log/images/词库/spend 台账六处模块全局绑定）|
|`tk_session_root` / `tk_root`|session / alias|会话级共享真实 Tk root|
|`app`|function|Toplevel 承载的完整 App（内存库 + mock 配置读写）|
|`mock_app`|function|手写 AppProtocol mock（`_log_calls`/`_st_calls` 记录）|
|`in_memory_db`|function|repository 切换 `:memory:` SQLite|
|`emulate_ui_scale`|function|模拟高 DPI：`emulate_ui_scale(1.5)` 把 `F` 里的字体点数与各模块的 `ui_scale` 同比放大，只影响调用之后新建的控件|

### Testing Patterns

- **隔离硬规则**：测试绝不读写真实用户配置/数据库（见 autouse `isolate_real_config`；2026-10-04 覆写事故的永久加固）
- **unittest.mock 广泛使用**（`@patch` 网络/session）；provider 测试同时用空 `cfg={}` 触发 Key 守卫 `ValueError`
- **协议护栏**：`test_protocol_compliance.py` 以 AST 校验 Protocol 声明、面板 `self.app.*` 引用与 `services/application/` 控制器引用都真实存在于 App
- **UI 测试**：会话级 Tk root + Toplevel 承载 App，组件/布局断言基于真实控件
- **时序断言**：不要用「短超时 + sleep」赌状态（例：把熔断冷却设成 10ms 后立刻断言 OPEN）——机器一慢就翻车；直接把到期时刻设到过去，或等线程自己置位的信号并边等边泵事件
- **CI 字体更宽**：GitHub Windows runner 没有微软雅黑，替代字体更宽；布局类改动推送前跑 `tests/test_ui_clipping.py`（含字体放大两成的用例）
- **模拟高 DPI 用 `emulate_ui_scale` 夹具，不要改 `tk scaling`**：Tk 按字体描述串缓存字体对象，只要有控件在用就一直留着，`tk scaling` 只影响之后新建的字体。全量顺序下前面的用例留下的控件会让之后新建的窗口拿到原尺寸字体，这样的护栏用例单跑有效、全量时抓不到缺陷。新增护栏后做一次突变验证（把被测代码改回有缺陷的版本），并在全量顺序下确认它确实失败
- **PowerShell 子进程**：从 pwsh 7 启动的 Windows PowerShell 5.1 会继承 `PSModulePath`，`Get-AuthenticodeSignature` 可能静默失败且退出码为 0——沿用 `tools/codesign.py` 的 `_query_powershell`（归一模块路径、空状态读 stderr）
- **探针脚本**：需要真实启动应用做验证时用隔离 profile（`USERPROFILE` / `HOME` 指向临时目录），绝不读写真实 `~/2image`
- 命名：`test_<function_name>_<scenario>`

### Running Tests

```bash
# All tests
pytest tests/ -v

# Single file
pytest tests/test_repository.py -v

# With coverage
pytest tests/ -v --cov=services --cov=config --cov=data --cov-report=term-missing
```

---

## Provider Quick Reference

Registry auto-discovers 21 active providers（`services/providers/__init__.py`）。
下表的 Tier 是注册表 `category`（决定路由顺序与预算分组），**不等于计费口径**：`free` 档里的 Gemini、ModelsLab、Segmind 实际按量计费或仅付费订阅。向导与报错里的额度 / 赠送文案以各家官方页面为准，过时说法由 `tests/test_provider_copy_claims.py` 拦截；每族模型的可选值只认 `config/model_catalog.py`。
可用性判断由 `PROVIDER_KEYS` / `OPTIONAL_KEY_PROVIDERS` / `MULTI_KEY_PROVIDERS` 驱动；
manifest 一致性由 `tests/test_registry_consistency.py` 护栏锁定。
`services/providers/adapter.py` 定义 `ImageProvider` Protocol（新式适配器接口 + `services/generation/errors.py` 错误分类），本身不是 provider——现有 `try_*` 函数继续原样工作。

**Nano Banana Pro 双入口**：`gemini`（免费档，`gemini_model` 下拉可选 Pro）与 `gemini_nano_banana_pro`（付费档）调用的是同一个模型——请求形态、出图档位与单价相同（付费档入口复用 `gemini.py` 的 `image_config_for` / `shrink_image_config`）。**Pro 一律按付费口径**：`gemini_model` 为 Pro 时，`router.dispatch_provider_id()` 把 `gemini` 解析为 `gemini_nano_banana_pro`——自动路由需要 `paid_auto_opt_in` 并与序列里的付费档入口去重，显式选择（单图 / 变体 / 队列）与 `generate_image` 的兜底链同样先解析再派发，预算预占与台账记付费日预算，历史写付费档入口的展示串；选其他模型时 `gemini` 仍是免费档超额桶、自动模式默认参与。历史估算把旧记录的展示串 `Gemini/gemini-3-pro-image` 归到 Pro 的定价上。改其中一条入口的请求形态时同步另一条（`tests/test_provider_size_aspect.py` 守着两边请求体一致）；解析规则由 `tests/test_pro_entry_dispatch.py` 守着；两边向导的说明卡写同一个预算口径（`tests/test_wizard_layout.py`）。

|Tier|Provider|Key in cfg|File|
|---|---|---|---|
|Free|SiliconFlow (★推荐)|`sf_key`|`siliconflow.py`|
|Free|Google Gemini Nano Banana|`gemini_key`|`gemini.py`|
|Free|Pollinations.AI|无（`pollinations_enabled` 开关）|`pollinations.py`|
|Free|Cloudflare AI|`cf_account_id` + `cf_api_token`（双凭证）|`cloudflare_ai.py`|
|Free|ModelsLab|`modelslab_key`|`modelslab.py`|
|Free|Segmind|`segmind_key`|`segmind.py`|
|Free|OpenRouter|`openrouter_key` + `openrouter_model`|`openrouter.py`|
|Free|HuggingFace|`hf_token`|`huggingface.py`|
|Free|StableHorde|`stablehorde_key`（可选，匿名可用）|`stablehorde.py`|
|Free|阿里云百炼 通义万相|`dashscope_key`|`dashscope_qwen.py`|
|Free|Bria AI|`bria_key`|`bria_ai.py`|
|Paid|OpenAI GPT-Image|`openai_key` + `gpt_image_model`|`openai_image.py`|
|Paid|Replicate FLUX|`replicate_key` + `replicate_model`|`replicate_flux.py`|
|Paid|xAI Grok|`xai_key`|`xai_grok.py`|
|Paid|BFL（FLUX 官方）|`bfl_key` + `bfl_model`|`bfl_flux.py`|
|Paid|Gemini Nano Banana Pro|`gemini_key`（与 gemini 共用）|`gemini_nano_banana_pro.py`|
|Commercial|Ideogram|`ideogram_key`|`ideogram.py`|
|Commercial|fal.ai FLUX 3.1|`fal_key` + `fal_model`|`fal_flux.py`|
|Commercial|Recraft|`recraft_key` + `recraft_style` + `recraft_model`|`recraft.py`|
|Commercial|MiniMax Image|`minimax_key` + `minimax_model`|`minimax_image.py`|
|Commercial|火山引擎 豆包 Seedream|`volcengine_key` + `ark_model`|`volcengine_ark.py`|

---

## Adding a New Provider

1. Create `services/providers/<name>.py` with:
   - `PROVIDER_INFO` dict (`name`, `category`, `config_key`, `description`)
   - Import from `services/providers/_net.py`: `SESSION`, `validate_image_url`, `safe_error_text`
   - `try_<name>(prompt, w, h, seed, cfg, log) -> (bytes, str)` function
   - Raise `ValueError` on missing key; call `validate_image_url()` before downloading any URL from the API response
2. No manual registration needed — `services/providers/__init__.py` auto-discovers via `pkgutil.iter_modules`
3. Add config key to `DEFAULT_CONFIG` in `config/settings.py`
4. Add a numbered section in `ui/wizard_free.py` or `ui/wizard_paid.py` (`section_header` → `info_card` → `key_field` → `dropdown_row` where the family has a catalog → `link_button`s), then register the stable ID in `WIZARD_CONFIGURED` (`services/providers/__init__.py`) — this is what makes missing-key prompts and the img2img dropdown agree with reality (`tests/test_registry_consistency.py` locks both)
5. If commercial tier: use `try/except ImportError` wrapper in `__init__.py` (see `ideogram.py` pattern) so app starts even if import fails
6. Add the stable ID to `services/generation/scenes.py::ROUTES` if it should participate in scene-based smart routing; key availability, paid opt-in and daily budget gating are applied automatically by `services/generation/router.py`

### Retiring a Provider

Delete the module and every registration point (registry whitelist, `WIZARD_CONFIGURED`, `DEFAULT_ORDER`, manifests, `scenes.py::ROUTES`, wizard section, `DEFAULT_CONFIG` keys, wizard copy, provider counts in the docs), but keep what existing data still refers to: the display-name aliases in `LEGACY_NAME_TO_ID`, the history display prefix in `budget._DISPLAY_PREFIX_TO_ID`, an entry in `RETIRED_PROVIDER_NAMES` (`provider_manifest.py`) and — for paid/commercial providers — `RETIRED_PAID_PROVIDERS` (`budget.py`) plus the unit price, so today's ledger and the historical cost estimate keep counting them. Never strip a retired provider's keys from the user's config file: `load_config()` merges the saved keys over the defaults, so leftovers are preserved and simply ignored.

---

## Build Process

```bash
# Manual build
python auto_build.py

# Under the hood:
# Step 1: check_build_env() + get_version() (version.json is read, never written)
# Step 2: pyinstaller_build() runs PyInstaller --onefile --icon=ICON_256x256.ico
# Step 3: pyinstaller_updater_build() builds 2image_updater.exe (tools/updater/updater.spec)
# Step 4: sign_artifacts() signs both executables — only when CODESIGN_* credentials exist
# Step 5: inno_setup_build() renders template.iss → writes auto_<ver>.iss → runs ISCC
# Step 6: sign_artifacts() signs the installer (tools/codesign.py verifies each signer; failure aborts)

# Custom build
python tools/build_inno_installer.py \
  --app-name "2image" --version 2.15.0 \
  --src-dir . --out-dir dist --iscc-path "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
```

### Build Outputs

|Artifact|Location|
|---|---|
|PyInstaller .exe|`dist/2image.exe` (portable asset in CI: `2image-portable-v<version>.exe`)|
|Inno Setup .iss|`installer/auto_<version>.iss`|
|Windows installer|`installer/Output/2image-setup-v<version>.exe` (≈ 28 MiB; portable ≈ 17 MiB)|

### Known Build Gaps

- `main.spec` already populates `hiddenimports` from provider modules and bundles icon + fonts in `datas`; when adding a new top-level package, verify the packaged exe actually imports it

- `console=False` — release builds are windowed; `print()` output in `main.py` is invisible in packaged builds (write to LOG_FILE instead)

### Release Process

版本号遵循 `release-notes/TEMPLATE.md` 的 SemVer 规则（破坏性变更 → MAJOR，新功能 / 子系统升级 → MINOR，修复 → PATCH）；`version.json` 手动维护，不自增。

1. 确认主干已推送且 CI 全绿（tag 构建会重跑质量门禁与测试矩阵）
2. 更新 `version.json`，按 `release-notes/TEMPLATE.md` 写 `release-notes/v<version>.md`——CI 以它为 Release 正文，最后一行是 `compare/<previous_tag>...<tag>` 完整变更链接
3. 同步 `AGENTS.md` / `CLAUDE.md` 里的版本号示例
4. 提交（标题 `release: vX.Y.Z`，正文概述本次发行包含的改动），在该提交上打**轻量标签** `vX.Y.Z`（与既有 tag 一致），推送 `main` 与标签
5. `gh run watch <id> --exit-status` 盯 tag 构建；完成后用 `gh release view vX.Y.Z --json isDraft,assets,body` 与 `gh api repos/<owner>/<repo>/releases/tags/vX.Y.Z` 核对：非草稿、资产齐全、资产 `digest` 与 `update.json` 的 sha256 / size 一致、正文以完整变更链接结尾

tag 触发的流水线（`build` job）：`verify_release_version.py`（tag = version.json = 发行说明文件名）→ PyInstaller 便携版 + 独立更新器 → 可选签名 → Inno 安装包 → 签名 → 清单 / 校验和 / SBOM（含每个产物的签名状态）→ 签名门禁 → 以**草稿**上传 → `release_gate.py assets`（状态 / 大小 / SHA-256）→ 发布 → `release_gate.py published`（按应用内更新器的同一通道复核）。

- 工作流文件取自**标签指向的提交**：修好 `.github/workflows/ci.yml` 后，旧标签上的重跑仍用旧定义。尚未发布的版本可以删除草稿（`gh release delete vX.Y.Z --yes --cleanup-tag`）、把标签移到含修复的提交再推送；已发布的版本不会就地替换资产（`overwrite_files: false`）。
- 多命令的 PowerShell 步骤只看最后一个退出码：每个 `python ...` 后面都要 `if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }`（有测试守着）。
- 不要把 PowerShell 数组直接传给原生命令：pwsh 会把每个元素拆成独立参数，argparse 的 `--flag` 只吃下第一个。清单类参数走文件（`--expect-file`）或重复标志（`--binary NAME=PATH`）。
- 签名默认关闭：配置仓库 secrets `CODESIGN_PFX_BASE64` + `CODESIGN_PFX_PASSWORD` 后自动签名并核对签发者；可选仓库变量 `CODESIGN_EXPECTED_THUMBPRINT` 固定签发者指纹。

### Git 提交规则

  - commit message 中禁止包含任何 `Co-Authored-By` 署名（包括但不限于 Claude、Anthropic、noreply@anthropic.com 等任何 AI 相关署名）

  - 所有提交仅保留用户本人的 git 作者信息（`用户名 <邮箱>`）

  - 创建 PR 时同样不添加任何 AI 合作者信息

### 仓库管理硬性规则（永远不可违反）

  - **禁止修改公共仓库的可见性**：不得将任何公开（public）仓库切换为私有（private）或内部（internal），即使是为了清除 contributor 缓存、刷新索引或其他任何原因。此操作会导致 star 和 fork 数据永久丢失。

  - **禁止通过 `gh repo edit --visibility` 切换任何仓库的可见性**：除非用户明确要求且已书面确认接受丢失 star/fork 的后果。

  - **禁止通过其他任何手段（API、浏览器设置等）修改仓库可见性**：本规则覆盖所有可能的可见性修改方式。
