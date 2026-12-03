"""3D 课件（three.js）骨架：整页的运行时由这里写死，AI 只填「场景 + 参数 + 标注」。

为什么不让模型从零写 3D 页面（与 2D 实验页的关键差别）：
  renderer/相机/灯光/resize/DPR/动画环/WebGL 兜底/性能护栏/dispose 这 8 段，
  每次都要重写、每次都容易写错一处，而且整页越长越容易被 max_tokens 截断。
  骨架固定下来之后，模型的输出只剩 100~200 行场景代码，失败可定位、token 省一半。

三样东西：
  render_three_page(...)   把 AI 产出的插槽拼成完整 HTML（服务端拼接，模型看不到骨架全文）
  THEMES                   3D 专用主题：默认亮底（投影仪上深底会糊成一片，这是实测教训）
  _RUNTIME_JS              浏览器侧运行时（含 JSON 场景解释器，供 scene_json 兜底模式用）

插槽契约见 backend/prompts/three_generator.py 的提示词。
"""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any

VENDOR_SCRIPT = "/vendor/three/three.global.js"

# 版本以 scripts/vendor_three.mjs 锁定的那份为准；能读到内置清单就用清单里的值。
VENDOR_VERSION = "0.187.0"
_MANIFEST = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "public" / "vendor" / "three" / "manifest.json"
if _MANIFEST.exists():
    try:
        VENDOR_VERSION = str(json.loads(_MANIFEST.read_text(encoding="utf-8")).get("version") or VENDOR_VERSION)
    except Exception:
        pass

# ── 主题：CSS 变量 + three 场景底色/网格色 ──
# 每个主题都给 bg（页面底）、panel（控件底）、ink（正文）、accent（强调）、
# scene（3D 背景色）、grid/axis（参考面与坐标轴），保证「页面配色」和「画面配色」不脱节。
THEMES: dict[str, dict[str, Any]] = {
    "bright": {
        "name": "亮底课堂（投影首选）",
        "bg": "#f4f6fa", "panel": "#ffffff", "ink": "#1f2937", "dim": "#6b7280",
        "accent": "#2563eb", "line": "#dbe2ec",
        "scene": "#eef2f8", "grid": "#c9d4e2", "axis": "#8aa0bd", "fog": "#eef2f8",
    },
    "paper": {
        "name": "纸质讲义",
        "bg": "#f7f4ec", "panel": "#fffdf7", "ink": "#33302a", "dim": "#7a756a",
        "accent": "#b45309", "line": "#e4ddcb",
        "scene": "#f2ede1", "grid": "#d8cfba", "axis": "#a89c82", "fog": "#f2ede1",
    },
    "lab": {
        "name": "实验室冷光",
        "bg": "#eef4f6", "panel": "#ffffff", "ink": "#12303a", "dim": "#5b7c88",
        "accent": "#0891b2", "line": "#d5e5ea",
        "scene": "#e6eef1", "grid": "#bcd2d9", "axis": "#7fa3ae", "fog": "#e6eef1",
    },
    "dark": {
        "name": "深色沉浸（仅大屏暗环境）",
        "bg": "#0f172a", "panel": "#182236", "ink": "#e5edf8", "dim": "#93a3ba",
        "accent": "#38bdf8", "line": "#27324a",
        "scene": "#111c30", "grid": "#2b3b57", "axis": "#4a6284", "fog": "#111c30",
    },
}
DEFAULT_THEME = "bright"


# JSON 场景描述模式（兜底路线）认识的图元。必须与 _RUNTIME_JS 里 GEOM 表 + buildNode 分支一致，
# tests/test_three_generator.py 会拿 JS 源码比对，漂一处就红。
GEOM_TYPES: tuple[str, ...] = (
    "box", "roundedBox", "sphere", "cylinder", "cone", "torus", "torusKnot", "plane",
    "ring", "circle", "capsule", "icosahedron", "octahedron", "tetrahedron", "dodecahedron",
    "line", "arrow", "grid", "axes", "group", "pointLight",
)


def theme_of(key: str | None) -> dict[str, Any]:
    return THEMES.get((key or "").strip(), THEMES[DEFAULT_THEME])


