"""JSON 文件读写。规矩：
  * 读不出来的文件不悄悄当成空的覆盖掉：另存一份 *.bad.json，再从空的开始，并在网页上提醒。
  * 写的时候不写 NaN / Infinity（浏览器的 JSON.parse 不认，整页会读不出数据）。
  * 先写临时文件再改名，写到一半被杀掉也不会留下半个文件。
"""
from __future__ import annotations

import json
import math
import os
import shutil
from decimal import Decimal
from pathlib import Path


def _clean(x):
    if isinstance(x, Decimal):
        if not x.is_finite():
            return None
        return int(x) if x == x.to_integral_value() else float(x)
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {str(k): _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    return x


def load(path: Path, default, errors: list[str] | None = None):
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if type(data) is not type(default):
            raise ValueError("格式不对")
        return data
    except (ValueError, UnicodeDecodeError) as e:
        bad = path.with_suffix(".bad.json")
        shutil.copyfile(path, bad)
        if errors is not None:
            errors.append(f"{path.name} 读不出来（{e}），已另存为 {bad.name}，这次从空的重新开始。")
        return default


def save(path: Path, data, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(_clean(data), ensure_ascii=False, allow_nan=False,
                      separators=(",", ":") if compact else None, indent=None if compact else 1)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text + "\n", encoding="utf-8")
    os.replace(tmp, path)


def num(x):
    """Decimal/字符串 → int/float；不是有限数字就 None。"""
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, Decimal):
        return _clean(x)
    if isinstance(x, (int, float)):
        return x if (isinstance(x, int) or math.isfinite(x)) else None
    return None
