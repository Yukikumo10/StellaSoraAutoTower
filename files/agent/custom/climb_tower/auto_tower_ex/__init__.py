"""AutoTowerEX 的通用策略、预设与 Maa 适配模块。"""

from __future__ import annotations

import sys
from typing import Any

from utils import logger as logger_module

FACADE_MODULE = "custom.climb_tower.universal_650_script"


def get_u650_logger():
    """返回与 universal_650_script 共享的日志器，便于统一日志名与测试断言。"""
    return logger_module.get_logger(FACADE_MODULE)


def facade_attr(name: str, default: Any) -> Any:
    """优先解析入口兼容模块上的同名符号，兼容外部调用与测试 monkeypatch。"""
    mod = sys.modules.get(FACADE_MODULE)
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return default