# ── 页面样式（内嵌，不引任何外部字体/CDN）──
_CSS = r"""
*{box-sizing:border-box}
html,body{margin:0;height:100%}
body{
  background:var(--bg);color:var(--ink);
  font-family:'Microsoft YaHei','PingFang SC','Noto Sans SC',system-ui,sans-serif;
  display:flex;flex-direction:column;overflow:hidden;
}
#app{flex:1;display:flex;flex-direction:column;min-height:0}
header{
  flex:none;display:flex;align-items:center;gap:12px;flex-wrap:wrap;
  padding:10px 16px;background:var(--panel);border-bottom:1px solid var(--line);
}
header h1{font-size:18px;margin:0;font-weight:700}
.badges{display:flex;gap:6px;flex-wrap:wrap}
.badge{
  font-size:12px;padding:2px 9px;border-radius:999px;
  background:color-mix(in srgb,var(--accent) 12%,transparent);
  color:var(--accent);border:1px solid color-mix(in srgb,var(--accent) 28%,transparent);
}
.badge.mute{background:transparent;color:var(--dim);border-color:var(--line)}
main{flex:1;display:flex;min-height:0}
#stage{flex:1;position:relative;min-width:0;background:var(--scene)}
#gl{position:absolute;inset:0}
#gl canvas{display:block}
#labels{position:absolute;inset:0;pointer-events:none;overflow:hidden}
#hint{
  position:absolute;left:12px;bottom:12px;display:flex;gap:8px;align-items:center;
  font-size:12px;color:var(--dim);background:color-mix(in srgb,var(--panel) 86%,transparent);
  border:1px solid var(--line);border-radius:8px;padding:6px 10px;max-width:min(92%,520px);
}
#hint button{
  all:unset;cursor:pointer;color:var(--accent);font-size:12px;padding:0 4px;
}
#perf{
  position:absolute;right:12px;top:12px;font-size:11px;color:var(--dim);
  background:color-mix(in srgb,var(--panel) 80%,transparent);border:1px solid var(--line);
  border-radius:6px;padding:3px 8px;font-variant-numeric:tabular-nums;
}
#panel{
  flex:none;width:320px;background:var(--panel);border-left:1px solid var(--line);
  display:flex;flex-direction:column;min-height:0;
}
#panel .sec{padding:12px 14px;border-bottom:1px solid var(--line);overflow:auto}
#panel .sec.grow{flex:1;min-height:0}
#panel h2{font-size:13px;margin:0 0 8px;color:var(--dim);font-weight:600;letter-spacing:.02em}
.note{font-size:13px;line-height:1.7;margin:0}
.ctl{margin-bottom:12px}
.ctl .row{display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.ctl label{font-size:13px}
.ctl .val{font-size:12px;color:var(--accent);font-variant-numeric:tabular-nums}
input[type=range]{width:100%;accent-color:var(--accent);margin:4px 0 0}
select,.toggle{
  width:100%;padding:6px 8px;border:1px solid var(--line);border-radius:6px;
  background:var(--bg);color:var(--ink);font-size:13px;font-family:inherit;
}
.steps{list-style:none;margin:0;padding:0}
.steps li{
  font-size:13px;line-height:1.6;padding:8px 10px;border-radius:8px;cursor:pointer;
  border:1px solid transparent;margin-bottom:6px;background:color-mix(in srgb,var(--bg) 60%,transparent);
}
.steps li:hover{border-color:var(--line)}
.steps li.on{border-color:var(--accent);background:color-mix(in srgb,var(--accent) 10%,transparent)}
.steps li b{display:block;font-weight:600;margin-bottom:2px}
.btns{display:flex;gap:8px;flex-wrap:wrap}
.btns button{
  flex:1;min-width:84px;padding:7px 10px;border-radius:8px;cursor:pointer;font-size:13px;
  border:1px solid var(--line);background:var(--bg);color:var(--ink);font-family:inherit;
}
.btns button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
#fallback{
  position:absolute;inset:0;display:none;flex-direction:column;justify-content:center;
  align-items:center;gap:14px;padding:24px;text-align:center;background:var(--scene);z-index:5;
}
#error{
  position:absolute;right:12px;top:40px;display:none;z-index:6;max-width:min(92%,420px);
}
#fallback .card,#error .card{
  background:var(--panel);border:1px solid var(--line);border-radius:14px;
  padding:20px 22px;max-width:640px;box-shadow:0 8px 30px rgba(15,23,42,.08);
}
#error .card{border-color:#fca5a5;text-align:left;padding:14px 16px}
#fallback h3,#error h3{margin:0 0 8px;font-size:16px}
#fallback p{margin:0;font-size:13px;line-height:1.7;color:var(--dim)}
#errlist{font-size:12px;color:#b91c1c;margin:8px 0 0;padding-left:18px;line-height:1.6}
.flat{display:grid;grid-template-columns:1fr auto;gap:4px 12px;font-size:13px;margin:0}
.flat dt{color:var(--dim)}
.flat dd{margin:0;font-variant-numeric:tabular-nums;text-align:right}
.lbl{
  font-size:12px;line-height:1.35;padding:2px 7px;border-radius:6px;white-space:nowrap;
  background:color-mix(in srgb,var(--panel) 92%,transparent);
  border:1px solid color-mix(in srgb,var(--accent) 40%,transparent);color:var(--ink);
}
@media (max-width:860px){
  main{flex-direction:column}
  #stage{min-height:52vh}
  #panel{width:auto;border-left:none;border-top:1px solid var(--line);max-height:46vh}
  #panel .sec.grow{max-height:22vh}
}
@media (prefers-reduced-motion:reduce){
  *{animation-duration:.001ms!important;transition-duration:.001ms!important}
}
"""

