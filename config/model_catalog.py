"""
config/model_catalog.py — 每族图像模型的「可选值 + 默认值」唯一来源

settings.DEFAULT_CONFIG 的默认值、provider 的兜底默认（cfg.get 的 fallback），
以及向导下拉（ui/wizard_free.py / ui/wizard_paid.py）的 values 列表均从这里引用，
避免同一模型清单散落多处后漂移——新增 / 改名模型只需改这一处。

治理边界（与 tests/test_model_catalog_consistency.py 的锁定范围一致）：
  · 跨 provider 的模型族（OpenAI/Gemini/MiniMax/Ark/BFL/xAI/万相/Recraft）
    全部收录于此；recraft/replicate 等单 provider 自有族中，Replicate 的
    模型清单留在其 provider 模块（_MODELS/MODEL_ORDER）——因为它的每个
    模型各有一套请求 schema（_build_input），schema 知识与清单必须同居，
    一致性测试从 provider 侧桥接锁定。
  · 显示名为 zh-CN 单语策略：括注（推荐/极速/旧版）直接服务主受众，
    不经 i18n（config 层禁止 import ui/i18n）。
  · 快照型 ID（如 Ark 的 doubao-seedream-4-5-251128）由官方轮替，
    退役时需发版更新目录——这是接受已知维护成本的有意选择，不是遗漏。

模型状态以各家官方文档/模型表核实为准（括注为最近一次核对时间）：
  · OpenAI deprecations 页与图像生成指南（2026-12-26：gpt-image-1 系已关停，
    gpt-image-2 于 2027-02-10 关停已移除，目录只留 2.5 / 2.6 的 Flare·Sunburst）
  · Gemini API 模型卡、deprecations 页与定价页（2026-12-27：nano-banana-3
    为最新旗舰，2.5-flash-image 2027-03-15 关停已移除）
  · 火山方舟模型表（2026-12-26：Seedream 5.5 仍为最新，正式 ID 带日期快照，
    "-t2i" 后缀仅 3.0 时代有效）
  · BFL 官方 OpenAPI 与发行说明（2026-12-26：FLUX 3.1 Image 为最新旗舰，
    FLUX.1 系归入 Previous Generation，flux-1.0 端点已弃用）
  · docs.x.ai 模型页与退役说明（2026-12-26：grok-imagine-image-2.0 仍为最新，
    image-pro 与 image-quality 已先后退役）
  · 阿里云百炼模型页、价格页与万相 2.7 API 参考（2026-12-26：wan2.7-image
    为最新一代，仅它和 wan2.7-image-pro 带北京地域 50 张免费额度）

注意：这是 config 层的纯常量模块，不得 import services/ui，防止依赖环。
"""

from __future__ import annotations

# ── OpenAI GPT-Image 家族（provider: services/providers/openai_image.py）──────
# 2026-12-26 按 OpenAI deprecations 页与图像生成指南核对：gpt-image-2 与
# gpt-image-2-2026-04-21 已列为 Deprecated，2027-02-10 关停，官方替代是
# gpt-image-2.6-sunburst 或 gpt-image-2.6-flare；gpt-image-1 系此前已关停。
# 全家族支持任意尺寸（16 的倍数，长边 ≤3840）与 xhigh / max 画质档。
# 移除的型号不再出现在目录，存量配置值由 provider 归一化到默认。
GPT_IMAGE_25_FLARE = "gpt-image-2.5-flare"
GPT_IMAGE_25_SUNBURST = "gpt-image-2.5-sunburst"
GPT_IMAGE_26_FLARE = "gpt-image-2.6-flare"
GPT_IMAGE_26_SUNBURST = "gpt-image-2.6-sunburst"

GPT_IMAGE_MODELS = [
    GPT_IMAGE_26_SUNBURST,
    GPT_IMAGE_26_FLARE,
    GPT_IMAGE_25_SUNBURST,
    GPT_IMAGE_25_FLARE,
]
GPT_IMAGE_DEFAULT = GPT_IMAGE_26_SUNBURST  # 官方弃用表列为 gpt-image-2 的首选替代

# 人类可读名称映射（括注取官方模型页的定位描述）
GPT_IMAGE_NAMES: dict[str, str] = {
    GPT_IMAGE_26_SUNBURST: "GPT-Image 2.6 Sunburst (细节精修·推荐)",
    GPT_IMAGE_26_FLARE: "GPT-Image 2.6 Flare (快速迭代)",
    GPT_IMAGE_25_SUNBURST: "GPT-Image 2.5 Sunburst (能力最强)",
    GPT_IMAGE_25_FLARE: "GPT-Image 2.5 Flare (日常·快速)",
}

