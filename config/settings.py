"""
config/settings.py
配置管理：路径常量、默认配置、读写接口

v8 变更：
  - APP_DIR 从 ~/.text_to_image_app 迁移到 ~/2image
  - 新增 migrate_legacy_data() 自动迁移旧版数据

v5 新增字段：
  together_key, gemini_key, openrouter_key, openrouter_model, xai_key
"""

import json
import os
import shutil
import time

from config.model_catalog import (
    ARK_IMAGE_DEFAULT,
    BFL_TXT2IMG_DEFAULT,
    DASHSCOPE_DEFAULT,
    FAL_IMAGE_DEFAULT,
    GEMINI_IMAGE_DEFAULT,
    GPT_IMAGE_DEFAULT,
    MINIMAX_IMAGE_DEFAULT,
    RECRAFT_DEFAULT,
    XAI_IMAGE_DEFAULT,
)

# ─── 应用路径 ──────────────────────────────────────────────────
APP_DIR = os.path.expanduser("~/2image")
LEGACY_APP_DIR = os.path.expanduser("~/.text_to_image_app")  # 旧版目录，用于一次性数据迁移
IMAGES_DIR = os.path.join(APP_DIR, "images")
DB_FILE = os.path.join(APP_DIR, "history.db")
HISTORY_FILE = os.path.join(APP_DIR, "history.json")  # 旧版，仅用于迁移
CONFIG_FILE = os.path.join(APP_DIR, "config.json")
LOG_FILE = os.path.join(APP_DIR, "debug.log")

os.makedirs(APP_DIR, mode=0o700, exist_ok=True)
os.makedirs(IMAGES_DIR, exist_ok=True)


def migrate_legacy_data() -> bool:
    """将旧版 ~/.text_to_image_app 的数据自动迁移到新的 ~/2image 目录。

    触发条件：新目录无 config.json（首次启动）且旧目录存在。
    迁移策略：将旧目录所有内容复制到新目录，旧目录保留作为备份。
    幂等安全：已部分迁移时可再次运行，不会覆盖已有文件。

    Returns:
        True if migration was performed, False otherwise.
    """
    # 新目录已有配置 → 非首次启动，不迁移
    if os.path.exists(CONFIG_FILE):
        return False

    # 旧目录不存在 → 全新安装，无需迁移
    if not os.path.isdir(LEGACY_APP_DIR):
        return False

    migrated = []
    for item in os.listdir(LEGACY_APP_DIR):
        src = os.path.join(LEGACY_APP_DIR, item)
        dst = os.path.join(APP_DIR, item)
        try:
            if os.path.isdir(src):
                # dirs_exist_ok 只为合并目录；copy_function 保证不覆盖：
                # 新目录里已有的文件（迁移后新生成的历史库、图片）可能比
                # 旧目录里的更新，覆盖等于用旧数据换掉新数据
                shutil.copytree(src, dst, dirs_exist_ok=True, copy_function=_copy_if_absent)
            else:
                _copy_if_absent(src, dst)
            migrated.append(item)
        except Exception as e:
            import sys

            print(f"[迁移警告] 复制 {item} 失败: {e}", file=sys.stderr)

    if migrated:
        import sys

        print(
            f"[迁移] 已从 {LEGACY_APP_DIR} 迁移 {len(migrated)} 个项目到 {APP_DIR}：{', '.join(migrated)}",
            file=sys.stderr,
        )
    return bool(migrated)


