"""
services/application/generation_controller.py — Generation orchestrator
─────────────────────────────────────────────────────────────────────────
Extracts single-image and variant generation flow from App._gen()
to slim down the main window class.
"""

from __future__ import annotations

import random
import threading
from tkinter import messagebox

from config.i18n import _
from config.settings import parse_size
from data.repository import add_entry
from services.generation.cancellation import CancellationToken
from services.generation.errors import DeadlineExceeded, GenerationCancelled
from services.image_service import generate_image, save_image_file
from services.providers import IMG2IMG_PROVIDERS, display_name_for, provider_id_for
from services.generation import scenes
from services.generation.router import dispatch_provider_id, get_provider_order
from services.translation import needs_translation, translate_to_en

MAX_PROMPT_CHARS = 2000


class GenerationController:
    """Orchestrates single-image and variant generation workflows."""

    def __init__(self, app) -> None:
        self.app = app
        self.root = app.root
        self._cancel_token: CancellationToken | None = None
        self._running = False

    def _auto_order(self, prompt: str, content, require_img2img: bool = False) -> list:
        """计算「自动」顺序并记录场景与优先级，便于用户理解路由结果。"""
        template_id = getattr(content, "_last_template_id", "") or ""
        order = get_provider_order(
            prompt,
            self.app.cfg,
            template_id=template_id,
            require_img2img=require_img2img,
        )
        scene = scenes.scene_for_template(template_id) or scenes.detect_scene(prompt)
        names = " > ".join(display_name_for(pid) for pid in order[:4])
        suffix = " …" if len(order) > 4 else ""
        self.app._log(f"🧭 智能路由 [{scene or 'default'}]：{names or '无可用接口'}{suffix}")
        return order

    def generate_or_cancel(self, event=None) -> None:
        """主生成按钮统一入口：空闲时启动生成，运行中变为取消。

        按钮的 command 常驻本方法，状态切换只改文案/可用性，
        避免多出口（成功/失败/取消）各自恢复 command 造成漂移。
        """
        if self._running:
            self.cancel_generation()
        else:
            self.generate(event)

    def generate(self, event=None) -> None:
        """Start single-image generation."""
        if self._running:
            # 在飞防重：Ctrl+R / 重新生成按钮不会并发派生第二个 worker
            return
        if getattr(self.app.content._batch_panel, "_running", False):
            # 批量变体在飞：再起单图会并发争用预览/历史与 _batch_params
            messagebox.showwarning(_("dlg_tip"), _("dlg_task_busy_body"), parent=self.app.root)
            return
        content = self.app.content
        prompt = content.pt.get("1.0", "end").strip()

        if len(prompt) > MAX_PROMPT_CHARS:
            self.app._st(_("status_prompt_too_long", cur=len(prompt), max=MAX_PROMPT_CHARS), "hl")
            return
        if not prompt:
            messagebox.showwarning(_("dlg_tip"), _("dlg_empty_prompt"), parent=self.app.root)
            return

        psel = content.pv.get()
        if psel.startswith("───"):
            messagebox.showinfo(_("dlg_tip"), _("dlg_pick_specific_provider"), parent=self.app.root)
            return
        # 下拉框展示 display name，路由/派发需要 stable id（免费档 Gemini 选了
        # Nano Banana Pro 时解析为付费档入口，预检与派发都按付费接口处理）
        psel_id = dispatch_provider_id(provider_id_for(psel), self.app.cfg)

        # Check if provider needs API key + budget guard（单图/变体共用）
        if not self._precheck_provider(psel):
            return

        # 在点击瞬间快照生成模式与参考图：worker 启动前用户可能已切换
        # 模式/清除参考图，若 worker 再读控件会拿到与前置校验不一致的状态。
        mode = getattr(content, "_gen_mode", "t2i")
        ref_image = getattr(content, "_ref_image", None) if mode == "i2i" else None
        strength = 0.6
        if mode == "i2i":
            strength_var = getattr(content, "_ref_strength", None)
            strength = strength_var.get() if strength_var is not None else 0.6

        # i2i 缺参考图此刻即可判定：不等工作线程，避免闪一轮生成态再报错
        if mode == "i2i" and ref_image is None:
            self.app._st(_("err_i2i_need_ref"), "err")
            return

        # 显式选择的接口若不支持参考图，直接拦下（正常下拉已过滤，
        # 这里防御旧配置/程序化调用把参考图静默丢弃）。
        if mode == "i2i" and psel != _("provider_auto") and psel_id not in IMG2IMG_PROVIDERS:
            self.app._st(_("err_i2i_provider_unsupported"), "err")
            return

        sz = content.szv.get()
        size = parse_size(sz)
        if size is None:
            # 只读下拉正常不会给出非法值；防御手改配置/程序化设值
            self.app._st(_("err_invalid_size", size=sz), "err")
            return
        w, h = size

        if psel == _("provider_auto"):
            porder = self._auto_order(prompt, content, require_img2img=(mode == "i2i"))
            if not porder:
                # 只有「路由结果为空」才建议配置免费 Key：已配置付费/商业
                # 接口的用户不应被这个弹窗打断。
                if not self.app.cfg.get("sf_key", "").strip() and not self.app.cfg.get("hf_token", "").strip():
                    if messagebox.askyesno(
                        _("dlg_suggest_free_key_title"), _("dlg_suggest_free_key_body"), parent=self.app.root
                    ):
                        self.app._open_wizard()
                        return
                if mode == "i2i":
                    # 路由已按 key/预算/能力过滤完：空列表就是「没有可用的
                    # 图生图接口」，提前提示而不是让 worker 跑一轮再报通用失败。
                    self.app._st(_("i2i_no_available_body"), "err")
                    return
                self.app._st(_("err_no_available_providers"), "err")
                return
        else:
            porder = [psel_id]

        self.app._batch_total = 1
        self.app._batch_done = 0
        params = {
            "prompt": prompt,
            "translated": "",
            "w": w,
            "h": h,
            "porder": porder,
            "cfg": self.app.cfg,
        }
        self.app._batch_params = params

        # Update UI state：主按钮转为"取消生成"（保持可点，经 generate_or_cancel 调度）
        content.gb.config(state="normal", text=_("btn_cancel_generation"))
        content.pb.start(10)  # 进度条常驻占位，仅启停不撤换
        self.app._st(_("status_translating"), "warn")
        content._prev_cv.delete("prev")
        content._prev_item = None
        content._prev_cv.update_idletasks()
        cw = content._prev_cv.winfo_width() or 600
        ch = content._prev_cv.winfo_height() or 400
        content._prev_cv.itemconfig(content._prev_ph, text=_("status_generating"))
        content._prev_cv.coords(content._prev_ph, cw // 2, ch // 2)
        self.app._log(f"── 开始: {prompt[:60]} ──")
        content._nb.select(0)

        # Create cancellation token for this generation job
        self._cancel_token = CancellationToken()
        self._running = True

        # Start generation thread
        threading.Thread(
            target=self._run_generation,
            args=(prompt, w, h, porder, self._cancel_token, mode, ref_image, strength, params),
            daemon=True,
        ).start()

    def cancel_generation(self) -> None:
        """Cancel the currently running generation, if any."""
        if self._cancel_token is not None:
            self._cancel_token.cancel()

    def _precheck_provider(self, psel: str) -> bool:
        """生成前置检查：Key 配置 + 付费日预算（单图与变体共用）。"""
        if not self._check_provider_key(psel):
            return False
        # PAY-001: 显式选择付费接口时，日预算用尽则阻断（免费接口不受限）
        from services.providers import resolve_provider_id
        from services.generation import budget

        cfg = self.app.cfg
        # 免费档 Gemini 选了 Nano Banana Pro 时按付费接口预检（付费日预算）
        pid = dispatch_provider_id(resolve_provider_id(psel), cfg)
        if pid and budget.is_paid(pid) and budget.over_budget(cfg):
            limit = budget.daily_budget(cfg)
            messagebox.showwarning(
                _("dlg_budget_exhausted_title"),
                _(
                    "dlg_budget_exhausted_body",
                    spent=f"${budget.spent_today(cfg):.2f}",
                    limit=f"${limit:.2f}",
                    provider=psel,
                ),
                parent=self.app.root,
            )
            return False
        if pid and pid in budget.OVERAGE_PROVIDERS and budget.over_overage_budget(cfg):
            limit = budget.overage_daily_budget(cfg)
            messagebox.showwarning(
                _("dlg_overage_budget_exhausted_title"),
                _(
                    "dlg_overage_budget_exhausted_body",
                    spent=f"${budget.spent_today_overage(cfg):.2f}",
                    limit=f"${limit:.2f}",
                    provider=psel,
                ),
                parent=self.app.root,
            )
            return False
        return True

    def _check_provider_key(self, psel: str) -> bool:
        """Check if selected provider has required API key configured.

        Registry-driven（ROUTE-001）: resolve display name → stable id →
        config key，新供应商自动纳入检查，无需在此维护硬编码名单。
        """
        from services.providers import (
            ALL_PROVIDERS,
            FREE_PROVIDERS,
            MULTI_KEY_PROVIDERS,
            OPTIONAL_KEY_PROVIDERS,
            PROVIDER_KEYS,
            resolve_provider_id,
        )

        pid = resolve_provider_id(psel)
        if pid is None or pid not in ALL_PROVIDERS:
            return True  # 自动模式 / 未知接口 — 交给运行时处理

        # 多键接口（如 Cloudflare 双凭证）：要求全部凭证就绪
        required_keys = MULTI_KEY_PROVIDERS.get(pid)
        if required_keys:
            if all(str(self.app.cfg.get(k, "") or "").strip() for k in required_keys):
                return True
            is_paid = pid not in FREE_PROVIDERS
            wizard_fn = self.app._open_paid_wizard if is_paid else self.app._open_wizard
            if messagebox.askyesno(
                _("dlg_need_config_title"),
                _("dlg_need_keys_body", provider=psel, keys="、".join(required_keys)),
                parent=self.app.root,
            ):
                wizard_fn()
            return False

        key_name = PROVIDER_KEYS.get(pid)
        if not key_name or pid in OPTIONAL_KEY_PROVIDERS:
            return True
        if str(self.app.cfg.get(key_name, "") or "").strip():
            return True

        # 缺 Key → 引导配置（付费接口走付费向导）
        is_paid = pid not in FREE_PROVIDERS
        wizard_fn = self.app._open_paid_wizard if is_paid else self.app._open_wizard
        if messagebox.askyesno(_("dlg_need_config_title"), _("dlg_need_key_body", provider=psel), parent=self.app.root):
            wizard_fn()
        return False

    def _run_generation(
        self,
        prompt: str,
        w: int,
        h: int,
        porder: list,
        token: CancellationToken | None = None,
        mode: str = "t2i",
        ref_image: bytes | None = None,
        strength: float = 0.6,
        params: dict | None = None,
    ) -> None:
        """Background generation worker.

        mode / ref_image / strength are snapshotted at click time; the
        worker never re-reads widgets that the user may have changed.
        """
        seed = random.randint(0, 2_147_483_647)
        translated = prompt
        # 使用点击时的配置快照：向导保存会替换 App.cfg，不能让它影响
        # 已在飞的这一笔生成（尤其是 Key/预算/付费 opt-in）。
        cfg = params["cfg"] if isinstance(params, dict) and "cfg" in params else self.app.cfg

        try:
            # 翻译也纳入取消保护：限流等待期间取消会抛 GenerationCancelled，
            # 若在 try 之外会逃逸工作线程导致界面永久停留在“生成中”
            if needs_translation(prompt):
                self.root.after(0, lambda: self.app._st(_("status_translating"), "warn"))
                translated = translate_to_en(prompt, log_cb=self.app._log, token=token)
                # 只更新本次任务自己的参数快照：批量任务可能已替换
                # app._batch_params，回写共享属性会串写另一任务的翻译结果。
                if isinstance(params, dict):
                    params["translated"] = translated

            if mode != "i2i":
                ref_image = None
            elif ref_image is None:
                # 防御程序化调用绕过 UI 前置检查：绝不静默退化成文生图
                self.root.after(0, lambda: self.app._err("i2i: no reference image", friendly=_("err_i2i_need_ref")))
                return

            data, used = generate_image(
                translated,
                w,
                h,
                seed,
                cfg,
                provider_order=porder,
                status_cb=self._make_status_cb(),
                log_cb=self.app._log,
                ref_image=ref_image,
                strength=strength,
                token=token,
            )

            # 取消是协作式的：请求可能在取消生效前就已经完成（付费接口
            # 此刻已经计费）。结果照常保存，不让已生成的图片白白丢弃，
            # 但要把「取消前来不及中断」如实告诉界面，不冒充一次正常成功。
            after_cancel = token is not None and token.is_cancelled()
            path = save_image_file(data, prompt, seed=seed, provider=used, translated=translated, size=f"{w}x{h}")
            add_entry(prompt, translated, path, used)
            self.root.after(0, lambda: self.app._ok(data, path, used, after_cancel=after_cancel))
        except GenerationCancelled:
            self.root.after(0, self.app._cancelled)
        except DeadlineExceeded as ex:
            err_msg = str(ex)
            # friendly 直供，绕开 _err 的子串归类，保留超时细节
            self.root.after(0, lambda: self.app._err(err_msg, friendly=_("err_timeout_detail", detail=err_msg)))
        except Exception as ex:
            # 传异常对象本身：ProviderError 家族在 _err 按 code 取文案
            self.root.after(0, lambda e=ex: self.app._err(e))
        finally:
            self._running = False

    # 编排器状态回调：转发到状态栏。
    # 此前给消息加 `[k/N]` 前缀，k 是尝试次数、N 是初始候选接口数，两者
    # 口径不同——单接口重试会显示 [3/1]，兜底链追加的接口又不在分母里。
    # 编排器的消息本身已带接口名与该接口的尝试序号。
    def _make_status_cb(self):

        def cb(msg: str) -> None:
            self.root.after(0, lambda: self.app._st(msg, "warn"))

        return cb

    def generate_variants(self) -> None:
        """Start variant batch generation."""
        content = self.app.content

        if self._running:
            # 单图在飞：批量变体会并发争用预览/历史与参数快照
            messagebox.showwarning(_("dlg_tip"), _("dlg_task_busy_body"), parent=self.app.root)
            return

        if getattr(content, "_gen_mode", "t2i") == "i2i":
            messagebox.showwarning(_("dlg_tip"), _("dlg_batch_no_img2img"), parent=self.app.root)
            return

        prompt = content.pt.get("1.0", "end").strip()
        if not prompt:
            messagebox.showwarning(_("dlg_tip"), _("dlg_empty_prompt"), parent=self.app.root)
            return
        if len(prompt) > MAX_PROMPT_CHARS:
            self.app._st(_("status_prompt_too_long", cur=len(prompt), max=MAX_PROMPT_CHARS), "hl")
            return

        psel = content.pv.get()
        if psel.startswith("───"):
            messagebox.showinfo(_("dlg_tip"), _("dlg_pick_specific_provider"), parent=self.app.root)
            return
        psel_id = dispatch_provider_id(provider_id_for(psel), self.app.cfg)

        # 变体与单图共用 Key + 预算前置检查，防止批量路径绕过付费阻断
        if not self._precheck_provider(psel):
            return

        n = max(1, min(6, content.variant_n_var.get()))
        sz = content.szv.get()
        size = parse_size(sz)
        if size is None:
            self.app._st(_("err_invalid_size", size=sz), "err")
            return
        w, h = size

        if psel == _("provider_auto"):
            porder = self._auto_order(prompt, content)
            if not porder:
                self.app._st(_("err_no_available_providers"), "err")
                return
        else:
            porder = [psel_id]

        self.app._batch_params = {
            "prompt": prompt,
            "translated": "",
            "w": w,
            "h": h,
            "porder": porder,
            "cfg": self.app.cfg,
        }
        content._nb.select(1)

        content._batch_panel.start_batch(
            n=n,
            params=self.app._batch_params,
            translate_fn=lambda p, cfg, log_cb, token=None: translate_to_en(p, log_cb=log_cb, token=token),
            generate_fn=generate_image,
            save_fn=save_image_file,
            log_fn=self.app._log,
            on_keep_fn=self.app._on_variant_kept,
        )
        self.app._st(_("status_batch_start", n=n), "warn")
        self.app._log(f"🎲 变体生成 n={n} size={sz}")
