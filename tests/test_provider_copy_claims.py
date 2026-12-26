"""向导与说明文档里的额度 / 赠送 / 价格承诺——不得再写官方页面已不再支持的数字。

2026-12-12 对照各家官方页面核实：
  · Gemini API 定价页：各图像模型的 Free Tier 一栏均为 Not available
  · ModelsLab 定价页 FAQ：「paid-only — there is no free tier, no free credits
    and no trial plan」
  · Bria 定价页：100 free generations（不是 1000）
  · xAI 模型页：只列每张单价；$25 赠送与 $150/月数据共享计划已不在官方文档
  · Segmind 计费文档：未提注册赠送额度，充值下限 $10
  · 提示词助手向导早已移除 HuggingFace 通道，改为 DeepSeek 官方 API
"""

from __future__ import annotations

from pathlib import Path

from config.i18n import STRINGS

COPY_PREFIXES = ("wz_", "wizard_", "link_")

# 已失效的承诺片段（两种语言一起盯）
STALE_CLAIMS = (
    "500次/天",  # Gemini 免费层
    "500/day",
    "全程免费",
    "entirely free",
    "免费额度 · 无需绑卡",
    "Free tier · no credit card",
    "免费 100次/天",  # ModelsLab 每日免费配额
    "100 images/day free",
    "ModelsLab (100/day)",
    "免费100次/天",
    "1000 次免费",  # Bria 实为 100 次
    "1,000 free",
    "送 1000 次",
    "注册送 $25",  # xAI 赠送额度与数据共享计划
    "free $25",
    "$25 free credit",
    "$150/月",
    "$150/month",
    "注册送 $5",  # Segmind 注册赠送
    "免费送 $5",
    "$5 free",
    "注册即送 $5",
    "SiliconFlow / HuggingFace",  # 提示词助手的 HF 通道已移除
    "新用户赠送 25 Credits",  # Stability AI 图像 API 已于 2026-12-10 关停
    "25 free Credits",
)

# 官方已公布弃用 / 关停日期的接口：向导标签必须带日期的提示，直到该接口被移除
# （2026-12-26 对照官方页面：Together AI 弃用表、Stability AI 发布说明）
RETIREMENT_NOTICES = {
    "wz_ta_tag": "2027-01-04",
    "wizard_paid_stability_section_sub": "2026-12-10",
}


def _offenders(text: str) -> list[str]:
    return [claim for claim in STALE_CLAIMS if claim in text]


def test_wizard_copy_no_longer_promises_retired_quotas():
    found = []
    for key, locales in STRINGS.items():
        if not key.startswith(COPY_PREFIXES):
            continue
        for lang, text in locales.items():
            found += [f"{key}[{lang}]: {claim}" for claim in _offenders(text)]
    assert found == [], found


def test_wizard_tags_name_the_announced_retirement_dates():
    for key, date in RETIREMENT_NOTICES.items():
        for lang, text in STRINGS[key].items():
            assert date in text, f"{key}[{lang}] 没有写出官方公布的日期 {date}"


# 超额预算提示必须点全每一个可能按量计费的免费档接口（此前漏了 Bria 与通义万相）
OVERAGE_LABELS = {
    "siliconflow": ("硅基流动", "SiliconFlow"),
    "gemini": ("Gemini", "Gemini"),
    "openrouter": ("OpenRouter", "OpenRouter"),
    "segmind": ("Segmind", "Segmind"),
    "modelslab": ("ModelsLab", "ModelsLab"),
    "together_ai": ("Together", "Together"),
    "bria_ai": ("Bria", "Bria"),
    "dashscope_qwen": ("通义万相", "Tongyi Wanxiang"),
}


def test_overage_budget_hint_names_every_overage_provider():
    from services.generation.budget import OVERAGE_PROVIDERS

    assert set(OVERAGE_LABELS) == set(OVERAGE_PROVIDERS)
    for lang, index in (("zh-CN", 0), ("en", 1)):
        text = STRINGS["wizard_paid_overage_budget_hint"][lang]
        missing = [pid for pid, labels in OVERAGE_LABELS.items() if labels[index] not in text]
        assert missing == [], (lang, missing)


def test_readme_provider_tables_no_longer_promises_retired_quotas():
    root = Path(__file__).resolve().parent.parent
    found = []
    for name in ("README.md", "README.en.md"):
        text = (root / name).read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if line.startswith("|"):
                found += [f"{name}:{lineno}: {claim}" for claim in _offenders(line)]
        for stale in ("注册送 1000 次", "1000 free calls", "100 次/天", "官方免费端点）", "(official free endpoint)"):
            if stale in text:
                found.append(f"{name}: {stale}")
    assert found == [], found


# 提供商的报错文案不经过 i18n，会原样出现在失败弹窗里：同样不得再写官方已
# 不支持的额度与赠送
PROVIDER_STALE_CLAIMS = (
    "每天 100 次",  # ModelsLab 早已没有免费层
    "免费 100次/天",
    "免费额度已用尽，请等明天重置",
    "新用户赠送 $25",  # xAI 赠送额度与数据共享计划
    "$150/月",
    "注册免费获赠 $5",  # Segmind 注册赠送
)


def test_provider_error_copy_no_longer_promises_retired_quotas():
    providers = Path(__file__).resolve().parents[1] / "services" / "providers"
    found = []
    for path in sorted(providers.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), 1):
            found += [f"{path.name}:{line_no}: {claim}" for claim in PROVIDER_STALE_CLAIMS if claim in line]
    assert found == [], found
