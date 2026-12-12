"""
services/phrase_library.py  v2
───────────────────────────────
提示词片段库：内置 45 条预设 + 用户自定义词条（持久化到 JSON）

v2 新增：
  PHRASE_DESCRIPTIONS  ── 每条内置词条的中文效果说明
  get_phrase_desc()    ── 按词条查询中文说明，供 phrase_panel 悬浮提示使用
"""

import json
import os
from config.settings import APP_DIR

_CUSTOM_FILE = os.path.join(APP_DIR, "phrase_library.json")
_USAGE_FILE = os.path.join(APP_DIR, "phrase_usage.json")
_DESC_FILE = os.path.join(APP_DIR, "phrase_desc.json")

# ── 内置 45 条预设（7 大分类）─────────────────────────────────
BUILTIN_PHRASES: dict[str, list[str]] = {
    "✨ 画质增强": [
        "masterpiece",
        "best quality",
        "ultra-detailed",
        "8K UHD",
        "HDR",
        "RAW photo",
        "sharp focus",
        "professional photography",
    ],
    "💡 光影效果": [
        "golden hour lighting",
        "volumetric light rays",
        "Rembrandt lighting",
        "neon night lighting",
        "soft natural window light",
        "backlit silhouette",
        "cinematic dramatic lighting",
    ],
    "🎨 艺术风格": [
        "photorealistic",
        "oil painting style",
        "watercolor illustration",
        "anime style",
        "cyberpunk aesthetic",
        "vintage film grain",
        "3D octane render",
    ],
    "📐 构图方式": [
        "rule of thirds",
        "centered symmetrical composition",
        "wide establishing shot",
        "extreme close-up",
        "bird's eye view",
        "low angle worm's eye view",
    ],
    "📷 镜头参数": [
        "85mm portrait lens, f/1.4 bokeh",
        "35mm street photography",
        "24mm wide angle, f/4",
        "macro lens extreme close-up",
        "fisheye 180° distortion",
        "telephoto 200mm compression",
    ],
    "🌙 氛围情绪": [
        "romantic dreamy atmosphere",
        "mysterious dark mood",
        "epic cinematic scale",
        "warm cozy feeling",
        "melancholic solitary tone",
        "cheerful vibrant energy",
    ],
    "👤 人物细节": [
        "smooth porcelain skin",
        "ultra-detailed hair strands",
        "fabric texture detail",
        "expressive detailed eyes",
        "natural minimal makeup",
    ],
}

ALL_CATEGORIES: list[str] = list(BUILTIN_PHRASES.keys())

# 历史卡片「保存为词条」的默认归宿分类（一键收藏，无需选分类）
MY_PHRASES_CATEGORY = "⭐ 我的词条"