# ── 浏览器侧运行时 ──
# 这一段是「AI 不许重写」的部分：WebGL 兜底、DPR 上限、可见性暂停、FPS 降级、
# 相机补间、控件生成、CSS2D 标注、资源释放，全在这里一次做对。
_RUNTIME_JS = r"""
(function () {
  'use strict'

  var SPEC = window.__THREE_SPEC__ || {};
  var THEME = SPEC.theme || {};
  var META = SPEC.meta || {};
  var PARAMS = SPEC.params || [];
  var ANNOTATIONS = SPEC.annotations || [];
  var SCENE_JSON = SPEC.sceneJson || null;

  var $ = function (id) { return document.getElementById(id) }
  var num = function (v, d) { v = Number(v); return isFinite(v) ? v : d }
  var clamp = function (v, lo, hi) { return Math.min(hi, Math.max(lo, v)) }
  var esc = function (s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]
    })
  }

  // 全局错误兜底：3D 页面最怕「静默白屏」，任何未捕获异常都必须看得见。
  var errBox = $('error'), errList = $('errlist')
  var shownErr = {}
  function reportError(msg) {
    msg = String(msg || '').slice(0, 300)
    if (!msg || shownErr[msg]) return
    shownErr[msg] = 1
    var li = document.createElement('li'); li.textContent = msg
    errList.appendChild(li)
    errBox.style.display = 'flex'
  }
  window.addEventListener('error', function (e) { reportError(e.message || '脚本错误') })
  // 把「装监听之前就已经报了」的那几条补上屏
  ;(window.__EARLY_ERRORS__ || []).forEach(function (m) { reportError(m) })
  window.addEventListener('unhandledrejection', function (e) {
    reportError('异步错误：' + ((e.reason && e.reason.message) || e.reason))
  })

  function hasWebGL() {
    try {
      var c = document.createElement('canvas')
      return !!(window.WebGLRenderingContext && (c.getContext('webgl2') || c.getContext('webgl')))
    } catch (e) { return false }
  }

  // 没有 three 或没有 WebGL：退化成「可读的图文版」，仍然带参数表与标注说明，绝不白屏。
  function degrade(reason) {
    var fb = $('fallback')
    $('fb-reason').textContent = reason
    var rows = PARAMS.map(function (p) {
      return '<dt>' + esc(p.label || p.key) + '</dt><dd>' + esc(p.value) + (p.unit ? ' ' + esc(p.unit) : '') + '</dd>'
    }).join('')
    var labels = ANNOTATIONS.map(function (a) { return '<li>' + esc(a.text) + '</li>' }).join('')
    $('fb-body').innerHTML =
      (META.note ? '<p style="margin-bottom:10px">' + esc(META.note) + '</p>' : '') +
      (rows ? '<dl class="flat">' + rows + '</dl>' : '') +
      (labels ? '<ul style="margin:10px 0 0;padding-left:18px;font-size:13px;line-height:1.8">' + labels + '</ul>' : '')
    fb.style.display = 'flex'
    var panel = $('panel')
    if (panel) panel.style.display = 'none'
    var hint = $('hint'); if (hint) hint.style.display = 'none'
  }

  if (!window.THREE) { degrade('three.js 未能加载'); return }
  if (!hasWebGL()) { degrade('本机浏览器未启用 WebGL（学校机房常见：显卡驱动过旧或硬件加速被策略关闭）'); return }

  var THREE = window.THREE
  var stage = $('stage')

  // ── 渲染器 / 场景 / 相机 ──
  var renderer
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: 'high-performance' })
  } catch (e) { degrade('WebGL 上下文创建失败：' + e.message); return }
  var DPR_CAP = 1.5   // 学校机核显居多，2.0 以上 DPR 是掉帧主因
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, DPR_CAP))
  renderer.outputColorSpace = THREE.SRGBColorSpace
  renderer.domElement.id = 'gl'
  $('gl').appendChild(renderer.domElement)

  // 文字标注走 DOM 层（CSS2D），不用贴图：投影仪上更清晰，而且文本可被选中/检索。
  var labelRenderer = new THREE.CSS2DRenderer()
  labelRenderer.setSize(100, 100)
  labelRenderer.domElement.style.position = 'absolute'
  labelRenderer.domElement.style.inset = '0'
  labelRenderer.domElement.style.pointerEvents = 'none'
  $('labels').appendChild(labelRenderer.domElement)

  var scene = new THREE.Scene()
  var bg = new THREE.Color(META.background || THEME.scene)
  scene.background = bg
  if (META.fog !== false) scene.fog = new THREE.Fog(bg, 40, 220)

  var camera = new THREE.PerspectiveCamera(50, 1, 0.05, 2000)
  var controls = new THREE.OrbitControls(camera, renderer.domElement)
  controls.enableDamping = true
  controls.dampingFactor = 0.08
  controls.rotateSpeed = 0.85
  controls.maxPolarAngle = Math.PI * 0.995

  var lights = new THREE.Group(); scene.add(lights)
  lights.add(new THREE.HemisphereLight(0xffffff, 0xbcd0e6, 1.15))
  var key = new THREE.DirectionalLight(0xffffff, 1.05); key.position.set(6, 10, 8); lights.add(key)
  var fill = new THREE.DirectionalLight(0xffffff, 0.35); fill.position.set(-8, -4, -6); lights.add(fill)

  var helpers = new THREE.Group(); scene.add(helpers)
  var grid = new THREE.GridHelper(20, 20, THEME.axis, THEME.grid)
  grid.material.transparent = true; grid.material.opacity = 0.55
  helpers.add(grid)
  var axes = new THREE.AxesHelper(3); helpers.add(axes)

  var root = new THREE.Group(); scene.add(root)   // AI 的一切都挂在这里，重建时整组释放

  // ── api：交给场景代码的工具箱 ──
  var ticks = []
  var api = {
    THREE: THREE, scene: scene, camera: camera, controls: controls, renderer: renderer,
    root: root, state: {}, labels: [],
    label: function (text, pos, cls) {
      var d = document.createElement('div')
      d.className = 'lbl' + (cls ? ' ' + cls : '')
      d.textContent = text
      var o = new THREE.CSS2DObject(d)
      o.position.set(num(pos && pos[0], 0), num(pos && pos[1], 0), num(pos && pos[2], 0))
      root.add(o); api.labels.push(o)
      return o
    },
    onTick: function (fn) { if (typeof fn === 'function') ticks.push(fn) },
    rebuild: function () { rebuild() },
    setInfo: function (html) { var el = $('note'); if (el) el.innerHTML = html },
    size: function () { return { w: stage.clientWidth, h: stage.clientHeight } },
    color: function (c, d) { return new THREE.Color(c == null ? d : c) },
    // 参考面/坐标轴暴露出来，「显示网格」这类 toggle 参数才有地方接
    helpers: helpers, grid: grid, axes: axes,
    find: function (name) { return root.getObjectByName(name) },
  }

  function disposeGroup(g) {
    g.traverse(function (o) {
      if (o.isCSS2DObject && o.element && o.element.parentNode) o.element.parentNode.removeChild(o.element)
      if (o.geometry) o.geometry.dispose()
      var mats = Array.isArray(o.material) ? o.material : (o.material ? [o.material] : [])
      mats.forEach(function (m) { if (m.map) m.map.dispose(); m.dispose() })
    })
    while (g.children.length) g.remove(g.children[0])
  }

  function clearRoot() { disposeGroup(root) }

  // ── JSON 场景解释器（scene_json 兜底模式：模型只描述，不写代码）──
  var GEOM = {
    box: function (a) { return new THREE.BoxGeometry(num(a[0], 1), num(a[1], 1), num(a[2], 1)) },
    roundedBox: function (a) { return new THREE.RoundedBoxGeometry(num(a[0], 1), num(a[1], 1), num(a[2], 1), num(a[3], 2), num(a[4], 0.08)) },
    sphere: function (a) { return new THREE.SphereGeometry(num(a[0], 1), num(a[1], 32), num(a[2], 24)) },
    cylinder: function (a) { return new THREE.CylinderGeometry(num(a[0], .5), num(a[1], .5), num(a[2], 1), num(a[3], 24)) },
    cone: function (a) { return new THREE.ConeGeometry(num(a[0], .5), num(a[1], 1), num(a[2], 24)) },
    torus: function (a) { return new THREE.TorusGeometry(num(a[0], 1), num(a[1], .3), num(a[2], 16), num(a[3], 48)) },
    torusKnot: function (a) { return new THREE.TorusKnotGeometry(num(a[0], 1), num(a[1], .3), num(a[2], 64), num(a[3], 8)) },
    plane: function (a) { return new THREE.PlaneGeometry(num(a[0], 1), num(a[1], 1)) },
    ring: function (a) { return new THREE.RingGeometry(num(a[0], .5), num(a[1], 1), num(a[2], 48)) },
    circle: function (a) { return new THREE.CircleGeometry(num(a[0], 1), num(a[1], 48)) },
    capsule: function (a) { return new THREE.CapsuleGeometry(num(a[0], .3), num(a[1], 1), num(a[2], 6), num(a[3], 16)) },
    icosahedron: function (a) { return new THREE.IcosahedronGeometry(num(a[0], 1), num(a[1], 0)) },
    octahedron: function (a) { return new THREE.OctahedronGeometry(num(a[0], 1), num(a[1], 0)) },
    tetrahedron: function (a) { return new THREE.TetrahedronGeometry(num(a[0], 1), num(a[1], 0)) },
    dodecahedron: function (a) { return new THREE.DodecahedronGeometry(num(a[0], 1), num(a[1], 0)) },
  }

  function buildNode(n, parent) {
    if (!n || typeof n !== 'object') return null
    var t = n.type
    if (t === 'group') {
      var g = new THREE.Group(); parent.add(g); (n.children || []).forEach(function (c) { buildNode(c, g) })
    } else if (t === 'line') {
      var pts = (n.points || []).map(function (p) { return new THREE.Vector3(num(p[0], 0), num(p[1], 0), num(p[2], 0)) })
      if (pts.length < 2) return null
      var geo = new THREE.BufferGeometry().setFromPoints(pts)
      var lm = new THREE.LineBasicMaterial({ color: n.color || THEME.axis, transparent: true, opacity: n.opacity == null ? 1 : n.opacity })
      g = new THREE.Line(geo, lm); parent.add(g)
    } else if (t === 'arrow') {
      var dir = new THREE.Vector3(num(n.dir && n.dir[0], 0), num(n.dir && n.dir[1], 1), num(n.dir && n.dir[2], 0)).normalize()
      g = new THREE.ArrowHelper(dir, new THREE.Vector3(), num(n.length, 1), n.color || THEME.accent, num(n.head, .2), num(n.headWidth, .1))
      parent.add(g)
    } else if (t === 'grid') {
      g = new THREE.GridHelper(num(n.size, 10), num(n.divisions, 10), THEME.axis, THEME.grid); parent.add(g)
    } else if (t === 'axes') {
      g = new THREE.AxesHelper(num(n.size, 2)); parent.add(g)
    } else if (t === 'pointLight') {
      g = new THREE.PointLight(n.color || 0xffffff, num(n.intensity, 1), num(n.distance, 0)); parent.add(g)
    } else if (GEOM[t]) {
      var mesh = new THREE.Mesh(GEOM[t](n.args || []), new THREE.MeshStandardMaterial({
        color: n.color == null ? 0x88aacc : n.color,
        metalness: num(n.metalness, .1), roughness: num(n.roughness, .7),
        transparent: n.opacity != null && n.opacity < 1, opacity: n.opacity == null ? 1 : n.opacity,
        wireframe: !!n.wireframe, side: n.doubleSide ? THREE.DoubleSide : THREE.FrontSide,
        emissive: n.emissive || 0x000000, flatShading: !!n.flatShading,
      }))
      if (t === 'plane' || t === 'ring' || t === 'circle') mesh.material.side = THREE.DoubleSide
      parent.add(mesh)
      g = mesh
    } else {
      return null
    }
    if (n.position) g.position.set(num(n.position[0], 0), num(n.position[1], 0), num(n.position[2], 0))
    if (n.rotation) g.rotation.set(num(n.rotation[0], 0), num(n.rotation[1], 0), num(n.rotation[2], 0))
    if (n.scale != null) {
      var s = Array.isArray(n.scale) ? n.scale : [n.scale, n.scale, n.scale]
      g.scale.set(num(s[0], 1), num(s[1], 1), num(s[2], 1))
    }
    if (n.name) g.name = n.name
    if (n.visible === false) g.visible = false
    if (t === 'group' && n.children) { /* 已在分支内处理 */ }
    return g
  }

  var named = {}
  function indexNames() {
    named = {}
    root.traverse(function (o) { if (o.name) named[o.name] = o })
  }

  function interpret(spec) {
    (spec.objects || []).forEach(function (n) { buildNode(n, root) })
    indexNames()
    ;(spec.labels || []).forEach(function (l) { api.label(l.text, l.position) })
    ;(spec.animations || []).forEach(function (a) {
      var obj = named[a.name]
      if (!obj) return
      if (a.spin) {
        var axis = a.spin.axis || 'y', sp = num(a.spin.speed, 1)
        api.onTick(function (dt) { obj.rotation[axis] += sp * dt })
      }
      if (a.orbit) {
        var o = a.orbit, r = num(o.radius, 2), sp2 = num(o.speed, .5), ph = num(o.phase, 0)
        var around = o.around ? (named[o.around] ? named[o.around].position : new THREE.Vector3()) : new THREE.Vector3()
        var inc = num(o.inclination, 0), t0 = 0
        api.onTick(function (dt, el) {
          t0 = el + ph
          obj.position.set(around.x + Math.cos(t0) * r,
                           around.y + Math.sin(t0) * Math.sin(inc) * r,
                           around.z + Math.sin(t0) * Math.cos(inc) * r)
        })
      }
    })
    ;(spec.binds || []).forEach(function (b) {
      var obj = named[b.name]; if (!obj || !b.bind) return
      applyBind(obj, b.bind)
    })
  }

  function applyBind(obj, bind) {
    var path = String(bind.to || '').split('.')
    var cur = obj
    for (var i = 0; i < path.length - 1 && cur; i++) cur = cur[path[i]]
    if (!cur) return
    var leaf = path[path.length - 1]
    var v = num(api.state[bind.param], 0)
    if (bind.mode === 'deg') v = v * Math.PI / 180
    // visible 这类布尔属性不能被数值运算污染：toggle 参数直接当开关用
    if (leaf === 'visible' || bind.mode === 'bool') cur[leaf] = !!v
    else cur[leaf] = v * num(bind.scale, 1) + num(bind.offset, 0)
  }
"""

