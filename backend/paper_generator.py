"""
Word 试卷生成引擎
使用 python-docx 生成排版规范的试卷文档（打印用）
支持 LaTeX 公式渲染（→图片嵌入）和 SVG/媒体图片嵌入
"""
import io
import json
import re
import os
from typing import Any
from pathlib import Path
from xml.etree import ElementTree

from docx import Document
from docx.shared import Pt, Cm, Inches, RGBColor, Emu
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.section import WD_ORIENT
from docx.oxml.ns import qn
from backend.docx_fonts import docx_font_body, docx_font_heading
from docx.oxml import OxmlElement, parse_xml

from backend.logger import logger
from backend.svg_safety import repair_dangling_markers

# ── 公式渲染（matplotlib 数学文本引擎，无需 LaTeX 系统安装） ──
_HAS_MPL = False
try:
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.mathtext import MathTextParser
    _HAS_MPL = True
except ImportError:
    logger.warning("matplotlib 未安装，LaTeX 公式将以纯文本方式显示")

# ── SVG 转换 ──
_HAS_CAIROSVG = False
try:
    import cairosvg
    _HAS_CAIROSVG = True
except ImportError:
    pass

_HAS_SVGLIB = False
try:
    from svglib.svglib import svg2rlg
    from reportlab.graphics import renderPM
    _HAS_SVGLIB = True
except ImportError:
    pass

# ── 原生公式（OMML）：LaTeX → MathML（latex2mathml）→ OMML（mathml2omml） ──
# 保真度最高：Word 内建公式对象，支持公式内中文、方程组/分段函数（mathtext 不认的
# \begin{array}/cases 这里都行）。缺库或单条转换失败自动降级 matplotlib/Unicode。
_HAS_OMML = False
try:
    from latex2mathml.converter import convert as _latex_to_mathml
    from mathml2omml import convert as _mathml_to_omml
    _HAS_OMML = True
except ImportError:
    logger.warning("latex2mathml/mathml2omml 未安装，公式将退回图片/Unicode 渲染")

# ═══════════════════════════════════════════════════════════════
# 样式常量
# ═══════════════════════════════════════════════════════════════

# 字体单一真值：系统配置 DOCX_FONT_BODY/DOCX_FONT_HEADING（默认宋体/黑体）。
# 默认参数置 None 于调用期解析；显式传参在调用期取配置值，改配置后重导即生效。

SIZE_TITLE = Pt(22)
SIZE_SUBTITLE = Pt(14)
SIZE_STUDENT_INFO = Pt(12)
SIZE_SECTION = Pt(13)
SIZE_QUESTION = Pt(12)
SIZE_OPTION = Pt(12)
SIZE_FOOTER = Pt(9)
SIZE_ANSWER_SECTION = Pt(11)

COLOR_LIGHT_GRAY = RGBColor(0x99, 0x99, 0x99)
COLOR_DARK = RGBColor(0x33, 0x33, 0x33)
COLOR_ANSWER = RGBColor(0xCC, 0x00, 0x00)  # 答案卷用红色标注答案
COLOR_EXPLANATION = RGBColor(0x00, 0x66, 0xCC)  # 解析用蓝色

# 分节序号汉字表：按"卷面实际出现的题型"动态编号。
# 旧实现把"一、二、三、四"硬编码进标签文本且只登记 4 类 —— fill/essay 导出成裸 key，
# 题型不全时序号跳号，不在表里的题型还会整类静默漏出卷子（见 ordered_type_groups）。
TYPE_ORDER = ["single", "multiple", "true_false", "fill", "short", "essay", "subjective"]

_CN_ORDINALS = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十",
                "十一", "十二", "十三", "十四", "十五", "十六"]


def ordered_type_groups(questions):
    """按题型分组：TYPE_ORDER 优先，清单外的题型按卷面出现顺序追加。

    分组题数之和恒等于输入题数 —— 任何题型都不会从试卷/答案卷/答题卡里消失；
    清单漂移最坏只影响排序，不再丢题。
    """
    groups = {}
    for q in questions:
        tk = str(q.get("type") or "single")
        groups.setdefault(tk, []).append(q)
    known = [tk for tk in TYPE_ORDER if groups.get(tk)]
    extra = [tk for tk in groups if tk not in TYPE_ORDER]
    return [(tk, groups[tk]) for tk in known + extra]


def section_label(type_key: str, index: int) -> str:
    """分节标题 = 动态中文序号 + 配置化中文标签（与 Excel 导出同走 question_labels 口径）。"""
    from backend.question_labels import question_type_label
    num = _CN_ORDINALS[index] if index < len(_CN_ORDINALS) else str(index + 1)
    return f"{num}、{question_type_label(type_key) or type_key}"


# ═══════════════════════════════════════════════════════════════
# LaTeX 公式渲染（→ PNG 图片）
# ═══════════════════════════════════════════════════════════════

# LaTeX 命令 → Unicode 字符映射（备选方案，当 matplotlib 不可用时使用）
_LATEX_UNICODE_MAP = {
    # 希腊字母
    r'\alpha': 'α', r'\beta': 'β', r'\gamma': 'γ', r'\delta': 'δ',
    r'\epsilon': 'ε', r'\zeta': 'ζ', r'\eta': 'η', r'\theta': 'θ',
    r'\iota': 'ι', r'\kappa': 'κ', r'\lambda': 'λ', r'\mu': 'μ',
    r'\nu': 'ν', r'\xi': 'ξ', r'\omicron': 'ο', r'\pi': 'π',
    r'\rho': 'ρ', r'\sigma': 'σ', r'\tau': 'τ', r'\upsilon': 'υ',
    r'\phi': 'φ', r'\chi': 'χ', r'\psi': 'ψ', r'\omega': 'ω',
    r'\Alpha': 'Α', r'\Beta': 'Β', r'\Gamma': 'Γ', r'\Delta': 'Δ',
    r'\Theta': 'Θ', r'\Lambda': 'Λ', r'\Xi': 'Ξ', r'\Pi': 'Π',
    r'\Sigma': 'Σ', r'\Phi': 'Φ', r'\Psi': 'Ψ', r'\Omega': 'Ω',
    # 数学符号
    r'\sum': '∑', r'\prod': '∏', r'\int': '∫', r'\oint': '∮',
    r'\infty': '∞', r'\partial': '∂', r'\nabla': '∇',
    r'\rightarrow': '→', r'\leftarrow': '←', r'\Rightarrow': '⇒',
    r'\Leftarrow': '⇐', r'\mapsto': '↦',
    r'\geq': '≥', r'\leq': '≤', r'\neq': '≠', r'\approx': '≈',
    r'\equiv': '≡', r'\times': '×', r'\div': '÷', r'\pm': '±',
    r'\cap': '∩', r'\cup': '∪', r'\subset': '⊂', r'\supset': '⊃',
    r'\subseteq': '⊆', r'\supseteq': '⊇',
    r'\in': '∈', r'\notin': '∉', r'\forall': '∀', r'\exists': '∃',
    r'\neg': '¬', r'\land': '∧', r'\lor': '∨',
    r'\sqrt': '√', r'\angle': '∠', r'\perp': '⊥',
    r'\triangle': '△', r'\square': '□',
    r'\therefore': '∴', r'\because': '∵',
    r'\prime': '′', r'\degree': '°',
    r'\leftrightarrow': '↔',
    r'\circ': '∘', r'\cdot': '·', r'\cdots': '…', r'\vdots': '⋮', r'\ddots': '⋱',
    r'\emptyset': '∅',
    r'\to': '→',
    # 比较类简写别名：题库/模型两种写法混用（\le 与 \leq），Unicode 表都要收
    r'\le': '≤', r'\ge': '≥', r'\ne': '≠', r'\lt': '<', r'\gt': '>',
    r'\mid': '|', r'\mp': '∓', r'\checkmark': '✓', r'\angstrom': 'Å',
    # 化学：可逆反应 / 气体沉淀箭头 / 条件箭头 / LaTeX 转义符
    r'\rightleftharpoons': '⇌', r'\uparrow': '↑', r'\downarrow': '↓',
    r'\xrightarrow': '→', r'\xleftarrow': '←',
    r'\%': '%', r'\$': '$', r'\&': '&',
    # 大写希腊补全
    r'\Epsilon': 'Ε', r'\Zeta': 'Ζ', r'\Eta': 'Η', r'\Iota': 'Ι',
    r'\Kappa': 'Κ', r'\Mu': 'Μ', r'\Nu': 'Ν', r'\Rho': 'Ρ',
    r'\Upsilon': 'Υ', r'\Chi': 'Χ',
    # 函数名
    r'\sin': 'sin', r'\cos': 'cos', r'\tan': 'tan',
    r'\log': 'log', r'\ln': 'ln', r'\lg': 'lg',
    r'\max': 'max', r'\min': 'min', r'\lim': 'lim',
    r'\sinh': 'sinh', r'\cosh': 'cosh', r'\tanh': 'tanh',
    r'\arcsin': 'arcsin', r'\arccos': 'arccos', r'\arctan': 'arctan',
}

