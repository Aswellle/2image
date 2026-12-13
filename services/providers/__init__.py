"""
services/providers/__init__.py
Provider 注册表  v8 — 自动发现 + stable provider_id
─────────────────────
v8 重构：
  · 使用 stable provider_id 作为 ALL_PROVIDERS / DEFAULT_ORDER 的 key
  · 保留 _NAME_TO_ID 映射，兼容旧的 display-name 查找
  · DEFAULT_ORDER 改为显式列表（不依赖 pkgutil 发现顺序）

v7 历史：
  · 使用 pkgutil 自动扫描 provider 模块
  · 各模块通过 PROVIDER_INFO 声明自身元信息
"""

import importlib
import logging
import pkgutil

_logger = logging.getLogger(__name__)

FREE_PROVIDERS: dict[str, callable] = {}
PAID_PROVIDERS: dict[str, callable] = {}
COMMERCIAL_PROVIDERS: dict[str, callable] = {}

# stable_id → config_key (None = no key required)
PROVIDER_KEYS: dict[str, str | None] = {}

# stable_id where an empty key is acceptable (e.g. StableHorde anonymous)
OPTIONAL_KEY_PROVIDERS: set[str] = set()
# 需要多个凭证全部就绪才可用的接口（如 Cloudflare 的 Account ID + API Token）
MULTI_KEY_PROVIDERS: dict[str, tuple[str, ...]] = {}

# stable_id → try_fn (img2img providers only)
IMG2IMG_PROVIDERS: dict[str, callable] = {}

# stable_id → display name (UI only; never use for routing or dispatch)
PROVIDER_NAMES: dict[str, str] = {}

# stable_id 的 Key 是否已在 wizard_free.py / wizard_paid.py 里有配置卡片。
# 与「分类」是两回事：付费向导同时承载付费与商业接口卡片。
# 新增向导卡片时在此登记（tests/test_registry_consistency.py 会与向导源码
# 实际写入的 cfg 键核对）；图生图下拉框只展示「支持图生图 且 有配置入口」
# 的接口，主界面文生图下拉框则展示全部已注册接口。
WIZARD_CONFIGURED: set[str] = {
    "bfl_flux",
    "bria_ai",
    "cloudflare_ai",
    "dashscope_qwen",
    "fal_flux",
    "gemini",
    "gemini_nano_banana_pro",
    "huggingface",
    "ideogram",
    "minimax_image",
    "modelslab",
    "openai_image",
    "openrouter",
    "pollinations",
    "recraft",
    "replicate_flux",
    "segmind",
    "siliconflow",
    "stability_ai",
    "stablehorde",
    "together_ai",
    "volcengine_ark",
    "xai_grok",
}

# Display name → stable_id (for backward compatibility)
_NAME_TO_ID: dict[str, str] = {}

_for_loop_registry = {
    "free": FREE_PROVIDERS,
    "paid": PAID_PROVIDERS,
    "commercial": COMMERCIAL_PROVIDERS,
}

for loader, module_name, is_pkg in pkgutil.iter_modules(__path__):
    if module_name.startswith("_"):
        continue
    try:
        mod = importlib.import_module(f".{module_name}", __package__)
    except Exception as e:
        # 注册表在导入期加载，这里不能走 log_to_file：那条通道在导入时解析
        # 的是用户真实的日志路径。标准库 logging 由应用启动时装的桥接并入
        # 调试日志，发布版没有标准输出也不丢
        _logger.warning("加载 %s 失败: %s", module_name, e)
        continue

    info = getattr(mod, "PROVIDER_INFO", None)
    if info is None:
        continue

    # Prefer stable "id", fall back to module_name
    stable_id = info.get("id", module_name)
    display_name = info.get("name", module_name)

    try_fn_name = info.get("try_fn", f"try_{module_name}")
    try_fn = getattr(mod, try_fn_name, None)
    if try_fn is None:
        _logger.warning("%s 中未找到 %s", module_name, try_fn_name)
        continue

    category = info.get("category", "free")
    if category in _for_loop_registry:
        _for_loop_registry[category][stable_id] = try_fn

    # Mappings
    _config_key = info.get("config_key")
    PROVIDER_KEYS[stable_id] = _config_key
    if info.get("key_optional"):
        OPTIONAL_KEY_PROVIDERS.add(stable_id)
    _extra_keys = info.get("extra_config_keys")
    if _extra_keys and _config_key:
        MULTI_KEY_PROVIDERS[stable_id] = (_config_key, *_extra_keys)
    _NAME_TO_ID[display_name] = stable_id
    PROVIDER_NAMES[stable_id] = display_name

    if info.get("supports_img2img"):
        IMG2IMG_PROVIDERS[stable_id] = try_fn

ALL_PROVIDERS = {**FREE_PROVIDERS, **PAID_PROVIDERS, **COMMERCIAL_PROVIDERS}

# Explicit free-provider order (not pkgutil-dependent)
DEFAULT_ORDER = [
    "pollinations",
    "siliconflow",
    "gemini",
    "cloudflare_ai",
    "modelslab",
    "segmind",
    "openrouter",
    "huggingface",
    "stablehorde",
    "together_ai",
    "dashscope_qwen",
    "bria_ai",
]


def resolve_provider_id(name_or_id: str) -> str | None:
    """Convert a legacy display name or stable ID to a stable ID."""
    if name_or_id in ALL_PROVIDERS:
        return name_or_id
    return _NAME_TO_ID.get(name_or_id)


def display_name_for(provider_id: str) -> str:
    """Return the UI display name for a stable ID (falls back to the ID)."""
    return PROVIDER_NAMES.get(provider_id, provider_id)


def provider_id_for(display: str) -> str:
    """Return the stable ID for a UI display name (falls back to the input)."""
    if display in ALL_PROVIDERS:
        return display
    return _NAME_TO_ID.get(display, display)
