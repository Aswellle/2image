<div align="center">

<img src="https://raw.githubusercontent.com/Aswellle/2image/main/assets/logo.png" alt="2image" width="200" />

<h1>2image</h1>
<p><strong>Desktop AI Image Generator · 23 Built-in Free, Paid & Commercial Image Generation Services</strong></p>

<p>
  One tool, all the major free, paid and commercial image generation APIs — minimal barrier to creation.<br/>
  Describe your image, generate with one click — no coding, no server setup, all data stays local.
</p>

[![CI](https://github.com/Aswellle/2image/actions/workflows/ci.yml/badge.svg)](https://github.com/Aswellle/2image/actions)
[![Downloads](https://img.shields.io/github/downloads/Aswellle/2image/total)](https://github.com/Aswellle/2image/releases)
[![Release](https://img.shields.io/github/v/release/Aswellle/2image)](https://github.com/Aswellle/2image/releases/latest)
[![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12-blue)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows-0078D4)](https://github.com/Aswellle/2image/releases/latest)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)

<p>
  <a href="https://github.com/Aswellle/2image/releases/latest"><b>📥 Download</b></a>
  &nbsp;·&nbsp;
  <a href="https://github.com/Aswellle/2image/issues">🐛 Report Issue</a>
  &nbsp;·&nbsp;
  <a href="#-quick-start">📖 Documentation</a>
</p>

<p>
  <b>Language:</b>
  <a href="#english">English</a>
  &nbsp;|&nbsp;
  <a href="https://github.com/Aswellle/2image/blob/main/README.md">中文</a>
</p>

</div>

---

<a id="english"></a>
## 🎨 What is 2image?

**2image** is a Windows desktop AI image generation tool.

Just describe the scene you want, and 2image automatically calls the most suitable image generation API — no coding required, no server setup, no data leaks. Everything stays on your own machine.

> "One tool, all the major free, paid and commercial image generation APIs — minimal barrier to creation."

---

## ✨ Key Features

### 🎯 One Interface, 23 Selectable APIs
Directly select from all 23 image generation services (12 free + 6 paid + 5 commercial) on the main interface, covering Pollinations, SiliconFlow, Gemini Nano Banana, Tongyi Wanxiang, Bria AI, OpenAI GPT-Image, Black Forest Labs FLUX, Ideogram, fal.ai FLUX 3.1, Recraft, MiniMax H3, Doubao Seedream and more. **Start with services that require no API key, then optionally configure free, paid or commercial APIs** — every API has a key entry and model picker in the Free API Keys or Paid API Keys wizard, so no manual config-file editing is needed. Generation tries available services in priority order.

### 🆓 Zero-Cost Start
**Pollinations.AI works without registration** — ready out of the box. Anonymous calls are subject to rate limits. After registering a few services with free tiers, you can unlock more high-quality models to cover everyday creative needs.

### 🧠 Smart Routing, One-Click Optimal
Once services are configured, entering "banner design" prioritizes Ideogram (excellent for text-in-image); entering "e-commerce product photo" prioritizes fal.ai FLUX 3.1 (photorealistic HD). Different scenes try suitable models in priority order, or you can manually specify an API. Single-image, batch and sequential-queue Auto modes share the same routing, and prompt templates are prioritized by their mapped scene. Paid and commercial APIs stay out of Auto mode by default; enable them (and set a daily USD budget) under "Paid API Keys → Auto routing & paid budget". Once enabled, prompts without a matched scene also try paid APIs after the free ones. For APIs that may bill per use once a free quota runs out (such as SiliconFlow, Gemini, OpenRouter, Segmind, ModelsLab, Together, Bria and Tongyi Wanxiang), a separate free-tier overage budget can be set (off by default).

### 🖼 Image-to-Image (img2img)
After uploading a reference image, the program shows only the img2img-capable APIs that have configuration entries — currently 8: Stability AI (with a "strength" slider to control modification intensity), Nano Banana Pro, Black Forest Labs FLUX, the Gemini Nano Banana family, OpenAI GPT-Image, Doubao Seedream, fal.ai FLUX 3.1, and MiniMax H3 (native reference editing via `/v1/images/edits`). Batch variant and queue modes automatically lock to img2img to prevent the reference image from being ignored.

### 🎲 Batch Variants — 6 Images at Once
Automatically generates multiple seed variants from the same prompt, compare and pick the best one — greatly improves creative efficiency. Supports standard mode and higher-quality mode (more steps / better models).

### 📋 Sequential Queue — Runs While You're Away
Add multiple tasks to a queue and let the program generate them sequentially. Pause, resume, or stop at any time; newly added tasks are automatically included in the current round.

### 🔧 AI Prompt Optimization
Built-in prompt optimization wizard turns vague ideas into high-quality English prompts. With a SiliconFlow key configured, it tries DeepSeek-V3.2, V3.1-Terminus, and Qwen3-8B in fallback order; you can also enter a DeepSeek official API key and manually choose the quality-first Pro (deepseek-v4-pro) or speed-first Flash (deepseek-flash) preset.
The wizard can generate 3 candidates at once and switch between them with ‹ / › or the arrow keys; history persists across sessions. Template cards support keyboard navigation, one-click retry reuses the previous parameters, and a guard protects manually edited results before regeneration.

### 📚 Prompt Phrase Library
Ships with 45 phrases across 7 categories, plus custom categories and phrases. `{{variable}}` placeholders in a phrase open a fill-in dialog before insertion; custom phrases can carry descriptions that travel with exports; the library supports JSON import/export and cross-machine merging. Search covers phrases and their bilingual descriptions and labels each hit with its category; phrases are sorted by usage frequency, and the hover card shows how often a phrase appears in generation history. History cards can also save a prompt to "⭐ My Phrases" in one click.

### 📊 Statistics Dashboard
Includes a full-year heatmap, provider usage distribution, Top-10 tags, plus favorite rate, 7-day trend, generation streak, and cost estimates (history estimate + today's ledger + budget progress), with one-click export to a multi-section CSV or a 1280×900 share image.

### 🀄 Native Chinese Support
Enter descriptions in any language — Chinese, Japanese, Russian, and more — and the program asks MyMemory to detect the language and translate it to English before sending to image APIs. No manual translation, no extra configuration.

### 🔒 Fully Local Data
All images, history, and configuration are saved on your machine (`~/2image/`). No user data is uploaded.

---

## 🚀 Quick Start

### Option A: Download Installer (Recommended)

1. Go to the [Releases page](https://github.com/Aswellle/2image/releases/latest)
2. Download `2image-setup-v*.exe` (installer) or `2image-portable-v*.exe` (portable)
3. Run — a configuration wizard appears on first launch (the setup wizard is available in Simplified Chinese and English and follows the Windows display language)
4. No API key required to start generating (Pollinations.AI is free without registration; anonymous calls are rate-limited)

### Option B: Run from Source

**Requirements**

- **OS**: Windows 10 / 11 (64-bit); the GUI is built on Tkinter and needs a desktop session.
- **Python**: 3.11 or 3.12 (CI validates both; 3.11 is the minimum supported version, 3.13 is not yet validated). Tkinter ships with the official Python installer — keep the default `tcl/tk` component selected.
- **Dependencies**: only `Pillow` and `requests`, installed from `requirements.txt`; no Node.js, database, or browser is required. Development/testing additionally needs `pytest`, `pytest-cov`, and `ruff` (also in `requirements.txt`).
- **Disk**: about 100 MB for source and dependencies; generated images live in `~/2image/images/`.

```bash
git clone https://github.com/Aswellle/2image.git
cd 2image
py -3.11 -m venv .venv          # 3.12 works too; a venv is optional
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

The first launch creates the `~/2image/` data directory; no API key is required to start generating (Pollinations.AI is free without registration; anonymous calls are rate-limited).

---

## 🌐 Supported Image Generation APIs

### Free APIs (Recommended to Configure First)

| API | Model | Free Tier | API Key Required |
|---|---|---|---|
| **Pollinations.AI** | Anonymous: single model SANA (768 px class); with a key the gen API: Z-Image-Turbo · FLUX.1-schnell · MOSS-Image (HQ tier prefers FLUX.2 Klein) | Anonymous: at most one image per IP every 45 s; the key channel uses your Pollinations balance | ❌ No registration needed |
| **SiliconFlow** ⭐ | Kolors (free) · Z-Image-Turbo; HQ tier Qwen-Image / Z-Image / MOSS-Image | Free credits on signup; paid models billed per image | ✅ Free registration |
| **Google Gemini** | Nano Banana family (Nano Banana 3 by default; 2.1 / 2 / 2 Lite / Pro switchable) | No free tier for image models in the official API: billing required, pay per image | ✅ Free registration |
| **Tongyi Wanxiang (DashScope)** | wan2.7-image (default) · wan2.7-image-pro · wan2.6-t2i (sync protocol) · wan2.5-t2i-preview (legacy async) | Beijing region: 50 free images each for the two wan2.7 models (within 90 days), then ¥0.2 / ¥0.5 per image; no free quota for 2.6 / 2.5 | ✅ Free registration |
| **Bria AI Fibo** | Fibo | 100 free calls on signup | ✅ Free registration |
| **Cloudflare Workers AI** | FLUX.2 [klein] 4B · FLUX.1-schnell; HQ mode: FLUX.2 [klein] 9B / FLUX.2 [dev] | 10k Neurons/day (~95 1024² images on Klein 4B) | ✅ Free registration |
| **HuggingFace** | Stable Diffusion 3 Medium | Free inference API | ✅ Free registration |
| **StableHorde** | Picks a model with online workers before each request: FLUX.1-Schnell · AlbedoBase XL 3.1 · Stable Diffusion | Anonymous available | ❌ Optional registration |
| **ModelsLab** | FLUX · SDXL · Realistic Vision · SD 1.5 | Paid plans only — no free tier or trial | ✅ Free registration |
| **Together AI** | FLUX.1-schnell (pay-as-you-go; the official free endpoint was retired) | Trial credits, if any, per the Together console | ✅ Free registration |
| **OpenRouter** | Unified Image API (default gemini-nano-banana-3) | Per-model billing; see model page for free availability | ✅ Free registration |
| **Segmind** | FLUX Schnell · SDXL · SD3 Medium | Pay-as-you-go; signup credits per the official site | ✅ Free registration |

### Paid APIs

| API | Features | Pricing |
|---|---|---|
| **💎 OpenAI GPT-Image** | gpt-image-2.6-sunburst default (2.5 / 2.6 Flare·Sunburst optional), text-to-image & reference image editing | Per-request |
| **💎 Nano Banana Pro** | Gemini 3 Pro Image, high-quality text-to-image and img2img, reuses Gemini key | Pay-per-use |
| **💎 Black Forest Labs FLUX** | Official FLUX 3.1 single endpoint for text-to-image & img2img (flux-3.1-image default), with FLUX 3 / 3 Klein and FLUX.2 Pro / Max / Flex optional | Pay-per-use |
| **💎 Stability AI** | SD3.5-large / core, supports img2img with a "strength" control | Per-credit |
| **💎 Replicate FLUX** | black-forest-labs/flux-3.1-image officially hosted (default), with FLUX 3 / FLUX.2 Pro and legacy 1.1 Pro / 1 Dev optional | Per-request |
| **💎 xAI Grok Imagine** | grok-imagine-image-2.0, with aspect-ratio & resolution controls | Per-request |

### Commercial APIs

These services appear in the main UI dropdown at the same level as free / paid APIs, with key entry and model selection in the Paid API Keys wizard — no custom configuration entry points required.

| API | Features |
|---|---|
| **Ideogram 4.6** | Best for text-in-image: banners, logos, posters with readable text, up to 4K, four quality tiers |
| **fal.ai FLUX** | FLUX 3.1 (default) or FLUX.2 Pro, text-to-image + instruction-based edit endpoints, ultra-HD photorealistic — best for product photos / portraits |
| **Recraft V4.1** | Design / illustration / vector, ideal for brand VI (recraftv4_1 default, plus V4.1 Flash V2 and legacy V3; the style switch applies to V3 only) |
| **MiniMax H3 Image** | H3-Image / H3-Image-Highspeed text-to-image + reference editing (`/v1/images/edits`), up to 20MP |
| **Doubao Seedream (Volcengine)** | Seedream 5.5 (default) / 5.0 Pro / 5.0 Flash text-to-image + native reference-image editing |

---

## 🏗 Architecture Overview

```
main.py
  └─ config/          Configuration layer: paths · themes · i18n · fonts · model catalog
  └─ data/            Data layer: SQLite history / tags / statistics (WAL mode, thread-safe)
  └─ services/        Service layer
  │   ├─ application/ App controllers: generation · menu · settings
  │   ├─ generation/  Orchestration · retry · budget · cancellation · download
  │   ├─ providers/   23 API implementations (auto-discovered via pkgutil, no manual registration)
  │   ├─ updater/     In-app self-update (manifest validation / integrity gates / rollback)
  │   └─ Prompt assistant · phrase library · translation · logging
  └─ ui/              Presentation layer: Tkinter dark theme, decoupled via Protocol interfaces
      └─ Main window · phrase library · statistics dashboard · prompt wizard · config wizards · viewer
```

**4-layer strict unidirectional dependency**: `ui` → `services` → `data` → `config`. No reverse references between layers.

---

## 🔌 Adding a New API

Just create a new free, paid or commercial API file — the framework discovers it automatically:

```python
# services/providers/my_api.py
from typing import Callable, Tuple

from services.generation.errors import ProviderConfigError
from services.providers._net import (
    get_session,         # shared per-thread Session — don't build your own
    raise_for_response,  # HTTP status → typed ProviderError
    validate_image_url,  # call before downloading any API-returned URL (SSRF guard)
)

PROVIDER_INFO = {
    "id":         "my_api",      # stable ID; falls back to the file name
    "name":       "My API",      # dropdown display name
    "category":   "free",        # free | paid | commercial
    "config_key": "my_api_key",  # cfg key for credentials
    # "supports_img2img": True, # declare for reference-image support
}

def try_my_api(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("my_api_key", "").strip()
    if not key:
        raise ProviderConfigError("MyAPI API key required. Sign up: https://...")
    resp = get_session().post(url, json=payload, timeout=60)
    raise_for_response(resp, "my_api")  # HTTP failures become typed errors
    # ...parse the response; call validate_image_url(url) before downloading
    return image_bytes, "My API"
```

Once saved, the API appears automatically in the main dropdown; free APIs also join the auto-routing fallback chain, while paid and commercial APIs join after auto-routing is enabled in the Paid API Keys wizard. Availability is derived from `config_key`, no manual registration needed.

To complete the integration:

1. Add `my_api_key` to `DEFAULT_CONFIG` in `config/settings.py`
2. Add a config card in `ui/wizard_free.py` (free) or `ui/wizard_paid.py` (paid/commercial) so users have an entry point to paste the key
3. For scene-based smart routing, add the stable ID to `ROUTES` in `services/generation/scenes.py`
4. For img2img support: declare `"supports_img2img": True` and register the config entry in `WIZARD_CONFIGURED` in `services/providers/__init__.py` to appear in the img2img dropdown

---

## 📦 Building a Release

```bash
# One-command build (requires Python 3.11+, PyInstaller, and Inno Setup 6)
pip install pyinstaller
python auto_build.py
# → dist/2image.exe                 Portable version
# → installer/Output/*.exe          Installer
```

CI/CD is configured via GitHub Actions — pushing a `v*` tag automatically triggers test → build → release.

Release binaries are not code-signed by default. Providing a certificate turns signing on: set `CODESIGN_PFX_BASE64` (repository secrets in CI) or `CODESIGN_PFX_FILE` (local) together with `CODESIGN_PFX_PASSWORD`; after signing, each file's signer is verified and a mismatch aborts the build. See `tools/codesign.py`.

---

## 🗂 Local Data Directory

| Path | Content |
|---|---|
| `~/2image/config.json` | API keys & preferences |
| `~/2image/history.db` | Generation history, tags, and statistics (SQLite) |
| `~/2image/images/` | Generated image files |
| `~/2image/phrase_library.json` | Custom phrase library (categories & phrases) |
| `~/2image/phrase_desc.json` | Custom phrase descriptions |
| `~/2image/phrase_usage.json` | Phrase usage counts (frequency sorting) |
| `~/2image/prompt_history.json` | Prompt assistant history (latest 8) |
| `~/2image/spend.json` | Today's paid-API spend ledger (cost estimates) |
| `~/2image/debug.log` | Debug log (rotating, max 5 MB) |

All data stays local. Delete this directory after uninstalling for complete removal.

> **Upgrade note**: The data directory has moved from the legacy `~/.text_to_image_app` to `~/2image`. On first launch, data from the old directory is automatically copied to the new location; the old directory is kept as a backup.
>
> **Models & compatibility**: API models track the official catalogs; legacy model IDs stored in config (e.g. Doubao 4.x / SeedEdit, retired Qwen-Image models such as 2.1, MiniMax image-01) are automatically normalized to current defaults, so no manual edits are needed. MiniMax H3 img2img uses `/v1/images/edits` (the reference image is sent as a data URI); that endpoint is not idempotent, so timeouts are not retried automatically to avoid double billing. Edits are synchronous and can take up to 10 minutes; a cancel takes effect after the request returns.

---

## 🤝 Contributing

File an Issue to report problems, or submit a Pull Request to contribute code.

Before submitting a PR, make sure tests and gates pass:

```bash
pytest tests/ -q          # 893 tests, including 81 end-to-end UI journeys
ruff check main.py config/ data/ services/ ui/ tools/ tests/ --select F821,E9
ruff format --check main.py config/ data/ services/ ui/ tools/ tests/
```

---

## 📄 License

This project is open-sourced under the [MIT License](LICENSE).

---

## ⭐ Support This Project

If 2image is useful to you, a ⭐️ star is greatly appreciated!

Every bit of support keeps the project moving forward.
