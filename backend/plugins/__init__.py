"""外部教学引擎插件注册器（P0 契约的唯一主程序入口）。

约定（所有插件遵守，详见《外部教学引擎插件统一规划》）：
- 每个插件是 backend/plugins/ 下的自包含子包，模块级暴露：
    NAME: str                 插件名（目录名一致）
    register(app) -> None     挂载路由（必须无条件可调用；运行时开关由端点内部 guard）
    startup(app) -> None      可选：启用时才启动后台任务
    shutdown(app) -> None     可选：回收后台任务
- 默认关闭：*_ENABLED 默认 False。关闭态 = 路由在但不干活、不起任何后台任务、
  不产生任何外部请求；对主程序零影响。
- 注册/启动失败绝不允许影响 SmartKBS 本体：全部 try 包裹并记日志。
"""
from __future__ import annotations

import importlib
import logging

logger = logging.getLogger("smartkbs.plugins")

# 已实现的插件（P2 时追加 "deeptutor"；缺包自动跳过，不影响启动）
PLUGINS: tuple[str, ...] = ("openmaic",)


def _load(name: str):
    try:
        return importlib.import_module(f"backend.plugins.{name}")
    except ModuleNotFoundError:
        return None
    except Exception as e:  # 包内语法/依赖错误：记录后跳过
        logger.error(f"[plugins] 加载插件 {name} 失败（已跳过，不影响主程序）: {e}")
        return None


def register_plugins(app) -> None:
    """挂载所有插件路由（在 main.py 的常规路由之后调用一次）。"""
    loaded = []
    for name in PLUGINS:
        mod = _load(name)
        if mod is None:
            continue
        try:
            mod.register(app)
            loaded.append(mod)
            logger.info(f"[plugins] 已挂载插件: {name}（运行时开关见系统配置）")
        except Exception as e:
            logger.error(f"[plugins] {name} 路由挂载失败（不影响主程序）: {e}", exc_info=True)
    app.state.plugins = loaded


def startup_plugins(app) -> None:
    for mod in getattr(app.state, "plugins", []) or []:
        fn = getattr(mod, "startup", None)
        if not callable(fn):
            continue
        try:
            fn(app)
        except Exception as e:
            logger.error(f"[plugins] {getattr(mod, 'NAME', '?')} 启动失败（不影响主程序）: {e}", exc_info=True)


def shutdown_plugins(app) -> None:
    for mod in getattr(app.state, "plugins", []) or []:
        fn = getattr(mod, "shutdown", None)
        if not callable(fn):
            continue
        try:
            fn(app)
        except Exception as e:
            logger.warning(f"[plugins] {getattr(mod, 'NAME', '?')} 关闭清理失败: {e}")
