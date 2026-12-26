"""
services/providers/dashscope_qwen.py — 阿里云百炼 通义万相（文生图）
认证: Header Authorization: Bearer <sk-key>（北京地域）
同步: POST https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation
      wan2.7-image / wan2.7-image-pro / wan2.6-t2i：一次请求直接返回图片 URL
异步: POST https://dashscope.aliyuncs.com/api/v1/services/aigc/text2image/image-synthesis
      GET  https://dashscope.aliyuncs.com/api/v1/tasks/{task_id}
      仅 wan2.5-t2i-preview：提交后拿 task_id，轮询 task_status 直到
      SUCCEEDED / FAILED

2026-12-26 对照百炼官方文档（万相 2.7 API 参考、文生图 V2 API 参考、模型页与价格页）：
  · wan2.7-image 与 wan2.7-image-pro 是最新一代，默认 wan2.7-image；两者只走
    同步协议
  · size 四款模型都可按 "宽*高" 给自由尺寸，只需落在各自的约束内（见
    _SIZE_RULES），不必从官方推荐档里挑——请求的宽高比得以保留（官方示例
    768*2700、1488*704、2985*1405 都不是 16 的倍数，不要求对齐）
  · n：wan2.6 与 wan2.5 默认 4 张且按张计费，必须显式送 1；wan2.7 默认 1
  · prompt_extend 只在 wan2.6 / wan2.5 的参数表里，默认开启，官方标注改写后的
    提示词可能触发 IPInfringement / DataInspection 误报——这两款关闭；
    wan2.7 的参数表没有该项，不下发
  · wan2.7 的思考模式 thinking_mode 默认开启（出图质量更好、耗时更长），
    不下发，沿用官方默认
  · 免费额度：仅北京地域，wan2.7 两款各 50 张（自开通百炼或模型发布之日起
    90 天内，以较晚者为准）；wan2.6-t2i 与 wan2.5-t2i-preview 所有地域均无
  · 官方建议迁移到业务空间专属域名（{WorkspaceId}.cn-beijing.maas.aliyuncs.com），
    并注明现有域名仍可正常使用；专属域名需要业务空间 ID，与本应用「只填
    一个 Key」的配置模式不匹配，继续走公共域名
  · 图片 URL 仅 24 小时有效，拿到后立即下载
  · wan2.7 还支持图像编辑 / 多图参考（图生图），本模块目前只接文生图
"""

import math
import threading
import time
from typing import Callable, Tuple

import requests

from config.model_catalog import (
    DASHSCOPE_DEFAULT,
    DASHSCOPE_MODELS,
    DASHSCOPE_WAN25,
    DASHSCOPE_WAN26,
    DASHSCOPE_WAN27,
    DASHSCOPE_WAN27_PRO,
)
from services.generation.errors import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderInvalidResponseError,
    ProviderTransientError,
    classify_http_error,
)
from services.providers._net import (
    get_session as _get_session,
    mark_billed,
    safe_error_text as _safe_error_text,
    safe_get_image as _safe_get_image,
    wait_before_retry as _wait,
)

PROVIDER_INFO = {
    "id": "dashscope_qwen",
    "name": "通义万相 (阿里云免费额度)",
    "category": "free",
    "config_key": "dashscope_key",
}


_LOCK = threading.Lock()
_LAST_DONE = [0.0]
_MIN_INTV = 2.0

# 各模型的尺寸约束：(总像素下限的等面积边长, 总像素上限的等面积边长, 宽高比上限)
#   wan2.7-image        [768*768, 2048*2048]，宽高比 [1:8, 8:1]
#   wan2.7-image-pro    [768*768, 4096*4096]（文生图），宽高比 [1:8, 8:1]
#   wan2.6-t2i          [1280*1280, 1440*1440]，宽高比 [1:4, 4:1]
#   wan2.5-t2i-preview  同 2.6
_SIZE_RULES: dict[str, tuple[int, int, float]] = {
    DASHSCOPE_WAN27: (768, 2048, 8.0),
    DASHSCOPE_WAN27_PRO: (768, 4096, 8.0),
    DASHSCOPE_WAN26: (1280, 1440, 4.0),
    DASHSCOPE_WAN25: (1280, 1440, 4.0),
}

# 走旧异步协议（提交 + 轮询）的模型；其余都走同步端点
_ASYNC_MODELS = frozenset({DASHSCOPE_WAN25})

# 官方模型名带 -preview 后缀：存量配置里的旧写法映射过去
_LEGACY_MODELS = {"wan2.5-t2i": DASHSCOPE_WAN25}

