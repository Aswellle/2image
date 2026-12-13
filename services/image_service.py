"""
services/image_service.py — 图片生成调度器 + 本地落盘

Phase 2 重构：
  - generate_image() 内部使用 GenerationOrchestrator（支持 cancellation/deadline/health/retry）
  - Provider 错误在边界映射到 ProviderError taxonomy
  - save_image_file() 改用 UUID 文件名 + 原子写入
  - 下载使用 bounded_download()
"""

import io
import os
import random
import re
import tempfile
import uuid
from datetime import datetime
from typing import Callable

import requests
from PIL import Image, PngImagePlugin

from config.settings import IMAGES_DIR

from config.i18n import _
from services.generation.cancellation import CancellationToken
from services.generation.errors import (
    DeadlineExceeded,
    GenerationCancelled,
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderPolicyError,
    ProviderQuotaError,
    ProviderRateLimitError,
    ProviderTransientError,
    classify_http_error,
)
from services.generation.orchestrator import GenerationOrchestrator
from services.logger import log_to_file
from services.providers import ALL_PROVIDERS, DEFAULT_ORDER
from services.providers._net import redact_secrets, reset_billed, safe_error_text, was_billed


def _wrap_provider_fn(fn: Callable) -> Callable:
    """Map provider exceptions to ProviderError taxonomy.

    Existing providers raise ValueError/RuntimeError with human-readable
    messages; the orchestrator needs ProviderError to make correct
    fallback decisions (e.g. 401 → don't retry, 400 → don't fallback).

    Classification order:
      1. Already a domain error → pass through untouched
      2. requests.HTTPError     → classify_http_error(status_code)
      3. requests.Timeout / ConnectionError → transient
      4. Message keyword match  → auth / quota / rate-limit / policy
      5. Anything else          → transient (retry, then fallback)
    """

    def _downgrade_if_billed(err: ProviderError) -> ProviderError:
        """计费请求已发出 → 禁止 orchestrator 重试，避免重复扣费。

        付费接口的 POST 一旦发送，客户端超时/5xx/图片下载失败都
        无法确认服务端是否已经生成并计费；此时重试整笔请求会造成
        重复扣费。provider 通过 ``_net.mark_billed()`` 声明这一状态。
        """
        # 限速（429）表示服务端拒收了请求：没有受理、没有计费，
        # 不在「可能已扣费」之列，保持可重试
        if was_billed() and err.retryable and not isinstance(err, ProviderRateLimitError):
            err.retryable = False
        return err

    def wrapped(prompt, width, height, seed, cfg, log_cb):
        reset_billed()
        # 供应商的日志行与异常文本都可能带上请求 URL 或被服务端回显的
        # Key：在包装层统一脱敏，比要求每个 provider 各自记得做可靠得多
        secrets = _known_secrets(cfg)

        def _safe_log(msg, _cb=log_cb):
            if _cb is not None:
                _cb(redact_secrets(msg, secrets))

        try:
            return fn(prompt, width, height, seed, cfg, _safe_log)
        except (ProviderError, GenerationCancelled) as exc:
            # Already domain errors, don't re-wrap. 但仍需按计费状态
            # 关闭重试（provider 内联重试/超时标记后抛出的瞬态错误）。
            if isinstance(exc, ProviderError):
                _scrub_message(exc, secrets)
                _downgrade_if_billed(exc)
            raise
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", None) or 0
            detail = safe_error_text(exc.response) if exc.response is not None else ""
            raise _downgrade_if_billed(classify_http_error(status, redact_secrets(detail, secrets))) from exc
        except (requests.Timeout, requests.ConnectionError) as exc:
            detail = redact_secrets(f"{type(exc).__name__}: {exc}", secrets)
            raise _downgrade_if_billed(ProviderTransientError(detail)) from exc
        except Exception as exc:
            raise _downgrade_if_billed(_classify_by_message(redact_secrets(str(exc), secrets))) from exc

    wrapped.__name__ = getattr(fn, "__name__", "wrapped_provider")
    return wrapped