_RUNTIME_JS = _RUNTIME_JS + r"""
  // ── 自动取景：3D 课件头号翻车原因是「物体在画面外」，这里由骨架兜住 ──
  function fitToScene(instant) {
    var box = new THREE.Box3().setFromObject(root)
    if (box.isEmpty()) return
    var size = box.getSize(new THREE.Vector3())
    var center = box.getCenter(new THREE.Vector3())
    var radius = Math.max(size.length() / 2, 0.5)
    var dist = radius / Math.sin((camera.fov * Math.PI / 180) / 2) * 1.35
    // 略高的四分之三视角：平视会把上下对称的部件叠成一个（实测甲烷只看见 2 个氢）
    var dir = new THREE.Vector3(0.95, 0.95, 1).normalize()
    var to = center.clone().add(dir.multiplyScalar(dist))
    controls.target.copy(center)
    if (instant) { camera.position.copy(to); controls.update() }
    else tweenCamera(to, center)
    var far = dist * 8 + 50
    camera.far = Math.max(far, 100); camera.near = Math.max(dist / 1000, 0.01)
    camera.updateProjectionMatrix()
    if (scene.fog) { scene.fog.near = dist * 1.2; scene.fog.far = dist * 6 }
    grid.position.y = box.min.y - 0.02
    var span = Math.max(size.x, size.z, 10)
    grid.scale.setScalar(clamp(span / 20, 0.5, 6))
  }

  var tween = null
  function tweenCamera(toPos, toTarget, ms) {
    tween = {
      p0: camera.position.clone(), p1: toPos.clone(),
      t0: controls.target.clone(), t1: toTarget.clone(),
      start: performance.now(), dur: ms || 700,
    }
  }
  function stepTween(now) {
    if (!tween) return
    var k = clamp((now - tween.start) / tween.dur, 0, 1)
    var e = k < .5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2
    camera.position.lerpVectors(tween.p0, tween.p1, e)
    controls.target.lerpVectors(tween.t0, tween.t1, e)
    if (k >= 1) tween = null
  }

  function applyUserCamera() {
    var c = META.camera
    if (!c || !c.position) return false
    camera.position.set(num(c.position[0], 6), num(c.position[1], 4), num(c.position[2], 8))
    controls.target.set(num(c.target && c.target[0], 0), num(c.target && c.target[1], 0), num(c.target && c.target[2], 0))
    controls.update()
    return true
  }

  // ── 构建 ──
  var buildFn = typeof build === 'function' ? build : null
  var applyFn = typeof apply === 'function' ? apply : null
  var triCount = 0

  function doBuild() {
    clearRoot(); ticks = []; api.labels = []
    if (buildFn) {
      buildFn(THREE, api)
      // code 模式下 annotations 块由骨架统一挂上（JSON 模式的标注在 interpret 里已处理）
      ANNOTATIONS.forEach(function (a) { api.label(a.text, a.position) })
    } else if (SCENE_JSON) interpret(SCENE_JSON)
    else { reportError('没有可用的场景定义'); return }
    indexNames()
    triCount = 0
    root.traverse(function (o) {
      if (o.geometry && o.geometry.index) triCount += o.geometry.index.count / 3
      else if (o.geometry && o.geometry.attributes && o.geometry.attributes.position) triCount += o.geometry.attributes.position.count / 3
    })
    var objCount = 0
    root.traverse(function (o) { if (o.isMesh || o.isLine || o.isPoints) objCount++ })
    // 给外部核对工具读：画面转得动但只有三块木头，同样是废课件。
    // 「首帧可交互」测不出这件事，必须把构件数暴露出去。
    window.__THREE_INFO__ = {
      objects: objCount, triangles: Math.round(triCount),
      labels: api.labels.length, ticks: ticks.length, params: PARAMS.length,
      steps: (META.steps || []).length, title: META.title || '',
    }
    if (triCount > 120000) {
      reportError('几何体面数约 ' + Math.round(triCount) + '，超过 12 万，建议降低分段数')
    }
  }

  function doApply() {
    if (applyFn) { applyFn(THREE, api); indexNames() }
  }

  // ── 控件面板 ──
  var controlsBox = $('controls')
  function buildControls() {
    controlsBox.innerHTML = ''
    PARAMS.forEach(function (p) {
      var wrap = document.createElement('div'); wrap.className = 'ctl'
      var head = document.createElement('div'); head.className = 'row'
      var lab = document.createElement('label'); lab.textContent = p.label || p.key
      var val = document.createElement('span'); val.className = 'val'
      head.appendChild(lab); head.appendChild(val); wrap.appendChild(head)
      api.state[p.key] = p.value
      if (p.options && p.options.length) {
        var sel = document.createElement('select')
        p.options.forEach(function (o) {
          var ov = (o && typeof o === 'object') ? o.value : o
          var ol = (o && typeof o === 'object') ? (o.label || o.value) : o
          var op = document.createElement('option'); op.value = ov; op.textContent = ol
          if (String(ov) === String(p.value)) op.selected = true
          sel.appendChild(op)
        })
        sel.onchange = function () { val.textContent = sel.options[sel.selectedIndex].textContent; change(p, sel.value) }
        wrap.appendChild(sel)
        val.textContent = sel.options[sel.selectedIndex] ? sel.options[sel.selectedIndex].textContent : ''
      } else if (p.type === 'toggle') {
        var btn = document.createElement('button'); btn.className = 'toggle'
        btn.textContent = p.value ? '开' : '关'
        btn.onclick = function () { p.value = !p.value; btn.textContent = p.value ? '开' : '关'; change(p, p.value) }
        wrap.appendChild(btn)
        val.textContent = ''
      } else {
        var inp = document.createElement('input'); inp.type = 'range'
        inp.min = p.min == null ? 0 : p.min; inp.max = p.max == null ? 10 : p.max
        inp.step = p.step == null ? 1 : p.step; inp.value = p.value
        var show = function () { val.textContent = Number(inp.value).toFixed(p.decimals == null ? 0 : p.decimals) + (p.unit ? ' ' + p.unit : '') }
        inp.oninput = function () { show(); change(p, Number(inp.value)) }
        wrap.appendChild(inp); show()
      }
      controlsBox.appendChild(wrap)
    })
  }

  function change(p, v) {
    api.state[p.key] = v
    if (p.rebuild) { doBuild(); doApply(); if (!META.keepView) fitToScene(true) }
    else doApply()
  }

  function syncControlsFromState() {
    var i = 0
    Array.prototype.forEach.call(controlsBox.children, function (wrap) {
      var p = PARAMS[i++]; if (!p) return
      var ctl = wrap.querySelector('input,select,button')
      var valEl = wrap.querySelector('.val')
      if (!ctl) return
      if (p.type === 'toggle') { ctl.textContent = api.state[p.key] ? '开' : '关'; return }
      if (ctl.tagName === 'SELECT') { ctl.value = api.state[p.key]; return }
      ctl.value = api.state[p.key]
      if (valEl) valEl.textContent = Number(api.state[p.key]).toFixed(p.decimals == null ? 0 : p.decimals) + (p.unit ? ' ' + p.unit : '')
    })
  }

  // ── 讲解步骤（点一下就把相机和参数都摆到位，这是 3D 最有价值的交互）──
  function buildSteps() {
    var box = $('steps'); if (!box) return
    var steps = META.steps || []
    if (!steps.length) { var sec = $('step-sec'); if (sec) sec.style.display = 'none'; return }
    box.innerHTML = ''
    steps.forEach(function (s, idx) {
      var li = document.createElement('li')
      li.innerHTML = '<b>' + (idx + 1) + '. ' + esc(s.title) + '</b>' + (s.text ? esc(s.text) : '')
      li.onclick = function () {
        Array.prototype.forEach.call(box.children, function (c) { c.classList.remove('on') })
        li.classList.add('on')
        if (s.params) {
          Object.keys(s.params).forEach(function (k) { api.state[k] = s.params[k] })
          syncControlsFromState()
          var needRebuild = PARAMS.some(function (p) { return p.rebuild && s.params[p.key] != null })
          if (needRebuild) doBuild()
          doApply()
        }
        if (s.camera && s.camera.position) {
          tweenCamera(
            new THREE.Vector3(num(s.camera.position[0], 6), num(s.camera.position[1], 4), num(s.camera.position[2], 8)),
            new THREE.Vector3(num(s.camera.target && s.camera.target[0], 0), num(s.camera.target && s.camera.target[1], 0), num(s.camera.target && s.camera.target[2], 0))
          )
        }
      }
      box.appendChild(li)
    })
  }

  // ── 标注压字避让 ──
  // 实测模型很爱一次给十几条标注，全显示就是一堆互相压着的白块。
  // 规则：离相机近的优先，屏幕矩形撞车的后来者隐藏。CSS2DRenderer 只写 display，
  // 所以我们用 visibility，不会每帧被它覆盖回去。
  var declutterAt = 0
  var _v = new THREE.Vector3()
  function declutter(now) {
    if (now - declutterAt < 250) return
    declutterAt = now
    if (!api.labels.length) return
    var w = stage.clientWidth || 1, h = stage.clientHeight || 1
    var items = []
    api.labels.forEach(function (l) {
      if (!l.visible) return
      _v.setFromMatrixPosition(l.matrixWorld).project(camera)
      if (_v.z < -1 || _v.z > 1) return
      var el = l.element
      items.push({
        el: el,
        d: camera.position.distanceTo(l.getWorldPosition(new THREE.Vector3())),
        x: (_v.x * 0.5 + 0.5) * w, y: (-_v.y * 0.5 + 0.5) * h,
        cw: el.offsetWidth || 60, ch: el.offsetHeight || 20,
      })
    })
    items.sort(function (a, b) { return a.d - b.d })
    var kept = []
    items.forEach(function (it) {
      var hit = kept.some(function (k) {
        return Math.abs(it.x - k.x) < (it.cw + k.cw) * 0.46 && Math.abs(it.y - k.y) < (it.ch + k.ch) * 0.7
      })
      if (hit) { it.el.style.visibility = 'hidden' }
      else { it.el.style.visibility = ''; kept.push(it) }
    })
  }

  // ── 尺寸 / 循环 / 性能护栏 ──
  function resize() {
    var w = stage.clientWidth || 1, h = stage.clientHeight || 1
    renderer.setSize(w, h); labelRenderer.setSize(w, h)
    camera.aspect = w / h; camera.updateProjectionMatrix()
  }
  if (window.ResizeObserver) new ResizeObserver(resize).observe(stage)
  window.addEventListener('resize', resize)

  var running = true, onScreen = true, paused = false
  if ('IntersectionObserver' in window) {
    new IntersectionObserver(function (es) { onScreen = es[0].isIntersecting }).observe(stage)
  }
  document.addEventListener('visibilitychange', function () { paused = document.hidden })

  var clock = new THREE.Clock()
  var frames = 0, acc = 0, lowStreak = 0, degraded = false
  function loop() {
    requestAnimationFrame(loop)
    if (!running || paused || !onScreen) { clock.getDelta(); return }
    var dt = Math.min(clock.getDelta(), 0.1), el = clock.elapsedTime
    stepTween(performance.now())
    for (var i = 0; i < ticks.length; i++) { try { ticks[i](dt, el) } catch (e) { reportError(e.message) } }
    controls.update()
    renderer.render(scene, camera)
    labelRenderer.render(scene, camera)
    declutter(performance.now())
    frames++; acc += dt
    if (acc >= 1) {
      var fps = frames / acc
      $('perf').textContent = Math.round(fps) + ' fps · ' + (triCount < 10000
        ? Math.round(triCount) + ' 面' : Math.round(triCount / 1000) + 'k 面')
      if (fps < 22) { lowStreak++ } else { lowStreak = 0 }
      if (lowStreak >= 3 && !degraded) {
        degraded = true
        renderer.setPixelRatio(1)
        api.labels.forEach(function (l) { l.visible = false })
        $('perf').textContent += ' · 已降画质'
      }
      frames = 0; acc = 0
    }
  }

  // 首次进入自动环绕半圈：让学生一眼知道「这个可以转」
  function introOrbit() {
    if (META.intro === false) return
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    var start = controls.getAzimuthalAngle(), t0 = performance.now(), dur = 2400
    var stop = function () { window.removeEventListener('pointerdown', stop); running = true }
    window.addEventListener('pointerdown', stop)
    var sph = new THREE.Spherical()
    var spin = function () {
      var k = clamp((performance.now() - t0) / dur, 0, 1)
      if (k >= 1) { window.removeEventListener('pointerdown', stop); return }
      // 没有 setAzimuthalAngle 这个 setter，只能自己把相机按球坐标绕 target 摆回去
      if (!tween) {
        sph.setFromVector3(camera.position.clone().sub(controls.target))
        sph.theta = start + Math.sin(k * Math.PI) * 1.1
        camera.position.setFromSpherical(sph).add(controls.target)
      }
      requestAnimationFrame(spin)
    }
    requestAnimationFrame(spin)
  }

  function resetView() { if (!applyUserCamera()) fitToScene(true); controls.update() }

  $('btn-reset').onclick = function () { resetView() }
  $('btn-play').onclick = function () {
    running = !running
    this.textContent = running ? '暂停动画' : '继续动画'
    this.classList.toggle('primary', !running)
  }
  $('btn-labels').onclick = function () {
    var on = api.labels.some(function (l) { return !l.visible })
    api.labels.forEach(function (l) {
      l.visible = on
      l.element.style.visibility = ''
    })
    declutterAt = 0
    this.textContent = on ? '隐藏标注' : '显示标注'
  }
  $('hint-close').onclick = function () { $('hint').style.display = 'none' }
  $('err-close').onclick = function () { $('error').style.display = 'none' }
  renderer.domElement.addEventListener('dblclick', resetView)
  window.addEventListener('keydown', function (e) {
    if (e.target && /INPUT|SELECT|TEXTAREA/.test(e.target.tagName)) return
    if (e.code === 'Space') { e.preventDefault(); $('btn-play').click() }
    else if (e.key === 'r' || e.key === 'R') resetView()
    else if (e.key >= '1' && e.key <= '9') {
      var li = ($('steps') || { children: [] }).children[Number(e.key) - 1]
      if (li) li.click()
    }
  })

  window.addEventListener('pagehide', function () {
    running = false
    disposeGroup(root); disposeGroup(helpers); disposeGroup(lights)
    controls.dispose(); renderer.dispose()
  })

  // ── 启动 ──
  try {
    buildControls()
    buildSteps()
    doBuild()
    if (!applyUserCamera()) fitToScene(true)
    resize()
    loop()
    introOrbit()
    $('boot').style.display = 'none'
  } catch (e) {
    reportError('初始化失败：' + (e && e.message))
    degrade('3D 场景初始化失败，已切换为图文说明')
  }
})();
"""