# 下标/上标的 Unicode 映射
_SUPERSCRIPTS = {
    '0': '⁰', '1': '¹', '2': '²', '3': '³', '4': '⁴',
    '5': '⁵', '6': '⁶', '7': '⁷', '8': '⁸', '9': '⁹',
    '+': '⁺', '-': '⁻', '=': '⁼', '(': '⁽', ')': '⁾',
    'n': 'ⁿ', 'i': 'ⁱ',
    'a': 'ᵃ', 'b': 'ᵇ', 'c': 'ᶜ', 'd': 'ᵈ', 'e': 'ᵉ', 'f': 'ᶠ', 'g': 'ᵍ',
    'h': 'ʰ', 'j': 'ʲ', 'k': 'ᵏ', 'l': 'ˡ', 'm': 'ᵐ', 'o': 'ᵒ', 'p': 'ᵖ',
    'r': 'ᵣ', 's': 'ˢ', 't': 'ᵗ', 'u': 'ᵘ', 'v': 'ᵛ', 'w': 'ʷ', 'x': 'ˣ',
    'y': 'ʸ', 'z': 'ᶻ',
}

_SUBSCRIPTS = {
    '0': '₀', '1': '₁', '2': '₂', '3': '₃', '4': '₄',
    '5': '₅', '6': '₆', '7': '₇', '8': '₈', '9': '₉',
    '+': '₊', '-': '₋', '=': '₌', '(': '₍', ')': '₎',
    'a': 'ₐ', 'e': 'ₑ', 'o': 'ₒ', 'x': 'ₓ',
    'h': 'ₕ', 'j': 'ⱼ', 'k': 'ₖ', 'l': 'ₗ', 'm': 'ₘ', 'n': 'ₙ', 'p': 'ₚ',
    's': 'ₛ', 't': 'ₜ', 'u': 'ᵤ', 'v': 'ᵥ', 'z': 'ᶻ',
}


def _sup_sub_unicode(text: str) -> str:
    """x^{...} / x_{...} 逐字符映射成 Unicode 上下标（化学物理常见多位：
    Ca^{2+}→Ca²⁺、C_6H_{12}O_6→C₆H₁₂O₆）；有一个字符映射不到就整组保留花括号。"""
    for marker, table in (("^", _SUPERSCRIPTS), ("_", _SUBSCRIPTS)):
        def _f(m, _t=table, _mk=marker):
            base, grp = m.group(1), m.group(2)
            chars = [_t.get(c) for c in grp]
            if grp and all(chars):
                return base + "".join(chars)
            return f"{base}{_mk}{{{grp}}}"
        pat = r"([a-zA-Z0-9\)\]}])" + re.escape(marker) + r"\{([^{}]*)\}"
        text = re.sub(pat, _f, text)
    return text


def _latex_to_png(latex_str: str, fontsize: int = 12, dpi: int = 150) -> io.BytesIO | None:
    """将 LaTeX 公式渲染为 PNG 图片（使用 matplotlib 数学文本引擎）

    Args:
        latex_str: LaTeX 公式内容（不含 $）
        fontsize: 字号
        dpi: 图片 DPI

    Returns:
        BytesIO 对象（PNG 数据），渲染失败返回 None
    """
    if not _HAS_MPL:
        return None
    # 如果公式包含中文字符，matplotlib 数学字体不支持，直接回退 Unicode
    if re.search(r'[\u4e00-\u9fff\u3000-\u303f]', latex_str):
        return None
    try:
        buf = io.BytesIO()
        fig, ax = plt.subplots(figsize=(0.01, 0.01), dpi=dpi)
        ax.axis('off')
        # mathtext 只认 \leq/\geq/\neq 系，题库简写先归一；\lt \gt 直接用 < >
        norm = re.sub(r"\\(le|ge|ne)(?![a-zA-Z])", r"\\\1q", latex_str)
        norm = norm.replace(r"\lt", "<").replace(r"\gt", ">")
        # 确保内容以 $ 包裹以触发 mathtext 渲染
        display_text = f'${norm}$'
        text_obj = ax.text(0, 0, display_text, fontsize=fontsize,
                           verticalalignment='bottom', horizontalalignment='left')
        fig.savefig(buf, format='png', bbox_inches='tight',
                    pad_inches=0.05, transparent=True, dpi=dpi)
        plt.close(fig)
        buf.seek(0)
        if buf.getbuffer().nbytes > 200:  # 确保有实际内容
            return buf
        return None
    except Exception as e:
        logger.warning(f"LaTeX 公式渲染失败: '{latex_str[:50]}' - {e}")
        return None


def _latex_to_unicode(latex_str: str) -> str:
    """将简单的 LaTeX 公式转换为 Unicode 近似文本（备选方案）

    处理: 上标 ^, 下标 _, \frac, \sqrt, 以及常见 LaTeX 命令
    """
    text = latex_str.strip()

    # 去除外层多余的 $（安全处理）
    text = text.strip('$')

    # 填空位 \underline{\quad} / \underline{\hspace{...}} 必须变成**看得见的下划线**：
    # matplotlib mathtext 不认 \underline，会走这里的 Unicode 回退，旧写法把花括号内容
    # 原样留下（\quad → 一个空格），结果" a = ____ "变成" a = "，学生没地方填。
    text = re.sub(r"\\underline\s*\{(?:\\quad|\\hspace\s*\{[^}]*\}|\\;|\\:| )*\}",
                  "______", text)
    text = re.sub(r"\\underline\s*\{([^{}]*)\}", r"\1", text)

    # 处理 \quad, \qquad → 空格
    text = re.sub(r'\\quad|\\qquad', ' ', text)

    # 细空格 \, \; \: 与反斜杠空格 → 普通空格（物理单位间常见 100\,\text{W}）
    text = re.sub(r"\\[,;: ]", " ", text)

    # 剥掉排版类命令的花括号：\mathrm{mA} / \textbf{甲} → mA / 甲
    # （配图里常见 $I_C=2\mathrm{mA}$，不处理就会输出 "\mathrmmA" 这种粘连串）
    _STYLE_CMD = (r"\\(?:mathrm|mathbf|mathbb|mathcal|mathit|mathsf|mathtt|operatorname"
                  r"|textbf|textit|textsf|textrm|emph|text)")
    for _ in range(8):
        nxt = re.sub(_STYLE_CMD + r"\s*\{([^{}]*)\}", r"\1", text)
        if nxt == text:
            break
        text = nxt

    # 条件箭头 \xrightarrow{通电} → —通电→（化学方程式上方条件，保留条件文字；
    # 必须放在 \text 剥壳之后，否则 {通电} 嵌套花括号匹配不上）
    text = re.sub(r"\\xrightarrow\s*\{([^{}]*)\}", r"—\1→", text)
    text = re.sub(r"\\xleftarrow\s*\{([^{}]*)\}", r"—\1←", text)

    # 处理 \frac{a}{b}
    # 用 [^{}]* 而不是 [^}]*：后者会把嵌套分式 \frac{\frac{a}{b}}{c} 从中间切错，
    # 切完仍残留 \frac 且再也匹配不上 —— 旧写法 while '\\frac' in text 于是**死循环**，
    # 导出请求永久挂住（实测卡死 >5 分钟，CPU 打满）。这里同时加"没变化就停"兜底。
    text = re.sub(r"\\frac(\d)(\d)", r"(\1)/(\2)", text)          # \frac12 这类无括号写法
    for _ in range(30):
        nxt = re.sub(r"\\frac\{([^{}]*)\}\{([^{}]*)\}", r"(\1)/(\2)", text, count=1)
        if nxt == text:
            break
        text = nxt
    # 剩下匹配不上的（如库里 q835 的 "\fracR_b2R_b1+R_b2" 这种漏了花括号的写法）
    # 只把命令名去掉，操作数留给后面的上下标规则处理，至少不会把源码印到卷面上
    text = text.replace("\\frac", "")

    # 处理 \sqrt[n]{x} 和 \sqrt{x}
    text = re.sub(r'\\sqrt\[([^}]*)\]\{([^}]*)\}', r'√[\1](\2)', text)
    text = re.sub(r'\\sqrt\{([^}]*)\}', r'√(\1)', text)

    # 处理上标 x^y（多位逐字符映射：Ca^{2+}→Ca²⁺；函数兼顾下标，重复调用无害）
    text = _sup_sub_unicode(text)
    text = re.sub(r'([a-zA-Z0-9\)\]}])\^([a-zA-Z0-9+\-])', lambda m: f'{m.group(1)}{_SUPERSCRIPTS.get(m.group(2), "^"+m.group(2))}', text)

    # 处理下标 x_y（同上）
    text = _sup_sub_unicode(text)
    text = re.sub(r'([a-zA-Z0-9\)\]}])\_([a-zA-Z0-9+\-])', lambda m: f'{m.group(1)}{_SUBSCRIPTS.get(m.group(2), "_"+m.group(2))}', text)

    # 替换 LaTeX 命令为 Unicode
    for cmd, unicode_char in sorted(_LATEX_UNICODE_MAP.items(), key=lambda x: -len(x[0])):
        text = text.replace(cmd, unicode_char)

    # 清理残余的 {}（分组括号）。但集合定界符 \{ \} 是内容本身（{x | 2≤x≤3}），
    # 先换成哨兵、清完再还原，否则解集类选项会被啃成 "\x| 2≤x≤3\"
    text = text.replace("\\{", "\x01").replace("\\}", "\x02")
    text = text.replace('{', '').replace('}', '')
    text = text.replace("\x01", "{").replace("\x02", "}")

    # 清理多余空格（保留单个空格）
    text = re.sub(r'  +', ' ', text)

    # 三级都认不出的命令最后兜底剥离，绝不让原始 \命令 上卷面
    text = _strip_unknown_commands(text)

    return text.strip()