# 配置里名称以这些后缀结尾的字符串项是凭证；值太短时不参与按值替换，
# 避免把恰好等于某个短值的普通文字也替换掉
_SECRET_SUFFIXES = ("_key", "_token", "_secret")


def _known_secrets(cfg: dict) -> tuple[str, ...]:
    """取出本次配置里的凭证值，供错误文本按值脱敏。"""
    if not isinstance(cfg, dict):
        return ()
    return tuple(
        value
        for name, value in cfg.items()
        if isinstance(value, str) and len(value) >= 8 and str(name).lower().endswith(_SECRET_SUFFIXES)
    )


def _scrub_message(exc: ProviderError, secrets: tuple[str, ...]) -> None:
    """把已经类型化的错误消息里出现的凭证替换为掩码（就地修改）。"""
    text = str(exc)
    safe = redact_secrets(text, secrets)
    if safe != text:
        exc.args = (safe,)


# 拉丁关键词用词边界正则匹配，避免子串误命中（如 "rate" 命中 "generate"）；
# 中文关键词无词边界概念，保留子串匹配。
_AUTH_LATIN = (
    r"\bkey\b",
    r"\btoken\b",
    r"\binvalid\b",
    r"\bmissing\b",
    r"\brequired\b",
    r"\bunauthorized\b",
    r"\b40[13]\b",
)
_AUTH_CJK = ("令牌", "密钥", "需要配置", "未配置", "无效")
_QUOTA_LATIN = (r"\bquota\b", r"\bbalance\b", r"\binsufficient\b", r"\b402\b")
_QUOTA_CJK = ("余额", "额度", "充值")
_RATE_LIMIT_LATIN = (r"\brate limit\b", r"\b429\b", r"\btoo many\b", r"\bthrottl")
_RATE_LIMIT_CJK = ("限流", "频繁")
_POLICY_LATIN = (r"\bpolicy\b", r"\bnsfw\b", r"\bsafety\b", r"\bcontent moderation\b", r"\bblocked\b")
_POLICY_CJK = ("违规", "敏感", "审核", "不合规")


def _msg_matches(msg: str, latin: tuple[str, ...], cjk: tuple[str, ...]) -> bool:
    if any(kw in msg for kw in cjk):
        return True
    return any(re.search(kw, msg, re.IGNORECASE) for kw in latin)


def _classify_by_message(msg: str) -> ProviderError:
    """Best-effort classification of a provider's plain-text error."""
    if _msg_matches(msg, _QUOTA_LATIN, _QUOTA_CJK):
        return ProviderQuotaError(msg)
    if _msg_matches(msg, _RATE_LIMIT_LATIN, _RATE_LIMIT_CJK):
        return ProviderRateLimitError(msg)
    if _msg_matches(msg, _AUTH_LATIN, _AUTH_CJK):
        return ProviderAuthError(msg)
    if _msg_matches(msg, _POLICY_LATIN, _POLICY_CJK):
        return ProviderPolicyError(msg)
    return ProviderTransientError(msg)