# ── Google Gemini 图像家族（provider: services/providers/gemini.py）──────────
# 2026-12-27 对照 Gemini API 官方模型卡、弃用表与定价页复核（上一轮 2026-12-26）：
#   · nano-banana-3（2026-12-08 GA）为最新旗舰，generateContent 可直接
#     调用，输出 1K/2K/4K/8K，设为默认；弃用表：No shutdown date announced
#   · nano-banana-2.1 同样未公布关停日期；3.1-flash-image 已是上一代（弃用表
#     给它列的推荐替代就是 NB3），两者继续收录
#   · 2.5-flash-image 为 legacy，官方公告 2027-03-15 关停——已从目录移除，
#     存量配置值由 provider 归一化到默认
#   · generateContent 仍受支持：官方文档示例如今以 Interactions API 为主，
#     应用两条入口走的 generateContent 没有被弃用的迹象
GEMINI_NB_3 = "gemini-nano-banana-3"  # Nano Banana 3（最新旗舰）
GEMINI_NB_21 = "gemini-nano-banana-2.1"  # Nano Banana 2.1
GEMINI_NB_V2 = "gemini-3.1-flash-image"  # Nano Banana 2（上一代）
GEMINI_NB_V2_LITE = "gemini-3.1-flash-lite-image"  # Nano Banana 2 Lite（轻量快速）
GEMINI_NB_PRO = "gemini-3-pro-image"  # Nano Banana Pro（最强画质）

GEMINI_IMAGE_MODELS = [
    GEMINI_NB_3,
    GEMINI_NB_21,
    GEMINI_NB_V2,
    GEMINI_NB_V2_LITE,
    GEMINI_NB_PRO,
]
GEMINI_IMAGE_DEFAULT = GEMINI_NB_3

# 人类可读名称映射
GEMINI_IMAGE_NAMES: dict[str, str] = {
    GEMINI_NB_3: "Nano Banana 3 (推荐)",
    GEMINI_NB_21: "Nano Banana 2.1",
    GEMINI_NB_V2: "Nano Banana 2 (上一代)",
    GEMINI_NB_V2_LITE: "Nano Banana 2 Lite (轻量)",
    GEMINI_NB_PRO: "Nano Banana Pro (最强)",
}

# 标记为弃用/即将下线的模型（UI 显示旧版标签）。已公布关停日期的模型
# 直接移出目录，所以这里为空；官方给某款公布关停日期时先在此登记。
GEMINI_IMAGE_DEPRECATED: set[str] = set()

# ── MiniMax 图像家族（provider: services/providers/minimax_image.py）─────────
# 2026-11-22 校准：H3-Image（2026-11-11 发布，文生图+编辑，最高
# 20MP）已上架 MiniMax 官方 API 平台；旧 image-01 已退役。
MINIMAX_H3_IMAGE = "MiniMax-H3-Image"
MINIMAX_H3_HS = "MiniMax-H3-Image-Highspeed"

MINIMAX_IMAGE_MODELS = [MINIMAX_H3_IMAGE, MINIMAX_H3_HS]
MINIMAX_IMAGE_DEFAULT = MINIMAX_H3_IMAGE

MINIMAX_IMAGE_NAMES: dict[str, str] = {
    MINIMAX_H3_IMAGE: "MiniMax H3 Image (推荐)",
    MINIMAX_H3_HS: "MiniMax H3 Image Highspeed (更快)",
}

# ── 火山引擎豆包（provider: services/providers/volcengine_ark.py）─────────────
# 正式模型 ID 为带日期快照（方舟文档示例同款）；"-t2i" 后缀仅 3.0 时代有效，
# 4.0 起若再使用会报「模型不存在」。
# Seedream 5.x 原生支持 image 参考图编辑（5.5 官方支持最多 10 张参考图与
# 多轮精准编辑）；旧 SeedEdit 3.0 通道随 4.x 一起退役。
# 2026-11-22 校准：5.5（2026-11-09 发布）为默认；4.5/4.0/3.0 已落后 1-3 代，
# 从目录移除——存量配置中的旧 ID 由 provider 自动归一化到新默认。
ARK_SEEDREAM_55_T2I = "doubao-seedream-5-5-261028"  # 豆包 Seedream 5.5（最新，多轮精准编辑/原生 RGBA）
ARK_SEEDREAM_50_PRO = "doubao-seedream-5-0-pro-260628"  # 豆包 Seedream 5.0 Pro（上一代旗舰）
ARK_SEEDREAM_50_FLASH = "doubao-seedream-5-0-flash-260915"  # 豆包 Seedream 5.0 Flash（同能力更快更省）