def _style_run(run, font_name: str, font_size, color=None, bold: bool = False):
    """统一给 run 上字体/字号/颜色 —— 之前三处各写一遍，加颜色时容易漏。"""
    run.font.name = font_name
    run._element.rPr.rFonts.set(qn('w:eastAsia'), font_name)
    run.font.size = font_size
    if bold:
        run.bold = True
    if color:
        run.font.color.rgb = color


# 末尾的 (?![A-Za-z]) 是必须的：符号表里有 \to，缺了词边界会把 "C:\tools" 咬成 "C:→ols"。
# 命令名按长度倒序排列，保证 \theta 不被更短的前缀抢走。
_BARE_LATEX_RE = re.compile(
    "(?:" + "|".join(sorted((re.escape(k) for k in _LATEX_UNICODE_MAP), key=len, reverse=True))
    + "|\\\\(?:mathrm|mathbf|mathbb|mathcal|textbf|textit|emph|textrm|mathsf|mathtt|operatorname|mathit|text)"
    + "(?:\\{([^{}]*)\\})?)(?![A-Za-z])")


def _bare_latex_to_unicode(text: str) -> str:
    r"""把**没有 $ 包裹**的裸 LaTeX 命令也转成可读字符。

    题库与 AI 配图里常见 "电流 \mu A"、"\times 30%"、"\beta=50" 这种漏了 $ 的写法，
    旧逻辑只在遇到 $...$ 时才走公式渲染，于是命令名被原样印到卷子上 —— 用户反馈的
    "公式符号有些无法显示"有一半是这种情况。
    只替换符号表里登记过的命令，且要求命令后不再跟字母，所以 "C:\tools" 不会被
    误伤成 "C:→ols"（\to 命中但后面还有 ols）。
    """
    if not text:
        return text
    # 提前返回只挡"既无反斜杠命令、也无 _{ }^{ 上下标"的纯文本 ——
    # Na_{2}CO_{3}、Ca^{2+} 这类裸化学式不含反斜杠，旧写法直接原样返回
    if "\\" not in text and "_{" not in text and "^{" not in text:
        return text
    # 细空格与条件箭头先处理，避免命令表替换后残留花括号
    text = re.sub(r"\\[,;: ]", " ", text)
    text = re.sub(r"\\xrightarrow\s*\{([^{}]*)\}", r"—\1→", text)
    text = re.sub(r"\\xleftarrow\s*\{([^{}]*)\}", r"—\1←", text)
    text = _BARE_LATEX_RE.sub(lambda m: (m.group(1) or "") if m.group(1) is not None
                              else _LATEX_UNICODE_MAP.get(m.group(0), m.group(0)), text)
    text = re.sub(r"\\frac\{([^{}]*)\}\{([^{}]*)\}", r"(\1)/(\2)", text)
    # \sqrt 被命令表变成 √ 后残留的 {…}：√{2} → √(2)
    text = re.sub(r"√\{([^{}]*)\}", r"√(\1)", text)
    # 多位上下标（选项常见裸写法：Na_{2}CO_{3}、Ca^{2+}）
    text = _sup_sub_unicode(text)
    # 未知命令兜底剥离（裸选项里也可能混 \ce{...} 之类）
    return _strip_unknown_commands(text)


_OMML_NSDECL = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
)


# ── 未知命令兜底剥离用的三个正则（都严格线性，无回溯风险）──
# S-REDOS（2026-12-21 安全报告）：这里曾经靠 `while prev != text:` 反复跑一个
# "只吃最内层花括号"的正则 —— 嵌套 d 层就要跑 d+1 轮、每轮把整串重扫一遍，
# 总扫描字符数 Θ(n²)。题面 20,000 字符上限里能塞 4,999 层 \a{...}，单题 1.4 s，
# 16 题一起导出能把 uvicorn 事件循环按死 24 s。现在三条正则都只做单次匹配，
# 配合下面的单趟扫描，整体 O(n)。
_ESC_PUNCT_RE = re.compile(r"\\([%$&#_{}~^])")
_CMD_GROUP_OPEN_RE = re.compile(r"\\[a-zA-Z@]+\*?\s*\{")
_BARE_CMD_RE = re.compile(r"\\[a-zA-Z@]+\*?")


def _strip_unknown_commands(text: str) -> str:
    """把三级通道都认不出的命令降级成可读文字，**绝不留反斜杠**：
    \\ce{H2O} → H2O（保留参数），裸 \\foo → 删除命令名。

    这是"支持所有学科"的关键：latex2mathml 遇到未知命令不报错，而是把 \\foo
    原样吐进 <m:t>，OMML 因此假装成功、跳过降级、把原始 LaTeX 印到卷面上。
    mhchem \\ce、自定义宏、拼写错误、任何教材的新记号都从这里兜住。

    实现（S-REDOS）：**单趟左→右扫描 + 帧栈，O(n)**。旧写法是固定点循环 ——
    每轮只剥掉最内层一层 \\cmd{...}，嵌套多深就跑多少轮且每轮全串重扫，最坏
    Θ(n²)；导出端点又在 async def 里同步调用，一次请求就能冻住整个事件循环。
    语义不变：
      · \\cmd{...}   → 去掉命令名与花括号，保留内容
      · 裸 \\cmd     → 整段删除
      · 普通分组 {…} → 原样保留（含 \\{ \\} 还原出来的字面花括号）
    只有"已闭合、且组内不残留任何花括号"的命令组才会被剥 —— 与旧实现反复
    剥离得到的结果一致；未闭合的花括号原样保留。
    """
    if not text:
        return text
    # LaTeX 转义标点先还原成字面字符（\% \$ \& \# \_ \{ \} \~ \^），否则漏反斜杠
    text = _ESC_PUNCT_RE.sub(r"\1", text)
    if "\\" not in text:
        return text

    # out 元素：str = 正文片段；None = "去留未定"的命令前缀占位（干净就整个消失）
    out: list[str | None] = []
    # 帧：[占位下标, 是否命令组, 前缀(含末尾的 "{"), 组内是否残留花括号]
    frames: list[list] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "{":
            out.append("{")
            frames.append([len(out) - 1, False, "{", False])
            i += 1
            continue
        if ch == "}" and frames:
            idx, opened_by_cmd, prefix, child_brace = frames.pop()
            if not opened_by_cmd:
                child_brace = True          # 普通分组一定留下花括号，外层命令就剥不动了
                out.append("}")             # 花括号原样保留
            elif child_brace:
                out[idx] = prefix           # 有残留就原样保留，prefix 自带末尾的 "{"
                out.append("}")
            else:
                out[idx] = None             # 干净的命令组：命令名和花括号一起消失
            if frames:
                frames[-1][3] = frames[-1][3] or child_brace
            i += 1
            continue
        if ch == "\\":
            m = _CMD_GROUP_OPEN_RE.match(text, i)
            if m:
                out.append(None)
                frames.append([len(out) - 1, True, m.group(0), False])
                i = m.end()
                continue
        out.append(ch)
        i += 1

    # 走到尾部还没闭合的帧：花括号必须留着，并逐层把外层命令组标脏
    while frames:
        idx, opened_by_cmd, prefix, _child_brace = frames.pop()
        if opened_by_cmd:
            out[idx] = prefix
        if frames:
            frames[-1][3] = True

    return _BARE_CMD_RE.sub("", "".join(part for part in out if part is not None))


