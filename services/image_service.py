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
from services.generation import budget as _budget
from services.generation.cancellation import CancellationToken
from services.generation.errors import (
    DeadlineExceeded,
    GenerationCancelled,
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderInvalidRequestError,
    ProviderPayloadTooLargeError,
    ProviderPolicyError,
    ProviderQuotaError,
    ProviderRateLimitError,
    ProviderTransientError,
    classify_http_error,
)
from services.generation.orchestrator import GenerationOrchestrator
from services.generation.router import dispatch_provider_id
from services.logger import log_to_file
from services.providers import ALL_PROVIDERS, DEFAULT_ORDER
from services.providers._net import (
    job_deadline,
    redact_secrets,
    reset_billed,
    safe_error_text,
    set_billing_hook,
    was_billed,
)

# 服务端明确拒收的请求没有被受理，也就没有计费：为它预占的预算要还回去。
# 瞬态错误、响应无效、取消都属于「说不清」——请求可能已被受理，预占保留
# 为已花费。按报错文字猜出来的类别不在此列（猜错会把已花的钱抹掉）。
_REJECTED_BY_SERVER = (
    ProviderAuthError,
    ProviderQuotaError,
    ProviderInvalidRequestError,
    ProviderPayloadTooLargeError,
    ProviderPolicyError,
    ProviderRateLimitError,
)


def _provider_id_of(fn: Callable) -> str | None:
    """注册表里这个接口函数对应的 stable id（直接包装原始函数时用来反查）。"""
    return next((pid for pid, registered in ALL_PROVIDERS.items() if registered is fn), None)


def _dispatch_order(order: list, cfg: dict) -> list:
    """把接口顺序解析成实际派发的入口 id 并去重（见 router.dispatch_provider_id）。"""
    resolved: list = []
    for name in order:
        pid = dispatch_provider_id(name, cfg)
        if pid not in resolved:
            resolved.append(pid)
    return resolved


def _past_deadline() -> bool:
    """本线程的任务截止时间是否已到（不在任务里时恒为 False）。"""
    deadline = job_deadline()
    return deadline is not None and deadline.is_expired()


