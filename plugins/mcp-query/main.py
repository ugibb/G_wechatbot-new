# -*- coding: utf-8 -*-
"""MCP 查询工具接入：/工具 <问题>。

工作流程：把各 MCP 服务器的工具清单喂给聊天模型 → 模型选一个工具并给参数
→ 真实调用 → 结果整理成文字回给用户。

设置（data/settings.json）示例：
{
  "servers": {
    "博查搜索": {"command": "npx", "args": ["-y", "bocha-search-mcp"], "env": {"BOCHA_API_KEY": "xxx"}},
    "weather":  {"url": "https://……/mcp"}
  }
}
stdio 型（command/args）在本机拉起进程；http/streamable 型（url）直连。
"""
import asyncio
import json
import re
import time

_host = None
_tools_cache = {}          # name -> [(tool_name, description, schema_summary)]
_tools_ts = 0.0
_CACHE_TTL = 600

# 会话自动触发闸：命中这些词才走工具查询，普通闲聊零开销
_QUERY_GATE_RE = re.compile(
    r"天气|气温|多少度|下雨|降温|升温|汇率|股价|股票|行情|新闻|油价|票价|快递|搜索|搜一下|查一下|查查|查下")

_DEFAULT_HINTS = {
    "天气/气温": "用[网页抓取]的 fetch 抓 https://wttr.in/{城市}?lang=zh&format=j1 （免密钥；城市用中文即可；简单回复可改 format=3）",
    "汇率/油价": "用 fetch 抓权威公开页（如 https://api.exchangerate-api.com/v4/latest/USD）",
    "其他实时信息": "用 fetch 抓对应官网页面，从正文提取",
}


def _servers():
    s = _host.settings() if _host else {}
    sv = s.get("servers") or {}
    return sv if isinstance(sv, dict) else {}


def _mcp_available():
    try:
        import mcp  # noqa: F401
        return True
    except Exception:
        return False


def _flatten_result(res):
    parts = []
    for c in getattr(res, "content", []) or []:
        t = getattr(c, "text", None)
        if t:
            parts.append(t)
    out = "\n".join(parts).strip()
    return out or json.dumps(getattr(res, "structuredContent", None) or {},
                             ensure_ascii=False)[:2000]


def _http_cm(url):
    """mcp 1.x 是 streamablehttp_client（返回3元组），2.x 改名且返回2元组。"""
    try:
        from mcp.client.streamable_http import streamablehttp_client as f
    except ImportError:
        from mcp.client.streamable_http import streamable_http_client as f
    return f(url)


def _streams(cm_value):
    return cm_value[0], cm_value[1]


async def _list_tools():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    found = {}
    for name, cfg in _servers().items():
        try:
            if cfg.get("url"):
                async with _http_cm(cfg["url"]) as st:
                    async with ClientSession(*_streams(st)) as s:
                        await s.initialize()
                        tools = (await s.list_tools()).tools
                        found[name] = [(t.name, t.description or "",
                                         json.dumps((t.input_schema or {}).get("properties", {}),
                                                    ensure_ascii=False)[:500]) for t in tools]
            elif cfg.get("command"):
                params = StdioServerParameters(
                    command=cfg["command"], args=cfg.get("args") or [],
                    env=cfg.get("env") or None)
                async with stdio_client(params) as (r, w):
                    async with ClientSession(r, w) as s:
                        await s.initialize()
                        tools = (await s.list_tools()).tools
                        found[name] = [(t.name, t.description or "",
                                         json.dumps((t.input_schema or {}).get("properties", {}),
                                                    ensure_ascii=False)[:500]) for t in tools]
        except Exception as e:
            _host.log.warning(f"服务器 {name} 连接失败: {e}")
            found[name] = []
    return found


async def _call_tool(server, tool, args):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    cfg = _servers().get(server) or {}
    if cfg.get("url"):
        async with _http_cm(cfg["url"]) as st:
            async with ClientSession(*_streams(st)) as s:
                await s.initialize()
                return _flatten_result(await s.call_tool(tool, args))
    params = StdioServerParameters(command=cfg["command"], args=cfg.get("args") or [],
                                   env=cfg.get("env") or None)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            return _flatten_result(await s.call_tool(tool, args))


def _run(coro):
    try:
        return asyncio.run(coro)
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()


def _get_tools(force=False):
    global _tools_cache, _tools_ts
    if not force and _tools_cache and time.time() - _tools_ts < _CACHE_TTL:
        return _tools_cache
    _tools_cache = _run(_list_tools())
    _tools_ts = time.time()
    return _tools_cache


