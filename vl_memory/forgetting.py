"""遗忘曲线：按关键性 key0-3 算一条记忆的保留度。

key 0 琐事 / 1 普通 / 2 重要 / 3 终身留痕。被检索次数、重要度、情绪强度都会拉长半衰期，
所以「经常被想起的事」忘得慢，「随手记的琐事」几天就淡。
"""
from __future__ import annotations

import math
import time

# 每级基础半衰期（天）
HALF_LIFE_DAYS = {0: 1.5, 1: 7.0, 2: 30.0, 3: 365.0}

MIN_RETENTION = 0.02
MAX_RETENTION = 1.0


def effective_half_life(key: int = 1, importance: float = 3.0,
                        access_count: int = 0, poignancy: float = 0.0) -> float:
    """实际半衰期（天）。"""
    base = HALF_LIFE_DAYS.get(int(key or 0), HALF_LIFE_DAYS[1])
    boost_recall = 1.0 + 0.18 * math.log1p(max(0, int(access_count or 0)))
    boost_import = 1.0 + max(-0.5, (float(importance or 3.0) - 3.0) / 14.0)
    boost_emotion = 1.0 + min(1.0, max(0.0, float(poignancy or 0.0)) / 150.0) * 0.5
    return max(0.2, base * boost_recall * boost_import * boost_emotion)


def retention(key: int = 1, ts: float = 0.0, importance: float = 3.0,
              access_count: int = 0, poignancy: float = 0.0,
              now: float | None = None) -> float:
    """0.02~1.0 的保留度；越接近 1 越清晰。"""
    born = float(ts or 0.0)
    if born <= 0:
        return MAX_RETENTION
    now = now if now is not None else time.time()
    age_days = max(0.0, (now - born) / 86400.0)
    half = effective_half_life(key, importance, access_count, poignancy)
    value = 0.5 ** (age_days / half)
    return max(MIN_RETENTION, min(MAX_RETENTION, value))


def describe(value: float) -> str:
    """给人看的记忆状态。"""
    if value >= 0.8:
        return "清晰"
    if value >= 0.5:
        return "还行"
    if value >= 0.25:
        return "有点模糊"
    return "快忘了"
