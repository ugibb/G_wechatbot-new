# -*- coding: utf-8 -*-
# 模板：复制成 06-src/config.py 再按自己的情况改。
# config.py 本身不入库（里面是真实昵称与本地路径）；密钥统一放 06-src/.env，模板见 .env.example。

# ***********************************************************************
# Modified based on the KouriChat project
# Copyright of this modification: Copyright (C) 2025, iwyxdxl
# Licensed under GNU GPL-3.0 or higher, see the LICENSE file for details.
# 
# This file is part of WeChatBot, which includes modifications to the KouriChat project.
# The original KouriChat project's copyright and license information are preserved in the LICENSE file.
# For any further details regarding the license, please refer to the LICENSE file.
# ***********************************************************************

# 密钥外置：下面凡是对外的 API Key / 口令，真值都放 06-src/.env（已 gitignore），
# 文件末尾的 secrets_env.apply(globals()) 会在本模块执行完之前把它们补进来。
# 留空 = 用 .env；在这里手填真值 = 以手填为准（WebUI 保存也只会写回空串，不会漏密钥）。
import secrets_env

# 用户列表(请配置要和bot说话的账号的微信昵称！)
# 例如：LISTEN_LIST = [['微信名1', '角色1'],['微信名2', '角色2']]
LISTEN_LIST = [['微信名1', '角色1'], ['群名1', '角色1']]

# DeepSeek API 配置
DEEPSEEK_API_KEY = ''
# DeepSeek 官方 API
DEEPSEEK_BASE_URL = 'https://api.deepseek.com'
# 官方API的V3模型
MODEL = 'deepseek-chat'
# 用户和AI对话轮数
MAX_GROUPS = 5

# 回复最大token
MAX_TOKEN = 2000
# DeepSeek温度
TEMPERATURE = 0.7

# 图片/表情包识别的 API 配置（Web UI 里选服务商：月之暗面 / DeepSeek官方 / WeAPIs / 其它）
# DeepSeek 官方已支持图片输入，用同一套字段即可：
#   MOONSHOT_BASE_URL = 'https://api.deepseek.com'
#   MOONSHOT_MODEL = 'deepseek-flash'
#   下面这个 API Key 填 DeepSeek 官方 Key（与 Chat 的 DEEPSEEK_API_KEY 可以不同）
MOONSHOT_API_KEY = ''
MOONSHOT_BASE_URL = 'https://api.deepseek.com'
MOONSHOT_MODEL = 'deepseek-flash'
MOONSHOT_TEMPERATURE = 0.5
ENABLE_IMAGE_RECOGNITION = True
ENABLE_EMOJI_RECOGNITION = True
# 引用媒体解析：被引用的图片/语音优先复用已有识别结果，无缓存时补识别归档本体
# （旧图会送上方视觉 API，语音走本地 whisper-stt）；视频暂只占位。动态读取，改后即生效
ENABLE_QUOTE_MEDIA_RESOLUTION = False

# 消息队列等待时间
QUEUE_WAITING_TIME = 7

# 表情包存放目录
EMOJI_DIR = 'assets/emojis'
ENABLE_EMOJI_SENDING = True
EMOJI_SENDING_PROBABILITY = 70

# 自动消息配置
AUTO_MESSAGE = '请你模拟系统设置的角色，在微信上找对方继续刚刚的话题或者询问对方在做什么'
ENABLE_AUTO_MESSAGE = False
# 等待时间
MIN_COUNTDOWN_HOURS = 1.0
MAX_COUNTDOWN_HOURS = 2.0
# 消息发送时间限制
QUIET_TIME_START = '22:00'
QUIET_TIME_END = '8:00'
# 不对群聊发送自动消息
IGNORE_GROUP_CHAT_FOR_AUTO_MESSAGE = False

# 消息回复时间间隔
# 间隔时间 = 字数 * (平均时间 + 随机时间)
AVERAGE_TYPING_SPEED = 0.5
RANDOM_TYPING_SPEED_MIN = 0.05
RANDOM_TYPING_SPEED_MAX = 0.1
SEPARATE_ROW_SYMBOLS = True

# 记忆功能
# 采用综合评分公式：0.6*重要度 - 0.4*(存在时间小时数)
# 示例：
# 重要度5的旧记忆（存在12小时）得分：0.65 - 0.412 = 3 - 4.8 = -1.8
# 重要度4的新记忆（存在1小时）得分：0.64 - 0.41 = 2.4 - 0.4 = 2.0 → 保留新记忆
ENABLE_MEMORY = True
MEMORY_TEMP_DIR = 'data/memory_temp'
MAX_MESSAGE_LOG_ENTRIES = 30
MAX_MEMORY_NUMBER = 50
UPLOAD_MEMORY_TO_AI = True
# 记忆存储方式：True = 保存到单独的JSON文件，False = 保存到prompt文件中
SAVE_MEMORY_TO_SEPARATE_FILE = True
CORE_MEMORY_DIR = 'data/core_memory'