# ─── 默认配置 ──────────────────────────────────────────────────
DEFAULT_CONFIG: dict = {
    "config_version": 2,
    "language": "zh-CN",
    # ── 免费接口 ──────────────────────────────────────────────
    "sf_key": "",  # 硅基流动 API Key
    "hf_token": "",  # HuggingFace Token
    "stablehorde_key": "",  # StableHorde Key（空=匿名）
    "segmind_key": "",  # Segmind API Key（注册送 $5）
    "pollinations_enabled": True,  # Pollinations.AI（无需 Key）
    "pollinations_key": "",  # 可选：新平台若要求鉴权可在此填写
    # ── 免费接口（v3 新增）────────────────────────────────────
    "cf_account_id": "",  # Cloudflare Account ID
    "cf_api_token": "",  # Cloudflare API Token
    "modelslab_key": "",  # ModelsLab API Key（仅付费订阅）
    # ── 免费接口（v5 新增）────────────────────────────────────
    "together_key": "",  # Together AI FLUX.1-schnell（按量计费，新户可能有赠送额度）
    "gemini_key": "",  # Google Gemini API（图像模型按张计费，无免费层）
    "openrouter_key": "",  # OpenRouter（统一 Image API，免费可用性请自行核实）
    "openrouter_model": "google/gemini-nano-banana-3",  # OpenRouter 公开模型表在册的最新图像模型（2026-12-26 核对）
    # ── 付费接口 ──────────────────────────────────────────────
    "openai_key": "",
    "stability_key": "",
    "replicate_key": "",
    # ── 付费接口（v5 新增）────────────────────────────────────
    "xai_key": "",  # xAI Grok Imagine（注册送 $25）
    # ── 商业变现接口（v6 新增）───────────────────────────────
    "ideogram_key": "",  # Ideogram 4.6（文字入图首选）
    "fal_key": "",  # fal.ai FLUX 3.1 / FLUX.2 Pro
    "fal_model": FAL_IMAGE_DEFAULT,  # 可选值见 config.model_catalog
    "recraft_key": "",  # Recraft V4.1（设计/插画/品牌VI）
    "recraft_style": "realistic_image",  # 仅 recraftv3 生效：realistic_image | digital_illustration | vector_illustration
    "recraft_model": RECRAFT_DEFAULT,  # 可选值见 config.model_catalog（Recraft）
    # ── 新增接口（v7：GPT-Image / Nano Banana / 国内外新增供应商）──
    # ── 新增接口（v8：火山豆包）──────────────────────────────────
    "volcengine_key": "",  # 火山引擎 Ark API Key（豆包 Seedream 文生图 / SeedEdit 图生图）
    "ark_model": ARK_IMAGE_DEFAULT,  # 可选值见 config.model_catalog（豆包系列）
    "bfl_key": "",  # BFL（FLUX 官方）API Key — wizard_paid 写入
    "minimax_key": "",  # MiniMax 图像 API Key
    "minimax_model": MINIMAX_IMAGE_DEFAULT,  # 可选值见 config.model_catalog（MiniMax）
    "ideogram_quality": "medium",  # very_low | low | medium | high（Ideogram 4.6）
    "dashscope_key": "",  # 阿里云百炼（通义万相）API Key
    "bria_key": "",  # Bria AI API Key
    # ── 付费模型偏好 ───────────────────────────────────────────
    "gpt_image_model": GPT_IMAGE_DEFAULT,  # 可选值见 config.model_catalog
    "gpt_image_quality": "auto",  # low | medium | high | xhigh | max | auto
    "stability_model": "core",
    "dashscope_model": DASHSCOPE_DEFAULT,  # 可选值见 config.model_catalog（通义万相）
    "xai_model": XAI_IMAGE_DEFAULT,  # 可选值见 config.model_catalog（Grok Imagine）
    "replicate_model": "flux-3.1-image",  # 须与 services.providers.replicate_flux.MODEL_ORDER[0] 一致
    "gemini_model": GEMINI_IMAGE_DEFAULT,  # 可选值见 config.model_catalog
    "bfl_model": BFL_TXT2IMG_DEFAULT,  # 可选值见 config.model_catalog（FLUX 3 系与 FLUX.2 Pro 支持图生图）
    "prompt_llm_preset": "siliconflow_auto",  # 提示词助手预设：siliconflow_auto | deepseek_pro | deepseek_flash
    "deepseek_key": "",  # DeepSeek 官方 API Key（Pro / Flash 预设）
    # ── 通用设置 ───────────────────────────────────────────────
    "default_size": "1024x1024",
    "show_wizard_on_start": True,
    "prompt_llm_variants": False,  # 提示词助手一次生成 3 个候选（耗时约 3 倍）
    # 启动时后台检查 GitHub 最新发行版（仅提示，绝不自动下载）
    "update_check_on_start": True,
    "sidebar_width": 360,
    # ── 付费边界（PAY-001）─────────────────────────────────────
    # False = 自动路由绝不使用付费接口（即使已配置 Key）；
    # 用户在下拉框显式选择付费接口不受此限制。
    "paid_auto_opt_in": False,
    # 付费日预算（USD，估算值）：当日估算消耗达到上限后，
    # 自动路由剔除付费接口、显式选择付费接口会被弹窗阻断；0 = 不限。
    "paid_daily_budget_usd": 2.0,
    # 免费档超额日预算（USD，估算值）：SiliconFlow / Gemini / OpenRouter /
    # Segmind / ModelsLab / Together 等有免费额度但超额可能计费的接口，
    # 单独累计到该桶；0 = 不启用（默认，保持免费接口不写台账）。
    "free_overage_daily_budget_usd": 0.0,
    # ── 变体质量设置 ───────────────────────────────────────────
    # variant_quality: "standard"（速度优先）| "high"（质量优先）
    # high 模式：各接口使用更高步数/更好模型，耗时约增加 50~100%
    "variant_quality": "high",
}

# 界面「尺寸」下拉的全部选项（宽x高），主区与设置窗口共用这一份。
# 下拉之外的尺寸（手改 config.json 的 default_size）是用户自己定下来的：
# parse_size 能解析就照常显示并用于生成，只有解析不出像素的值才回落默认。
SIZE_OPTIONS: tuple[str, ...] = (
    "512x512",
    "768x768",
    "1024x1024",
    "1024x576",
    "1280x720",
    "1920x1080",
    "576x1024",
    "720x1280",
    "768x1024",
)
_MAX_SIDE_PX = 8192


def parse_size(value) -> tuple[int, int] | None:
    """把「宽x高」解析成像素对（x / × 分隔均可）；格式非法或超出范围返回 None。"""
    try:
        w_text, h_text = str(value).replace("×", "x").lower().split("x")
        w, h = int(w_text), int(h_text)
    except (TypeError, ValueError, AttributeError):
        return None
    if w <= 0 or h <= 0 or w > _MAX_SIDE_PX or h > _MAX_SIDE_PX:
        return None
    return w, h