# ──────────────────────────────────────────────────────────────
#   词条中文说明字典（用于 phrase_panel 悬浮提示）
#   每条 60～100 字，突出「可见的画面效果」而非学术定义
# ──────────────────────────────────────────────────────────────
PHRASE_DESCRIPTIONS: dict[str, str] = {
    # ─── ✨ 画质增强 ──────────────────────────────────────────
    "masterpiece": (
        "🏆 最高画质总指令。让模型向博物馆级艺术品看齐，"
        "整体精细度与构图美感大幅提升。几乎适用所有场景，"
        "是使用频率最高的质量提升词，建议每次生成都加上。"
    ),
    "best quality": (
        "🌟 「最佳质量」通用提升词。显著减少模糊与瑕疵，"
        "提高细节渲染优先级。常与 masterpiece 搭配使用，"
        "双重强化画面品质，两者叠加效果更明显。"
    ),
    "ultra-detailed": (
        "🔬 「超高细节」。皮肤纹理、布料编织、树叶脉络等"
        "微观细节更加丰富细腻，让图像经得起放大审视。"
        "追求精致感的人像、静物场景的首选提升词。"
    ),
    "8K UHD": (
        "📺 模拟 8K 超高清分辨率画质。画面锐度与信息量大幅"
        "提升，常与 masterpiece 连用进一步强化细节。"
        "适合需要大尺寸展示或印刷输出的图像场景。"
    ),
    "HDR": (
        "🌈 高动态范围（High Dynamic Range）。增强亮部与暗部"
        "层次对比，颜色更饱满鲜艳，对比更强烈。"
        "尤其适合光线复杂的风景与建筑题材，防止过曝失真。"
    ),
    "RAW photo": (
        "📷 模拟相机 RAW 原始格式直出效果。质感真实自然，"
        "无过度后期调色感，还原真实生活质感。"
        "适合纪实摄影风格、强调真实感的人像与街头场景。"
    ),
    "sharp focus": (
        "🎯 「锐利对焦」。主体边缘清晰分明，消除软焦模糊感。"
        "与浅景深（bokeh）配合使用效果最佳：主体锐利，"
        "背景柔化。适合人像特写与产品摄影。"
    ),
    "professional photography": (
        "📸 「专业摄影」级别。照明设计与构图达到商业摄影水准，"
        "整体质感如同杂志大片。"
        "适合需要广告图或时尚写真感的高品质图像。"
    ),
    # ─── 💡 光影效果 ──────────────────────────────────────────
    "golden hour lighting": (
        "🌅 「黄金时段光」。日出后或日落前约一小时的暖橙色"
        "低角度自然光，光线柔和且富有方向感。"
        "是人像与风景摄影最受追捧的自然光效，浪漫氛围感极强。"
    ),
    "volumetric light rays": (
        "✨ 「体积光」（丁达尔效应）。光线穿透烟雾或树叶缝隙"
        "时产生的可见光柱，神圣感与戏剧感强烈。"
        "常见于森林晨光、教堂彩窗光等场景，视觉冲击力极大。"
    ),
    "Rembrandt lighting": (
        "🎨 17世纪荷兰画家的经典布光法。脸颊一侧形成三角形"
        "亮斑，另侧进入阴影，对比鲜明、立体感强。"
        "是肖像摄影与艺术人像的经典用光技法，高级感十足。"
    ),
    "neon night lighting": (
        "🔮 「霓虹夜光」。赛博朋克风的彩色霓虹灯光在人物与"
        "建筑上形成蓝/粉/绿色鲜艳色彩投影，科幻感十足。"
        "适合都市夜景、赛博朋克人像等现代感主题。"
    ),
    "soft natural window light": (
        "🪟 「柔和自然窗光」。从窗口漫射进来的散射光，均匀"
        "无硬阴影，皮肤质感细腻通透。是日系摄影和室内人像"
        "的经典光源，还原生活真实感与亲切感的首选。"
    ),
    "backlit silhouette": (
        "🌇 「逆光剪影」。主体轮廓清晰而内部为暗色，背景产生"
        "光晕（Flare），文艺感与戏剧感十足。"
        "适合落日海边、逆光树林等富有诗意的场景。"
    ),
    "cinematic dramatic lighting": (
        "🎬 「电影级戏剧光效」。强对比的高光与深暗阴影，模拟"
        "好莱坞大片的布光风格，为画面注入强烈视觉张力。"
        "适合英雄、悬疑、史诗等视觉冲击力强的题材。"
    ),
    # ─── 🎨 艺术风格 ──────────────────────────────────────────
    "photorealistic": (
        "📸 「照片级写实」。高度逼真，细节与质感与真实照片"
        "几乎难以区分。适合需要超现实感或以假乱真效果，"
        "是写实人像、产品展示的核心风格词。"
    ),
    "oil painting style": (
        "🖼 「油画风格」。模拟传统油画的厚重笔触感、丰富色层"
        "叠加与古典质感，历史感与艺术感并重。"
        "适合肖像、风景等具有欧洲古典艺术氛围的主题。"
    ),
    "watercolor illustration": (
        "🎨 「水彩插画」。半透明色彩晕染、边缘柔和自然、"
        "隐约纸纹感，风格温柔清新。适合儿童读物封面、"
        "情感类插图与轻松愉快的主题。"
    ),
    "anime style": (
        "✨ 「日本动漫风格」。大眼睛、细腻线条、明快色彩，"
        "适合二次元角色设计、轻小说封面、游戏角色立绘。"
        "注意：与写实词同用会相互冲突，建议单独使用。"
    ),
    "cyberpunk aesthetic": (
        "🤖 「赛博朋克美学」。霓虹灯与黑暗对比、科技感改造"
        "与反乌托邦都市背景。常见于未来都市夜景、"
        "机械义肢人、数字朋克等科幻主题。"
    ),
    "vintage film grain": (
        "📽 「复古胶片颗粒」。模拟上世纪胶卷的噪点感与特有"
        "色调偏移（偏黄绿），营造强烈怀旧感与年代感。"
        "适合复古主题，让图像像珍贵的老照片般充满故事感。"
    ),
    "3D octane render": (
        "💻 「Octane 3D 渲染」。基于物理光线追踪，玻璃折射、"
        "金属高光、皮肤次表面散射效果极为真实细腻。"
        "适合产品可视化、科幻场景与概念设计图。"
    ),
    # ─── 📐 构图方式 ──────────────────────────────────────────
    "rule of thirds": (
        "📐 「三分构图法」。将画面分成九宫格，主体置于交叉点，"
        "视觉平衡而富有动感。摄影最基础也最实用的构图原则，"
        "适合绝大多数场景，让画面自然好看而不显呆板。"
    ),
    "centered symmetrical composition": (
        "⚖ 「中心对称构图」。主体居于正中，左右完全对称，"
        "庄重、权威且视觉冲击力强，极具仪式感。"
        "适合建筑门廊、正面人像、LOGO类图像。"
    ),
    "wide establishing shot": (
        "🌄 「宽景定场镜头」。展示大范围环境与空间比例关系，"
        "赋予画面宏大叙事感与史诗气质。适合奇幻世界、"
        "影视剧开场或自然风光的全景展示。"
    ),
    "extreme close-up": (
        "🔍 「极端特写」。聚焦极小范围（眼球、嘴唇、指尖），"
        "视觉冲击力极强，让观者感受到强烈临近感。"
        "常用于悬疑类或需要强调细节情绪张力的图像。"
    ),
    "bird's eye view": (
        "🐦 「鸟瞰俯视角度」。从正上方向下俯视，展示整体布局"
        "与几何图案，视角独特新颖、构图感强。"
        "适合城市俯瞰、餐食摆拍、大型集会等宏观场景。"
    ),
    "low angle worm's eye view": (
        "🐛 「仰视蚯蚓视角」。从极低处向上仰视，使主体显得"
        "高大雄伟、充满压迫感与力量感。"
        "适合英雄形象塑造、摩天高楼与纪念碑类构图。"
    ),
    # ─── 📷 镜头参数 ──────────────────────────────────────────
    "85mm portrait lens, f/1.4 bokeh": (
        "📸 人像黄金焦段 + 超大光圈。浅景深令背景呈现奶油般"
        "柔化（Bokeh），主体与背景分离感极佳，背景虚化超美。"
        "是专业人像摄影最受欢迎的镜头参数组合。"
    ),
    "35mm street photography": (
        "🚶 35mm 广角小焦段，视角接近人眼自然视野，环境代入"
        "感强。保留人物的同时保留生动的生活场景，真实感强。"
        "适合街头纪实、城市生活类图像。"
    ),
    "24mm wide angle, f/4": (
        "🌐 超广角焦段，视角约 84°，强烈的透视感与夸张的空间"
        "纵深效果。适合风景与建筑摄影，"
        "能最大程度呈现大场景的宏大气势。"
    ),
    "macro lens extreme close-up": (
        "🔬 「微距镜头特写」。将微小物体放大数倍，呈现肉眼"
        "难以察觉的细节（花蕊、昆虫复眼、水滴倒影）。"
        "视觉震撼，科普摄影与微观世界展示必备词。"
    ),
    "fisheye 180° distortion": (
        "🐟 「鱼眼镜头」。180° 超广视角配合强烈球面畸变，"
        "画面四周明显弯曲变形，视觉效果夸张独特。"
        "常见于极限运动第一视角、全景球形摄影与艺术创作。"
    ),
    "telephoto 200mm compression": (
        "🔭 200mm 长焦镜头。前后景在视觉上被「压缩」叠加，"
        "产生背景与前景贴近的空间压缩感。"
        "适合野生动物、远处人像及层叠山峦等远摄场景。"
    ),
    # ─── 🌙 氛围情绪 ──────────────────────────────────────────
    "romantic dreamy atmosphere": (
        "💕 「浪漫梦幻氛围」。柔焦光晕、飘落花瓣、粉紫梦幻"
        "色调，营造甜美爱恋、如梦似幻的温柔感。"
        "适合情侣写真、花语主题、少女风格图像。"
    ),
    "mysterious dark mood": (
        "🌑 「神秘黑暗情绪」。低调暗部、冷蓝黑色调阴影、"
        "隐约若现的轮廓，营造悬疑、哥特风格的神秘压抑感。"
        "适合惊悚、奇幻、哲学主题的图像创作。"
    ),
    "epic cinematic scale": (
        "🎬 「史诗电影尺度」。宏大视野、壮观光效与开阔构图，"
        "给人荡气回肠的叙事感，如同大制作电影海报。"
        "适合奇幻、历史战争、科幻星际等宏大主题图像。"
    ),
    "warm cozy feeling": (
        "🕯 「温暖舒适感」。暖黄橙色调、居家陈设、柔和台灯或"
        "壁炉灯光，传递安全感与慵懒惬意感。"
        "适合生活方式类图像，让人感到放松与归属感。"
    ),
    "melancholic solitary tone": (
        "🌧 「忧郁孤独基调」。冷蓝灰色调、空旷构图、"
        "孤独人物的背影或仰望空旷天空，带有淡淡哀愁。"
        "适合文学艺术类主题图像，诗意的孤独美感。"
    ),
    "cheerful vibrant energy": (
        "☀ 「欢快活力感」。鲜艳高饱和色彩、动态姿势、"
        "阳光明媚的高亮场景，充满青春朝气与正能量。"
        "适合青少年、运动、节日庆典类图像。"
    ),
    # ─── 👤 人物细节 ──────────────────────────────────────────
    "smooth porcelain skin": (
        "✨ 「如瓷器般光滑肌肤」。细腻白皙、几乎无瑕疵的"
        "完美皮肤质感，是美妆广告、时尚写真与商业人像"
        "中使用频率最高的肤质描述词。"
    ),
    "ultra-detailed hair strands": (
        "💇 「超细腻发丝」。每根头发纹理清晰可辨，层次感与"
        "飘动感自然真实，大幅提升整体精致感。"
        "适合需要精细头发表现的人像特写场景。"
    ),
    "fabric texture detail": (
        "👗 「布料纹理细节」。精准还原丝绸光泽、棉麻粗糙感、"
        "皮革纹路或针织网孔等面料质感。"
        "大幅提升服饰画面的真实感与品质感，适合时装类图像。"
    ),
    "expressive detailed eyes": (
        "👁 「富有表情的细节眼睛」。瞳孔纹路、睫毛层次与"
        "高光点清晰细腻，让人物眼神充满情感张力。"
        "是人物「灵魂之窗」最重要的细节词，大幅提升气质。"
    ),
    "natural minimal makeup": (
        "💋 「自然裸妆效果」。轻薄底妆、保留皮肤原有质地，"
        "追求清新素颜感，让人物看起来真实不过度美化。"
        "适合日系或纪实风格的人像，更有亲和力与真实感。"
    ),
}