# ── 页面外壳 ──
# 注意：插槽用 /*__TOKEN__*/ 形式，渲染时整段替换；模型永远看不到骨架全文，
# 因此不存在「模型把骨架抄错一段」这类失败。
_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="smartkbs:render" content="three">
<meta name="smartkbs:recipe" content="__RECIPE_KEY__">
<meta name="smartkbs:three" content="__THREE_VERSION__">
<title>__TITLE__</title>
<style>
:root{
  --bg:__BG__;--panel:__PANEL__;--ink:__INK__;--dim:__DIM__;
  --accent:__ACCENT__;--line:__LINE__;--scene:__SCENE__;
}
__CSS__
__EXTRA_CSS__
</style>
</head>
<body>
<div id="app">
  <header>
    <h1>__TITLE__</h1>
    <div class="badges">__BADGES__</div>
  </header>
  <main>
    <div id="stage">
      <div id="gl"></div>
      <div id="labels"></div>
      <div id="perf">-- fps</div>
      <div id="hint">
        <span>🖱️ 拖拽旋转 · 滚轮缩放 · 双击复位 · 空格暂停 · 数字键切步骤</span>
        <button id="hint-close" title="知道了">✕</button>
      </div>
      <div id="boot" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--dim);font-size:14px">
        正在加载 3D 场景…
      </div>
      <div id="fallback">
        <div class="card">
          <h3>🖥️ 这台设备上看 3D 有点困难</h3>
          <p id="fb-reason"></p>
          <div id="fb-body" style="text-align:left;max-height:50vh;overflow:auto"></div>
        </div>
      </div>
      <div id="error">
        <div class="card">
          <h3>⚠️ 页面脚本报错 <button id="err-close" style="float:right;all:unset;cursor:pointer;color:var(--dim)">✕</button></h3>
          <ul id="errlist"></ul>
          <p style="font-size:12px;color:var(--dim);margin-top:8px">把这条错误信息发给老师或管理员，就能直接定位问题。</p>
        </div>
      </div>
    </div>
    <aside id="panel">
      <div class="sec"><h2>🎛️ 参数</h2><div id="controls"></div></div>
      <div class="sec" id="step-sec"><h2>🧭 讲解步骤</h2><ol class="steps" id="steps"></ol></div>
      <div class="sec grow"><h2>📖 教学要点</h2><p class="note" id="note">__NOTE__</p></div>
      <div class="sec">
        <div class="btns">
          <button id="btn-reset">复位视角</button>
          <button id="btn-play">暂停动画</button>
          <button id="btn-labels">隐藏标注</button>
        </div>
      </div>
    </aside>
  </main>