def _latex_to_omml_xml(latex_str: str) -> str | None:
    r"""LaTeX → OMML XML 字符串；任何一步失败返回 None（调用方走降级链）

    进转换器之前先做一次"Word 写法"归一（backend/math_text.to_word_latex）：
    - \ce{...} → 等价 LaTeX（mhchem 宏 latex2mathml 不认，会在正文里留下 \ce）
    - \SI/\pu/\unit → 数值\,\text{单位}；\label/\nonumber 去掉
    - aligned/gathered → matrix（mathml2omml 对 <maligngroup> 直接报 not well-formed）
    """
    if not _HAS_OMML:
        return None
    try:
        from backend.math_text import to_word_latex
        latex_str = to_word_latex(latex_str)
    except Exception:                     # 归一失败不影响导出，按原样继续
        pass
    # \underline 转换产物是细线空框，学生没法填：留给 Unicode 链（专门转成 ______）
    if "\\underline" in latex_str:
        return None
    try:
        mathml = _latex_to_mathml(latex_str.strip())
        omml = _mathml_to_omml(mathml) if mathml else None
    except Exception:
        return None
    # 必须含 oMath 容器且有实际文字 run，否则视为转换失败
    if omml and "oMath" in omml and "<m:t>" in omml:
        # latex2mathml 会把认不出的命令原样塞进 <m:t>（如 \ce、\foo、\mydegree），
        # Word 里就显示成字面反斜杠。就地清洗每个 m:t 文本，保住其余数学结构。
        omml = re.sub(r"(<m:t[^>]*>)([^<]*)(</m:t>)",
                      lambda m: m.group(1) + _strip_unknown_commands(m.group(2)) + m.group(3),
                      omml)
        return omml
    return None