def _pick_tool(question, tools):
    catalog = []
    for srv, lst in tools.items():
        for t_name, t_desc, t_args in lst:
            catalog.append(f"- 服务器[{srv}] 工具[{t_name}]：{t_desc[:120]} 参数:{t_args}")
    if not catalog:
        return None, None
    hints = (_host.settings().get("hints") or _DEFAULT_HINTS)
    hint_lines = "\n".join(f"- {k}：{v}" for k, v in hints.items())
    prompt = (
        "你是工具调度器。根据用户问题从下面工具里选一个最合适的，只输出 JSON："
        '{"server":"...","tool":"...","args":{...}}；确实没有合适工具则输出 {"server":null}\n\n'
        "可用工具：\n" + "\n".join(catalog) +
        "\n\n用法提示（选工具/构造参数时参考）：\n" + hint_lines +
        f"\n\n用户问题：{question}")
    try:
        raw = _host.llm([{"role": "user", "content": prompt}]) or ""
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end < 0:
            return None, None
        pick = json.loads(raw[start:end + 1])
        if not pick.get("tool"):
            return None, None
        return (pick.get("server"), pick.get("tool"),
                pick.get("args") or pick.get("arguments") or {}), pick
    except Exception as e:
        _host.log.warning(f"工具选择失败: {e}")
        return None, None


def on_startup(host):
    global _host
    _host = host
    host.log.info("mcp-query 插件已启动")


def augment_prompt(ctx):
    """会话内自动工具查询：命中关键词 → 选工具 → 调用 → 结果注入上下文。"""
    if not _host:
        return None
    msg = (ctx.get("content") or "").strip()
    if len(msg) < 3 or not _QUERY_GATE_RE.search(msg):
        return None
    if "[实时工具查询结果" in msg:      # 防止对已注入结果的消息重复查询
        return None
    try:
        tools = _get_tools()
        if not any(tools.values()):
            return None
        pick, _ = _pick_tool(msg, tools)
        if not pick:
            _host.log.info(f"关键词命中但模型认为无合适工具: {msg[:30]}")
            return None
        srv, tool, args = pick
        result = _run(_call_tool(srv, tool, args))
        result = (result or "").strip()
        if not result or result.startswith("Error executing tool"):
            _host.log.warning(f"工具 {srv}/{tool} 返回错误，跳过注入: {result[:120]}")
            return None
        if len(result) > 1500:
            result = result[:1500] + "…"
        _host.log.info(f"会话自动工具 {srv}/{tool}({str(args)[:60]}) → {len(result)}字")
        return ("[实时工具查询结果·来自 " + srv + "/" + tool + "]\n" + result +
                "\n（以上是刚查到的实时数据，回答用户时直接采用，不要说查不到。）")
    except Exception as e:
        _host.log.warning(f"会话自动工具查询失败: {e}")
        return None


def cmd_tools(arg, ctx):
    if not _host:
        return "MCP 插件还没就绪"
    if not _mcp_available():
        return "MCP 运行库还没装上（pip install mcp），装完重启 bot 即可"
    question = (arg or "").strip()
    if not question:
        try:
            tools = _get_tools(force=True)
        except Exception as e:
            return f"连接 MCP 服务器失败：{str(e)[:100]}"
        lines = []
        for srv, lst in tools.items():
            names = "、".join(t[0] for t in lst[:8]) or "（连接失败或无工具）"
            lines.append(f"[{srv}] {names}")
        head = "当前接入的 MCP 工具：\n" if lines else "还没配置 MCP 服务器：WebUI「插件管理 → MCP 查询工具 → 设置」里加 servers。"
        return head + "\n".join(lines) + "\n\n用法：/工具 你的问题"
    try:
        tools = _get_tools()
        pick, _ = _pick_tool(question, tools)
        if not pick:
            return "这个问题现有工具帮不上，抱歉～（发 /工具 可看能查什么）"
        srv, tool, args = pick
        result = _run(_call_tool(srv, tool, args))
        result = (result or "（工具没有返回内容）").strip()
        _host.log.info(f"工具调用 {srv}/{tool}({str(args)[:80]}) → {len(result)}字")
        if result.startswith("Error executing tool"):
            return f"工具执行报错了（{result[:100]}），参数可能不对，换个说法再试试？"
        if len(result) > 1200:
            result = result[:1200] + "…"
        return f"🔍 {srv}·{tool}\n{result}"
    except Exception as e:
        _host.log.warning(f"工具执行失败: {e}")
        return f"工具调用出了点问题（{str(e)[:80]}）"


COMMANDS = {"/工具": cmd_tools, "/mcp": cmd_tools}