</div>

<script src="__VENDOR__"></script>
<script>
/* 错误监听要抢在场景脚本之前装。
   实测模型会在 build 之外写顶层 api.onTick(...)，那时 api 还不存在，
   报错发生在骨架装监听之前 —— 不提前装就只剩控制台一行红字，页面上毫无痕迹，
   老师只会觉得「这个 3D 有点不对但说不上来」。 */
window.__EARLY_ERRORS__ = [];
window.addEventListener('error', function (e) {
  window.__EARLY_ERRORS__.push(String((e && e.message) || '脚本错误').slice(0, 300));
});
</script>
<script>
/* AI 产出 · 场景构建（骨架之外的唯一代码位） */
__SCENE_JS__
</script>
<script>
window.__THREE_SPEC__ = {
  theme: __THEME_JSON__,
  meta: __META_JSON__,
  params: __PARAMS_JSON__,
  annotations: __ANNOTATIONS_JSON__,
  sceneJson: __SCENE_JSON__,
};
</script>
<script>
__RUNTIME__
</script>
</body>
</html>
"""

_TOKEN_RE = re.compile(r"__[A-Z_]+__")


def _json_embed(value: Any) -> str:
    """安全内联 JSON：中文不转义（可读、可 diff），并切断 </script> 注入面。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def _badges(meta: dict[str, Any], recipe_label: str) -> str:
    """徽章：标记由服务端拼，文本一律转义 —— 转义发生在内容上，不是发生在整段标记上。"""
    out = []
    if recipe_label:
        out.append(f'<span class="badge">🧊 {_html_safe(recipe_label)}</span>')
    for key, cls in (("subject", ""), ("grade", "mute"), ("knowledgePoint", "mute")):
        val = str(meta.get(key) or "").strip()
        if val:
            out.append(f'<span class="badge{cls}">{_html_safe(val)}</span>')
    return "".join(out)


