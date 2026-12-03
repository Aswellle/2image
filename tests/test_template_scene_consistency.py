"""提示词模板与智能路由场景映射的一致性护栏。"""

from __future__ import annotations

import re

from services.generation.scenes import TEMPLATE_SCENE
from services.prompt_assistant import TEMPLATES

_KNOWN_PLACEHOLDERS = {"subject", "prop_hint"}


def test_every_template_has_a_scene_mapping():
    """模板新增后若忘记登记场景，自动路由会退回关键词推断。"""
    assert set(TEMPLATES) == set(TEMPLATE_SCENE)


def test_template_placeholders_are_supported():
    """apply_template 只替换 subject / prop_hint，未知占位符会原样泄漏。"""
    for template_id, template in TEMPLATES.items():
        placeholders = set(re.findall(r"\{(\w+)\}", template.get("positive_template", "")))
        assert placeholders <= _KNOWN_PLACEHOLDERS, f"{template_id}: {sorted(placeholders - _KNOWN_PLACEHOLDERS)}"