ARK_IMAGE_MODELS = [
    ARK_SEEDREAM_55_T2I,
    ARK_SEEDREAM_50_PRO,
    ARK_SEEDREAM_50_FLASH,
]
ARK_IMAGE_DEFAULT = ARK_SEEDREAM_55_T2I  # 默认最新发布

ARK_IMAGE_NAMES: dict[str, str] = {
    ARK_SEEDREAM_55_T2I: "豆包 Seedream 5.5 (推荐)",
    ARK_SEEDREAM_50_PRO: "豆包 Seedream 5.0 Pro",
    ARK_SEEDREAM_50_FLASH: "豆包 Seedream 5.0 Flash (更快更省)",
}

# 原生支持参考图编辑（image 参数）的模型——5.x 全系支持
ARK_NATIVE_I2I_MODELS = {ARK_SEEDREAM_55_T2I, ARK_SEEDREAM_50_PRO, ARK_SEEDREAM_50_FLASH}

# ── Black Forest Labs 文生图模型（provider: services/providers/bfl_flux.py）───
# 2026-12-26 按 BFL 官方 OpenAPI、文档与发行说明核对：
#   · FLUX 3.1 Image（2026-12-03 GA）为最新旗舰，/v1/flux-3.1-image 单端点
#     承担生成与编辑（images 最多 10 张），设为默认
#   · FLUX 3 Image（2026-10-01）与 FLUX 3 Image Klein 为上一代，继续收录
#   · FLUX.2 [pro] 是官方推荐的编辑端点（input_image×8）；flux-2-pro 为
#     固定快照，flux-2-pro-preview 为滚动预览端点
#   · FLUX.1 系在官方文档归入 Previous Generation：flux-1.0 端点已弃用，
#     flux-pro-1.1 未公布关停日期，保留为旧版
BFL_FLUX31 = "flux-3.1-image"
BFL_FLUX3 = "flux-3-image"
BFL_FLUX3_KLEIN = "flux-3-image-klein"
BFL_FLUX2_PRO = "flux-2-pro"
BFL_FLUX2_PRO_PREVIEW = "flux-2-pro-preview"
BFL_FLUX2_MAX = "flux-2-max"
BFL_FLUX2_FLEX = "flux-2-flex"
BFL_FLUX_PRO_11 = "flux-pro-1.1"

BFL_TXT2IMG_MODELS = [
    BFL_FLUX31,
    BFL_FLUX3,
    BFL_FLUX3_KLEIN,
    BFL_FLUX2_PRO,
    BFL_FLUX2_PRO_PREVIEW,
    BFL_FLUX2_MAX,
    BFL_FLUX2_FLEX,
    BFL_FLUX_PRO_11,
]
BFL_TXT2IMG_DEFAULT = BFL_FLUX31

BFL_IMAGE_NAMES: dict[str, str] = {
    BFL_FLUX31: "FLUX 3.1 Image (最新旗舰·推荐)",
    BFL_FLUX3: "FLUX 3 Image",
    BFL_FLUX3_KLEIN: "FLUX 3 Image Klein (蒸馏·快速)",
    BFL_FLUX2_PRO: "FLUX.2 Pro",
    BFL_FLUX2_PRO_PREVIEW: "FLUX.2 Pro Preview",
    BFL_FLUX2_MAX: "FLUX.2 Max (最高画质)",
    BFL_FLUX2_FLEX: "FLUX.2 Flex (排版)",
    BFL_FLUX_PRO_11: "FLUX 1.1 Pro (旧版)",
}

# ── fal.ai FLUX（provider: services/providers/fal_flux.py）──────────────────
# 2026-12-26 按 fal.ai 官方 queue OpenAPI 核对：
#   · FLUX 3.1（blackforestlabs/flux-3.1）为最新旗舰：输入只有 aspect_ratio
#     预设与 resolution 档位（1k / 2k / 4k），没有 seed 与精确宽高
#   · FLUX.2 Pro（fal-ai/flux-2-pro）仍在线：接受 seed 与任意宽高
FAL_FLUX31 = "flux-3.1"
FAL_FLUX2_PRO = "flux-2-pro"

FAL_IMAGE_MODELS = [
    FAL_FLUX31,
    FAL_FLUX2_PRO,
]
FAL_IMAGE_DEFAULT = FAL_FLUX31