def generate_image(
    prompt,
    w,
    h,
    seed,
    cfg,
    provider_order=None,
    status_cb=None,
    log_cb=None,
    ref_image: bytes | None = None,
    strength: float = 0.6,
    token: CancellationToken | None = None,
    deadline_seconds: float = 180.0,
):
    """生成图片。

    ref_image: 参考图字节（图生图模式），None = 纯文生图。
    strength:  变化强度 0.1~0.9，越小越接近原图（仅 img2img 模式有效）。
    token:     可选的 CancellationToken，用于立即取消正在进行的生成。
    deadline_seconds: 任务级绝对截止时间（秒）。

    img2img 参数通过临时 cfg 副本传递给支持该功能的 provider，
    不影响原始 cfg（不会写入 config.json）。
    """
    if seed is None:
        seed = random.randint(0, 2_147_483_647)
    if log_cb is None:
        log_cb = log_to_file

    # 图生图：构造含临时参数的 cfg 副本，不污染原始配置
    eff_cfg = cfg
    if ref_image is not None:
        eff_cfg = {**cfg, "_ref_image": ref_image, "_ref_strength": float(strength)}
        log_to_file(f"[img2img] 参考图 {len(ref_image) // 1024}KB  强度={strength:.1f}")

    # 取消下发：轮询型供应商在轮询循环里检查 cfg["_cancel_check"]，
    # 提交-轮询任务（最长 6 分钟）在用户取消后立即中断而非空转到超时。
    # 限速退避与轮询间隔走 cfg["_cancel_wait"]：等待期间取消立即生效，
    # 而不是等 30s 退避结束后把请求再发出去。
    # 注入前确保是副本，绝不污染调用方共享的 cfg。
    if token is not None:
        if eff_cfg is cfg:
            eff_cfg = dict(cfg)
        eff_cfg["_cancel_check"] = token.throw_if_cancelled
        eff_cfg["_cancel_wait"] = token.wait

    order = list(DEFAULT_ORDER if provider_order is None else provider_order)

    from services.providers import (
        FREE_PROVIDERS,
        IMG2IMG_PROVIDERS,
        MULTI_KEY_PROVIDERS,
        OPTIONAL_KEY_PROVIDERS,
        PROVIDER_KEYS,
    )
    from services.generation import budget as _budget

    # 图生图能力护栏：即使调用方传入了纯文生图接口，也绝不把参考图
    # 静默丢掉后退化成文生图。显式选择且全部不支持时直接给出可操作错误；
    # 自动顺序里混入的不支持项则跳过，由下方兜底链补入图生图接口。
    only_img2img = ref_image is not None
    if only_img2img:
        requested = list(order)
        order = [name for name in requested if name in IMG2IMG_PROVIDERS]
        skipped = [name for name in requested if name not in IMG2IMG_PROVIDERS]
        if skipped:
            log_to_file(f"[img2img] 跳过不支持参考图的接口: {', '.join(skipped)}")
        if provider_order is not None and requested and not order:
            raise ProviderConfigError(_("err_i2i_provider_unsupported"))

    # 用户关闭 Pollinations 后，显式顺序里的它同样不得被调用
    if not cfg.get("pollinations_enabled", True):
        order = [name for name in order if name != "pollinations"]

    # 预算护栏：显式选择付费/超额接口时，队列、批量等非单图入口没有
    # 前置弹窗，必须在这里统一阻断，避免超预算后继续产生费用。
    paid_allowed = bool(cfg.get("paid_auto_opt_in"))
    over_budget = _budget.over_budget(cfg)
    over_overage = _budget.over_overage_budget(cfg)
    if provider_order is not None and order:
        first = order[0]
        if _budget.is_paid(first) and over_budget:
            raise ProviderQuotaError(_("err_budget_exhausted_runtime"))
        if first in _budget.OVERAGE_PROVIDERS and over_overage:
            raise ProviderQuotaError(_("err_overage_budget_exhausted_runtime"))

    # Build providers dict with error mapping wrapper
    providers = {}
    for name in order:
        fn = ALL_PROVIDERS.get(name)
        if fn is not None:
            providers[name] = _wrap_provider_fn(fn)
    # Add any remaining providers not in the given order as final fallback.
    # 过滤未配置 Key / 未开启付费 opt-in / 超预算的接口——防止显式选择
    # 免费接口失败后，自动回退链产生未授权的付费调用。
    # 图生图只追加支持参考图的接口：否则参考图会被静默忽略。
    for name, fn in ALL_PROVIDERS.items():
        if name in providers or fn is None:
            continue
        if only_img2img and name not in IMG2IMG_PROVIDERS:
            continue
        if name == "pollinations" and not cfg.get("pollinations_enabled", True):
            continue
        if name in _budget.OVERAGE_PROVIDERS and over_overage:
            # 免费档超额桶已用尽：兜底链不得再引入这些接口
            continue
        if name not in FREE_PROVIDERS and (not paid_allowed or over_budget):
            continue
        required_keys = MULTI_KEY_PROVIDERS.get(name)
        if required_keys:
            if not all(str(cfg.get(k, "") or "").strip() for k in required_keys):
                continue
        else:
            key_name = PROVIDER_KEYS.get(name)
            if key_name and name not in OPTIONAL_KEY_PROVIDERS and not str(cfg.get(key_name, "") or "").strip():
                continue
        providers[name] = _wrap_provider_fn(fn)
        if name not in order:
            # orchestrator 只遍历 provider_order：追加的兜底接口必须同步
            # 写入顺序，否则永远不会被尝试（历史死代码）。
            order.append(name)

    orch = GenerationOrchestrator(
        providers=providers,
        deadline_seconds=deadline_seconds,
    )

    try:
        result = orch.run(
            prompt,
            w,
            h,
            seed,
            eff_cfg,
            log_cb=log_cb,
            status_cb=status_cb,
            token=token,
            provider_order=order,
        )
    except GenerationCancelled:
        raise  # Propagate to caller for special handling

    if result.cancelled:
        raise GenerationCancelled("生成已取消")
    if result.deadline_exceeded:
        raise DeadlineExceeded(_("err_deadline_body", seconds=deadline_seconds))
    if result.image_bytes is not None:
        # provider_id 已是注册表 stable id，付费预算/健康度按它查表；
        # 展示串（含模型名）仅用于界面与历史记录展示
        used = result.provider_id or ""
        shown = result.provider_display or used
        # PAY-001: 记录估算消耗（付费桶 / 免费档超额桶），单图、队列、
        # 批量统一入口；未启用的桶与真正免费的接口为 no-op
        try:
            from services.generation import budget

            total = budget.record_spend(used, cfg)
            if budget.is_paid(used):
                limit = budget.daily_budget(cfg)
                if total and limit > 0:
                    log_to_file(
                        f"💰 付费消耗估算 +${budget.estimate_cost(used):.2f} （今日 ${total:.2f} / ${limit:.2f}）"
                    )
            elif used in budget.OVERAGE_PROVIDERS:
                limit = budget.overage_daily_budget(cfg)
                if total and limit > 0:
                    log_to_file(
                        f"🆓 免费档超额估算 +${budget.estimate_cost(used):.2f} （今日 ${total:.2f} / ${limit:.2f}）"
                    )
        except Exception:
            pass  # 预算记录失败绝不影响生成结果
        return result.image_bytes, shown

    # 全链失败：优先重抛编排器标记的最后一个类型化错误——调用方
    # （App._err）据此按错误码触发配置类弹窗与下一步指引；裸
    # RuntimeError 会让弹窗门控在生产路径永不可达。
    final_error = getattr(result, "final_error", None)
    if isinstance(final_error, ProviderError):
        raise final_error
    raise RuntimeError("所有接口均失败:\n" + "\n".join(result.errors))


