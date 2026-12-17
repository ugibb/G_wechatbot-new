# -*- coding: utf-8 -*-
"""买菜管家的领域层（core）。

迁移契约：本包（grocery_core）内禁止 import bot / wxbot / config / plugins._sdk / flask。
外部依赖只有构造注入的三样——db_path、llm(messages)->str、clock()，
二期搬进服务域时整目录平移即可。
"""
from .engine import GroceryCore, split_items  # noqa: F401

__all__ = ["GroceryCore", "split_items"]
