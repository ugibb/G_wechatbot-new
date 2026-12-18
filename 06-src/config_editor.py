# -*- coding: utf-8 -*-

# ***********************************************************************
# Copyright (C) 2025, iwyxdxl
# Licensed under GNU GPL-3.0 or higher, see the LICENSE file for details.
# 
# This file is part of WeChatBot.
# WeChatBot is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# 
# WeChatBot is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
# 
# You should have received a copy of the GNU General Public License
# along with WeChatBot.  If not, see <http://www.gnu.org/licenses/>.
# ***********************************************************************

from flask import Flask, render_template, request, redirect, url_for, jsonify, session
import re
import ast
import os
import sys
import subprocess
import psutil
import tempfile
import shutil
from filelock import FileLock
from functools import wraps
import webbrowser
from threading import Timer
import logging
from queue import Queue
import time

app = Flask(
    __name__,
    template_folder=os.path.join("assets", "templates"),
    static_folder=os.path.join("assets", "static"),
)

app.secret_key = os.urandom(24).hex()  # 48位十六进制字符串
bot_process = None
_bot_log_files = []  # 保持机器人日志文件句柄，避免被回收后子进程写日志失败

# 全局日志队列
log_queue = Queue()

last_heartbeat_time = 0  # 上次收到心跳的时间戳
HEARTBEAT_TIMEOUT = 15   # 心跳超时阈值（秒），应大于 bot.py 的 HEARTBEAT_INTERVAL
current_bot_pid = None
manual_stop_ts = 0.0  # 最近一次手动停止的时刻，守护线程在此窗口内不得自动拉起
# 守护线程 20 秒一拍，若在本进程被 terminate、而 bot_process 句柄尚未清空的间隙里
# 插进来，会把这次手动停止误判成意外退出，拉起一个抢不到单实例锁、随即退出的重复进程。
MANUAL_STOP_GRACE = 45
_boot_autostart_active = False  # 开机自启线程进行中，守护线程让位，避免双重拉起/消耗限套次数


@app.route('/login', methods=['GET', 'POST'])
def login():
    config = parse_config()
    if not config.get('ENABLE_LOGIN_PASSWORD', False):
        return redirect(url_for('index'))

    if request.method == 'POST':
        password = request.form.get('password', '')
        stored_pwd = config.get('LOGIN_PASSWORD', '')
        
        if password == stored_pwd:
            session['logged_in'] = True
            return redirect(url_for('index'))
        else:
            return render_template('login.html', error="密码错误")

    return render_template('login.html')

@app.route('/logout')
def logout():
    session.pop('logged_in', None)
    return redirect(url_for('login'))

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        config = parse_config()
        if config.get('ENABLE_LOGIN_PASSWORD', False):
            if not session.get('logged_in'):
                return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