def save_image_file(
    image_bytes, prompt, seed: int = 0, provider: str = "", translated: str = "", size: str = ""
) -> str:
    """
    Save image with UUID-based filename and atomic write.

    Filename format: YYYY/MM/DD/<uuid>.png
    Prevents collisions and path traversal.
    """
    date_dir = os.path.join(IMAGES_DIR, datetime.now().strftime("%Y/%m/%d"))
    os.makedirs(date_dir, exist_ok=True)

    file_id = uuid.uuid4().hex
    final_path = os.path.join(date_dir, f"{file_id}.png")

    img = Image.open(io.BytesIO(image_bytes))

    # Embed metadata in PNG tEXt chunks
    meta = PngImagePlugin.PngInfo()
    meta.add_text("Prompt", prompt[:500])
    if translated:
        meta.add_text("Translated", translated[:500])
    if seed:
        meta.add_text("Seed", str(seed))
    if provider:
        meta.add_text("Provider", provider)
    if size:
        meta.add_text("Size", size)

    # Atomic write: write to temp file, then rename
    fd, tmp_path = tempfile.mkstemp(dir=date_dir, suffix=".tmp")
    try:
        os.close(fd)
        img.save(tmp_path, "PNG", pnginfo=meta)
        os.replace(tmp_path, final_path)
    except Exception:
        # Clean up temp file on failure
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return final_path