# ── 用户自定义词条 ────────────────────────────────────────────
def _load_custom() -> dict[str, list[str]]:
    """读取自定义词条；文件损坏时保留 .bak 备份并返回空，绝不静默清库。"""
    try:
        if os.path.exists(_CUSTOM_FILE):
            with open(_CUSTOM_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            # 结构校验：合法 JSON 也可能是 {"分类": "不是列表"} 这类脏数据，
            # 直接返回会让后续 append/遍历在词库面板里抛异常。
            if isinstance(data, dict) and all(
                isinstance(k, str) and isinstance(v, list) and all(isinstance(x, str) for x in v)
                for k, v in data.items()
            ):
                return data
            raise ValueError("invalid custom phrase library structure")
    except Exception:
        try:
            backup = _CUSTOM_FILE + ".corrupt.bak"
            if os.path.exists(_CUSTOM_FILE):
                import shutil

                shutil.copy2(_CUSTOM_FILE, backup)
        except Exception:
            pass
    return {}


def _save_custom(data: dict) -> None:
    """原子写入自定义词条（temp + os.replace），防止断电/崩溃损坏词库。"""
    import tempfile

    os.makedirs(os.path.dirname(_CUSTOM_FILE), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(_CUSTOM_FILE), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _CUSTOM_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def get_all_phrases() -> dict[str, list[str]]:
    """合并内置 + 用户自定义，返回完整词库。"""
    merged = {k: list(v) for k, v in BUILTIN_PHRASES.items()}
    custom = _load_custom()
    for cat, phrases in custom.items():
        if cat in merged:
            for p in phrases:
                if p not in merged[cat]:
                    merged[cat].append(p)
        else:
            merged[cat] = list(phrases)
    return merged


def _load_usage() -> dict[str, int]:
    """读取词条使用计数；文件损坏时返回空（计数是体验优化，宁可归零）。"""
    try:
        if os.path.exists(_USAGE_FILE):
            with open(_USAGE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {k: int(v) for k, v in data.items() if isinstance(v, (int, float)) and v > 0}
    except Exception:
        pass
    return {}


def _save_usage(data: dict[str, int]) -> None:
    """原子写入使用计数（与词库同款 temp + os.replace）。"""
    import tempfile

    os.makedirs(os.path.dirname(_USAGE_FILE), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(_USAGE_FILE), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _USAGE_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def record_phrase_use(phrase: str) -> None:
    """词条被追加到输入框时计数 +1（低频操作，直接落盘）。"""
    clean = phrase.strip()
    if not clean:
        return
    usage = _load_usage()
    usage[clean] = usage.get(clean, 0) + 1
    _save_usage(usage)


def get_phrase_usage() -> dict[str, int]:
    """词条 → 使用次数（面板按频次降序稳定排序用）。"""
    return _load_usage()


# ══════════════════════════════════════════════════════════════
#   分类稳定 ID 与双语展示（DATA-I18N-001）
# ══════════════════════════════════════════════════════════════
# 词库以中文分类名为持久化键（自定义词库 JSON 引用它），
# 词条内容本就是英文生图提示词；翻译面 = 分类展示名 + 词条说明。
PHRASE_CATEGORY_IDS: dict[str, str] = {
    "✨ 画质增强": "quality",
    "💡 光影效果": "lighting",
    "🎨 艺术风格": "style",
    "📐 构图方式": "composition",
    "📷 镜头参数": "camera",
    "🌙 氛围情绪": "mood",
    "👤 人物细节": "people",
    MY_PHRASES_CATEGORY: "my_phrases",
}

PHRASE_DESCRIPTIONS_EN: dict[str, str] = {
    "masterpiece": (
        "🏆 The master quality switch. Pushes the model toward museum-grade "
        "artistry — overall refinement and composition improve dramatically. "
        "Works in almost every scene; the most-used quality booster, worth adding every time."
    ),
    "best quality": (
        "🌟 Generic quality lift. Cuts blur and artifacts noticeably and raises "
        "detail-rendering priority. Pairs with masterpiece for a compounding effect."
    ),
    "ultra-detailed": (
        "🔬 Ultra detail. Skin pores, fabric weave, leaf veins — micro detail gets "
        "far richer and survives zooming-in. First pick for refined portraits and still life."
    ),
    "8K UHD": (
        "📺 Simulates 8K ultra-HD sharpness. Raises acuity and information density; "
        "stacks well with masterpiece. Best for large displays or print output."
    ),
    "HDR": (
        "🌈 High Dynamic Range. Boosts highlight/shadow separation and saturation — "
        "colors pop with stronger contrast. Ideal for tricky light in landscapes and architecture."
    ),
    "RAW photo": (
        "📷 Simulates straight-out-of-camera RAW. Real, un-graded texture that feels "
        "documentary and true to life. Great for reportage, honest portraits, street scenes."
    ),
    "sharp focus": (
        "🎯 Crisp subject edges, no soft-focus haze. Best combined with bokeh: "
        "razor-sharp subject against melted background. Perfect for portraits and product shots."
    ),
    "professional photography": (
        "📸 Professional-grade lighting and composition — reads like commercial or "
        "editorial photography. Use when the image needs ad-campaign polish."
    ),
    "golden hour lighting": (
        "🌅 Warm, low-angle sunlight in the hour after sunrise or before sunset — "
        "soft yet directional. The most beloved natural light for portraits and landscapes; "
        "pure romance."
    ),
    "volumetric light rays": (
        "✨ Visible light shafts (Tyndall effect) cutting through mist or leaves — "
        "dramatic and almost sacred. Think forest morning light or cathedral windows."
    ),
    "Rembrandt lighting": (
        "🎨 The classic Dutch-master setup: a triangle of light on one cheek, the other "
        "side in shadow. High-contrast, sculptural — a portrait staple with instant sophistication."
    ),
    "neon night lighting": (
        "🔮 Cyberpunk neon: blue/pink/green signage light washing over people and buildings. "
        "Perfect for night cityscapes and futuristic characters."
    ),
    "soft natural window light": (
        "🪟 Diffused window light — even, shadowless, flattering skin. The signature light "
        "of Japanese-style photography and indoor portraits; warm and true."
    ),
    "backlit silhouette": (
        "🌇 Clear rim outline with a dark body and a glowing background flare — poetic and "
        "theatrical. Sunset shores and backlit woods shine here."
    ),
    "cinematic dramatic lighting": (
        "🎬 Hollywood-grade contrast: blazing highlights against deep shadow. Adds serious "
        "visual tension — hero shots, thriller moods, epic scenes."
    ),
    "photorealistic": (
        "📸 Photo-real: nearly indistinguishable from a real photograph. The core style word "
        "for lifelike portraits and product renders."
    ),
    "oil painting style": (
        "🖼 Traditional oil-painting brushwork, layered color and classical texture — "
        "historic and artistic at once. Suits portraits and landscapes with European flavor."
    ),
    "watercolor illustration": (
        "🎨 Soft translucent washes, gentle edges and a hint of paper grain — tender and "
        "fresh. Lovely for children's books and emotional illustrations."
    ),
    "anime style": (
        "✨ Japanese anime: big eyes, clean linework, bright palettes — for 2D characters, "
        "light-novel covers and game art. Note: conflicts with photoreal terms; use alone."
    ),
    "cyberpunk aesthetic": (
        "🤖 Neon versus darkness, body augmentation, dystopian cityscapes — the full "
        "cyberpunk look for futuristic night scenes."
    ),
    "vintage film grain": (
        "📽 Old-film grain with a yellow-green shift — heavy nostalgia, like a treasured photo from another era."
    ),
    "3D octane render": (
        "💻 Physically-based Octane rendering: glass refraction, metal highlights, subsurface "
        "scattering — ultra-convincing for product viz and concept art."
    ),
    "rule of thirds": (
        "📐 The classic grid: subject on an intersection for balance with subtle energy. "
        "The most universally useful composition rule."
    ),
    "centered symmetrical composition": (
        "⚖ Dead-center symmetry — solemn, authoritative, ceremonial. Gateways, frontal portraits, logo-like imagery."
    ),
    "wide establishing shot": (
        "🌄 A vast environmental view that sets scale and epic scope — fantasy worlds, "
        "cinematic openers, grand landscapes."
    ),
    "extreme close-up": (
        "🔍 Extreme proximity on a tiny area (eyes, lips, fingertips) — intense intimacy and tension."
    ),
    "bird's eye view": (
        "🐦 Straight-down overhead angle revealing layout and geometry — city maps, flat-lays, crowds."
    ),
    "low angle worm's eye view": (
        "🐛 Worm's-eye view looking up — subjects loom tall, powerful and imposing. Heroes, skyscrapers, monuments."
    ),
    "85mm portrait lens, f/1.4 bokeh": (
        "📸 The portrait golden pair: 85mm + f/1.4. Creamy background separation — the most loved portrait recipe."
    ),
    "35mm street photography": (
        "🚶 35mm — near-human-eye field of view that keeps the subject AND the living "
        "street around them. Documentary and city-life standard."
    ),
    "24mm wide angle, f/4": (
        "🌐 Ultra-wide 84° view with dramatic perspective depth — landscapes and architecture at their most monumental."
    ),
    "macro lens extreme close-up": (
        "🔬 True macro magnification — stamens, insect compound eyes, droplets. Micro-worlds the naked eye misses."
    ),
    "fisheye 180° distortion": (
        "🐟 180° view with strong barrel distortion — warped edges, exaggerated and "
        "playful. Action cams and creative panoramas."
    ),
    "telephoto 200mm compression": (
        "🔭 200mm compression stacks foreground and background together — wildlife, "
        "distant portraits, layered mountain ranges."
    ),
    "romantic dreamy atmosphere": (
        "💕 Soft-focus glow, drifting petals, pink-violet pastel — sweet, dreamlike tenderness "
        "for couples and floral themes."
    ),
    "mysterious dark mood": (
        "🌑 Low-key shadows, cold blue-black palette, half-glimpsed outlines — gothic suspense and mystery."
    ),
    "epic cinematic scale": (
        "🎬 Grand vistas and monumental light — blockbuster-poster storytelling for fantasy, war and sci-fi themes."
    ),
    "warm cozy feeling": (
        "🕯 Warm ambers, homey props, lamp or fireplace glow — safety and lazy comfort. "
        "Lifestyle imagery at its most relaxing."
    ),
    "melancholic solitary tone": (
        "🌧 Cold blue-grey, empty space, a lone figure facing the sky — poetic loneliness with a hint of sorrow."
    ),
    "cheerful vibrant energy": (
        "☀ Saturated color, dynamic poses, bright sunshine — youthful positive energy for sports and celebration."
    ),
    "smooth porcelain skin": (
        "✨ Flawless porcelain-smooth skin — the highest-frequency skin descriptor in "
        "beauty advertising and fashion portraits."
    ),
    "ultra-detailed hair strands": (
        "💇 Every strand readable, with natural flow and layering — instantly elevates portrait refinement."
    ),
    "fabric texture detail": (
        "👗 Silk sheen, linen roughness, leather grain, knit weave — fabric realism that sells garments."
    ),
    "expressive detailed eyes": (
        "👁 Iris patterns, lash layers, catchlights — the windows of the soul, and the "
        "single most expressive detail on a face."
    ),
    "natural minimal makeup": (
        "💋 Barely-there makeup that keeps real skin texture — fresh, approachable, "
        "honest. Perfect for Japanese-style portraiture."
    ),
}


def phrase_category_id(cat_zh: str) -> str:
    """中文分类名 → 稳定 ID。"""
    return PHRASE_CATEGORY_IDS.get(cat_zh, cat_zh)


def phrase_category_display(cat_zh: str) -> str:
    """分类展示名：按当前语言解析（持久化键仍是中文）。"""
    from config.i18n import _

    cid = PHRASE_CATEGORY_IDS.get(cat_zh)
    if cid:
        return _(f"phrase_cat_{cid}")
    return cat_zh


def get_phrase_desc(phrase: str) -> str:
    """返回词条效果说明：优先用户自定义说明，其次按当前语言取内置版本。

    查表键统一 strip，与 set/get_custom_desc 的存储键保持对称。
    """
    phrase = phrase.strip()
    custom = _load_descs().get(phrase)
    if custom:
        return custom
    from config.i18n import get_language

    if get_language() == "en":
        en = PHRASE_DESCRIPTIONS_EN.get(phrase)
        if en:
            return en
    return PHRASE_DESCRIPTIONS.get(phrase, "")


def get_custom_desc(phrase: str) -> str:
    """用户为词条写的自定义说明（不含内置说明）；无则空串。"""
    return _load_descs().get(phrase.strip(), "")


def set_custom_desc(phrase: str, desc: str) -> None:
    """设置用户自定义词条说明；传空串即清除（悬浮说明回落到内置版本）。"""
    name = phrase.strip()
    if not name:
        return
    data = _load_descs()
    clean = desc.strip()
    if clean:
        data[name] = clean
    else:
        data.pop(name, None)
    _save_descs(data)


def _load_descs() -> dict[str, str]:
    """读取自定义词条说明（词条 → 说明文本）；文件损坏归零。"""
    try:
        if os.path.exists(_DESC_FILE):
            with open(_DESC_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items() if str(v).strip()}
    except Exception:
        pass
    return {}


def _save_descs(data: dict[str, str]) -> None:
    """原子写入自定义说明（与词库同款 temp + os.replace）。"""
    import tempfile

    os.makedirs(os.path.dirname(_DESC_FILE), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(_DESC_FILE), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _DESC_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add_category(name: str) -> bool:
    """新建空的自定义分类；与内置/已有分类重名或空名返回 False。"""
    name = name.strip()
    if not name or name in BUILTIN_PHRASES or name in _load_custom():
        return False
    data = _load_custom()
    data[name] = []
    _save_custom(data)
    return True


def add_custom_phrase(category: str, phrase: str) -> bool:
    """向自定义词库添加词条；返回是否真正写入。

    与本分类已有自定义词条或内置词条重复时不写入（返回 False），
    让调用方能够区分「已添加」与「重复」并给出相应反馈。
    """
    phrase = phrase.strip()
    category = category.strip()
    if not phrase or not category:
        return False
    data = _load_custom()
    if category not in data:
        data[category] = []
    if phrase in data[category] or is_builtin(category, phrase):
        return False
    data[category].append(phrase)
    _save_custom(data)
    return True


def delete_custom_phrase(category: str, phrase: str) -> None:
    data = _load_custom()
    if category in data and phrase in data[category]:
        data[category].remove(phrase)
        if not data[category]:
            del data[category]
        _save_custom(data)


def is_builtin(category: str, phrase: str) -> bool:
    return phrase in BUILTIN_PHRASES.get(category, [])


def phrase_matches(phrase: str, kw: str) -> bool:
    """词条或其效果说明（中英双语说明都参与匹配）包含关键词。

    搜「虚化」能命中 bokeh 词条、搜 "soft light" 能命中中文说明
    里的「柔和」，让说明文本也成为检索入口。
    """
    kw = kw.strip().lower()
    if not kw:
        return False
    if kw in phrase.lower():
        return True
    haystack = (PHRASE_DESCRIPTIONS.get(phrase, "") + PHRASE_DESCRIPTIONS_EN.get(phrase, "")).lower()
    return kw in haystack


def export_custom(path: str) -> int:
    """导出自定义词库为 JSON，返回导出的词条总数。

    v2 格式：{"version": 2, "phrases": {分类: [词条]}, "descriptions": {词条: 说明}}；
    只含自定义层（内置 45 条随应用分发）。旧版格式仍可被导入。
    与词库保存同款临时文件 + 原子替换，中断不留半截导出文件。
    """
    import tempfile

    data = _load_custom()
    total = sum(len(v) for v in data.values())
    payload = {"version": 2, "phrases": data, "descriptions": _load_descs()}
    target_dir = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(target_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return total


def import_custom(path: str) -> tuple[int, int]:
    """从 JSON 合并导入自定义词条，返回 (新增数, 跳过数)。

    支持两种格式：
    - v2：{"version": 2, "phrases": {...}, "descriptions": {...}}
    - 旧版：{分类: [词条]}
    合并语义：分类并入现有自定义层（可新建分类），已存在的词条跳过；
    内置词条不写库（避免把内置层固化进自定义文件）。说明只并入自定义
    层的词条，不覆盖内置词条的官方说明。结构非法的文件抛 ValueError。
    """
    with open(path, "r", encoding="utf-8-sig") as f:
        # 记事本等编辑器保存的 JSON 常带 BOM；按 utf-8 读会在第一步就报
        # “格式无效”，用户看到的是文件损坏而不是编码问题
        incoming = json.load(f)

    desc_map: dict = {}
    if isinstance(incoming, dict) and incoming.get("version") == 2 and isinstance(incoming.get("phrases"), dict):
        raw_desc = incoming.get("descriptions")
        if isinstance(raw_desc, dict):
            desc_map = raw_desc
        incoming = incoming["phrases"]
    if not isinstance(incoming, dict) or any(
        not isinstance(k, str) or not isinstance(v, list) or any(not isinstance(x, str) for x in v)
        for k, v in incoming.items()
    ):
        raise ValueError("invalid phrase library format")

    data = _load_custom()
    added = skipped = 0
    for category, phrases in incoming.items():
        bucket = data.setdefault(category, [])
        for phrase in phrases:
            clean = phrase.strip()
            if not clean:
                skipped += 1
                continue
            if clean in bucket or is_builtin(category, clean):
                skipped += 1
                continue
            bucket.append(clean)
            added += 1
    if added:
        _save_custom(data)

    # 说明合并：只落到自定义层的词条上，内置词条说明保持官方版本
    if desc_map:
        merged = _load_descs()
        custom_phrases = {p for phrases in data.values() for p in phrases}
        changed = False
        for phrase, desc in desc_map.items():
            if not isinstance(phrase, str) or not isinstance(desc, str):
                continue
            if not desc.strip() or phrase.strip() not in custom_phrases:
                continue
            if merged.get(phrase) != desc.strip():
                merged[phrase] = desc.strip()
                changed = True
        if changed:
            _save_descs(merged)

    return added, skipped