def _omml_rpr_xml(color, bold: bool, font_size) -> str | None:
    """拼 m:r 用的 w:rPr（WordprocessingML 顺序：b → color → sz）。"""
    parts = []
    if bold:
        parts.append("<w:b/>")
    if color is not None:
        parts.append(f'<w:color w:val="{color}"/>')
    if font_size is not None:
        try:
            half = int(round(font_size.pt * 2))
            parts.append(f'<w:sz w:val="{half}"/><w:szCs w:val="{half}"/>')
        except (AttributeError, TypeError):
            pass
    if not parts:
        return None
    return ('<w:rPr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            + "".join(parts) + "</w:rPr>")


def _append_omml(paragraph, omml_xml: str, color=None, bold: bool = False,
                 font_size=None) -> bool:
    """把 OMML 片段插入段落。m:oMath 是 w:p 的行内内容，与 w:r 平级。

    答案卷的公式必须跟随答案文字变红/加粗：OMML 本身不带文字样式
    （mathml2omml 只产出 m:rPr 数学样式），给每个 m:r 注入 w:rPr。
    """
    try:
        wrapper = parse_xml(f"<w:p {_OMML_NSDECL}>{omml_xml}</w:p>")
        nodes = [c for c in list(wrapper)
                 if c.tag.endswith("}oMath") or c.tag.endswith("}oMathPara")]
        rpr_xml = _omml_rpr_xml(color, bold, font_size)
        if rpr_xml:
            for node in nodes:
                for el in node.iter(qn("m:r")):
                    kids = list(el)
                    pos = 1 if (kids and kids[0].tag == qn("m:rPr")) else 0
                    el.insert(pos, parse_xml(rpr_xml))
        for node in nodes:
            paragraph._p.append(node)
        return bool(nodes)
    except Exception as e:
        logger.debug(f"OMML 插入失败，走降级链: {e}")
        return False


def _render_math_segment(paragraph, latex_content: str, font_name: str, font_size,
                         color=None, bold: bool = False, block: bool = False) -> bool:
    """单条公式三级降级：OMML 原生公式 → matplotlib PNG → Unicode 近似文本

    Returns:
        是否渲染成功（三种方式全失败返回 False，公式将被丢弃并告警）
    """
    omml = _latex_to_omml_xml(latex_content)
    if omml and _append_omml(paragraph, omml, color=color, bold=bold,
                             font_size=font_size):
        return True
    # \underline 填空位不走图片：OMML 转成细空框、mathtext 画的横线太窄，
    # 学生没地方写字；统一交给 Unicode 链（转成 ______，宽且可编辑）
    img_buf = None if "\\underline" in latex_content else _latex_to_png(
        latex_content, fontsize=12 if block else 11)
    if img_buf:
        run = paragraph.add_run()
        if block:
            run.add_picture(img_buf, width=Cm(6))
        else:
            run.add_picture(img_buf, height=Cm(0.8))
        return True
    unicode_text = _latex_to_unicode(latex_content)
    if unicode_text:
        _style_run(paragraph.add_run(unicode_text), font_name, font_size, color, bold)
        return True
    logger.warning(f"公式三级渲染全部失败，已跳过: {latex_content[:60]!r}")
    return False


def _render_latex_inline(paragraph, text: str, font_name: str, font_size, doc=None,
                         color=None, bold: bool = False):
    """渲染包含 LaTeX 公式的文本到段落

    支持 $...$（行内公式）和 $$...$$（独立公式）
    单条公式三级降级：OMML 原生公式 → matplotlib 图片 → Unicode 近似文本
    """
    # 先处理 $$...$$（独立公式，块级）
    parts = re.split(r'(\$\$[^$]+\$\$)', text)
    for i, part in enumerate(parts):
        if part.startswith('$$') and part.endswith('$$'):
            latex_content = part[2:-2].strip()
            if not latex_content:
                continue
            # 三级降级：OMML 原生公式 → matplotlib PNG → Unicode 近似
            if _render_math_segment(paragraph, latex_content, font_name, font_size,
                                    color, bold, block=True):
                run2 = paragraph.add_run()
                run2.add_break(WD_BREAK.LINE)
        else:
            # 处理行内 $...$
            _render_latex_inline_inner(paragraph, part, font_name, font_size, color, bold)


def _render_latex_inline_inner(paragraph, text: str, font_name: str, font_size,
                               color=None, bold: bool = False):
    """渲染含行内公式 $...$ 的文本"""
    parts = re.split(r'(\$[^$]+\$)', text)
    for part in parts:
        if part.startswith('$') and part.endswith('$'):
            latex_content = part[1:-1].strip()
            if not latex_content:
                continue
            # 三级降级：OMML 原生公式 → matplotlib PNG → Unicode 近似
            _render_math_segment(paragraph, latex_content, font_name, font_size, color, bold)
        else:
            if part.strip():
                _style_run(paragraph.add_run(_bare_latex_to_unicode(part)),
                           font_name, font_size, color, bold)


# ═══════════════════════════════════════════════════════════════
# SVG / 媒体图片嵌入
# ═══════════════════════════════════════════════════════════════

_CJK_RE = re.compile(r'[\u3000-\u303f\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]')

# 候选按"本机最可能有 + 中文覆盖最全"排序；真正用哪个由下面的探针实测决定
_SVG_CJK_CANDIDATES = (
    "Microsoft YaHei", "微软雅黑", "SimSun", "宋体", "SimHei", "黑体",
    "Noto Sans CJK SC", "Source Han Sans SC", "PingFang SC",
    "WenQuanYi Micro Hei", "Arial Unicode MS",
)
_SVG_CJK_FONT: str | None = None
_SVG_CJK_FONT_PROBED = False


def _png_ink(png_bytes: bytes) -> int:
    """PNG 里有墨的像素数。用来判断字体到底画没画出字形 —— 豆腐块/空白的墨点很少。"""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
        return sum(1 for p in im.getdata() if p[3] > 40)
    except Exception:
        return -1


def _svg_cjk_font() -> str | None:
    """挑一个 cairosvg 在本机真能渲染出中文的字体族；挑不出来返回 None（保持原行为）。

    为什么不硬编码：题库里的配图 SVG 大多不写 font-family，或写 sans-serif / Arial，
    cairo 于是回落到只含拉丁字形的默认面 —— 中文全变成豆腐块（实测墨点 476，
    而 Microsoft YaHei 2619、SimSun 1467）。但像 "Noto Sans CJK SC" 这种名字本机
    根本没装，写上去照样回落。所以只能拿探针实测，而不是照抄一份字体清单。
    """
    global _SVG_CJK_FONT, _SVG_CJK_FONT_PROBED
    if _SVG_CJK_FONT_PROBED:
        return _SVG_CJK_FONT
    _SVG_CJK_FONT_PROBED = True
    if not _HAS_CAIROSVG:
        return None
    probe = ('<svg xmlns="http://www.w3.org/2000/svg" width="160" height="48">'
             '<text x="4" y="34" font-size="26" fill="black">泡沫导电</text></svg>')
    try:
        baseline = _png_ink(cairosvg.svg2png(bytestring=probe.encode("utf-8"), output_width=160))
    except Exception as e:
        logger.warning(f"[导出] SVG 字体探针失败，配图中文可能显示为方框: {e}")
        return None
    if baseline <= 0:
        return None
    for fam in _SVG_CJK_CANDIDATES:
        try:
            svg = probe.replace("<text ", f'<text font-family="{fam}" ', 1)
            got = _png_ink(cairosvg.svg2png(bytestring=svg.encode("utf-8"), output_width=160))
        except Exception:
            continue
        if got >= baseline * 1.5:          # 明显比"回落字体"画得多 ⇒ 真拿到中文字形
            _SVG_CJK_FONT = fam
            logger.info(f"[导出] SVG 配图中文改用字体 {fam}（默认字体渲染不出中文）")
            return fam
    logger.warning("[导出] 本机没有可渲染中文的字体可用于 SVG 转图，配图里的中文会显示为方框")
    return None


def _svg_text_unlatex(seg: str) -> str:
    """把一段 SVG 文本里的 $...$ LaTeX 源码转成可读 Unicode。"""
    if "$" not in seg:
        return seg
    conv = re.sub(r"\$([^$]+)\$", lambda m: _latex_to_unicode(m.group(1)), seg)
    conv = _bare_latex_to_unicode(conv)
    # 转换结果里若出现裸 &，要重新转义，否则 SVG 解析直接报错
    return re.sub(r"&(?!(amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", conv)


def _prepare_svg(svg_content: str) -> str:
    """导出前修三处配图 SVG 的老毛病：

      1) 文本节点里残留的 LaTeX 源码 —— AI 生成配图时常把 $I_B=40\\mu A$ 直接写进
         <text>，导出后老师看到的就是这串源码；
      2) 含中文却没有可渲染中文的字体 —— 注入探针挑出来的字体族。用 <style> 里的
         CSS 规则，优先级高于 font-family 呈现属性，作者写的 sans-serif/Arial 一并盖掉
         （中文字体本身带拉丁字形，拉丁部分不会变差）；
      3) 引用了未定义 id 的 marker —— AI 流程图常写 marker-end="url(#arrow)"
         却忘了定义 #arrow，浏览器只是不画箭头，cairosvg 却整张图抛
         "'NoneType' object has no attribute 'get'"，配图直接消失（q1387 事故）。
    """
    if not svg_content:
        return svg_content
    out = svg_content
    out = repair_dangling_markers(out)
    if "$" in out or "\\" in out:
        # 先走 backend.math_text 的**真排版**：$R_1$ → 带 dy 偏移的小号 tspan、
        # $\frac{6}{x}$ → 分子/横线/分母三段。以前这里只有 _svg_text_unlatex，
        # 它把 LaTeX 转成"可读的 Unicode 字符串"，能防乱码但画不出真正的上下标与
        # 分数线（R₁ 在常见字体里还是豆腐块），所以是"不报错"而不是"排对了"。
        # 两步顺序不能反：排版会新增 <text> 元素，必须赶在下面注入中文字体之前做完。
        try:
            from backend.math_text import mathify_svg
            out, _n = mathify_svg(out)
        except Exception as exc:                # noqa: BLE001 — 排版失败退回老路子，不能把整卷导出带崩
            logger.warning("导出配图公式排版失败，回退 Unicode 转换: %s", exc)
        # 残留兜底：<tspan> 内部等 mathify 不覆盖的写法，仍按老逻辑转成可读字符
        if "$" in out:
            out = re.sub(r">([^<>]*)<", lambda m: ">" + _svg_text_unlatex(m.group(1)) + "<", out)
    if _CJK_RE.search(out):
        fam = _svg_cjk_font()
        if fam:
            # 先把作者声明的字体全部去掉（呈现属性 + 内联 style 两种写法），再用
            # **呈现属性**注入探针挑出来的字体族。
            # 实测这里不能用 <style> CSS 规则：cairosvg 对 text 元素只认呈现属性，
            # 注入 CSS 后中文墨点不升反降（606 → 427），等于白改。
            out = re.sub(r'\s+font-family\s*=\s*"[^"]*"', "", out)
            out = re.sub(r"\s+font-family\s*=\s*'[^']*'", "", out)
            out = re.sub(r"font-family\s*:[^;\"\']+;?", "", out)
            out = out.replace("<text ", f'<text font-family="{fam}" ')
            out = re.sub(r"<text>", '<text font-family="%s">' % fam, out)
            out = out.replace("<tspan ", f'<tspan font-family="{fam}" ')
    return out


def _svg_to_png(svg_content: str, width_cm: float = 6, question_id: Any = 0) -> io.BytesIO | None:
    """将 SVG 代码转换为 PNG 图片

    优先使用 cairosvg（质量好），备选 svglib，都不行则返回 None
    """
    if not svg_content or not svg_content.strip():
        return None
    svg_content = _prepare_svg(svg_content)
    try:
        if _HAS_CAIROSVG:
            png_data = cairosvg.svg2png(
                bytestring=svg_content.encode('utf-8'),
                output_width=int(width_cm * 96),
            )
            return io.BytesIO(png_data)
        elif _HAS_SVGLIB:
            buf = io.BytesIO()
            drawing = svg2rlg(io.BytesIO(svg_content.encode('utf-8')))
            renderPM.drawToFile(drawing, buf, fmt='PNG')
            buf.seek(0)
            return buf
    except Exception as e:
        # 转换失败会**静默丢图**：卷面上那道题的配图直接消失。带上题号才查得出来，
        # 否则老师拿到试卷才会发现"图呢？"
        logger.warning(f"SVG 转 PNG 失败（该题配图将从试卷中缺失）question_id={question_id}: {e}")
    return None


def _embed_media_files(paragraph, media_files: list | str | None, question_id: int,
                       done: set[str] | None = None):
    """在段落后嵌入媒体图片（从已生成的 media_files 中读取）

    media_files 格式: [{"key": "img1", "type": "image", "url": "..."}]
    done: 本题已经嵌过的 URL 集合，跨「配图清单」与「正文引用」共用，
    同一张图两边都提到时只嵌一遍。
    """
    if not media_files:
        return

    if isinstance(media_files, str):
        try:
            media_files = json.loads(media_files)
        except (json.JSONDecodeError, TypeError):
            return

    if not isinstance(media_files, list):
        return

    urls = []
    for mf in media_files:
        if not isinstance(mf, dict):
            continue
        if mf.get("type", "") != "image":
            continue
        # role=inline 是正文 Markdown 引用的登记项：由 _extract_md_images 那条路径嵌图，
        # 这里再嵌一次就会在同一道题下出现两张一样的图
        if str(mf.get("role") or "") == "inline":
            continue
        url = mf.get("url", "")
        if url:
            urls.append(url)
    _embed_image_urls(paragraph, urls, question_id, done=done)


_MD_IMG_RE = re.compile(r'!\[[^\]]*\]\(\s*([^)\s]+)(?:\s+"[^"]*")?\s*\)')


def _extract_md_images(text: str) -> tuple[str, list[str]]:
    """把正文里的 Markdown 图片摘出来：返回（去掉图片语法后的文本, [url, ...]）。

    「正文内嵌图」是早期插入入口留在题干/解析里的历史数据。Word 里不能把
    `![说明](url)` 原样印出去，必须先摘掉语法、再按 URL 把图片嵌进本题配图区。
    """
    if not text:
        return text or "", []
    urls = [m.group(1) for m in _MD_IMG_RE.finditer(text)]
    if not urls:
        return text, []
    cleaned = _MD_IMG_RE.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, urls


def _embed_image_urls(paragraph, urls: list[str], question_id: int,
                      done: set[str] | None = None) -> int:
    """按 URL 嵌入图片，返回成功张数；同一张图被多处引用只嵌一次。

    done 可由调用方传入，让同一道题的多个图片来源共用一份「已嵌清单」。
    """
    embedded = 0
    seen: set[str] = done if done is not None else set()
    for url in urls:
        if not url or url in seen:
            continue
        seen.add(url)
        # 本题目录找不到时，再按 URL 自带的 id 找一次（跨题引用 / 共享素材）
        image_path = _resolve_media_path(url, question_id) or _resolve_media_path(url, None)
        if not image_path or not image_path.exists():
            logger.info(f"Word 导出跳过定位不到的图片: {url}")
            continue
        try:
            run = paragraph.add_run()
            run.add_picture(str(image_path), width=Cm(8))
            run.add_break(WD_BREAK.LINE)
            embedded += 1
        except Exception as e:
            logger.warning(f"嵌入正文图片失败: {url} - {e}")
    return embedded


def _resolve_media_path(url: str, question_id: int) -> Path | None:
    """解析媒体文件 URL 为本地路径

    统一交给 backend.question_media：它会按题库目录、闯关新目录
    （question_media/quest/&lt;id&gt;）与闯关历史平铺目录依次查找，并且只允许落在配图根目录
    内。过去这里只认 ``question_media/<id>``，闯关换命名空间后导出就会丢图。
    """
    from backend.question_media import resolve_media_path

    found = resolve_media_path(url, question_id)
    if found:
        return found
    # 兼容历史上直接写绝对路径进来的 media_files
    url_clean = (url or "").split("?")[0].rstrip("/")
    if os.path.isabs(url_clean):
        path = Path(url_clean)
        if path.is_file():
            return path
    return None


def _set_cell_border(cell, **kwargs):
    """设置单元格边框"""
    tc = cell._tc
    tcPr = tc.get_or_add_tcPr()
    tcBorders = OxmlElement('w:tcBorders')
    for edge in ('start', 'top', 'end', 'bottom', 'insideH', 'insideV'):
        if edge in kwargs:
            element = OxmlElement(f'w:{edge}')
            for attr, val in kwargs[edge].items():
                element.set(qn(f'w:{attr}'), str(val))
            tcBorders.append(element)
    tcPr.append(tcBorders)


def _set_line_spacing(paragraph, spacing=1.5):
    """设置段落行间距"""
    pf = paragraph.paragraph_format
    pf.line_spacing = spacing


def _add_run(paragraph, text, font_name=None, size=SIZE_QUESTION,
             bold=False, color=None, underline=False):
    """添加文本片段"""
    font_name = font_name or docx_font_body()
    run = paragraph.add_run(text)
    run.font.name = font_name
    run._element.rPr.rFonts.set(qn('w:eastAsia'), font_name)
    run.font.size = size
    run.bold = bold
    if color:
        run.font.color.rgb = color
    if underline:
        run.font.underline = True
    return run


def _add_paragraph(doc, text="", font_name=None, size=SIZE_QUESTION,
                   bold=False, alignment=None, space_before=0, space_after=0,
                   color=None, first_line_indent=None):
    """添加段落"""
    p = doc.add_paragraph()
    if text:
        _add_run(p, text, font_name, size, bold, color)
    if alignment is not None:
        p.alignment = alignment
    pf = p.paragraph_format
    pf.space_before = Pt(space_before)
    pf.space_after = Pt(space_after)
    _set_line_spacing(p, 1.5)
    if first_line_indent:
        pf.first_line_indent = Cm(first_line_indent)
    return p


def _create_student_info_table(doc, school_name, exam_title, subject,
                                grade, semester, exam_desc):
    """创建考生信息栏（使用无边框表格实现对齐）"""
    # 学校名称 + 试卷标题
    p_school = _add_paragraph(doc, school_name, docx_font_heading(), SIZE_SUBTITLE,
                              bold=True, alignment=WD_ALIGN_PARAGRAPH.CENTER,
                              space_after=2)
    p_title = _add_paragraph(doc, exam_title, docx_font_heading(), SIZE_TITLE,
                             bold=True, alignment=WD_ALIGN_PARAGRAPH.CENTER,
                             space_after=2)

    # 副标题行
    subtitle_parts = []
    if semester:
        subtitle_parts.append(semester)
    if subject:
        subtitle_parts.append(subject)
    if grade:
        subtitle_parts.append(grade)
    if subtitle_parts:
        _add_paragraph(doc, "  ".join(subtitle_parts), docx_font_body(), SIZE_STUDENT_INFO,
                       alignment=WD_ALIGN_PARAGRAPH.CENTER, space_after=6)

    # 考生信息表格（无边框）
    table = doc.add_table(rows=1, cols=6)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER

    # 设置表格无边框
    for row in table.rows:
        for cell in row.cells:
            _set_cell_border(cell,
                             start={"val": "none", "sz": "0"},
                             top={"val": "none", "sz": "0"},
                             end={"val": "none", "sz": "0"},
                             bottom={"val": "none", "sz": "0"})

    cells = table.rows[0].cells
    info_items = [
        ("姓名：", "_" * 12),
        ("班级：", "_" * 10),
        ("得分：", "_" * 10),
    ]

    for i, (label, underline) in enumerate(info_items):
        p = cells[i * 2].paragraphs[0]
        _add_run(p, label, docx_font_body(), SIZE_STUDENT_INFO)
        cells[i * 2].width = Cm(2.5)

        p2 = cells[i * 2 + 1].paragraphs[0]
        _add_run(p2, underline, docx_font_body(), SIZE_STUDENT_INFO)
        cells[i * 2 + 1].width = Cm(5)

    # 考试说明
    if exam_desc:
        _add_paragraph(doc, f"说明：{exam_desc}", docx_font_body(), Pt(10),
                       color=COLOR_LIGHT_GRAY, space_before=4, space_after=2)

    # 总分提示行
    _add_paragraph(doc, "", docx_font_body(), Pt(6), space_after=2)

    return doc


def _render_options(paragraph, options_dict: dict[str, str] | None, doc=None) -> list[str]:
    """在段落中渲染选项（A. xxx    B. xxx    C. xxx    D. xxx）

    支持选项文本中的 LaTeX 公式 $...$。
    返回选项里摘出来的图片 URL：Word 不能把 `![说明](url)` 原样印出去，
    调用方要把这些图嵌进本题配图区。
    """
    image_urls: list[str] = []
    if not options_dict:
        return image_urls
    kept: dict[str, Any] = {}
    for k, v in options_dict.items():
        if isinstance(v, str) and "![" in v:
            text_part, urls = _extract_md_images(v)
            kept[k] = text_part
            image_urls.extend(urls)
        else:
            kept[k] = v
    options_dict = kept
    keys = list(options_dict.keys())
    # 每行两个选项
    for i in range(0, len(keys), 2):
        line_text = ""
        for j in range(2):
            if i + j < len(keys):
                k = keys[i + j]
                opt_text = options_dict[k]
                # 检查是否含公式：$...$ 包裹的，或没包裹的裸命令（"约 \mu A 级"）
                if ('$' in str(opt_text) or "\\" in str(opt_text)) and (_HAS_MPL or _HAS_OMML):
                    run = paragraph.add_run("\n")
                    run.font.size = Pt(4)  # 微小的换行间隔
                    # 渲染选项标签
                    _add_run(paragraph, f"{k}. ")
                    # 渲染选项文本（含公式）
                    _render_latex_inline_inner(paragraph, opt_text, docx_font_body(), SIZE_OPTION)
                else:
                    line_text += f"{k}. {_plain_text(opt_text)}    "
        if line_text:
            run = paragraph.add_run("\n" + line_text.strip())
            run.font.name = docx_font_body()
            run._element.rPr.rFonts.set(qn('w:eastAsia'), docx_font_body())
            run.font.size = SIZE_OPTION

    return image_urls


def _render_true_false_options(paragraph):
    """判断题选项：在题号后加（  ）"""
    run = paragraph.add_run("\n（  ）")
    run.font.name = docx_font_body()
    run._element.rPr.rFonts.set(qn('w:eastAsia'), docx_font_body())
    run.font.size = SIZE_OPTION


def _render_short_answer_lines(doc, line_count=6):
    """简答题留空行"""
    for _ in range(line_count):
        _add_paragraph(doc, "_______________________________________________",
                       docx_font_body(), Pt(11), color=COLOR_LIGHT_GRAY, space_before=0, space_after=0)


def _add_section_title(doc, title: str, label: str, total_score: float):
    """添加题型标题行"""
    p = _add_paragraph(doc, "", space_before=8, space_after=4)
    _add_run(p, label, docx_font_heading(), SIZE_SECTION, bold=True)
    _add_run(p, f"（共 {total_score:.0f} 分）", docx_font_body(), Pt(11), color=COLOR_LIGHT_GRAY)
    return p


def _sanitize_text(text: str) -> str:
    """清理文本中的特殊字符，防止破坏 XML"""
    if not text:
        return ""
    # 替换 XML 非法字符
    text = text.replace('\x00', '').replace('\r', '')
    return text


# ── 题干里的代码块（阅读程序写结果、算法填空）：等宽 + 保留缩进 + 浅底纹 ──
FONT_CODE = "Consolas"
CODE_FILL = "F2F2F2"
_FENCE_RE = re.compile(r"\n?```[^\n]*\n([\s\S]*?)```[ \t]*\n?")


def _split_code_fences(text: str) -> list[tuple[bool, str]]:
    """把 ``` 围栏切成独立段：代码段走等宽渲染，正文段仍走公式/加粗那套。"""
    out: list[tuple[bool, str]] = []
    last = 0
    for m in _FENCE_RE.finditer(text or ""):
        if m.start() > last:
            out.append((False, text[last:m.start()]))
        out.append((True, m.group(1).rstrip("\n")))
        last = m.end()
    if not out:
        return [(False, text or "")]
    if last < len(text or ""):
        out.append((False, text[last:]))
    return out


def _shade_run(run, fill: str = CODE_FILL) -> None:
    """给一个 run 铺底色 —— Word 里没有 <pre>，只能逐段上色模拟代码块。"""
    try:
        rPr = run._element.get_or_add_rPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), fill)
        rPr.append(shd)
    except Exception:
        pass


