"""内置的检索式记忆引擎（原 virtual-life 引擎的本项目平移版）。

store.py 负责存和召回，forgetting.py 负责遗忘曲线。对外统一走项目根目录的
vl_memory_bridge.py，别在这里做业务耦合，方便单独删掉整个功能。
"""