def _copy_if_absent(src: str, dst: str) -> str:
    """只在目标不存在时复制；目标已存在则保留目标（可能是更新的数据）。

    兼容 shutil.copytree 的 copy_function 约定：(src, dst) -> dst。
    """
    if not os.path.exists(dst):
        shutil.copy2(src, dst)
    return dst


def load_config() -> dict:
    """从磁盘加载配置，缺失键用默认值补全。"""
    cfg = DEFAULT_CONFIG.copy()
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            try:
                saved_ver = int(saved.get("config_version", 1) or 1)
            except (TypeError, ValueError):
                saved_ver = 1
            if saved_ver < 2:
                saved = _migrate_config_v1_to_v2(saved)
            cfg.update(saved)
            # 手改配置可能把布尔值写成字符串；"false" 在 Python 里是
            # 真值，会让 paid_auto_opt_in / pollinations_enabled 反向生效。
            for key, default in DEFAULT_CONFIG.items():
                if key not in cfg:
                    continue
                if isinstance(default, bool):
                    if not isinstance(cfg[key], bool):
                        cfg[key] = _coerce_env_value(default, str(cfg[key]))
                elif isinstance(default, (int, float)):
                    # 手改的 "abc"/null 会让 App 启动时的 int() 直接崩溃；
                    # 非法数值回落到默认值。
                    if not isinstance(cfg[key], (int, float)) or isinstance(cfg[key], bool):
                        try:
                            cfg[key] = type(default)(cfg[key])
                        except (TypeError, ValueError):
                            cfg[key] = default
    except Exception as e:
        import sys

        # 损坏的配置不能静默丢弃：先留一份 .corrupt.bak，用户还能手工
        # 找回 API Key 等设置；随后本次会话使用默认值继续启动。
        try:
            if os.path.exists(CONFIG_FILE):
                import shutil

                shutil.copy2(CONFIG_FILE, CONFIG_FILE + ".corrupt.bak")
        except OSError:
            pass
        print(f"[warn] 配置加载失败，使用默认配置: {e}", file=sys.stderr)

    # 环境变量覆盖（最高优先级，用于 CI 密钥注入）
    # 命名规则: TEXTIMG_<CONFIG_KEY_UPPERCASE>
    # 示例: TEXTIMG_SF_KEY, TEXTIMG_HF_TOKEN, TEXTIMG_OPENAI_KEY
    _prefix = "TEXTIMG_"
    for key, default in DEFAULT_CONFIG.items():
        env_val = os.environ.get(_prefix + key.upper(), "")
        if env_val:
            cfg[key] = _coerce_env_value(default, env_val)

    # 手改配置或环境变量写入解析不出像素的尺寸时回落默认，
    # 保证生成入口拿到的永远是合法的「宽x高」
    if parse_size(cfg.get("default_size")) is None:
        cfg["default_size"] = DEFAULT_CONFIG["default_size"]

    return cfg


def _coerce_env_value(default, env_val: str):
    """按 DEFAULT_CONFIG 中该键的类型转换环境变量字符串。

    修复：布尔键此前直接接收原始字符串，"0"/"false" 亦为真值，
    导致 paid_auto_opt_in 等安全默认被环境变量反向打开。
    """
    if isinstance(default, bool):
        return env_val.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(default, (int, float)):
        try:
            return type(default)(env_val)
        except ValueError:
            return default  # 非法数值保持默认，避免类型污染
    return env_val


def _migrate_config_v1_to_v2(cfg: dict) -> dict:
    """Migrate v1 config to v2 format."""
    cfg["config_version"] = 2
    # Future migrations go here
    return cfg


# os.replace 的重试参数：Windows 上目标文件被杀毒软件/索引器短暂占用时
# 会报「拒绝访问」，通常几十毫秒内自行释放。凡是「临时文件 + 改名」的落盘
# 都应走 replace_with_retry；一直被占用时照常抛出 PermissionError
_REPLACE_ATTEMPTS = 6
_REPLACE_DELAY = 0.02


def replace_with_retry(src: str, dst: str) -> None:
    for attempt in range(1, _REPLACE_ATTEMPTS + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS:
                raise
            time.sleep(_REPLACE_DELAY * attempt)


def save_config(cfg: dict) -> None:
    """将配置持久化到磁盘（原子写入，防止断电损坏）。"""
    import tempfile

    os.makedirs(APP_DIR, mode=0o700, exist_ok=True)
    # 每次写入用独立的临时文件：固定文件名在两次保存交叠时会互相写进
    # 同一个半截文件，再把损坏的内容改名成正式配置
    fd, tmp = tempfile.mkstemp(dir=APP_DIR, prefix="config.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush()
            # 数据先落盘再改名：断电后不会留下空文件或半截内容
            os.fsync(f.fileno())
        replace_with_retry(tmp, CONFIG_FILE)  # 同卷改名，读者只会看到完整的旧文件或新文件
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(CONFIG_FILE, 0o600)