def _append_code_lines(paragraph, code: str, size, color=None) -> None:
    lines = (code or "").rstrip("\n").split("\n")
    for i, line in enumerate(lines):
        body = line.replace("\t", "    ")
        lead = len(body) - len(body.lstrip(" "))
        # Word 会吃掉行首普通空格，缩进用不间断空格保住 —— Python 的缩进就是题目本身
        run = paragraph.add_run("\u00A0" * lead + body[lead:])
        _style_run(run, FONT_CODE, size or Pt(9.5), color)
        _shade_run(run)
        if i < len(lines) - 1:
            run.add_break()


def _render_question_text(paragraph, q_text: str, doc=None, color=None,
                          size=None, bold: bool = False):
    """渲染题目文本（解析、答案也用这一套，别再退回纯文本 run）

    支持:
    - LaTeX 公式 $...$ 和 $$...$$（OMML 原生公式，缺库/失败降级图片、Unicode）
    - Markdown **加粗**（转为普通加粗）
    - 纯文本直接输出
    """
    text = _sanitize_text(q_text)
    if not text:
        return
    font_size = size or SIZE_QUESTION

    for is_code, seg in _split_code_fences(text):
        if is_code:
            _append_code_lines(paragraph, seg, Pt(9.5), color)
            continue
        if not seg.strip():
            continue
        # 是否含公式：$...$ 包裹的，或没包裹的裸命令（\mu、\beta 等）
        # 代码段已经在上面走掉，bash 提示符里的 $ 不会再被误当公式
        has_math = ('$' in seg) or bool(re.search(r"\\[a-zA-Z]{2,}", seg))
        if has_math and (_HAS_MPL or _HAS_OMML):
            _render_latex_inline(paragraph, seg, docx_font_body(), font_size, doc, color, bold)
            continue
        parts = re.split(r'(\*\*.*?\*\*)', seg)
        for part in parts:
            if not part:
                continue
            if part.startswith('**') and part.endswith('**'):
                _add_run(paragraph, part[2:-2], docx_font_body(), font_size, True, color, bold)
            else:
                _add_run(paragraph, part, docx_font_body(), font_size, bold, color)