# 旧异步协议端点（仅 wan2.5-t2i-preview）
# （help.aliyun.com/zh/model-studio/text-to-image-v2-api-reference）。
# wanx2.1 系列已列入阿里云「停止新购及服务下线」公告，已退役。
_SUBMIT_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/text2image/image-synthesis"
_TASK_URL = "https://dashscope.aliyuncs.com/api/v1/tasks/{task_id}"
# 同步端点（wan2.7 / wan2.6；公共网关，纯 API Key，与 qwen-vl 系 multimodal 同路径）
_SYNC_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"

_TIMEOUT = 30
_SYNC_TIMEOUT = 120
_MAX_POLL = 30
_POLL_INTERVAL = 8


def _fit_size(model: str, w: int, h: int) -> str:
    """按 "宽*高" 给出该模型约束内的自由尺寸，并保持请求的宽高比。

    宽高比越界时压缩长边；总像素超上限时等比缩小（向下取整，不会超出
    上限），不足下限时等比放大（向上取整，不会低于下限）。
    """
    min_side, max_side, max_ratio = _SIZE_RULES[model]
    w, h = max(1, int(w)), max(1, int(h))
    short, long_ = min(w, h), max(w, h)
    if long_ > short * max_ratio:
        long_ = int(short * max_ratio)
        w, h = (long_, short) if w >= h else (short, long_)
    min_area, max_area = min_side * min_side, max_side * max_side
    area = w * h
    if area > max_area:
        scale = (max_area / area) ** 0.5
        w, h = max(1, int(w * scale)), max(1, int(h * scale))
    elif area < min_area:
        scale = (min_area / area) ** 0.5
        w, h = math.ceil(w * scale), math.ceil(h * scale)
    return f"{w}*{h}"


def _norm_model(model: str, log: Callable) -> str:
    """模型选择：cfg["dashscope_model"] 由免费向导的只读下拉写入。

    旧写法映射到官方 ID；目录外值（已退役的 wan2.1 系等）归一化到当前
    默认并记日志，避免拿已下线模型撞「模型不存在」；空值回落目录默认。
    """
    model = (model or "").strip()
    if not model:
        return DASHSCOPE_DEFAULT
    if model in _LEGACY_MODELS:
        log(f"[万相] 模型 {model!r} 为旧写法，已映射到官方 ID {_LEGACY_MODELS[model]}")
        return _LEGACY_MODELS[model]
    if model not in DASHSCOPE_MODELS:
        log(f"[万相] 模型 {model!r} 不在目录，已归一化到默认 {DASHSCOPE_DEFAULT}")
        model = DASHSCOPE_DEFAULT
    return model