@app.route('/start_bot', methods=['POST'])
def start_bot():
    global bot_process
    if bot_process is None or bot_process.poll() is not None:
        # 如果目录下存在 user_timers.json 则删除
        user_timers_path = os.path.join(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data'), 'user_timers.json')
        if os.path.exists(user_timers_path):
            try:
                os.remove(user_timers_path)
            except Exception as e:
                app.logger.warning(f"重置主动消息定时器失败: {e}")

        bot_dir = os.path.dirname(os.path.abspath(__file__))
        
        bot_py = os.path.join(bot_dir, 'bot.py')
        bot_exe = os.path.join(bot_dir, 'bot.exe')
        
        if os.path.exists(bot_py):
            cmd = [sys.executable, bot_py]
        elif os.path.exists(bot_exe):
            cmd = [bot_exe]
        else:
            return {'error': 'No bot executable found'}, 404

        creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0
        bot_log = None
        try:
            log_dir = os.path.join(os.path.dirname(bot_dir), '05-log', 'logs')
            os.makedirs(log_dir, exist_ok=True)
            bot_log = open(os.path.join(log_dir, 'bot.log'), 'a', encoding='utf-8')
            _bot_log_files.append(bot_log)
        except Exception as e:
            app.logger.warning(f"无法创建机器人日志文件，改为继承控制台输出: {e}")
        bot_process = subprocess.Popen(
            cmd,
            creationflags=creation_flags,
            stdout=bot_log,
            stderr=subprocess.STDOUT if bot_log else None,
            env={**os.environ, 'PYTHONUNBUFFERED': '1', 'PYTHONUTF8': '1'}
        )
    return {'status': 'started'}, 200

@app.route('/stop_bot', methods=['POST'])
def stop_bot():
    global bot_process, last_heartbeat_time, current_bot_pid, manual_stop_ts
    manual_stop_ts = time.time()  # 先打点：见 _bot_supervisor 的窗口判断
    # 检查状态时，也考虑 current_bot_pid 是否指示有活跃进程
    is_considered_running = False
    if bot_process and bot_process.poll() is None:
        is_considered_running = True
    elif (time.time() - last_heartbeat_time) < HEARTBEAT_TIMEOUT and current_bot_pid is not None:
        try:
            if psutil.pid_exists(current_bot_pid): # 确保PID对应的进程还存在
                 is_considered_running = True
        except Exception: # psutil.pid_exists 可能会抛出异常，例如权限问题
            pass

    if not is_considered_running:
        app.logger.info("尝试停止机器人，但根据进程对象和心跳判断，机器人似乎已停止。")
        # 即使如此，也调用stop_bot_process来清理状态
        stop_bot_process(pid_to_kill=current_bot_pid if current_bot_pid else (bot_process.pid if bot_process else None))
        return {'status': 'stopped'}, 200
    else:
        pid_from_flask_process = bot_process.pid if bot_process else None
        # 优先使用 current_bot_pid，因为它更可能是最新的
        # 如果 current_bot_pid 和 flask 记录的 pid 不同，且 flask 的 pid 进程也存在，都尝试杀掉
        pids_to_attempt_kill = set()
        if current_bot_pid:
            pids_to_attempt_kill.add(current_bot_pid)
        if pid_from_flask_process:
            pids_to_attempt_kill.add(pid_from_flask_process)

        app.logger.info(f"准备停止机器人，目标PID(s): {pids_to_attempt_kill}")
        for pid in pids_to_attempt_kill:
            stop_bot_process(pid_to_kill=pid) # 传入要杀死的PID

        # 最终状态由 stop_bot_process 设置 current_bot_pid 和 last_heartbeat_time
        return {'status': 'stopped'}, 200
    


def stop_bot_process(pid_to_kill=None):
    global bot_process, last_heartbeat_time, current_bot_pid
    
    process_killed_successfully = False

    if pid_to_kill:
        try:
            if psutil.pid_exists(pid_to_kill):
                bot_psutil = psutil.Process(pid_to_kill)
                app.logger.info(f"尝试终止PID为 {pid_to_kill} 的机器人进程...")
                bot_psutil.terminate()
                bot_psutil.wait(timeout=5) # 等待进程终止
                app.logger.info(f"通过 terminate 成功停止了PID {pid_to_kill}。")
                process_killed_successfully = True
            else:
                app.logger.info(f"PID {pid_to_kill} 指定的进程不存在。")
                process_killed_successfully = True # 认为已停止
        except psutil.NoSuchProcess:
            app.logger.info(f"尝试终止PID {pid_to_kill} 时，进程已不存在。")
            process_killed_successfully = True # 认为已停止
        except psutil.TimeoutExpired: # psutil.TimeoutExpired
            app.logger.warning(f"Terminate PID {pid_to_kill} 超时，尝试 kill。")
            try:
                if psutil.pid_exists(pid_to_kill): # 再次确认存在
                    bot_psutil_kill = psutil.Process(pid_to_kill)
                    bot_psutil_kill.kill()
                    bot_psutil_kill.wait(timeout=3)
                    app.logger.info(f"通过 kill 成功停止了PID {pid_to_kill}。")
                    process_killed_successfully = True
            except psutil.NoSuchProcess:
                 app.logger.info(f"尝试 kill PID {pid_to_kill} 时，进程已不存在。")
                 process_killed_successfully = True
            except Exception as e_kill:
                app.logger.error(f"Kill PID {pid_to_kill} 失败: {e_kill}")
        except Exception as e:
            app.logger.error(f"停止PID {pid_to_kill} 时发生错误: {e}")

    # 清空 Flask 维护的 bot_process 句柄。句柄 PID 是 .venv 的启动器外壳，心跳里的
    # current_bot_pid 才是真实解释器进程，两者不相等；只按 PID 相等判断会漏清句柄，
    # 守护线程随后就会把这次手动停止当成意外退出重新拉起。
    if bot_process is not None and process_killed_successfully:
        bp = bot_process
        try:
            live_children = [c for c in bp.children(recursive=True) if c.is_running()]
        except Exception:
            live_children = []
        if bp.poll() is None and live_children:
            app.logger.warning(f"bot_process (PID {bp.pid}) 名下仍有存活进程，保留句柄不清空。")
        else:
            if bp.poll() is None:
                try:
                    bp.terminate()
                    bp.wait(timeout=5)
                except Exception as _wrap_err:
                    app.logger.warning(f"结束机器人启动器外壳失败: {_wrap_err}")
            app.logger.info(f"清空 Flask 维护的 bot_process 对象 (原PID: {bp.pid})。")
            bot_process = None
    
    # 如果被杀死的PID是当前记录的机器人PID，则清空current_bot_pid
    if current_bot_pid and pid_to_kill == current_bot_pid and process_killed_successfully:
        app.logger.info(f"清空 current_bot_pid (原PID: {current_bot_pid})。")
        current_bot_pid = None

    last_heartbeat_time = 0
    if not current_bot_pid and not bot_process: # 确保如果所有已知进程句柄都清了，才彻底标记
        app.logger.info("所有已知的机器人进程句柄均已清理。重置心跳时间。")
    elif current_bot_pid:
        app.logger.warning(f"调用 stop_bot_process 后，current_bot_pid ({current_bot_pid}) 仍有值。可能存在未完全停止的实例或状态不同步。但心跳已重置。")

# ---------- 机器人意外退出自动拉起 ----------
_auto_restart_times = []  # 最近拉起时间戳，限套用


def _bot_supervisor():
    """bot 进程意外死亡（含 UI 卡死看门狗自杀，exit code 43）时自动重新拉起。
    手动 Stop Bot 会清空 bot_process，不会触发拉起。"""
    global bot_process
    while True:
        time.sleep(20)
        try:
            if _boot_autostart_active:
                continue  # 开机自启负责此阶段的拉起与重试
            p = bot_process
            if p is None or p.poll() is None:
                continue
            now = time.time()
            if now - manual_stop_ts < MANUAL_STOP_GRACE:
                continue  # 手动停止/重启进行中，句柄由 stop_bot / start_bot 负责
            _auto_restart_times[:] = [t for t in _auto_restart_times if now - t < 900]
            if len(_auto_restart_times) >= 3:
                app.logger.critical("bot 15 分钟内意外退出已达 3 次，放弃自动拉起，请检查 logs/bot.log")
                bot_process = None
                continue
            _auto_restart_times.append(now)
            app.logger.warning(f"检测到 bot 进程意外退出 (code={p.returncode})，自动拉起 ({len(_auto_restart_times)}/3)...")
            bot_process = None
            start_bot()
        except Exception as _sup_err:
            app.logger.warning(f"bot 守护检查异常: {_sup_err}")


# ---------- 开机/随项目自启：WebUI 起来后自动拉起微信与 bot ----------
_WECHAT_EXE = r"C:\Program Files\Tencent\Weixin\Weixin.exe"
_BOOT_BUDGET_S = 30 * 60     # 总预算：微信可能需要人工确认登录，给足等待
_BOOT_RETRY_S = 30           # 每轮失败后的重试间隔
_BOOT_HB_WAIT_S = 45         # 单轮等待心跳上限（bot 正常几秒内即发心跳）


def _wechat_running():
    for p in psutil.process_iter(['name']):
        try:
            if (p.info['name'] or '').lower() in ('weixin.exe', 'wechat.exe'):
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def _bot_alive_by_heartbeat():
    if (time.time() - last_heartbeat_time) >= HEARTBEAT_TIMEOUT or current_bot_pid is None:
        return False
    try:
        return psutil.pid_exists(current_bot_pid)
    except Exception:
        return False


def _boot_autostart():
    """随项目自启：确保微信在跑，然后经 start_bot() 收口拉起 bot，以心跳为就绪信号。
    微信未登录时 bot 会初始化失败即退，按间隔重试直到预算耗尽。"""
    global _boot_autostart_active, bot_process
    _boot_autostart_active = True
    try:
        time.sleep(10)  # 等 Flask 开始监听，心跳才进得来
        if _bot_alive_by_heartbeat():
            app.logger.info("[自启] bot 已在运行（心跳存活，如 WebUI 重启后的孤儿 bot），跳过自启")
            return
        if not _wechat_running():
            if os.path.exists(_WECHAT_EXE):
                # 经 cmd start 中转：cmd 立即退出，微信不挂在 WebUI 进程树下，
                # Console 停止本项目时不会连带杀微信
                subprocess.Popen(['cmd', '/c', 'start', '', _WECHAT_EXE])
                app.logger.info("[自启] 微信未运行，已拉起 Weixin.exe，等待登录就绪")
            else:
                app.logger.warning(f"[自启] 未找到微信 {_WECHAT_EXE}，请手动启动并登录")
        stop_mark = manual_stop_ts
        deadline = time.time() + _BOOT_BUDGET_S
        attempt = 0
        while time.time() < deadline:
            if manual_stop_ts != stop_mark:
                app.logger.info("[自启] 检测到手动停止，放弃自启")
                return
            if _bot_alive_by_heartbeat():
                app.logger.info("[自启] bot 心跳已存活（用户或守护已拉起），自启结束")
                return
            attempt += 1
            app.logger.info(f"[自启] 第 {attempt} 次尝试启动 bot...")
            start_bot()
            hb_deadline = time.time() + _BOOT_HB_WAIT_S
            while time.time() < hb_deadline:
                if _bot_alive_by_heartbeat():
                    app.logger.info("[自启] bot 心跳已收到，自启完成")
                    return
                if manual_stop_ts != stop_mark:
                    app.logger.info("[自启] 检测到手动停止，放弃自启")
                    return
                time.sleep(3)
            p = bot_process
            if p is not None and p.poll() is not None:
                app.logger.warning(f"[自启] bot 已退出 (code={p.returncode})，微信可能尚未就绪，{_BOOT_RETRY_S}s 后重试")
                bot_process = None
            time.sleep(_BOOT_RETRY_S)
        app.logger.critical("[自启] 30 分钟内 bot 仍未就绪，放弃自启。请确认微信已登录后在页面手动 Start Bot")
    except Exception as e:
        app.logger.warning(f"[自启] 异常: {e}")
    finally:
        _boot_autostart_active = False


@app.route('/bot_heartbeat', methods=['POST'])
def bot_heartbeat():
    global last_heartbeat_time, current_bot_pid
    try:
        last_heartbeat_time = time.time()
        data = request.get_json()
        
        if data and 'pid' in data:
            received_pid = data.get('pid')
            if received_pid and isinstance(received_pid, int):
                if current_bot_pid != received_pid:
                    app.logger.info(f"Bot PID updated via heartbeat: old={current_bot_pid}, new={received_pid}")
                    current_bot_pid = received_pid
            else:
                app.logger.warning(f"Received heartbeat with invalid PID: {received_pid}")
        else:
            app.logger.debug("Received heartbeat without PID information.")

        return jsonify({'status': 'heartbeat_received'}), 200
    except Exception as e:
        app.logger.error(f"Error processing heartbeat: {e}")
        current_bot_pid = None
        return jsonify({'error': 'Failed to process heartbeat'}), 500

try:
    import secrets_env as _se
    _SECRET_KEYS = _se.SECRET_KEYS
except Exception:                      # 极端情况下（模块被删）退化成不外置，功能优先
    _se = None
    _SECRET_KEYS = ()


def _env_secret(name):
    try:
        return (_se.read_env_file() if _se else {}).get(name, "")
    except Exception:
        return ""


def parse_config():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    config_path = os.path.join(script_dir, 'config.py')
    config = {}
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line.startswith('#') or not line:
                    continue
                match = re.match(r'^(\w+)\s*=\s*(.+)$', line)
                if match:
                    var_name = match.group(1)
                    var_value_str = match.group(2)
                    try:
                        var_value = ast.literal_eval(var_value_str)
                        config[var_name] = var_value
                    except:
                        config[var_name] = var_value_str
        return _effective(config)
    except FileNotFoundError:
        raise Exception(f"配置文件不存在于: {config_path}")


def _effective(cfg):
    """密钥外置后，按文件文本读出来的密钥是空的——这里用 .env 补上再交给调用方。

    只补 SECRET_KEYS 里的项，其余一律以 config.py 的字面量为准。
    """
    try:
        import secrets_env
        return secrets_env.effective(cfg)
    except Exception:
        return cfg

def update_config(new_values):
    """
    更新配置文件内容，确保文件写入安全性和原子性，避免文件被清空或损坏。
    """
    script_dir = os.path.dirname(os.path.abspath(__file__))
    config_path = os.path.join(script_dir, 'config.py')
    lock_path = config_path + '.lock'  # 文件锁路径

    # 使用文件锁，确保只有一个进程/线程能操作 config.py
    with FileLock(lock_path):
        try:
            # 读取现有配置文件内容
            with open(config_path, 'r', encoding='utf-8') as f:
                lines = f.readlines()

            new_lines = []
            for line in lines:
                line_stripped = line.strip()
                # 保留注释或空行
                if line_stripped.startswith('#') or not line_stripped:
                    new_lines.append(line)
                    continue

                # 匹配配置项的键值对
                match = re.match(r'^\s*(\w+)\s*=.*', line)
                if match:
                    var_name = match.group(1)
                    # 如果新配置中包含此变量，更新其值
                    if var_name in new_values:
                        value = new_values[var_name]
                        # 和 .env 里的密钥一样的值不落脚本：密钥只该待在 .env，
                        # 否则一次「原样保存」就把真 key 又写回可提交的文件里了
                        if var_name in _SECRET_KEYS and str(value or "") == _env_secret(var_name):
                            value = ""
                        new_line = f"{var_name} = {repr(value)}\n"
                        new_lines.append(new_line)
                    else:
                        # 保留未修改的变量
                        new_lines.append(line)
                else:
                    # 如果行不符合格式，则直接保留
                    new_lines.append(line)

            # 写入临时文件，确保写入成功后再替换原文件
            with tempfile.NamedTemporaryFile('w', delete=False, dir=script_dir, encoding='utf-8') as temp_file:
                temp_file_name = temp_file.name
                temp_file.writelines(new_lines)

            # 替换原配置文件
            shutil.move(temp_file_name, config_path)
        except Exception as e:
            # 捕获并记录异常，以便排查问题
            raise Exception(f"更新配置文件失败: {e}")


@app.route('/', methods=['GET', 'POST'])
def index():
    # 旧配置编辑器已并入微信助手 SPA，根路径直接进助手
    return redirect('/assistant', code=302)


class WebLogHandler(logging.Handler):
    def emit(self, record):
        log_entry = self.format(record)
        log_queue.put(log_entry)

# 配置日志处理器
web_handler = WebLogHandler()
web_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
logging.getLogger().addHandler(web_handler)


@app.route('/api/log', methods=['POST'])
def receive_bot_log():
    try:
        # 增加Content-Type检查
        if not request.is_json:
            return jsonify({'error': 'Unsupported Media Type'}), 415

        # 支持两种格式：单个日志或日志数组
        if 'logs' in request.json:  # 批量日志
            logs_data = request.json.get('logs', [])
            if isinstance(logs_data, list):
                for log_entry in logs_data:
                    if log_entry:
                        # 添加进程标识和颜色标记
                        colored_log = f"[BOT] \033[34m{log_entry.strip()}\033[0m"
                        log_queue.put(colored_log)
                return jsonify({'status': 'success', 'processed': len(logs_data)})
            return jsonify({'error': 'Invalid logs format'}), 400
            
        elif 'log' in request.json:  # 兼容单条日志格式
            log_data = request.json.get('log')
            if log_data:
                # 添加进程标识和颜色标记
                colored_log = f"[BOT] \033[34m{log_data.strip()}\033[0m"
                log_queue.put(colored_log)
            return jsonify({'status': 'success'})
            
        else:
            return jsonify({'error': 'Missing log data'}), 400
            
    except Exception as e:
        app.logger.error(f"日志接收失败: {str(e)}")
        return jsonify({'error': str(e)}), 500


def kill_process_using_port(port):
    """
    检查指定端口是否被占用，如果被占用则结束占用的进程
    """
    # 遍历所有连接
    for conn in psutil.net_connections():
        # 由于 config 中 PORT 可能为字符串，转换为 int
        if conn.laddr and conn.laddr.port == port:
            # 根据不同平台，监听状态可能不同（Linux一般为 'LISTEN'，Windows为 'LISTENING'）
            if conn.status in ('LISTEN', 'LISTENING'):
                try:
                    proc = psutil.Process(conn.pid)
                    print(f"检测到端口 {port} 被进程 {conn.pid} 占用，尝试结束该进程……")
                    proc.kill()
                    proc.wait(timeout=3)
                    print(f"进程 {conn.pid} 已被成功结束。")
                except Exception as e:
                    print(f"结束进程 {conn.pid} 时出现异常：{e}")

# ==== AI 角色论坛（页面 + 帖子 / 点赞 / 评论 / NPC 设置）====
try:
    import forum_routes
    forum_routes.register(app)
except Exception as _forum_err:
    print(f"[论坛] 论坛路由注册失败（不影响主功能）: {_forum_err}")

# ==== 微信助手（消息中心 / 待办 / 数据统计 / 通讯 / 知识 / 授权）====
try:
    from assistant_routes import register_assistant_routes
    register_assistant_routes(app)
except Exception as _as_err:
    print(f"[助手] 路由注册失败（不影响主功能）: {_as_err}")

# ==== 插件管理（安装 / 启停 / 卸载 / 市场）====
try:
    from plugins import _manager as _pm
    _pm.register_routes(app)
except Exception as _pm_err:
    print(f"[插件] 管理路由注册失败（不影响主功能）: {_pm_err}")


if __name__ == '__main__':
    # 配置应用日志级别
    app.logger.setLevel(logging.INFO)
    
    # 添加控制台处理器确保论坛相关日志显示
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    console_handler.setFormatter(formatter)
    app.logger.addHandler(console_handler)
    
    class BotStatusFilter(logging.Filter):
        def filter(self, record):
            msg = record.getMessage()
            # 允许论坛相关的日志通过
            if '/forum/' in msg or 'forum' in msg.lower():
                return True
            # 如果日志消息中包含以下日志，则返回 False（不记录）
            if '/bot_status' in msg or \
               '/api/log' in msg or \
               '/bot_heartbeat' in msg:
                return False
            return True

    # 获取 werkzeug 的日志记录器并添加过滤器
    werkzeug_logger = logging.getLogger('werkzeug')
    werkzeug_logger.addFilter(BotStatusFilter())

    # 验证配置文件完整性
    try:
        from forum_routes import validate_config

        validate_config()
    except Exception as _npc_cfg_err:
        print(f"[论坛] NPC 配置校验跳过: {_npc_cfg_err}")


    # 配置文件存在检查
    config_path = os.path.join(os.path.dirname(__file__), 'config.py')
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"核心配置文件缺失: {config_path}")
    
    config = parse_config()
    PORT = config.get('PORT', '5000')

    # 在启动服务器前检查端口是否被占用，若占用则结束该进程
    kill_process_using_port(PORT)

    # 启动 bot 守护线程（意外退出自动拉起）
    import threading as _thr
    _thr.Thread(target=_bot_supervisor, name="BotSupervisor", daemon=True).start()
    # 开机/随项目自启：WebUI 就绪后自动拉起微信与 bot（Console 托管入口）
    _thr.Thread(target=_boot_autostart, name="BootAutostart", daemon=True).start()

    print("\033[32m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m")
    print("\033[32m✅ 微信助手 WebUI 启动成功！\033[0m")
    print("\033[32m✅ 当前版本为：version：2.2.4\033[0m")
    print("\033[32m⚠️ 请注意PC端微信\033[0m")
    print("\033[32m🈲 禁止登录新注册小号，极大几率封号\033[0m")
    print("\033[32m☣️ 买来你就被骗了，倒卖死全家喔\033[0m")
    print("\033[32m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m")
    print("")
    print(f"\033[36m📡 访问地址: http://localhost:{config.get('PORT', '5000')}/assistant\033[0m")
    print("\033[90m   → 浏览器将自动打开，如未打开请手动访问上述地址\033[0m")
    if config.get('ENABLE_LOGIN_PASSWORD', False):
        print("")
        print(f"\033[33m🔐 登录密码: {config.get('LOGIN_PASSWORD', '未设置')}\033[0m")
        print("\033[90m   → 请妥善保管，勿泄露给他人\033[0m")
    print("")
    print("\033[33m💡 常见问题：\033[0m")
    print("\033[90m   问题1: 点击Start Bot没反应，提示微信窗口找不到\033[0m")
    print("\033[90m        → 解决: 重启一次微信\033[0m")
    print("")
    print("\033[90m   问题2: 导入配置后出现404心跳报错日志\033[0m")
    print("\033[90m        → 解决: 重启一次桌面上的启动机器人.bat\033[0m")
    print("")
    print("\033[32m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m")
    
    # 在启动服务器前设置定时器打开浏览器
    def open_browser():
        webbrowser.open(f'http://localhost:{PORT}/assistant')
    
    Timer(1, open_browser).start()  # 延迟1秒确保服务器已启动

    # 根据配置决定绑定地址
    #host = "0.0.0.0" if config.get('ENABLE_LOGIN_PASSWORD', False) else "127.0.0.1"
    app.run(host= "127.0.0.1", debug=False, port=PORT)