def _plain_text(text: str) -> str:
    """把 $...$ 与裸命令都转成可读 Unicode、去掉 ** 标记
    —— 用于放不下公式图片的窄格子（如答题卡题号）。"""
    out = _sanitize_text(text or "")
    # 答题卡这类窄格子放不下图片，围栏符号去掉、代码留成普通文字即可
    out = _FENCE_RE.sub(lambda m: m.group(1), out)
    out = re.sub(r"\$([^$]+)\$", lambda m: _latex_to_unicode(m.group(1)), out)
    out = _bare_latex_to_unicode(out)
    return out.replace("**", "")


# ═══════════════════════════════════════════════════════════════
# 主生成函数
# ═══════════════════════════════════════════════════════════════

def generate_exam_paper(
    exam_info: dict[str, Any],
    questions: list[dict[str, Any]],
    school_name: str = "",
    semester: str = "",
    show_answer_key: bool = False,
) -> io.BytesIO:
    """生成 Word 试卷文档

    Args:
        exam_info: 考试信息（title, subject, grade, total_score, duration, description 等）
        questions: 题目列表（已排序）
        school_name: 学校名称
        semester: 学年学期
        show_answer_key: 是否生成答案卷（True=教师答案卷, False=学生试卷）

    Returns:
        BytesIO 对象（可直接作为 HTTP 响应返回）
    """
    doc = Document()

    # ── 页面设置 ──
    section = doc.sections[0]
    section.page_width = Cm(21.0)   # A4
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.54)
    section.bottom_margin = Cm(2.54)
    section.left_margin = Cm(3.18)
    section.right_margin = Cm(3.18)

    # ── 默认样式 ──
    style = doc.styles['Normal']  # type: ignore[union-attr]
    style.font.name = docx_font_body()
    style.font.size = SIZE_QUESTION
    style._element.rPr.rFonts.set(qn('w:eastAsia'), docx_font_body())

    title = _sanitize_text(exam_info.get("title", "试卷"))
    subject = _sanitize_text(exam_info.get("subject", ""))
    grade = _sanitize_text(exam_info.get("target_grade", exam_info.get("grade", "")))
    total_score = exam_info.get("total_score", 100)
    duration = exam_info.get("duration", 45)
    description = _sanitize_text(exam_info.get("description", ""))

    # ── 考生信息栏 ──
    exam_title_text = f"{title}"
    if show_answer_key:
        exam_title_text += "（参考答案及解析）"

    _create_student_info_table(
        doc, school_name, exam_title_text,
        subject, grade, semester,
        description if not show_answer_key else "",
    )

    if show_answer_key:
        _add_paragraph(doc, "【机密·教师专用】", docx_font_heading(), Pt(10),
                       bold=True, color=COLOR_ANSWER,
                       alignment=WD_ALIGN_PARAGRAPH.CENTER, space_after=6)
    else:
        # 考试须知
        notice = f"注意事项：1. 本试卷满分 {total_score:.0f} 分，考试时间 {duration} 分钟。"
        notice += " 2. 选择题请将答案填涂在答题卡上，简答题请在答题纸上作答。"
        _add_paragraph(doc, notice, docx_font_body(), Pt(10), color=COLOR_LIGHT_GRAY,
                       space_before=4, space_after=6)

    # ── 按题型分组遍历（E1: 不漏题型、序号动态、标签走配置） ──
    question_number = 0

    for _gi, (type_key, group) in enumerate(ordered_type_groups(questions)):
        # 计算该题型总分
        type_total = sum(float(q.get("question_score", q.get("score", 5))) for q in group)

        # 题型标题
        label = section_label(type_key, _gi)
        _add_section_title(doc, title, label, type_total)

        # 逐题渲染
        for q in group:
            question_number += 1
            q_text = _sanitize_text(q.get("question_text", ""))
            # 正文内嵌图（早期「插入图片」留下的 Markdown）：先摘掉语法，稍后按 URL 嵌进配图区
            q_text, stem_urls = _extract_md_images(q_text)
            answer_urls: list[str] = []
            q_score = float(q.get("question_score", q.get("score", 5)))
            q_options = q.get("options")
            if isinstance(q_options, str):
                try:
                    q_options = json.loads(q_options)
                except (json.JSONDecodeError, TypeError):
                    q_options = None

            # 题目行
            p_q = _add_paragraph(doc, "", space_before=4, space_after=1)
            if show_answer_key:
                # 答案卷：题号后标注答案
                correct, answer_urls = _extract_md_images(
                    _sanitize_text(q.get("correct_answer", "")))
                _add_run(p_q, f"{question_number}. ", docx_font_body(), SIZE_QUESTION, bold=True)
                _render_question_text(p_q, q_text)
                _add_run(p_q, "  【答案】", docx_font_body(), Pt(11), bold=True, color=COLOR_ANSWER)
                # 答案本身也可能带公式（填空尤其常见），不能再走纯文本 run
                _render_question_text(p_q, correct, color=COLOR_ANSWER, size=Pt(11), bold=True)
                _add_run(p_q, f"  ({q_score:.0f}分)", docx_font_body(), Pt(10),
                         color=COLOR_LIGHT_GRAY)
            else:
                _add_run(p_q, f"{question_number}. ", docx_font_body(), SIZE_QUESTION, bold=True)
                _render_question_text(p_q, q_text)
                _add_run(p_q, f"  ({q_score:.0f}分)", docx_font_body(), Pt(10),
                         color=COLOR_LIGHT_GRAY)

            # 选项渲染
            option_urls: list[str] = []
            if type_key == "single" or type_key == "multiple":
                option_urls = _render_options(p_q, q_options, doc) or []
            elif type_key == "true_false":
                _render_true_false_options(p_q)

            # ── SVG 配图嵌入 ──
            svg_content = q.get("svg_content")
            has_svg = q.get("has_svg", 0)
            if svg_content and (has_svg or str(has_svg) == "1"):
                p_svg = _add_paragraph(doc, "", space_before=2, space_after=2)
                p_svg.alignment = WD_ALIGN_PARAGRAPH.CENTER
                svg_png = _svg_to_png(svg_content, width_cm=10, question_id=q.get("id", 0))
                if svg_png:
                    run = p_svg.add_run()
                    run.add_picture(svg_png, width=Cm(10))

            # ── 媒体文件嵌入（已上传的图片） ──
            # 同一道题里，配图清单与正文引用可能指向同一张图：共用一份已嵌集合去重
            embedded_urls: set[str] = set()
            media_files = q.get("media_files")
            if media_files:
                _embed_media_files(p_q, media_files, q.get("id", 0), done=embedded_urls)

            # 题干 / 选项 / 参考答案里的内嵌图统一嵌到本题配图区，
            # 否则 Word 里会原样印出 ![说明](/api/files/...) 这种文本
            inline_urls = list(dict.fromkeys(stem_urls + option_urls + answer_urls))
            if inline_urls:
                _embed_image_urls(p_q, inline_urls, q.get("id", 0), done=embedded_urls)

            # 简答题留空（仅在学生试卷中）
            if type_key == "short" and not show_answer_key:
                line_count = max(3, int(q_score / 2))
                _render_short_answer_lines(doc, line_count)

            # 答案卷：显示解析
            if show_answer_key:
                explanation, exp_urls = _extract_md_images(
                    _sanitize_text(q.get("explanation", "")))
                if explanation:
                    p_exp = _add_paragraph(doc, "", space_before=1, space_after=2)
                    _add_run(p_exp, "【解析】", docx_font_body(), Pt(10),
                             bold=True, color=COLOR_EXPLANATION)
                    # 旧写法用 _add_run 直接塞纯文本，解析里的 $...$ 公式整串原样印在
                    # 答案卷上（题干和选项都走公式渲染，只有解析漏了）
                    _render_question_text(p_exp, explanation,
                                          color=COLOR_EXPLANATION, size=Pt(10))
                if exp_urls:
                    p_exp_img = _add_paragraph(doc, "", space_before=1, space_after=2)
                    _embed_image_urls(p_exp_img, exp_urls, q.get("id", 0), done=embedded_urls)
                # 知识点
                kp = _sanitize_text(q.get("knowledge_points", ""))
                if kp:
                    p_kp = _add_paragraph(doc, "", space_before=0, space_after=2)
                    _add_run(p_kp, "【知识点】", docx_font_body(), Pt(9),
                             bold=True, color=COLOR_LIGHT_GRAY)
                    _add_run(p_kp, kp, docx_font_body(), Pt(9),
                             color=COLOR_LIGHT_GRAY)

    # ── 页脚：页码 ──
    _add_page_number(doc)

    # ── 生成输出 ──
    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf


