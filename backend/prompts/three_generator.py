"""3D 课件（three.js）生成器：提示词 → 解析 → 体检 → 拼进骨架。

与 2D 实验页最大的流程差别：2D 是「模型产整页 HTML，我们剥壳存盘」；
3D 是「模型只产四个插槽，整页由 backend.prompts.three_skeleton 拼」。
原因见 three_skeleton.py 顶部注释：骨架不进模型输出，token 省一半、截断风险降一档、
失败能定位到「场景代码写错」而不是「整页哪都可能是错的」。

两条产出模式：
  code  模型写 build/apply 函数（表达力强，默认）
  json  模型只写 JSON 场景描述（骨架内置解释器执行，稳；code 连续失败时自动降级）
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import pathlib
from typing import Any

from backend.prompts import three_skeleton
from backend.prompts.three_recipes import recipe_brief, recipe_label, recipe_of

# scene 代码的长度上限（字符）。与预算表 AI_TOKENS_THREE_HTML 是一对：
# 额度是给模型写不完的容错，上限是防止它把装饰件写到截断 —— 截断的产物比短一点的产物糟得多。
MAX_SCENE_CHARS = 14000
SCENE_LEN_BUDGET_LINES = 320
MAX_PARAMS = 14
MAX_ANNOTATIONS = 16
MAX_STEPS = 8

# 违规写法 → 人话说明。命中即拒绝落盘：3D 页面一旦带着这些写法存进资源库，
# 学生点开就是白屏，而且没人知道为什么（历史上 2D 课件吃过同样的亏）。
FORBIDDEN: tuple[tuple[str, str], ...] = (
    (r"three\.min\.js", "引用了已删除的 UMD 构建 three.min.js（r160 起不存在）"),
    (r"(?:https?:)?//(?:cdn\.|unpkg|jsdelivr|cdnjs)", "引用了外部 CDN，校园网无外网必然白屏"),
    (r"importmap|import\s+[\w{*]", "用了 ES 模块语法，骨架是普通脚本"),
    (r"\bexport\s", "用了 ES 模块语法，骨架是普通脚本"),
    (r"new\s+THREE\.WebGLRenderer", "自己建渲染器：骨架已建好，重复建会互相覆盖"),
    (r"new\s+THREE\.Scene\s*\(", "自己建场景：请把物体加进 api.root"),
    (r"new\s+THREE\.PerspectiveCamera", "自己建相机：骨架已建好并负责取景"),
    (r"new\s+THREE\.OrbitControls", "自己建控制器：骨架已建好"),
    (r"new\s+THREE\.(?:CSS2DRenderer|WebGLRenderer)", "自己建渲染/标注层：骨架已建好"),
    (r"GLTFLoader|FBXLoader|OBJLoader|TextureLoader|CubeTextureLoader|\.glb|\.fbx|\.hdr|\.ktx2",
     "加载外部模型/贴图：内网没有资产库，必然加载失败"),
    (r"\bTHREE\.Geometry\s*\(|\bFace3\b", "用了 r125 就移除的旧几何 API"),
    (r"outputEncoding|sRGBEncoding|LinearEncoding|physicallyCorrectLights|useLegacyLights",
     "用了已废弃的色彩/光照 API（r152+ 改为 outputColorSpace）"),
    (r"requestAnimationFrame|setInterval|setTimeout\s*\(\s*function", "自己起动画循环：请改用 api.onTick"),
    # 服务端会拿 node 真跑一遍这段代码（桩试跑），所以「能碰到机器」的写法一律静态判死，
    # 不等它跑起来再发现 —— 跑起来才发现就太晚了。
    (r"\brequire\s*\(|\bprocess\s*\.|child_process|\b__dirname\b|new\s+Function\s*\(",
     "用了 Node 能力（require/process/child_process/Function 构造器），服务端试跑会碰到机器本身"),
    # 实测漏网两条：globalThis.fetch() 与 import('https://…') 都不匹配上面任何一条，
    # 而桩试跑是「真执行」—— 结果服务器被模型写的代码驱动着发了一个外网请求（SSRF/外传面）。
    # 光靠遮蔽挡不住（import() 是语法，遮蔽不掉），所以这一层必须以静态拒绝为主。
    (r"\bfetch\s*\(|\bimport\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|new\s+Worker\s*\(",
     "用了出网或另起执行体的写法（fetch/import()/XHR/WebSocket/Worker），3D 课件没有理由需要"),
    (r"while\s*\(\s*(?:1|true)\s*\)|for\s*\(\s*;\s*;\s*\)", "写了死循环（课堂机器会直接卡死）"),
    (r"document\.write|\balert\s*\(|\beval\s*\(", "用了会破坏页面或弹窗打扰的写法"),
    (r"</script", "场景代码里出现了 </script，会截断脚本块"),
    (r"\bwindow\.(?:THREE|__THREE_SPEC__)\s*=", "覆写了骨架的全局对象"),
)

_BLOCK_RE = re.compile(r"```[ \t]*(meta|scene|params|annotations|sceneJson|css)\b[^\n]*\n(.*?)```",
                       re.S | re.I)
_SECTION_RE = re.compile(r"^#{1,4}\s*(meta|scene|params|annotations|sceneJson|css)\b[^\n]*$", re.M | re.I)
# 通用围栏扫描：模型基本不会老实用我们规定的 info string，实测 qwen3.7-flash 直接交 ```json + ```js。
_ANY_FENCE_RE = re.compile(r"```([a-zA-Z0-9_+-]*)[ \t]*\n(.*?)```", re.S)

_NAMED_KEYS = {"meta": "meta", "scene": "scene", "params": "params",
               "annotations": "annotations", "scenejson": "sceneJson", "css": "css"}


def _looks_json(text: str) -> bool:
    t = text.strip()
    return t.startswith("{") or t.startswith("[")


def _classify(info: str, body: str) -> str | None:
    """按 info 标记认；认不出就按内容形状认。

    形状判断的顺序有讲究：params 与 annotations 都是 JSON 数组，靠首项的键区分
    （key/label 是参数，text/position 是标注）；sceneJson 也带 objects，必须先于 meta 判。
    """
    key = _NAMED_KEYS.get((info or "").lower())
    if key:
        return key

    t = body.strip()
    if "function build" in t or ("THREE" in t and "api.root" in t and not _looks_json(t)):
        return "scene"
    if _looks_json(t):
        data = _quick_json(t)
        if isinstance(data, dict):
            if "objects" in data:
                return "sceneJson"
            if "title" in data or "note" in data:
                return "meta"
        if isinstance(data, list) and data and isinstance(data[0], dict):
            first = data[0]
            if "key" in first or "label" in first:
                return "params"
            if "text" in first and "position" in first:
                return "annotations"
    if t.lower().startswith(("<!doctype html", "<html")):
        return "raw_html"
    return None


def _quick_json(text: str):
    """只为分类用的轻量解析：容错交给后面 _loads 的统一关口，这里不求修复只求别误判。"""
    try:
        return json.loads(text)
    except Exception:
        return None


# ══════════════════════════════════════════════════════════════
# 提示词组装
# ══════════════════════════════════════════════════════════════

def _fmt(template: str, **kwargs: Any) -> str:
    """占位符替换复用 html_generator 的口径：只认 {word}，CSS/JSON 里的花括号原样保留。"""
    from backend.prompts.html_generator import _prompt_format
    return _prompt_format(template, **kwargs)


def build_three_prompt(
    *,
    topic: str = "",
    subject: str = "",
    grade: str = "",
    custom_prompt: str = "",
    recipe: str = "free",
    rag_context: str = "",
    mode: str = "code",
) -> str:
    subject_info = " / ".join([x for x in (subject, grade) if x]) or "通用"
    req = (custom_prompt or "").strip() or "无额外要求，按该学科常规教学设计。"
    rk = recipe_of(recipe)

    if mode == "json":
        return _fmt(
            THREE_PROMPT_JSON,
            topic_block=f"主题：{topic or req}\n学科/年级：{subject_info}\n老师要求：{req}",
            recipe_label=rk["label"],
            recipe_brief=recipe_brief(recipe),
        )

    return _fmt(
        THREE_PROMPT_CODE,
        topic=topic or req,
        subject_info=subject_info,
        custom_prompt=req,
        recipe_label=rk["label"],
        recipe_brief=recipe_brief(recipe),
        rag_context=(rag_context or "（无检索结果，按学科常识设计，但不要编造数据）"),
        scene_lines=SCENE_LEN_BUDGET_LINES,
        api_doc=_API_DOC,
        meta_doc=_META_DOC,
        params_doc=_PARAMS_DOC,
        annot_doc=_ANNOT_DOC,
        # 注意：_prompt_format 只扫模板本身，值里的 {scene_lines} 不会被替换，
        # 所以长度预算在这里显式代入（否则界面上会看到一串花括号）
        rules=_RULES.replace("{scene_lines}", str(SCENE_LEN_BUDGET_LINES)),
        example=_EXAMPLE,
    )


# ══════════════════════════════════════════════════════════════
# 解析
# ══════════════════════════════════════════════════════════════

_KEYS = ("meta", "scene", "params", "annotations", "sceneJson", "css")


def parse_three_output(text: str) -> dict[str, str]:
    """把模型输出拆成插槽。三种写法都要接得住：

    1) ```meta / ```scene / ```params / ```annotations 四个具名块（我们要求的写法）
    2) ```json / ```js 这类通用围栏（实测绝大多数模型就这样，靠内容形状认）
    3) ### meta 小节标题分节；以及彻底无视格式、直接交整页 HTML（raw_html 分支）
    """
    src = text or ""
    out: dict[str, str] = {}

    # 第一遍：具名围栏，命中就是权威
    for name, body in _BLOCK_RE.findall(src):
        key = _NAMED_KEYS.get(name.lower(), "sceneJson" if name.lower() == "scenejson" else None)
        if key and key not in out and body.strip():
            out[key] = body.strip()

    # 第二遍：还缺的槽位，用通用围栏按形状补
    for info, body in _ANY_FENCE_RE.findall(src):
        if not body.strip():
            continue
        key = _classify(info, body)
        if key and key not in out:
            out[key] = body.strip()

    # 第三遍：小节标题
    if not out:
        marks = list(_SECTION_RE.finditer(src))
        for i, m in enumerate(marks):
            key = _NAMED_KEYS.get(m.group(1).lower())
            end = marks[i + 1].start() if i + 1 < len(marks) else len(src)
            body = re.sub(r"^```[a-zA-Z]*\s*", "", src[m.end():end].strip())
            body = re.sub(r"```\s*$", "", body).strip()
            if key and key not in out and body:
                out[key] = body

    return out


def _loads(raw: Any, name: str, problems: list[str]) -> Any:
    """JSON 模式里 params/annotations 就嵌在 sceneJson 对象内部，传进来的已经是 list/dict。

    以前直接 str() 再 json.loads，Python 的单引号 repr 必然解析失败 ——
    报错说「params 不是 JSON」，其实是它自己把已经解析好的东西弄坏了。
    """
    if raw is None:
        return None
    if isinstance(raw, (list, dict)):
        return raw
    body = str(raw).strip()
    if body == "":
        return None
    body = re.sub(r"^```[a-zA-Z]*\s*", "", body)
    body = re.sub(r"```\s*$", "", body).strip()
    try:
        return json.loads(body)
    except (json.JSONDecodeError, TypeError):
        pass
    from backend import ai_json
    got = ai_json.try_parse(body)
    if got is not None:
        problems.append(f"提示：{name} 不是严格 JSON，已按容错方式修复后使用")
        return got
    problems.append(f"{name} 无法解析为 JSON")
    return None


_FUNC_BODY_RE = re.compile(r"function\s+(?:build|apply)\s*\([^)]*\)\s*\{")


def _strip_known_functions(code: str) -> str:
    """把 build / apply 的函数体挖掉，剩下的就是「顶层残留」。

    顶层出现 api./THREE. 一定是错的：骨架的 api 只在 build(THREE, api) 调用期间存在。
    这类写法静态剥壳看不出来，只有真机跑才有反应 —— 所以必须在落盘前用结构判掉。
    """
    out: list[str] = []
    i = 0
    while True:
        m = _FUNC_BODY_RE.search(code, i)
        if not m:
            out.append(code[i:])
            break
        out.append(code[i:m.start()])
        depth, j = 1, m.end()
        while j < len(code) and depth:
            ch = code[j]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            j += 1
        i = j
    return "".join(out)


def _scan_top_level(code: str) -> list[str]:
    rest = _strip_known_functions(code)
    # 注释与字符串里的 api. 不算，先粗剥一层
    rest = re.sub(r"/\*.*?\*/", " ", rest, flags=re.S)
    rest = re.sub(r"//[^\n]*", " ", rest)
    rest = re.sub(r"(\"[^\"\n]*\"|'[^'\n]*')", "''", rest)
    hits = []
    if re.search(r"\bapi\s*\.", rest):
        hits.append("build/apply 之外用了 api（骨架的 api 只在 build 调用时存在，"
                    "顶层执行时还没定义，整段动画会直接 ReferenceError）")
    if re.search(r"\bnew\s+THREE\s*\.", rest):
        hits.append("build/apply 之外就 new 了三维对象（此时场景还没建好）")
    return hits


def _scan_forbidden(code: str) -> list[str]:
    """命中哪条就带上哪段原文。

    只说「用了会破坏页面或弹窗打扰的写法」，谁都改不动 —— 报错必须指到那一行，
    否则排查等于重跑一次生成。
    """
    hits = []
    for pat, why in FORBIDDEN:
        m = re.search(pat, code)
        if m:
            line = code[:m.start()].count("\n") + 1
            hits.append("%s（第 %d 行命中：%s）" % (why, line, m.group(0).strip()[:40]))
    return hits


def _pick(spec: dict[str, str], meta: Any, names: tuple[str, ...]):
    """按别名顺序在插槽里找，再找 meta 对象里的同名字段。"""
    for n in names:
        if spec.get(n):
            return spec.get(n)
    if isinstance(meta, dict):
        for n in names:
            if meta.get(n) is not None:
                return meta.get(n)
    return None


def _check_params(params: Any, problems: list[str]) -> list[dict[str, Any]]:
    if not isinstance(params, list) or not params:
        problems.append("params 必须是非空 JSON 数组")
        return []
    if len(params) > MAX_PARAMS:
        problems.append(f"params 最多 {MAX_PARAMS} 个（当前 {len(params)}）")
        params = params[:MAX_PARAMS]
    seen: set[str] = set()
    ok: list[dict[str, Any]] = []
    for i, p in enumerate(params):
        if not isinstance(p, dict):
            problems.append(f"params[{i}] 不是对象")
            continue
        key = str(p.get("key") or "").strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,23}", key):
            problems.append(f"params[{i}] 的 key「{key}」必须是英文标识符")
            continue
        if key in seen:
            problems.append(f"params 里 key「{key}」重复")
            continue
        seen.add(key)
        if not p.get("label"):
            p["label"] = key
        if p.get("options") and not isinstance(p["options"], list):
            problems.append(f"params「{key}」的 options 必须是数组")
            p.pop("options", None)
        if p.get("type") != "toggle" and not p.get("options"):
            for f in ("min", "max", "step", "value"):
                if p.get(f) is not None and not isinstance(p[f], (int, float)):
                    problems.append(f"params「{key}」的 {f} 必须是数字")
        ok.append(p)
    if not ok:
        problems.append("params 里没有一个合法参数")
    return ok


def _check_annotations(anns: Any, problems: list[str]) -> list[dict[str, Any]]:
    if anns is None:
        return []
    if not isinstance(anns, list):
        problems.append("annotations 必须是 JSON 数组")
        return []
    if len(anns) > MAX_ANNOTATIONS:
        problems.append(f"annotations 最多 {MAX_ANNOTATIONS} 条（当前 {len(anns)}）")
        anns = anns[:MAX_ANNOTATIONS]
    out = []
    for i, a in enumerate(anns):
        if not isinstance(a, dict) or not a.get("text"):
            problems.append(f"annotations[{i}] 缺少 text")
            continue
        pos = a.get("position")
        if not (isinstance(pos, list) and len(pos) == 3 and all(isinstance(x, (int, float)) for x in pos)):
            problems.append(f"annotations[{i}] 的 position 必须是 [x,y,z] 三个数字")
            continue
        a["text"] = str(a["text"])[:40]
        out.append(a)
    return out


# ══════════════════════════════════════════════════════════════
# 体检
# ══════════════════════════════════════════════════════════════

_SMOKE_HARNESS = r"""
const mk = () => new Proxy(function () {}, {
  get(t, k) {
    if (k === Symbol.toPrimitive) return () => 0
    if (k === 'then' || k === 'inspect' || k === Symbol.iterator) return undefined
    return mk()
  },
  apply() { return mk() },
  construct() { return mk() },
  has() { return true },
})
// 这是「在服务进程里跑模型写的代码」，能碰机器/能出网的东西必须先摘掉。
// 实测过三轮漏网：① require('fs') 能读服务器文件；② process.exit() 让试跑静默通过；
// ③ globalThis.fetch() 真的发出外网请求（遮蔽 var process 挡不住 globalThis）。
// 所以：局部 var 遮蔽 + globalThis 上真摘除，两道一起上；静态拒绝仍是主力。
const REAL_PROCESS = globalThis.process
var require = undefined, process = undefined, Buffer = undefined, module = undefined
var exports = undefined, __dirname = '', __filename = ''
for (const k of ['fetch', 'XMLHttpRequest', 'WebSocket', 'EventSource', 'Worker']) {
  try { globalThis[k] = undefined } catch (e) {}
}
try { globalThis.process = undefined } catch (e) {}
if (REAL_PROCESS && REAL_PROCESS.on) {
  // 异步里炸的错（Promise/import()）默认不进 catch，会静默溜过试跑
  REAL_PROCESS.on('unhandledRejection', (r) => {
    console.error('SMOKEBUILD:' + (r && r.constructor && r.constructor.name) + ':' + (r && r.message))
  })
}
global.THREE = mk(); global.window = mk(); global.document = mk(); global.localStorage = mk()
// 模型代码里的 console.log 会刷屏，但报错必须能出来：先留一份真 error 再改写 console
const SMOKE_OUT = console.error.bind(console)
global.console = { log() {}, warn() {}, error() {} }
var TICKS = []
var apiBase = {
  onTick: function (fn) { if (typeof fn === 'function') TICKS.push(fn) },
  label: function () { return mk() },
  find: function () { return mk() },
  rebuild: function () {}, setInfo: function () {},
  size: function () { return { w: 100, h: 100 } },
  color: function () { return mk() },
  state: new Proxy({}, { get: function () { return 1 }, has: function () { return true } }),
  root: mk(), scene: mk(), camera: mk(), controls: mk(), renderer: mk(),
  helpers: mk(), grid: mk(), axes: mk(), labels: [],
}
const api = new Proxy(apiBase, {
  get: function (t, k) { return k in t ? t[k] : mk() },
  has: function () { return true },
})
__CODE__
try {
  if (typeof build === 'function') { build(THREE, api); if (typeof apply === 'function') apply(THREE, api) }
  // 关键：动画里的错要跑一帧才看得见，只调 build 等于没测
  for (var i = 0; i < TICKS.length; i++) { TICKS[i](0.016, 0.1); TICKS[i](0.016, 0.2) }
} catch (e) {
  SMOKE_OUT('SMOKEBUILD:' + (e && e.constructor && e.constructor.name) + ':' + (e && e.message))
}
"""


def _smoke_enabled() -> bool:
    """桩试跑能不能跑：默认开；现场不放心可以用 SMARTKB_THREE_SMOKE=0 关掉。

    关掉只是少一道判废（出网/Node 能力的静态拒绝仍在），
    代价是「用了没定义过的变量」这类只有真执行才暴露的错会漏到浏览器里。
    """
    import os
    return (os.environ.get("SMARTKB_THREE_SMOKE", "1") or "").strip() != "0"


def _node_smoke_run(code: str) -> tuple[bool, str]:
    """在桩环境里真把 build/apply 跑一遍，专抓 ReferenceError。

    为什么需要它：`incidentRay is not defined` 这种错，语法检查过、剥壳过、围栏形状也对，
    只有跑起来才炸 —— 而它炸在动画里，页面上看着「只是没动」，是最难发现的一类坏页面
    （2026-12-03 批量验收里 free 形态就是这么漏网的）。
    桩用 Proxy 兜住一切属性访问，所以只有「变量根本没定义」才会露出来，
    不会因为算出 NaN 而误报。判定保守：ReferenceError 致命（走 json 兜底重试），
    其它异常只作提示。没有 node 的机器（学校服务器多半没有）直接跳过，不阻断生成。
    """
    import shutil
    import subprocess
    if not _smoke_enabled():
        return True, ""
    node = shutil.which("node")
    if not node:
        return True, ""
    tmp = pathlib.Path(tempfile.gettempdir()) / "smartkb_three_smoke.js"
    try:
        tmp.write_text(_SMOKE_HARNESS.replace("__CODE__", code), encoding="utf-8")
        # 内存给个硬顶：模型写出 1e8 个对象时不该把服务进程拖垮
        r = subprocess.run([node, "--max-old-space-size=192", tmp], capture_output=True, timeout=8)
    except subprocess.TimeoutExpired:
        # 桩环境里 8 秒跑不完，基本只有死循环/极重计算两种可能；
        # 放过它的代价是课堂上一台机器卡死，判死的代价只是白跑一次兜底 —— 取前者。
        return False, "场景代码在桩环境里 8 秒没跑完（疑似死循环或计算量过大）"
    except Exception:
        return True, ""
    err = (r.stderr or b"").decode("utf-8", "replace")
    m = re.search(r"ReferenceError: (\w+) is not defined", err)
    if m:
        return False, f"代码里用了没定义过的 {m.group(1)}（真机跑必然报错）"
    m2 = re.search(r"SMOKEBUILD:(\w+):(.{0,80})", err)
    if m2 and m2.group(1) == "ReferenceError":
        return False, "场景代码运行时报错：" + m2.group(2)
    if m2:
        return True, "提示：桩环境试跑出现 " + m2.group(1) + "（不一定是真错，人工核对一下）"
    return True, ""


def _node_syntax_ok(code: str) -> tuple[bool, str]:
    """有 node 就做一次真语法校验；生产机不一定装 node，拿不到就跳过（不阻断生成）。"""
    import shutil
    node = shutil.which("node")
    if not node:
        return True, ""
    tmp = pathlib.Path(tempfile.gettempdir()) / "smartkb_three_scene.js"
    try:
        tmp.write_text(code, encoding="utf-8")
        r = subprocess.run([node, "--check", str(tmp)], capture_output=True, timeout=10)
    except Exception:
        return True, ""
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        brief = next((ln.strip() for ln in err if "SyntaxError" in ln), "")
        return False, (brief or (err[0] if err else "scene 代码语法错误"))[:160]
    return True, ""


def validate_three_spec(spec: dict[str, str]) -> tuple[bool, list[str]]:
    """返回 (能不能落盘, 问题清单)。

    3D 页面坏掉的样子比 2D 更隐蔽（画布一片空白、控制台一行红字），
    学生不会报告、老师也看不出来 —— 所以宁可当场报错重试，也不存半成品进资源库。
    """
    from backend import ai_json

    problems: list[str] = []

    if spec.get("raw_html"):
        html = spec["raw_html"]
        ok, why = ai_json.looks_like_html(html), ""
        if not ok:
            return False, ["模型输出的整页 HTML 不合格"]
        bad, why = ai_json.html_is_complete(html)
        if not bad:
            problems.append(f"整页 HTML 不完整：{why}")
        bad, why = ai_json.js_guards_ok(html)
        if not bad:
            problems.append(f"页面脚本有问题：{why}")
        hits = _scan_forbidden(re.sub(r"<script[^>]*>.*?</script>", " ", html, flags=re.S))
        problems.extend(hits)
        # 关键校验：整页里得真的有三维引擎的痕迹。
        # 不查这一步的话，模型「无视格式、直接交一张 2D 页」也会被收下、
        # 存成 3D 资源并标 render='three' —— 老师拿到的是 2D，报表里的 3D 占比还是脏的。
        three_evidence = (
            three_skeleton.VENDOR_SCRIPT in html
            or bool(re.search(r"\bTHREE\.\w+", html))
            or bool(re.search(r"/(?:cdn\.jsdelivr\.net/npm|unpkg\.com|cdnjs\.cloudflare\.com)/three", html, re.I))
        )
        if not three_evidence:
            problems.append("整页里没有三维引擎的痕迹（既没引内置 three，也没用 THREE.），"
                            "这其实是一张普通网页，不该按 3D 资源保存")
        fatal = [p for p in problems if not p.startswith("提示：")]
        return (not fatal), problems

    scene = (spec.get("scene") or "").strip()
    scene_json_raw = spec.get("scenejson") or spec.get("sceneJson")
    if not scene and not scene_json_raw:
        return False, ["既没有 scene 代码块，也没有 sceneJson 代码块"]

    meta = _loads(spec.get("meta"), "meta", problems)
    if scene_json_raw and not isinstance(meta, dict):
        meta = _loads(scene_json_raw, "sceneJson", problems)
    if not isinstance(meta, dict):
        problems.append("meta 必须是 JSON 对象")
        meta = {}
    title = str(meta.get("title") or "").strip()
    if not title:
        problems.append("meta.title 不能为空")
    elif len(title) > 60:
        problems.append(f"meta.title 过长（{len(title)} 字）")

    steps = meta.get("steps") or []
    if not isinstance(steps, list):
        problems.append("meta.steps 必须是数组")
        steps = []
    elif len(steps) > MAX_STEPS:
        problems.append(f"meta.steps 最多 {MAX_STEPS} 条（当前 {len(steps)}）")
        steps = steps[:MAX_STEPS]

    # 别名兼容：模型经常把四块内容合成一个 JSON 交出来，键名还各样（parameters/controls/markers）。
    # 认这些别名不是迁就，而是「内容对、键名不巧」不该判废整页 —— 判废的代价是白等一次生成。
    params = _check_params(_loads(_pick(spec, meta, ("params", "parameters", "controls")), "params", problems), problems)
    anns = _check_annotations(_loads(_pick(spec, meta, ("annotations", "labels", "markers")), "annotations", problems), problems)

    if scene:
        if len(scene) > MAX_SCENE_CHARS:
            problems.append(f"scene 代码过长（{len(scene)} 字符，上限 {MAX_SCENE_CHARS}）："
                        "请删掉装饰件与重复标注，只保留讲清知识点必需的部分")
        if "function build" not in scene:
            problems.append("scene 里必须定义 function build(THREE, api)")
        problems.extend(_scan_forbidden(scene))
        good, why = ai_json.js_guards_ok(f"<script>{scene}</script>")
        if not good:
            problems.append(why)
        good, why = _node_syntax_ok(scene)
        if not good:
            problems.append(f"scene 代码语法错误：{why}")
        problems.extend(_scan_top_level(scene))
        good, why = _node_smoke_run(scene)
        if not good:
            problems.append(why)
        elif why:
            problems.append(why)

    spec["_meta"] = meta            # type: ignore[assignment]
    spec["_params"] = params          # type: ignore[assignment]
    spec["_annotations"] = anns       # type: ignore[assignment]
    spec["_scene_json"] = (meta if (scene_json_raw and not scene) else None)  # type: ignore[assignment]
    _scan_scene_json_objects(spec, problems)
    # 「提示：」开头的不致命（页面能用，只是该提醒），其余一律拒绝落盘
    fatal = [p for p in problems if not p.startswith("提示：")]
    return (not fatal), problems


def _scan_scene_json_objects(spec: dict[str, str], problems: list[str]) -> None:
    """JSON 模式里的未知图元只提醒不拦停。

    骨架会跳过不认识的 type，页面照样能开；但「模型发明了个图元」必须留下记录，
    否则就是悄悄少画一个物体 —— 老师看不出，学生更看不出。
    """
    scene_json_raw = spec.get("scenejson") or spec.get("sceneJson")
    if not scene_json_raw or (spec.get("scene") or "").strip():
        return
    data = _quick_json(str(scene_json_raw).strip())
    if not isinstance(data, dict):
        return
    seen: set[str] = set()

    def walk(nodes) -> None:
        if not isinstance(nodes, list):
            return
        for n in nodes:
            if not isinstance(n, dict):
                continue
            t = str(n.get("type") or "")
            if t and t not in three_skeleton.GEOM_TYPES:
                seen.add(t)
            walk(n.get("children"))

    walk(data.get("objects"))
    if seen:
        problems.append("提示：场景描述里有骨架不认识的图元（已跳过）：" + "、".join(sorted(seen)))


# ══════════════════════════════════════════════════════════════
# 本地化 + 拼装
# ══════════════════════════════════════════════════════════════

_CDN_THREE_SRC_RE = re.compile(
    r"""(src=["'])(?:https?:)?//"""
    r"""(?:cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|fastly\.jsdelivr\.net)"""
    r"""/(?:npm/|cdn/|ajax/libs/)?three(?:\.js)?[@/][^"'<>\s]*\.js""",
    re.I,
)


def localize_three_refs(html: str) -> str:
    """把模型可能写出来的 three CDN 链接改指内置副本（与 Chart.js/KaTeX 同一套路）。

    只动 src 属性：`import ... from 'https://...'` 那种模块写法改指 IIFE 包只会破得更隐蔽，
    而它本来就在体检的 import 规则里被拦下了，走不到这一步。
    """
    return _CDN_THREE_SRC_RE.sub(lambda m: m.group(1) + three_skeleton.VENDOR_SCRIPT, html)


def stamp_three_meta(html: str, recipe: str = "") -> str:
    """给「模型无视格式、直接交整页」的产物补上骨架那三条 meta。

    不补的话，这类页面在报表里只有 DB 一条记录，
    `backfill_three_render.py` 靠文件里的 meta 认 3D —— 同一件事两种页面两种口径，
    回填出来的数一定对不上现场。
    """
    tags = (f'<meta name="smartkbs:render" content="three">'
            f'<meta name="smartkbs:recipe" content="{three_skeleton._html_safe(recipe or "free")}">'
            f'<meta name="smartkbs:three" content="{three_skeleton.VENDOR_VERSION}">')
    if "smartkbs:render" in html:
        return html
    m = re.search(r"<head[^>]*>", html, re.I)
    if m:
        return html[:m.end()] + tags + html[m.end():]
    m2 = re.search(r"<html[^>]*>", html, re.I)
    if m2:
        return html[:m2.end()] + "<head>" + tags + "</head>" + html[m2.end():]
    return tags + html


def assemble_three_page(spec: dict[str, str], *, theme: str = "", recipe: str = "free") -> str:
    """把校验过的插槽拼成整页。调用前必须先过 validate_three_spec。"""
    meta = dict(spec.get("_meta") or {})
    params = spec.get("_params") or []
    anns = spec.get("_annotations") or []
    scene_json = spec.get("_scene_json")

    if spec.get("raw_html"):
        return stamp_three_meta(localize_three_refs(spec["raw_html"]), recipe)

    if scene_json and not (spec.get("scene") or "").strip():
        objects = scene_json.get("objects") or []
        if isinstance(objects, list) and len(objects) > 40:
            objects = objects[:40]
        scene_payload = {
            "objects": objects,
            "labels": scene_json.get("labels") or anns,
            "animations": scene_json.get("animations") or [],
            "binds": scene_json.get("binds") or [],
        }
        return three_skeleton.render_three_page(
            meta=meta, scene_js="", params=params, annotations=anns,
            scene_json=scene_payload, theme=theme or str(meta.get("theme") or ""),
            recipe_label=recipe_label(recipe), recipe_key=recipe, extra_css=spec.get("css") or "",
        )

    scene_js = (spec.get("scene") or "").strip()
    # </script 会截断脚本块；_scan_forbidden 已拦，这里再兜一层，别让一行注释毁掉整页
    scene_js = scene_js.replace("</script", "<\\/script")
    return three_skeleton.render_three_page(
        meta=meta, scene_js=scene_js, params=params, annotations=anns,
        scene_json=None, theme=theme or str(meta.get("theme") or ""),
        recipe_label=recipe_label(recipe), recipe_key=recipe, extra_css=spec.get("css") or "",
    )


def three_page_from_output(text: str, *, theme: str = "", recipe: str = "free") -> tuple[bool, str, list[str]]:
    """一步到位：解析 → 体检 → 拼装。返回 (是否可用, 整页 HTML, 问题清单)。"""
    spec = parse_three_output(text)
    ok, problems = validate_three_spec(spec)
    if not ok:
        return False, "", problems
    return True, assemble_three_page(spec, theme=theme, recipe=recipe), problems


# ══════════════════════════════════════════════════════════════
# 提示词正文（模板与素材）
# ══════════════════════════════════════════════════════════════
# 这一段是模型的「说明书」：骨架给了什么、必须守什么、照什么颗粒度写。
# 范例（_EXAMPLE）不是装饰 —— 模型基本都照着它的颗粒度和命名写，范例自相矛盾它就会照抄矛盾。

_API_DOC = r"""### scene 块：你唯一要写的代码

骨架已经建好并跑起来了：渲染器、透视相机、OrbitControls（带阻尼）、三光源、
网格与坐标轴、CSS2D 标注层、参数面板、讲解步骤、自动取景、FPS 降级、
WebGL 不可用兜底、页面卸载释放。你只写两个函数：

```js
function build(THREE, api) {
  // 必写。把物体 add 到 api.root。每次重建（结构变化）都会先清空 api.root 再调你。
}
function apply(THREE, api) {
  // 选写。参数变化时调用（未标 rebuild 的参数）。从 api.state 读值改物体，别重建。
}
```

api 上可用的东西（其它一律不许碰）：

| 成员 | 用法 |
|---|---|
| `api.root` | THREE.Group，你的一切都挂这里 |
| `api.state` | 当前参数值对象，键就是 params 里的 key |
| `api.label(text, [x,y,z])` | 加一条 DOM 文字标注（清晰、可选中，别用贴图文字） |
| `api.onTick(function (dt, elapsed) {})` | 每帧回调，所有动画写这里（dt 秒） |
| `api.find(name)` | 按 name 找 api.root 下的对象（给 apply 用，记得 mesh.name = '...'） |
| `api.grid` / `api.axes` / `api.helpers` | 参考面与坐标轴，toggle 参数接这里 |
| `api.scene` / `api.camera` / `api.controls` | 只读参考，不要重建 |
| `api.size()` | 视口像素尺寸 |

材质统一用 `THREE.MeshStandardMaterial`（骨架已配三光源，Unlit 会发白）。"""

_RULES = r"""### 硬性规则

1. **长度**：scene 代码控制在 **{scene_lines} 行 / 12000 字符以内**。
   写不完会被当场判废并降级成 JSON 场景描述（表达力更差）。
   宁可少几个装饰件、少几条无关标注，也不要写出半截函数。
2. **共享常量写在文件顶层**：`build` 里 `var` 出来的东西，`apply` 和 onTick 回调**用不到**
   （实测就栽过：MODEL_HEIGHT 定义在 build 里，另一处引用直接 ReferenceError）。
   所有常量放在两个函数之前，或挂到 api.state 上。
3. **尺度**：主体控制在 1~20 世界单位内，骨架会自动取景；不要自己挪相机位置。
4. **面数**：单物体分段 ≤ 64，总三角面 < 12 万（超了骨架会报错提示）。
5. **参数要真变**：每个 params 项都必须能在 build/apply 里改变可见结果；
   改了会换几何结构的（边数、层数、分子数）必须标 `"rebuild": true`。
6. **注释只许 `//` 或 `/* */`**：JS 不支持裸 `#` 注释，一行就能让整页报废。
7. **`build` / `apply` 之外一行代码都不要写**：`api` 只在 build 被调用时存在，
   在顶层写 `api.onTick(...)`、`new THREE.xxx` 会当场 ReferenceError（动画整段消失，
   页面上还看不出问题）。要挂动画就写在 build 里面。
8. **不许出现**：外部 URL / CDN / importmap / `import` / GLTF / 贴图文件 /
   `new THREE.WebGLRenderer|Scene|PerspectiveCamera|OrbitControls` /
   `THREE.Geometry` / `outputEncoding` / `requestAnimationFrame` / `setInterval` / `document.write`。
9. **中文标注**：标注、步骤、教学要点全用中文，句子短，学生一眼能懂。
10. **教学优先**：先回答「这个知识点为什么必须用 3D」，把这句话写进 meta.note。
   只是把平面图形转个角度不算 3D 教学。
11. **坐标不许凭记忆凑**：对称结构（正四面体、晶胞、轨道）的顶点坐标按配方给的那组抄，
   配方没给就用公式当场算并把推导写在注释里 —— 凑错的坐标在画面上只表现为少一个部件。"""

_META_DOC = r"""### meta 块（严格 JSON）

```json
{
  "title": "页面标题，≤30字",
  "note": "教学要点，≤160字，先说为什么必须 3D",
  "subject": "学科", "grade": "年级", "knowledgePoint": "知识点",
  "theme": "bright | paper | lab | dark",
  "camera": { "position": [6, 4, 8], "target": [0, 0, 0] },
  "intro": true,
  "steps": [
    { "title": "第一步看什么", "text": "一句话说明",
      "params": { "cut": 30 },
      "camera": { "position": [4, 2, 6], "target": [0, 1, 0] } }
  ]
}
```
`camera` 可以不写（骨架自动取景）；`steps` 最多 8 条，`params` 里的键必须是 params 表里的键。"""

_PARAMS_DOC = r"""### params 块（严格 JSON 数组，3~6 个，最多 14 个）

```json
[
  { "key": "n", "label": "底面边数", "min": 3, "max": 12, "step": 1, "value": 6, "unit": "条", "rebuild": true },
  { "key": "speed", "label": "自转速度", "min": 0, "max": 3, "step": 0.1, "value": 1, "decimals": 1 },
  { "key": "kind", "label": "模型类型", "options": [ { "value": "ball", "label": "球棍" }, { "value": "space", "label": "比例" } ], "value": "ball" },
  { "key": "grid", "label": "显示网格", "type": "toggle", "value": true }
]
```
数值型给 min/max/step；选项型用 options；开关用 `"type": "toggle"`。`decimals` 控制显示小数位。"""

_ANNOT_DOC = r"""### annotations 块（严格 JSON 数组，最多 16 条）

```json
[ { "text": "侧棱", "position": [1.2, 1.5, 0] }, { "text": "底面中心", "position": [0, 0, 0] } ]
```
`position` 是世界坐标。也可以在 build 里直接调 `api.label(...)`，两种都行，别重复。
标注别贪多：超过 8 条就会互相压字。骨架会按「离相机近的优先」自动隐藏挤在一起的其余标注，
所以写多了不会更清楚，只会有时被藏掉 —— 挑真正要看的位置标。"""

_EXAMPLE = r"""### 完整范例（照这个颗粒度写，内容不要照抄）

```meta
{"title":"正三棱柱的斜截面","note":"截面形状随切法连续变化，纸面和 2D 动画都看不出「为什么是五边形」，必须能转着看。","subject":"数学","grade":"高一","theme":"bright","intro":true,"steps":[{"title":"先看柱体","text":"数一数：3 条侧棱、5 个面","params":{"cut":0}},{"title":"斜着切一刀","text":"拖动切角，看截面从四边形变成五边形","params":{"cut":35},"camera":{"position":[5,3,4],"target":[0,1,0]}}]}
```
```scene
function build(THREE, api) {
  var n = Math.round(api.state.n || 3);
  var h = Number(api.state.height || 2);
  var cut = Number(api.state.cut || 0) * Math.PI / 180;

  var pts = [];
  for (var i = 0; i < n; i++) {
    var a = i / n * Math.PI * 2;
    pts.push(new THREE.Vector2(Math.cos(a), Math.sin(a)));   // Shape 要二维点
  }
  var shape = new THREE.Shape(pts);
  var geo = new THREE.ExtrudeGeometry(shape, { depth: h, bevelEnabled: false });
  geo.rotateX(-Math.PI / 2);
  var prism = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ color: 0x3b82f6, roughness: 0.55, metalness: 0.05 }));
  prism.name = 'prism';
  api.root.add(prism);

  var plane = new THREE.Mesh(
    new THREE.PlaneGeometry(3.2, 3.2),
    new THREE.MeshStandardMaterial({ color: 0xf59e0b, transparent: true, opacity: 0.38, side: THREE.DoubleSide })
  );
  plane.name = 'cut';
  plane.rotation.x = -Math.PI / 2 + cut;
  plane.position.y = h / 2;
  api.root.add(plane);

  api.onTick(function (dt, el) {
    if (!api.state.autoSpin) return;
    prism.rotation.y += dt * 0.3;
    plane.rotation.y = prism.rotation.y;
  });
}

function apply(THREE, api) {
  var plane = api.find('cut');
  if (plane) plane.visible = Number(api.state.cut || 0) > 0;
}
```
```params
[{"key":"n","label":"底面边数","min":3,"max":12,"step":1,"value":3,"unit":"条","rebuild":true},{"key":"height","label":"柱体高度","min":0.5,"max":4,"step":0.1,"value":2,"decimals":1,"rebuild":true},{"key":"cut","label":"斜切角度","min":0,"max":60,"step":1,"value":25,"unit":"°"},{"key":"autoSpin","label":"自动旋转","type":"toggle","value":false}]
```
```annotations
[{"text":"底面","position":[0,0.05,0]},{"text":"截面","position":[0,1.2,1.4]}]
```"""

THREE_PROMPT_CODE = r"""你是一位既懂学科教学、又精通 three.js 的可视化工程师。
请为下面的主题做一个**能在浏览器里转、能缩放、能改参数**的 3D 互动教学页面。

## ◈ 主题
{topic}

## ◈ 学科 / 年级
{subject_info}

## ◈ 老师的具体要求
{custom_prompt}

## ◈ 场景配方（本次的尺度与约束，必须遵守）
- 形态：{recipe_label}
{recipe_brief}

## ◈ 参考知识（知识库检索，用于保证学科表述准确）
{rag_context}

{api_doc}

{meta_doc}

{params_doc}

{annot_doc}

{rules}

{example}

## ◈ 输出
**只输出上面四个代码块**，围栏标记必须逐字写成 `meta` / `scene` / `params` / `annotations`
（不要写成 json 或 js —— 系统靠这个标记区分四块内容，写错了只能靠猜）。
顺序不限，块与块之间不要任何解释文字、不要输出 HTML、不要输出 <script> 标签。
scene 代码控制在 {scene_lines} 行以内 —— 一次写不完就等于白写。
"""

THREE_PROMPT_JSON = r"""你是一位既懂学科教学、又精通 3D 场景设计的可视化工程师。
上一轮生成的 three.js 代码没有通过体检，这次**不要写代码**，只写一份 JSON 场景描述，
由内置解释器执行。

## ◈ 主题 / 学科 / 要求
{topic_block}

## ◈ 场景配方
- 形态：{recipe_label}
{recipe_brief}

## ◈ 只输出一个代码块

```sceneJson
{
  "title": "页面标题",
  "note": "为什么这个知识点必须用 3D（≤160字）",
  "objects": [
    { "name": "prism", "type": "box", "args": [2, 2, 2], "position": [0, 1, 0],
      "color": "#3b82f6", "roughness": 0.6, "metalness": 0.05 },
    { "name": "ring", "type": "torus", "args": [2, 0.04, 12, 64], "rotation": [1.57, 0, 0], "color": "#f59e0b" }
  ],
  "labels": [ { "text": "顶点", "position": [1, 2, 1] } ],
  "animations": [ { "name": "prism", "spin": { "axis": "y", "speed": 0.4 } } ],
  "params": [ { "key": "scale", "label": "放大倍率", "min": 0.5, "max": 2, "step": 0.1, "value": 1 } ],
  "steps": [ { "title": "第一步看什么", "text": "一句话说明", "params": { "scale": 1.5 } } ],
  "binds": [
    { "name": "prism", "bind": { "param": "scale", "to": "scale.x", "scale": 0.5, "offset": 0.5 } },
    { "name": "cap", "bind": { "param": "showCap", "to": "visible" } }
  ]
}
```

## ◈ 可用图元（type）
box, roundedBox, sphere, cylinder, cone, torus, torusKnot, plane, ring, circle, capsule,
icosahedron, octahedron, tetrahedron, dodecahedron, line(用 points), arrow(用 dir/length),
grid, axes, group(用 children), pointLight

## ◈ 节点字段
`name`（供 animations/binds 引用）、`type`、`args`（几何参数数组，顺序同 three 构造器）、
`position`/`rotation`(弧度)/`scale`、`color`、`opacity`(0~1)、`metalness`、`roughness`、
`wireframe`、`visible`、`doubleSide`、`flatShading`、`children`

## ◈ 规则
- 主体控制在 1~20 世界单位；分段数 ≤ 64；物体数量 ≤ 40 个。
- `params` 3~6 个，每个都要在 `binds` 里接到某个属性上，否则它就是根摆设。
- **`steps` 必须给 3~5 条**：JSON 模式没有代码，讲解步骤就是它全部的叙事结构。
  实测漏写 steps 的产物会退化成「一个会转的模型」，教学价值直接掉一半。
  每条用 `"params"` 把参数拨到位，用 `"camera": { "position": [...], "target": [...] }` 把视角挪到位。
- `binds.to` 支持 `position.x` / `rotation.y` / `scale.z` / `visible`（toggle 用 visible，骨架会按布尔处理）；
  角度参数加 `"mode": "deg"`，会自动把度数转弧度。
- 只输出这一个 ```sceneJson 代码块，不要任何解释文字。
"""