# ===== 记忆体系 v3（M2 切读总开关）=====
# True：回复走 memories 召回 + messages 原文窗口；旧 chat_contexts.json / memory_temp 停写，
#       旧 core_memory JSON 不再合并（那 10 条已迁进 memories），旧抽取线程不启动。
# False：一键回退到 M1 之前的旧记忆路径，旧文件保持原样未被删除。
MEMORY_V3_READ = True

# ===== 聊天记录风格模仿 与 上下文读取 =====
# 名单里的用户：不再使用他的 Prompt 文件，改用「读取聊天记录」生成的风格档案
# （保存在 HistoryProfiles/<昵称>.md，在配置页的用户列表里勾选并生成）
HISTORY_STYLE_USERS = []
# 风格档案目录（相对程序根目录）
HISTORY_PROFILE_DIR = 'data/history_profiles'
# 生成档案时读最近多少条聊天记录
HISTORY_READ_LIMIT = 60
# 用哪个模型生成风格档案；留空 = 用「Chat 模型配置」里的 MODEL。
# API 地址与 Key 仍沿用 Chat 模型那一套（只换模型名）
HISTORY_PROFILE_MODEL = ''
# 风格档案最长多少字符（超出截断，避免吃光上下文）
HISTORY_PROFILE_MAX_CHARS = 3000

# 未启用风格档案的用户：启动时先预读一次聊天记录做背景，
# 之后由模型判断这条消息是否需要更多上下文，需要时再重新读一次
ENABLE_CONTEXT_FETCH = False
# 每次读取最近多少条消息
CONTEXT_MESSAGE_LIMIT = 30
# 注入的背景文本上限（字符）
CONTEXT_MAX_CHARS = 2500

# 是否接收全部群聊消息
ACCEPT_ALL_GROUP_CHAT_MESSAGES = True
ENABLE_GROUP_AT_REPLY = True
ENABLE_GROUP_KEYWORD_REPLY = True
GROUP_KEYWORD_LIST = ['机器人', '人机']
GROUP_CHAT_RESPONSE_PROBABILITY = 100
GROUP_KEYWORD_REPLY_IGNORE_PROBABILITY = True

# 登录配置编辑器设置
ENABLE_LOGIN_PASSWORD = False
LOGIN_PASSWORD = ''
PORT = 5000

# 文字指令识别开关
# 开启后，私聊/群聊（满足触发条件）中以“/”开头的指令将被解析并执行
ENABLE_TEXT_COMMANDS = True

# 定时器/提醒设置
# 启用提醒功能
ENABLE_REMINDERS = True
# 是否允许在安静时间内发送提醒 (True/False)
# 如果设置为 False，则在安静时间内安排的提醒将被跳过。
ALLOW_REMINDERS_IN_QUIET_TIME = True
# 是否使用语音通话进行提醒
# 群聊无法使用语音通话进行提醒
USE_VOICE_CALL_FOR_REMINDERS = True

# 防撤回：挂载后把监听会话的消息镜像到本地（只读微信库 + 写自己的镜像目录，
# 不驱动界面），对方撤回后用 /撤回 指令可以看到原文。镜像目录见
# ~/Documents/wechatauto_recall
ENABLE_RECALL_GUARD = True
# 启动时把每个会话最近多少条历史消息补进镜像（0 = 不补）
RECALL_BACKFILL = 50
# 撤回轮询间隔（秒）
RECALL_SCAN_INTERVAL = 2.0
# 每会话每轮重读最近多少条消息用于比对
RECALL_SCAN_LIMIT = 30
# 发现新的撤回时，由机器人往那个会话发一条提醒（含原文）。会主动发消息，默认关
ENABLE_RECALL_NOTICE = False

# 文本指令 /朋友圈（或 /pyq）：查看发指令者（或指定昵称）最近的朋友圈动态
# 读本地 sns.db，不打开微信界面
ENABLE_MOMENTS_COMMAND = False
# /朋友圈 每次返回的条数（也可在指令后面直接跟数字，如「/朋友圈 10」）
MOMENTS_QUERY_LIMIT = 5
# /朋友圈互动（或 /pyqi）：查询「谁赞了/评论了你的朋友圈」。含账号社交信息，默认关
ENABLE_MOMENTS_INTERACTIONS = False
# 朋友圈监听：轮询监听对象的新动态，等对方下次发消息时随上下文告知模型
ENABLE_MOMENTS_WATCH = False
# 朋友圈监听轮询间隔（秒，最小 30）
MOMENTS_WATCH_INTERVAL = 120

