"""wechatbot-new 插件系统包。

宿主唯一入口：plugins/_loader.py；管理页后端：plugins/_manager.py。
每个插件一个自包含文件夹 plugins/<id>/（plugin.json + main.py + data/ + logs/ + state.json）。
"""