def render_three_page(
    *,
    meta: dict[str, Any],
    scene_js: str = "",
    params: list[dict[str, Any]] | None = None,
    annotations: list[dict[str, Any]] | None = None,
    scene_json: dict[str, Any] | None = None,
    theme: str = "",
    recipe_label: str = "",
    recipe_key: str = "",
    extra_css: str = "",
) -> str:
    """把 AI 产出的插槽拼成完整课件页。

    scene_js 与 scene_json 二选一：前者是模型写的 build/apply 函数（表达力强），
    后者是纯 JSON 场景描述（稳，兜底用）。运行时先看 build 函数，没有再解释 JSON。
    """
    th = theme_of(theme or meta.get("theme"))
    params = params or []
    annotations = annotations or []

    # 标注既可以直接在 scene 代码里用 api.label()，也可以只写在 annotations 里；
    # 后者由骨架统一挂上去，模型不需要为此写一行代码。
    if annotations and not scene_js:
        scene_json = dict(scene_json or {})
        scene_json.setdefault("labels", annotations)

    html = _HTML
    repl = {
        "__TITLE__": meta.get("title") or "3D 互动教学",
        "__NOTE__": meta.get("note") or "",
        "__BADGES__": _badges(meta, recipe_label),
        "__VENDOR__": VENDOR_SCRIPT,
        "__SCENE_JS__": scene_js or "/* 本页面使用 JSON 场景描述 */",
        "__SCENE_JSON__": _json_embed(scene_json),
        "__THEME_JSON__": _json_embed(th),
        "__META_JSON__": _json_embed(meta),
        "__PARAMS_JSON__": _json_embed(params),
        "__ANNOTATIONS_JSON__": _json_embed(annotations),
        "__RUNTIME__": _RUNTIME_JS,
        "__CSS__": _CSS,
        "__RECIPE_KEY__": _html_safe(recipe_key or "free"),
        "__THREE_VERSION__": VENDOR_VERSION,
        "__EXTRA_CSS__": extra_css or "",
    }
    for k, v in {
        "__BG__": th["bg"], "__PANEL__": th["panel"], "__INK__": th["ink"], "__DIM__": th["dim"],
        "__ACCENT__": th["accent"], "__LINE__": th["line"], "__SCENE__": th["scene"],
    }.items():
        repl[k] = v
    # __BADGES__ 不在此列：它已经是「转义过的内容 + 服务端标记」，再转义一次就把标签露出来了
    for token in ("__TITLE__", "__NOTE__", "__EXTRA_CSS__"):
        repl[token] = _html_safe(repl[token])

    def _sub(m: re.Match) -> str:
        return str(repl.get(m.group(0), m.group(0)))

    return _TOKEN_RE.sub(_sub, html)


def _html_safe(text: Any) -> str:
    """模型产出的文本进 HTML 前必须转义 —— 它是 AI 输出，不能当可信标记。

    标题/要点直接内插的话，模型只要写一句 <img onerror=...> 就在课件里成了 XSS 面；
    课件是教师生成的，但学生点开的是同一个源，必须按不可信内容处理。
    """
    s = str(text if text is not None else "")
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))