# 联网搜索配置
# 机器人本体联网 = 本机直接抓取 Bing + 抓正文，不调用「会联网的大模型」。
# 下面这组 ONLINE_* 是「角色论坛热点开场」专用模型（微信助手 > 模型与 API > 论坛热点检索模型）。
ENABLE_ONLINE_API = True
# 搜索引擎返回结果条数（1-10）
WEB_SEARCH_RESULT_COUNT = 6
# 额外抓取前几条结果的正文（0 = 只用搜索摘要）
WEB_FETCH_PAGE_COUNT = 2
ONLINE_BASE_URL = 'https://api.deepseek.com'
ONLINE_MODEL = 'deepseek-flash'
ONLINE_API_KEY = ''
ONLINE_API_TEMPERATURE = 0.5
ONLINE_API_MAX_TOKEN = 2000
SEARCH_DETECTION_PROMPT = '是否需要查询今天的天气、最新的新闻事件、特定网站的内容、股票价格、特定人物的最新动态、歌词、小说情节、游戏内容、网络热梗、历史信息等'
ONLINE_FIXED_PROMPT = ''

# 是否启用自动抓取消息中URL链接内容的功能
ENABLE_URL_FETCHING = False
# 网络请求超时时间 (秒)
REQUESTS_TIMEOUT = 10
# 抓取网页时使用的 User-Agent，模拟浏览器防止被屏蔽
# REQUESTS_USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
# REQUESTS_USER_AGENT = 'Mozilla/5.0 (iPhone; CPU iPhone OS 15_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.0 Mobile/15E148 Safari/604.1'
REQUESTS_USER_AGENT = 'Mozilla/5.0 (Linux; Android 10; SM-G975F) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Mobile Safari/537.36'
# 从网页提取内容的最大字符数，防止上下文过长，影响AI处理效率和成本
MAX_WEB_CONTENT_LENGTH = 2000

# 定时重启配置
ENABLE_SCHEDULED_RESTART = True
RESTART_INTERVAL_HOURS = 2.0
RESTART_INACTIVITY_MINUTES = 15

# 强制移除括号当中的内容
REMOVE_PARENTHESES = False

# 是否使用辅助模型
ENABLE_ASSISTANT_MODEL = True
ASSISTANT_BASE_URL = 'https://api.deepseek.com'
ASSISTANT_MODEL = 'deepseek-flash'
ASSISTANT_API_KEY = ''
ASSISTANT_TEMPERATURE = 0.2
ASSISTANT_MAX_TOKEN = 1000
USE_ASSISTANT_FOR_MEMORY_SUMMARY = True

# 敏感词处理配置
# 开启后遇到敏感词时自动清除Memory_Temp文件和聊天上下文
ENABLE_SENSITIVE_CONTENT_CLEARING = True

# 论坛自定义模型配置（可选）
ENABLE_FORUM_CUSTOM_MODEL = False
FORUM_BASE_URL = 'https://vg.v1api.cc/v1'
FORUM_MODEL = 'deepseek-ai/DeepSeek-V3'
FORUM_API_KEY = ''
FORUM_TEMPERATURE = 1.0
FORUM_MAX_TOKEN = 1200



# ===== 视频自动截获（自动点微信视频气泡的下载按钮，逼本体落盘）=====
VIDEO_AUTO_FETCH = True
VIDEO_FETCH_PRIVATE = True
VIDEO_FETCH_GROUP = False
VIDEO_FETCH_DELAY = 8


# ===== 买菜好友观察（备注带前缀=新好友：自动进监听+纠人设+发欢迎语，只进不出）=====
FRIEND_WATCH = {'enabled': False, 'prefixes': ['买菜-'], 'persona': '买菜助手', 'welcome': '嗨，我是你的买菜小助手～ 不用绑定，直接按住说话就行。现在可以随口试试发一句：‘家里没鸡蛋了，明天买盒鸡翅’。', 'card': {'badge': '家庭买菜小助手 · 欢迎光临', 'title': '嗨，我是你的买菜小助手～', 'subtitle': '不用绑定 · 按住说话就能用', 'sections': [{'head': '平时想到，随口记', 'quote': '家里没鸡蛋了，明天买盒鸡翅'}, {'head': '去菜场时，直接问', 'quote': '今天买什么？', 'desc': '自动打出家里缺的 + 顺手加购 + 一句话理由'}, {'head': '越用越懂你', 'desc': '不好用随时吐槽 · 记进今晚进化清单'}], 'footer': '现在就可以随口试一句试试看'}}


# ===== 密钥外置：留空项由 06-src/.env 顶上（本行必须在文件最后）=====
secrets_env.apply(globals())