def generate_answer_key(
    exam_info: dict[str, Any],
    questions: list[dict[str, Any]],
    school_name: str = "",
    semester: str = "",
) -> io.BytesIO:
    """生成教师答案卷（含答案和解析）"""
    return generate_exam_paper(
        exam_info=exam_info,
        questions=questions,
        school_name=school_name,
        semester=semester,
        show_answer_key=True,
    )


def _add_page_number(doc):
    """为文档添加页码（页脚居中）"""
    for section in doc.sections:
        footer = section.footer
        footer.is_linked_to_previous = False
        p = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER

        # 使用 Word 域代码实现页码
        run = p.add_run()
        fld_char1 = OxmlElement('w:fldChar')
        fld_char1.set(qn('w:fldCharType'), 'begin')
        run._element.append(fld_char1)

        run2 = p.add_run()
        instr = OxmlElement('w:instrText')
        instr.set(qn('xml:space'), 'preserve')
        instr.text = ' PAGE '
        run2._element.append(instr)

        run3 = p.add_run()
        fld_char2 = OxmlElement('w:fldChar')
        fld_char2.set(qn('w:fldCharType'), 'end')
        run3._element.append(fld_char2)

        # 居中
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER


def generate_answer_sheet(
    exam_info: dict[str, Any],
    questions: list[dict[str, Any]],
    school_name: str = "",
    semester: str = "",
) -> io.BytesIO:
    """生成答题卡（选择题填涂区域 + 简答题作答区）

    学校名与学期此前不收，导致答题卡页眉与试卷/答案卷对不上 ——
    同一场考试三份文档抬头不一致，监考收发时容易混。
    """
    doc = Document()

    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(2.0)
    section.right_margin = Cm(2.0)

    style = doc.styles['Normal']  # type: ignore[union-attr]
    style.font.name = docx_font_body()
    style.font.size = Pt(11)
    style._element.rPr.rFonts.set(qn('w:eastAsia'), docx_font_body())

    title = _sanitize_text(exam_info.get("title", "试卷"))

    _head = "  ".join(x for x in (_sanitize_text(school_name or ""), title,
                                  _sanitize_text(semester or "")) if x)
    _add_paragraph(doc, f"{_head} — 答题卡", docx_font_heading(), SIZE_SUBTITLE,
                   bold=True, alignment=WD_ALIGN_PARAGRAPH.CENTER, space_after=6)

    # 考生信息
    table_info = doc.add_table(rows=1, cols=4)
    table_info.alignment = WD_TABLE_ALIGNMENT.CENTER
    info_cells = table_info.rows[0].cells
    labels = ["姓名：________", "班级：________", "考号：________", "得分：________"]
    for i, lbl in enumerate(labels):
        info_cells[i].text = lbl
        for paragraph in info_cells[i].paragraphs:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER

    _add_paragraph(doc, "", space_after=6)

    # 按题型生成填涂区域（E1: 与试卷同一套分组/标签；未知题型走简答作答区，不再漏出答题卡）
    question_number = 0

    for _gi, (type_key, group) in enumerate(ordered_type_groups(questions)):
        label = section_label(type_key, _gi)

        if type_key in ("single", "multiple"):
            _add_paragraph(doc, label, docx_font_heading(), SIZE_SECTION, bold=True, space_before=6, space_after=4)

            # 创建填涂表格（每行 5 题）
            cols = 5
            rows_count = (len(group) + cols - 1) // cols
            table = doc.add_table(rows=rows_count, cols=cols)
            table.alignment = WD_TABLE_ALIGNMENT.CENTER

            idx = 0
            for r in range(rows_count):
                for c in range(cols):
                    if idx < len(group):
                        q = group[idx]
                        question_number += 1
                        num = question_number
                        cell = table.rows[r].cells[c]
                        # 选项个数按题目实际有几个来印（旧写法写死 4/5 个，
                        # 三选项的题多印 [D]、六选项的题少印一格，学生无从填涂）
                        _opts = q.get("options")
                        if isinstance(_opts, str):
                            try:
                                _opts = json.loads(_opts)
                            except (json.JSONDecodeError, TypeError):
                                _opts = None
                        _n = len(_opts) if isinstance(_opts, dict) and _opts else 4
                        _marks = " ".join(f"[{chr(65 + i)}]" for i in range(min(max(_n, 2), 8)))
                        cell.text = f"{num}. {_marks}"
                        for paragraph in cell.paragraphs:
                            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                            for run in paragraph.runs:
                                run.font.size = Pt(10)
                        idx += 1

        elif type_key == "true_false":
            _add_paragraph(doc, label, docx_font_heading(), SIZE_SECTION, bold=True, space_before=6, space_after=4)

            # 判断题每行 8 题
            p_tf = _add_paragraph(doc, "", space_after=4)
            for q in group:
                question_number += 1
                _add_run(p_tf, f"{question_number}. [对] [错]    ")

        elif type_key == "short":
            _add_paragraph(doc, label, docx_font_heading(), SIZE_SECTION, bold=True, space_before=6, space_after=4)
            for q in group:
                question_number += 1
                # 答题卡格子里放不下公式图片，而且截断会把 $...$ 切成半边 —— 先转可读文本再截
                # 内嵌图语法在答题卡格子里既放不下也没意义：摘掉语法只留文字
                q_text = _plain_text(_extract_md_images(q.get("question_text", ""))[0])[:40]
                _add_paragraph(doc, f"{question_number}. {q_text}", docx_font_body(), Pt(10),
                               space_before=2, space_after=1)
                _render_short_answer_lines(doc, 4)

        else:
            # E1(答题卡漏题实锤): 旧实现只认识单选/多选/判断/简答四个分支 ——
            # 填空题、作文、主观题和任何新题型在这张答题卡上**整节消失**，学生无从作答。
            # 兜底统一给作答区：填空 2 行；其余按分值给 4~8 行。
            _add_paragraph(doc, label, docx_font_heading(), SIZE_SECTION, bold=True, space_before=6, space_after=4)
            for q in group:
                question_number += 1
                # 内嵌图语法在答题卡格子里既放不下也没意义：摘掉语法只留文字
                q_text = _plain_text(_extract_md_images(q.get("question_text", ""))[0])[:40]
                _add_paragraph(doc, f"{question_number}. {q_text}", docx_font_body(), Pt(10),
                               space_before=2, space_after=1)
                try:
                    _score = float(q.get("question_score", q.get("score", 5)))
                except (TypeError, ValueError):
                    _score = 5.0
                if type_key == "fill":
                    _lines = 2
                else:
                    _lines = min(8, max(4, int(_score / 2)))
                _render_short_answer_lines(doc, _lines)

    _add_page_number(doc)

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