FAL_IMAGE_NAMES: dict[str, str] = {
    FAL_FLUX31: "FLUX 3.1 (最新旗舰·推荐)",
    FAL_FLUX2_PRO: "FLUX.2 Pro (支持 seed 与精确尺寸)",
}

# ── xAI Grok Imagine（provider: services/providers/xai_grok.py）──────────────
# 官方模型页仅列 grok-imagine-image-2.0（推荐，支持 quality 参数）与
# grok-imagine-image；grok-imagine-image-quality 已不在册。
XAI_IMAGE_2 = "grok-imagine-image-2.0"
XAI_IMAGE_1 = "grok-imagine-image"

XAI_IMAGE_MODELS = [XAI_IMAGE_2, XAI_IMAGE_1]
XAI_IMAGE_DEFAULT = XAI_IMAGE_2

XAI_IMAGE_NAMES: dict[str, str] = {
    XAI_IMAGE_2: "Grok Imagine 2.0 (推荐)",
    XAI_IMAGE_1: "Grok Imagine",
}

# ── 阿里云百炼 通义万相（provider: services/providers/dashscope_qwen.py）──────
# 2026-12-26 对照百炼官方模型页、价格页与万相 2.7 API 参考：
#   · wan2.7-image 与 wan2.7-image-pro（图像生成与编辑）是最新一代；仅北京
#     地域各有 50 张免费额度（自开通百炼或模型发布之日起 90 天内，以较晚者
#     为准），之后 ¥0.2 / ¥0.5 每张——wan2.7-image 为默认
#   · wan2.6-t2i（¥0.2/张）是上一代纯文生图，所有地域均无免费额度
#   · wan2.5-t2i-preview（¥0.2/张）只支持旧异步协议；官方 ID 带 -preview
#     后缀，存量配置里的 wan2.5-t2i 由 provider 映射过去
#   · wan2.1 系已列入阿里云「停止新购及服务下线」公告，退役——存量配置
#     归一化到默认
DASHSCOPE_WAN27 = "wan2.7-image"  # 万相 2.7 图像生成（同步协议，含北京地域免费额度）
DASHSCOPE_WAN27_PRO = "wan2.7-image-pro"  # 万相 2.7 旗舰版（文生图最高 4096²）
DASHSCOPE_WAN26 = "wan2.6-t2i"  # 万相 2.6 文生图（同步协议）
DASHSCOPE_WAN25 = "wan2.5-t2i-preview"  # 万相 2.5 Preview（旧异步协议）

DASHSCOPE_MODELS = [
    DASHSCOPE_WAN27,
    DASHSCOPE_WAN27_PRO,
    DASHSCOPE_WAN26,
    DASHSCOPE_WAN25,
]
DASHSCOPE_DEFAULT = DASHSCOPE_WAN27

DASHSCOPE_NAMES: dict[str, str] = {
    DASHSCOPE_WAN27: "通义万相 2.7 (推荐)",
    DASHSCOPE_WAN27_PRO: "通义万相 2.7 Pro (旗舰)",
    DASHSCOPE_WAN26: "通义万相 2.6 (上一代)",
    DASHSCOPE_WAN25: "通义万相 2.5 Preview (旧异步协议)",
}

# ── Recraft（provider: services/providers/recraft.py）────────────────────────
# 2026-12-26 对照 Recraft 官方 API 文档（模型总览 / 端点 / 尺寸附录）：
#   · 官方默认模型是 recraftv4_1（$0.035/张），继续作为默认
#   · recraftv4_1_flash_v2 为 2026-11 发布的极速廉价款（$0.007/张，仅光栅、
#     无风格），取代同年的 V4.1 Flash
#   · recraftv3 为上一代（官方标 previous generation）：curated style、
#     negative prompt 与 inpainting/outpainting 等编辑操作仍只在 v3 上提供
RECRAFT_V41 = "recraftv4_1"
RECRAFT_V41_FLASH_V2 = "recraftv4_1_flash_v2"
RECRAFT_V3 = "recraftv3"

RECRAFT_MODELS = [RECRAFT_V41, RECRAFT_V41_FLASH_V2, RECRAFT_V3]
RECRAFT_DEFAULT = RECRAFT_V41

RECRAFT_IMAGE_NAMES: dict[str, str] = {
    RECRAFT_V41: "Recraft V4.1 (推荐)",
    RECRAFT_V41_FLASH_V2: "Recraft V4.1 Flash V2 (极速·低价)",
    RECRAFT_V3: "Recraft V3 (旧版·支持风格)",
}