def _wrap_provider_fn(fn: Callable, provider_id: str | None = None) -> Callable:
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

    预算在这里预占：接口每发出一笔可能计费的请求（``mark_billed()``），
    之前先在台账上记一格；预算不够就在请求发出之前拦下。请求被明确拒收
    时归还；成功或「说不清」的失败保持已记账。
    """
    pid = provider_id or _provider_id_of(fn)

    def wrapped(prompt, width, height, seed, cfg, log_cb):
        reset_billed()
        # 供应商的日志行与异常文本都可能带上请求 URL 或被服务端回显的
        # Key：在包装层统一脱敏，比要求每个 provider 各自记得做可靠得多
        secrets = _known_secrets(cfg)
        held = [0]  # 本次尝试里尚未结算的预占数

        def _safe_log(msg, _cb=log_cb):
            if _cb is not None:
                _cb(redact_secrets(msg, secrets))

        def _billing(event: str) -> None:
            if event == "send":
                if not _budget.reserve(pid, cfg):
                    refused = ProviderQuotaError(
                        _("err_overage_budget_exhausted_runtime")
                        if pid in _budget.OVERAGE_PROVIDERS and not _budget.is_paid(pid)
                        else _("err_budget_exhausted_runtime")
                    )
                    refused.budget_refused = True  # 这一笔没有发出去；之前几笔照旧记账
                    raise refused
                held[0] += 1
            elif held[0] > 0:
                held[0] -= 1
                _budget.release(pid, cfg)

        def _settle(err: ProviderError, typed: bool = True) -> ProviderError:
            """一笔请求失败之后的结算。

            ``typed``：类别来自接口抛出的类型化错误或 HTTP 状态码（可信），
            而不是按报错文字猜的。预算拦下的是本来就没发出去的那一笔，
            不影响同一次尝试里之前已经发出的请求。
            """
            if typed and isinstance(err, _REJECTED_BY_SERVER) and not getattr(err, "budget_refused", False):
                for _index in range(held[0]):
                    _budget.release(pid, cfg)
                held[0] = 0
            # 计费请求已发出 → 禁止 orchestrator 重试，避免重复扣费：付费接口
            # 的 POST 一旦发送，客户端超时/5xx/图片下载失败都无法确认服务端
            # 是否已经生成并计费。限速（429）表示请求被拒收，保持可重试
            if was_billed() and err.retryable and not isinstance(err, ProviderRateLimitError):
                err.retryable = False
            return err

        set_billing_hook(_billing)
        try:
            try:
                return fn(prompt, width, height, seed, cfg, _safe_log)
            except DeadlineExceeded:
                # 任务截止时间：不是接口的失败，原样交给编排层收尾
                raise
            except (ProviderError, GenerationCancelled) as exc:
                # Already domain errors, don't re-wrap. 但仍需按计费状态
                # 关闭重试（provider 内联重试/超时标记后抛出的瞬态错误）。
                if isinstance(exc, ProviderError):
                    _scrub_message(exc, secrets)
                    _settle(exc)
                    # 到点之后才浮上来的可重试失败（接口自己吞掉了截止异常，
                    # 改报「轮询超时」之类）是截止时间造成的，同样不算接口失败
                    if exc.retryable and _past_deadline():
                        raise DeadlineExceeded("Job deadline reached") from exc
                raise
            except requests.HTTPError as exc:
                status = getattr(exc.response, "status_code", None) or 0
                detail = safe_error_text(exc.response) if exc.response is not None else ""
                raise _settle(classify_http_error(status, redact_secrets(detail, secrets))) from exc
            except (requests.Timeout, requests.ConnectionError) as exc:
                # 请求超时已被压到任务截止时间（_net._JobAwareSession）：
                # 到点即是收尾，不是接口慢；这一笔可能已被受理，预占保持
                if _past_deadline():
                    raise DeadlineExceeded("Job deadline reached") from exc
                detail = redact_secrets(f"{type(exc).__name__}: {exc}", secrets)
                raise _settle(ProviderTransientError(detail)) from exc
            except Exception as exc:
                raise _settle(_classify_by_message(redact_secrets(str(exc), secrets)), typed=False) from exc
        finally:
            set_billing_hook(None)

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

    # Nano Banana Pro 一律按付费口径：免费档 Gemini 的下拉里选了 Pro 时，
    # gemini 在派发前解析为付费档入口——预算预占、兜底链的 opt-in 判断与
    # 历史展示串都跟着走付费档（见 router.dispatch_provider_id）
    order = _dispatch_order(list(DEFAULT_ORDER if provider_order is None else provider_order), cfg)

    from services.providers import (
        FREE_PROVIDERS,
        IMG2IMG_PROVIDERS,
        MULTI_KEY_PROVIDERS,
        OPTIONAL_KEY_PROVIDERS,
        PROVIDER_KEYS,
    )

    # 未指定顺序时走默认免费链：其中被解析成付费档入口的 Gemini 只在用户
    # 允许自动模式调用付费接口、且付费预算未用尽时保留
    if provider_order is None:
        _paid_ok = bool(cfg.get("paid_auto_opt_in")) and not _budget.over_budget(cfg)
        order = [name for name in order if name in FREE_PROVIDERS or _paid_ok]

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
    # 免费档选了 Pro 的 Gemini 在这里同样按付费接口处理，不会以免费档的
    # 身份被追加进兜底链。
    for raw_name, fn in ALL_PROVIDERS.items():
        name = dispatch_provider_id(raw_name, cfg)
        if name != raw_name:
            fn = ALL_PROVIDERS.get(name)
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
        # PAY-001: 这一笔的估算消耗在请求发出之前已经预占（见 _wrap_provider_fn），
        # 这里只取今日累计写日志，不再记第二次
        try:
            total = _budget.bucket_total(used, cfg)
            if _budget.is_paid(used):
                limit = _budget.daily_budget(cfg)
                if total and limit > 0:
                    log_to_file(
                        f"💰 付费消耗估算 +${_budget.estimate_cost(used):.2f} （今日 ${total:.2f} / ${limit:.2f}）"
                    )
            elif used in _budget.OVERAGE_PROVIDERS:
                limit = _budget.overage_daily_budget(cfg)
                if total and limit > 0:
                    log_to_file(
                        f"🆓 免费档超额估算 +${_budget.estimate_cost(used):.2f} （今日 ${total:.2f} / ${limit:.2f}）"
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