def try_dashscope_qwen(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("dashscope_key", "").strip()
    if not key:
        raise ProviderConfigError("需要阿里云 DashScope API Key！注册：https://dashscope.console.aliyun.com/")

    model = _norm_model(cfg.get("dashscope_model", ""), log)
    if model in _ASYNC_MODELS:
        return _generate_async(model, prompt, w, h, seed, key, cfg, log)
    return _generate_sync(model, prompt, w, h, seed, key, log)


def _generate_async(
    model: str, prompt: str, w: int, h: int, seed: int, key: str, cfg: dict, log: Callable
) -> Tuple[bytes, str]:
    """wan2.5-t2i-preview：旧异步协议（提交 + 轮询），任务通常 1~2 分钟。"""
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "X-DashScope-Async": "enable",
    }
    payload = {
        "model": model,
        "input": {"prompt": prompt},
        "parameters": {
            "size": _fit_size(model, w, h),
            "n": 1,  # 官方默认 4 张且按张计费
            "seed": seed % 2_147_483_647,
            "watermark": False,
            "prompt_extend": False,  # 默认开启；改写可能触发审核误报
        },
    }

    with _LOCK:
        gap = time.time() - _LAST_DONE[0]
        if gap < _MIN_INTV:
            time.sleep(_MIN_INTV - gap)
        # 提交即可能消耗额度/计费：提交后的失败不得整笔重试
        mark_billed()
        try:
            resp = _get_session().post(_SUBMIT_URL, headers=headers, json=payload, timeout=_TIMEOUT)
        except requests.exceptions.ConnectionError as e:
            _LAST_DONE[0] = time.time()
            raise ProviderTransientError(f"无法连接 DashScope: {e}")
        _LAST_DONE[0] = time.time()

    log(f"► 通义万相 {model}  提交任务  状态:{resp.status_code}")
    if resp.status_code == 401:
        raise ProviderAuthError("DashScope API Key 无效")
    if resp.status_code != 200:
        raise classify_http_error(resp.status_code, f"DashScope 提交失败 {resp.status_code}: {_safe_error_text(resp)}")

    task_id = resp.json().get("output", {}).get("task_id", "")
    if not task_id:
        raise ProviderInvalidResponseError(f"DashScope 响应中无 task_id：{resp.json()}")

    log(f"  任务 ID: {task_id}，开始轮询…")
    for i in range(_MAX_POLL):
        _wait(_POLL_INTERVAL, cfg)
        # 任务已在服务端运行：单次轮询的网络抖动不能让整笔任务作废
        try:
            poll_resp = _get_session().get(
                _TASK_URL.format(task_id=task_id),
                headers={"Authorization": f"Bearer {key}"},
                timeout=_TIMEOUT,
            )
            if poll_resp.status_code != 200:
                log(f"    轮询 {i + 1}/{_MAX_POLL} 状态异常 {poll_resp.status_code}，继续等待…")
                continue
            output = poll_resp.json().get("output", {})
        except (requests.RequestException, ValueError, AttributeError) as exc:
            log(f"    轮询 {i + 1}/{_MAX_POLL} 请求异常，继续等待: {exc}")
            continue
        if not isinstance(output, dict):
            log(f"    轮询 {i + 1}/{_MAX_POLL} 响应格式异常，继续等待…")
            continue
        status = output.get("task_status", "")
        log(f"    轮询 {i + 1}/{_MAX_POLL}：{status}")

        if status == "SUCCEEDED":
            results = output.get("results", [])
            if not results or not results[0].get("url"):
                raise ProviderInvalidResponseError(f"DashScope 任务成功但无图片 URL：{output}")
            img_url = results[0].get("url", "")
            log("  下载图片中…")
            data = _safe_get_image(img_url, timeout=60)
            log(f"  ✓ 通义万相 {model} 成功  {len(data) // 1024}KB")
            return data, f"DashScope/{model}"

        if status in ("FAILED", "CANCELED", "UNKNOWN"):
            raise ProviderInvalidResponseError(f"DashScope 任务失败：{output.get('message', status)}")
        # PENDING / RUNNING 继续轮询

    raise ProviderTransientError("DashScope 任务轮询超时（240s），请稍后在控制台查看任务状态")


def _generate_sync(model: str, prompt: str, w: int, h: int, seed: int, key: str, log: Callable) -> Tuple[bytes, str]:
    """wan2.7 / wan2.6 同步协议：multimodal-generation 端点直接返回图片 URL。

    body 用 input.messages 结构（单轮、仅一个 text）。
    """
    size = _fit_size(model, w, h)
    parameters: dict = {"size": size, "n": 1, "watermark": False, "seed": seed % 2_147_483_647}
    if model == DASHSCOPE_WAN26:
        parameters["prompt_extend"] = False  # 默认开启；改写可能触发审核误报
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "input": {"messages": [{"role": "user", "content": [{"text": prompt}]}]},
        "parameters": parameters,
    }

    with _LOCK:
        gap = time.time() - _LAST_DONE[0]
        if gap < _MIN_INTV:
            time.sleep(_MIN_INTV - gap)
        mark_billed()
        try:
            resp = _get_session().post(_SYNC_URL, headers=headers, json=payload, timeout=_SYNC_TIMEOUT)
        except requests.exceptions.ConnectionError as e:
            _LAST_DONE[0] = time.time()
            raise ProviderTransientError(f"无法连接 DashScope: {e}")
        _LAST_DONE[0] = time.time()

    log(f"► 通义万相 {model}  同步生成  尺寸:{size}  状态:{resp.status_code}")
    if resp.status_code == 401:
        raise ProviderAuthError("DashScope API Key 无效")
    if resp.status_code != 200:
        raise classify_http_error(resp.status_code, f"DashScope 生成失败 {resp.status_code}: {_safe_error_text(resp)}")

    # 响应：output.choices[0].message.content[] 内 type=="image" 项带 image URL
    try:
        output = resp.json().get("output", {})
        choices = output.get("choices", [])
        content = choices[0].get("message", {}).get("content", []) if choices else []
        img_url = next((c.get("image") for c in content if c.get("type") == "image" and c.get("image")), "")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        # 远端 JSON 结构不可信：畸形响应按契约归类为 invalid_response
        raise ProviderInvalidResponseError(f"DashScope 同步响应结构异常：{exc}")
    if not img_url:
        raise ProviderInvalidResponseError(f"DashScope 同步响应中无图片 URL：{resp.json()}")
    data = _safe_get_image(img_url, timeout=60)
    log(f"  ✓ 通义万相 {model} 成功  {len(data) // 1024}KB")
    return data, f"DashScope/{model}"
