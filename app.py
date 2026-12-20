import difflib
import fcntl
import functools
import hashlib
import hmac
import http.client
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import subprocess
import tempfile
import threading
import time
import unicodedata
import uuid
from collections import deque
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from flask import Flask, abort, current_app, flash, g, jsonify, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer
from dotenv import load_dotenv
from werkzeug.security import check_password_hash, generate_password_hash

import season_editor

load_dotenv()


def env_path(name, default):
    return os.environ.get(name, default)


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def xysky_service_active():
    try:
        return subprocess.run(['systemctl', 'is-active', '--quiet', 'sky-xysky'],
                              capture_output=True, timeout=2).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


from official_client import OfficialClient, OfficialApiError


UDP_ROOM_PORTS = tuple(range(19133, 19163))


def udp_room_unit(port):
    return 'xysky-udp-colorsky' if port == 19138 else f'xysky-udp-colorsky-{port}'


SERVICES = (
    ('sky-xysky', '账号服务', 'HTTP / WebSocket'),
    *((udp_room_unit(port), f'UDP 房间 {port}', 'ENet / UDP') for port in UDP_ROOM_PORTS),
    ('xysky-qwd', 'QWD 房间管理', 'HTTP / WebSocket'),
)
PAGE_SIZE = 20
ONLINE_WINDOW_SECONDS = 120
MODERATION_CATEGORY_LABELS = {
    'politics': '涉政',
    'sexual': '色情',
    'minor': '未成年',
    'crime': '违法犯罪',
    'abuse': '辱骂',
    'self_harm': '自伤',
}
MODERATION_SEVERITY_LABELS = {'P0': 'P0 严重', 'P1': 'P1 高', 'P2': 'P2 关注'}
MODERATION_STATUS_LABELS = {'pending': '待审核', 'claimed': '审核中', 'resolved': '已处理', 'dismissed': '已驳回'}
BEHAVIOR_WINDOW_SECONDS = 7 * 86400
BEHAVIOR_CATEGORY_LABELS = {
    'chat_spam': '聊天刷屏',
    'chat_repeat': '重复内容轰炸',
    'social_harass': '社交骚扰',
    'message_bomb': '消息轰炸',
    'connect_churn': '连接抖动',
    'manual_flag': '人工标记',
}
BEHAVIOR_LEVEL_WEIGHTS = {'report': 12}
BEHAVIOR_LEVEL_THRESHOLDS = (('P0', 50), ('P1', 25), ('P2', 12))
INFRACTION_TYPES = (('ban', '登录封禁'), ('warning', '警告'))
INFRACTION_REASONS = (
    ('chat_abuse', '聊天辱骂 / 骚扰'),
    ('forbidden_content', '发布违禁内容'),
    ('minor_safety', '涉及未成年人安全'),
    ('fraud', '诈骗 / 交易风险'),
    ('cheat', '作弊 / 外挂'),
    ('advertising', '广告 / 刷屏'),
    ('other', '其他违规'),
)
INFRACTION_DURATIONS = (
    ('1', '1 小时'), ('6', '6 小时'), ('24', '1 天'), ('72', '3 天'),
    ('168', '7 天'), ('720', '30 天'), ('8760', '365 天'), ('permanent', '永久'),
)
INFRACTION_STATUS_LABELS = {'active': '生效中', 'expired': '已过期', 'revoked': '已解除'}
BEIJING_TZ = timezone(timedelta(hours=8))
WALRUS_DEFAULT_SUBJECT = '海象预警提醒'
WALRUS_DEFAULT_BODY = ('您好，系统检测到您近期在聊天中多次出现辱骂言论（{window} 小时内 {count} 次）。\n'
                       '根据海象预警规则，您的账号已被禁言 {hours} 小时，解禁时间：{until}（北京时间）。\n'
                       '请遵守社区规范，后续再次触发将递增处罚。')
WALRUS_DEFAULT_REMINDER_SUBJECT = '海象预警提醒'
WALRUS_DEFAULT_REMINDER_BODY = ('您好，系统检测到您的聊天内容包含辱骂言论（{window} 小时内第 {count} 次，当前阈值 {threshold} 次）。\n'
                                '请立即停止不当言论，遵守社区规范。')
MONITOR_UNITS = (
    ('sky-xysky', '账号服务'),
    *((udp_room_unit(port), f'UDP 房间 {port}') for port in UDP_ROOM_PORTS),
    ('xysky-qwd', 'QWD 房间管理'),
    ('xysky-motd-proxy', 'HTTP/WS 代理'),
    ('xysky-admin', '管理后台'),
)
MONITOR_PORTS = (
    ('SSH', 22, 'tcp'),
    ('HTTP/WS 代理', 80, 'tcp'),
    ('管理后台 HTTPS', 8443, 'tcp'),
    ('旧版代理入口', 25565, 'tcp'),
    ('账号服务内部端口', 18080, 'tcp'),
    *((f'UDP 房间 {port}', port, 'udp') for port in UDP_ROOM_PORTS),
    ('QWD HTTP', 1131, 'tcp'),
    ('历史 TCP 入口', 8000, 'tcp'),
    ('历史 UDP 入口', 9312, 'udp'),
    ('未启用 HTTPS 配置端口', 25566, 'tcp'),
)
_UDP_PORT_CACHE = {'at': 0, 'ports': ()}


def local_udp_ports():
    """本地实际在用的 UDP 房间端口：已启用的 systemd 单元 + 当前监听端口。

    缩容后未启用的端口不再参与监控，避免被误报为“异常”。
    """
    now = time.monotonic()
    if now - _UDP_PORT_CACHE['at'] < 15:
        return _UDP_PORT_CACHE['ports']
    ports = set()
    try:
        result = subprocess.run(
            ['systemctl', 'list-unit-files', 'xysky-udp-colorsky-*.service',
             '--state=enabled', '--no-legend', '--no-pager'],
            capture_output=True, text=True, timeout=2, check=False)
        for line in result.stdout.splitlines():
            match = re.search(r'xysky-udp-colorsky-(\d+)\.service', line)
            if match:
                ports.add(int(match.group(1)))
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        for line in Path('/proc/net/udp').read_text().splitlines()[1:]:
            columns = line.split()
            port = int(columns[1].rsplit(':', 1)[1], 16)
            if 19133 <= port <= 19162:
                ports.add(port)
    except (OSError, ValueError, IndexError):
        pass
    values = tuple(sorted(ports))
    _UDP_PORT_CACHE.update({'at': now, 'ports': values})
    return values


def monitor_units():
    return (
        ('sky-xysky', '账号服务'),
        *((udp_room_unit(port), f'UDP 房间 {port}') for port in local_udp_ports()),
        ('xysky-qwd', 'QWD 房间管理'),
        ('xysky-motd-proxy', 'HTTP/WS 代理'),
        ('xysky-admin', '管理后台'),
    )


def monitor_ports():
    return (
        ('SSH', 22, 'tcp'),
        ('HTTP/WS 代理', 80, 'tcp'),
        ('管理后台 HTTPS', 8443, 'tcp'),
        ('旧版代理入口', 25565, 'tcp'),
        ('账号服务内部端口', 18080, 'tcp'),
        *((f'UDP 房间 {port}', port, 'udp') for port in local_udp_ports()),
        ('QWD HTTP', 1131, 'tcp'),
        ('历史 TCP 入口', 8000, 'tcp'),
        ('历史 UDP 入口', 9312, 'udp'),
        ('未启用 HTTPS 配置端口', 25566, 'tcp'),
    )


ADMIN_PERMISSIONS = {
    'dashboard': '总览',
    'players': '玩家中心',
    'playtime': '在线时长',
    'tasks': '任务与活动',
    'social': '社交与审核',
    'chat_archive': '聊天归档',
    'mute': '禁言管理',
    'cinema': '影院管理',
    'messages': '消息中心',
    'notify': '实时通知',
    'plugins': '官方插件',
    'monitor': '服务监控',
    'nodes': '节点管理',
    'trends': '趋势报表',
    'logs': '服务日志',
}

# 路径前缀 → 权限模块；未命中且属于 /admin/ 的请求一律拒绝（fail closed）
ADMIN_PERMISSION_HINTS = {
    'dashboard': '在线人数、趋势与告警概览',
    'players': '玩家资料、货币、物品、Buff 与会话',
    'playtime': '玩家在线时长统计',
    'tasks': '每日任务、季节排期、活动与季节投票',
    'social': '内容审核、举报、消息审核、行为审核',
    'chat_archive': '聊天归档页面、举报聊天上下文与官方聊天记录查询',
    'mute': '玩家禁言设置与解除（聊天归档需单独授权）',
    'cinema': '光遇影院影片上传、放映频道排期与恢复官方',
    'messages': '单人消息、全服邮件、MOTD',
    'notify': 'WebSocket 通知与全服广播',
    'plugins': '插件状态与官方操作面板',
    'monitor': '服务状态、资源占用与重启',
    'logs': '账号服务与代理日志',
    'nodes': 'QWD 节点与房间',
    'trends': '玩家与货币趋势报表',
}

PERMISSION_PREFIXES = (
    ('/admin/admins', 'admins'),
    ('/admin/walrus', 'admins'),
    ('/admin/ban-requests', 'dashboard'),
    ('/admin/api/overview', 'dashboard'),
    ('/admin/incidents', 'monitor'),
    ('/admin/api/monitor', 'monitor'),
    ('/admin/api/nodes', 'nodes'),
    ('/admin/api/trends', 'trends'),
    ('/admin/account-binds', 'players'),
    ('/admin/players/playtime', 'playtime'),
    ('/admin/players', 'players'),
    ('/admin/users', 'players'),
    ('/admin/user/', 'players'),
    ('/admin/economy', 'players'),
    ('/admin/dyes', 'players'),
    ('/admin/items', 'players'),
    ('/admin/wax-yield', 'players'),
    ('/admin/tasks', 'tasks'),
    ('/admin/seasons', 'tasks'),
    ('/admin/season-vote', 'tasks'),
    ('/admin/social/chat', 'chat_archive'),
    ('/admin/social', 'social'),
    ('/admin/reports', 'social'),
    ('/admin/mutes', 'mute'),
    ('/admin/cinema', 'cinema'),
    ('/admin/chat-messages', 'chat_archive'),
    ('/admin/chat-moderation', 'social'),
    ('/admin/behavior', 'social'),
    ('/admin/messages', 'messages'),
    ('/admin/mail', 'messages'),
    ('/admin/motd', 'messages'),
    ('/admin/magic', 'messages'),
    ('/admin/notify/online-chat', 'admins'),
    ('/admin/notify', 'notify'),
    ('/admin/dye-forge', 'plugins'),
    ('/admin/initialize', 'plugins'),
    ('/admin/plugins', 'plugins'),
    ('/admin/official', 'plugins'),
    ('/admin/ops/', 'plugins'),
    ('/admin/monitor', 'monitor'),
    ('/admin/logs', 'logs'),
    ('/admin/nodes', 'nodes'),
    ('/admin/trends', 'trends'),
    ('/admin/service/', 'monitor'),
    ('/admin/maintenance', 'dashboard'),
    ('/admin/', 'dashboard'),
)

PUBLIC_PATHS = {'/', '/vote', '/admin/login', '/admin/logout'}

NAV_ENDPOINT_MODULES = {
    'dashboard': 'dashboard',
    'players_list': 'players', 'players_profile_entry': 'players', 'player_height': 'players',
    'account_binds': 'players',
    'players_online': 'players', 'economy': 'players', 'dyes': 'players', 'player_items': 'players', 'player_buffs': 'players',
    'user_detail': 'players', 'player_profile': 'players', 'playtime_stats': 'playtime',
    'tasks_daily': 'tasks', 'tasks_progress': 'tasks', 'seasons': 'tasks', 'tasks_events': 'tasks',
    'tasks_preview': 'tasks', 'season_vote_admin': 'tasks', 'tasks_static': 'tasks',
    'social': 'social', 'reports': 'social', 'chat_messages': 'chat_archive', 'chat_moderation': 'social',
    'behavior_review': 'social', 'social_infractions': 'social', 'social_friends': 'social',
    'social_mutes': 'mute',
    'cinema_page': 'cinema', 'cinema_upload': 'cinema',
    'chat_moderation_detail': 'social', 'behavior_review_detail': 'social',
    'messages_single': 'messages', 'messages_broadcast': 'messages', 'messages_status': 'messages',
    'motd': 'messages', 'mail': 'messages', 'magic_mail': 'messages', 'broadcast_mail': 'messages',
    'notify_single': 'notify', 'notify_broadcast': 'notify',
    'plugins_page': 'plugins', 'official_operations': 'plugins',
    'monitor_page': 'monitor', 'monitor_data': 'monitor', 'incidents_page': 'monitor', 'logs': 'logs',
    'nodes_page': 'nodes', 'nodes_data': 'nodes', 'nodes_merge': 'nodes', 'nodes_allocation': 'nodes',
    'trends_page': 'trends', 'trends_data': 'trends',
    'admin_accounts': 'admins',
    'walrus_alert': 'admins',
}

SEASON_NAMES = {
    'season_01': '感恩季（春季）', 'season_02': '感恩季',
    'season_03': '追光季', 'season_04': '归属季', 'season_05': '音韵季',
    'season_06': '魔法季', 'season_07': '圣岛季', 'season_08': '预言季',
    'season_09': '梦想季', 'season_10': '集结季', 'season_11': '小王子季',
    'season_12': '风行季', 'season_13': '深渊季', 'season_14': '表演季', 'season_15': '破晓季',
    'season_16': '欧若拉季', 'season_17': '追忆季', 'season_18': '夜行季',
    'season_19': '拾光季', 'season_20': '归巢季', 'season_21': '九色鹿季',
    'season_22': '筑巢季', 'season_23': '二重奏季', 'season_24': '姆明季',
    'season_25': '彩染季', 'season_26': '青鸟季', 'season_27': '双星季：暮星篇',
    'season_28': '迁徙季', 'season_29': '织光季', 'season_30': '狂欢季',
    'season_31': '梵高季', 'season_32': '珍珠季',
}


WHITEBIRD_HAIR_ID = 298050356
WHITEBIRD_MASK_ID = 570479295


class MonitorSampler:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.cached_at = 0.0
        self.cached = None
        self.cpu_previous = None
        self.network_previous = None
        self.service_cpu_previous = {}
        self.logs_cached_at = 0.0
        self.logs_cached = {'available': False, 'window_seconds': 300, 'error_count': None, 'authorization_count': None}

    def snapshot(self):
        now = time.monotonic()
        with self.lock:
            if self.cached is not None and now - self.cached_at < 0.8:
                return self.cached
            host = self._host()
            services = self._services(now, host['uptime_seconds'])
            network = self._network(now)
            ports = self._ports()
            game = self._game()
            faults = self._faults(now)
            self.cached = {'sampled_at': int(time.time()), 'host': host, 'services': services,
                           'network': network, 'ports': ports, 'game': game, 'faults': faults,
                           'qwd': self._qwd()}
            self.cached_at = now
            return self.cached

    def _host(self):
        result = {'cpu_percent': None, 'load': None, 'memory': None, 'swap': None,
                  'disk': None, 'uptime_seconds': None}
        try:
            values = {}
            for line in Path('/proc/meminfo').read_text().splitlines():
                key, raw = line.split(':', 1)
                values[key] = int(raw.strip().split()[0]) * 1024
            total = values.get('MemTotal')
            available = values.get('MemAvailable')
            if total is not None and available is not None:
                used = total - available
                result['memory'] = {'total_bytes': total, 'used_bytes': used,
                                    'used_percent': round(used * 100 / total, 1) if total else None}
            swap_total = values.get('SwapTotal')
            swap_free = values.get('SwapFree')
            if swap_total is not None and swap_free is not None:
                swap_used = swap_total - swap_free
                result['swap'] = {'total_bytes': swap_total, 'used_bytes': swap_used,
                                  'used_percent': round(swap_used * 100 / swap_total, 1) if swap_total else 0}
        except (OSError, ValueError, IndexError, ZeroDivisionError):
            self.app.logger.warning('读取主机内存监控指标失败')
        try:
            counters = [int(value) for value in Path('/proc/stat').read_text().splitlines()[0].split()[1:]]
            total_ticks = sum(counters[:8])
            idle_ticks = sum(counters[3:5])
            if self.cpu_previous is not None:
                total_delta = total_ticks - self.cpu_previous[0]
                idle_delta = idle_ticks - self.cpu_previous[1]
                if total_delta > 0:
                    result['cpu_percent'] = round(max(0, total_delta - idle_delta) * 100 / total_delta, 1)
            self.cpu_previous = (total_ticks, idle_ticks)
        except (OSError, ValueError, IndexError):
            self.app.logger.warning('读取主机 CPU 监控指标失败')
        try:
            result['load'] = [float(value) for value in Path('/proc/loadavg').read_text().split()[:3]]
            result['uptime_seconds'] = round(float(Path('/proc/uptime').read_text().split()[0]), 1)
        except (OSError, ValueError, IndexError):
            self.app.logger.warning('读取主机负载或运行时长失败')
        try:
            stat = os.statvfs('/')
            total_bytes = stat.f_blocks * stat.f_frsize
            free_bytes = stat.f_bavail * stat.f_frsize
            used_bytes = total_bytes - free_bytes
            result['disk'] = {'total_bytes': total_bytes, 'used_bytes': used_bytes,
                              'available_bytes': free_bytes,
                              'used_percent': round(used_bytes * 100 / total_bytes, 1) if total_bytes else None}
        except OSError:
            self.app.logger.warning('读取主机磁盘监控指标失败')
        return result

    def _services(self, now, uptime_seconds):
        properties = 'Id,ActiveState,SubState,MainPID,ActiveEnterTimestampMonotonic,NRestarts,CPUUsageNSec,MemoryCurrent'
        command = ['systemctl', 'show', '--no-pager', f'--property={properties}', *(unit for unit, _ in monitor_units())]
        records = {}
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=2, check=False)
            if result.returncode == 0:
                current = {}
                for line in result.stdout.splitlines() + ['']:
                    if not line:
                        if current.get('Id'):
                            records[current['Id'].removesuffix('.service')] = current
                        current = {}
                        continue
                    key, separator, value = line.partition('=')
                    if not separator:
                        continue
                    if key == 'Id' and current.get('Id'):
                        records[current['Id'].removesuffix('.service')] = current
                        current = {}
                    current[key] = value
        except (OSError, subprocess.TimeoutExpired):
            pass
        services = []
        for unit, label in monitor_units():
            record = records.get(unit, {})
            active = record.get('ActiveState')
            pid = self._integer(record.get('MainPID'))
            active_since = self._integer(record.get('ActiveEnterTimestampMonotonic'))
            if active_since is not None and active_since >= 1 << 63:
                active_since = None
            cpu_ns = self._integer(record.get('CPUUsageNSec'))
            memory = self._integer(record.get('MemoryCurrent'))
            if cpu_ns is not None and cpu_ns >= 1 << 63:
                cpu_ns = None
            if memory is not None and memory >= 1 << 63:
                memory = None
            cpu_percent = None
            previous = self.service_cpu_previous.get(unit)
            if cpu_ns is not None and previous is not None and now > previous[0]:
                cpu_percent = round(max(0, cpu_ns - previous[1]) /
                                    ((now - previous[0]) * 10_000_000 * (os.cpu_count() or 1)), 1)
            if cpu_ns is not None:
                self.service_cpu_previous[unit] = (now, cpu_ns)
            services.append({
                'name': unit, 'label': label, 'state': active, 'sub_state': record.get('SubState'),
                'active': True if active == 'active' else False if active is not None else None,
                'pid': pid if pid else None,
                'uptime_seconds': round(max(0, uptime_seconds - active_since / 1_000_000), 1)
                    if active == 'active' and active_since is not None and uptime_seconds is not None else None,
                'restart_count': self._integer(record.get('NRestarts')),
                'cpu_percent': cpu_percent, 'memory_bytes': memory,
            })
        return services

    def _qwd(self):
        result = {'available': False, 'healthy': None, 'nodes': None, 'rooms': [], 'servers': []}
        try:
            connection = http.client.HTTPConnection(os.environ.get('QWD_MONITOR_HOST', '127.0.0.1'),
                                                    int(os.environ.get('QWD_MONITOR_PORT', '1131')), timeout=1)
            token = os.environ.get('QWD_DEBUG_TOKEN', '').strip()
            headers = {'x-debug-token': token} if token else {}
            connection.request('GET', '/debug/allnode', headers=headers)
            response = connection.getresponse()
            payload = json.loads(response.read().decode('utf-8'))
            connection.close()
            data = payload.get('data', {}) if isinstance(payload, dict) else {}
            nodes = data.get('nodes', []) if isinstance(data, dict) else []
            rooms = []
            for node in nodes:
                for room in node.get('rooms', []) if isinstance(node, dict) else []:
                    rooms.append({
                        'room_id': room.get('roomId'),
                        'udp_host': room.get('udpHost'),
                        'udp_port': room.get('udpPort'),
                        'players': room.get('playerCount', room.get('players', 0)),
                        'capacity': room.get('capacity'),
                    })
            servers = {}
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                host = ''
                for room in node.get('rooms') or []:
                    if isinstance(room, dict) and room.get('udpHost'):
                        host = str(room['udpHost'])
                        break
                if not host:
                    host = '未知'
                entry = servers.setdefault(host, {'host': host, 'nodes': 0, 'healthy': 0,
                                                  'rooms': 0, 'players': 0, 'capacity': 0})
                entry['nodes'] += 1
                if node.get('connected') and not node.get('draining'):
                    entry['healthy'] += 1
                for room in node.get('rooms') or []:
                    if not isinstance(room, dict):
                        continue
                    entry['rooms'] += 1
                    players = room.get('playerCount', room.get('players', 0))
                    if isinstance(players, int) and not isinstance(players, bool):
                        entry['players'] += players
                    capacity = room.get('capacity')
                    if isinstance(capacity, int) and not isinstance(capacity, bool):
                        entry['capacity'] += capacity
            result.update({'available': response.status == 200,
                           'healthy': sum(1 for node in nodes if node.get('connected') and not node.get('draining')),
                           'nodes': len(nodes), 'rooms': rooms,
                           'servers': sorted(servers.values(), key=lambda row: (-row['nodes'], row['host']))})
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return result

    def _network(self, now):
        interfaces = []
        try:
            for line in Path('/proc/net/dev').read_text().splitlines()[2:]:
                name, raw = line.split(':', 1)
                name = name.strip()
                if name == 'lo':
                    continue
                values = [int(value) for value in raw.split()]
                interfaces.append((name, values[0], values[8]))
        except (OSError, ValueError, IndexError):
            return {'available': False, 'interfaces': [], 'rx_bytes_per_second': None, 'tx_bytes_per_second': None}
        elapsed = now - self.network_previous[0] if self.network_previous else None
        previous = self.network_previous[1] if self.network_previous else {}
        current = {name: (rx, tx) for name, rx, tx in interfaces}
        output = []
        total_rx = total_tx = 0.0
        for name, rx, tx in interfaces:
            old = previous.get(name)
            rx_rate = round(max(0, rx - old[0]) / elapsed, 1) if old and elapsed and elapsed > 0 else None
            tx_rate = round(max(0, tx - old[1]) / elapsed, 1) if old and elapsed and elapsed > 0 else None
            if rx_rate is not None:
                total_rx += rx_rate
                total_tx += tx_rate
            output.append({'name': name, 'rx_bytes_per_second': rx_rate, 'tx_bytes_per_second': tx_rate})
        self.network_previous = (now, current)
        return {'available': True, 'interfaces': output,
                'rx_bytes_per_second': round(total_rx, 1) if elapsed else None,
                'tx_bytes_per_second': round(total_tx, 1) if elapsed else None}

    def _ports(self):
        listeners = set()
        for filename, protocol in (('/proc/net/tcp', 'tcp'), ('/proc/net/tcp6', 'tcp'),
                                   ('/proc/net/udp', 'udp'), ('/proc/net/udp6', 'udp')):
            try:
                for line in Path(filename).read_text().splitlines()[1:]:
                    columns = line.split()
                    local_port = int(columns[1].rsplit(':', 1)[1], 16)
                    remote_port = int(columns[2].rsplit(':', 1)[1], 16)
                    if (protocol == 'udp' and remote_port == 0) or (protocol == 'tcp' and columns[3] == '0A'):
                        listeners.add((protocol, local_port))
            except (OSError, ValueError, IndexError):
                continue
        ports = []
        for label, number, protocol in monitor_ports():
            connect_ms = None
            http_status = None
            if protocol == 'tcp':
                started = time.monotonic()
                if number == 80:
                    connection = http.client.HTTPConnection('127.0.0.1', number, timeout=0.5)
                    try:
                        connection.request('HEAD', '/')
                        response = connection.getresponse()
                        http_status = response.status
                        response.close()
                        connect_ms = round((time.monotonic() - started) * 1000, 1)
                    except (OSError, http.client.HTTPException):
                        pass
                    finally:
                        connection.close()
            ports.append({'label': label, 'port': number, 'protocol': protocol,
                          'listening': (protocol, number) in listeners, 'connect_ms': connect_ms,
                          'probe': protocol == 'tcp' and number == 80, 'http_status': http_status})
        return ports

    def _game(self):
        database = Path(self.app.config['DATABASE'])
        result = {'available': False, 'user_count': None, 'online_count': None,
                  'database_bytes': None, 'wal_bytes': 0, 'shm_bytes': 0}
        try:
            result['database_bytes'] = database.stat().st_size
            for suffix, key in (('-wal', 'wal_bytes'), ('-shm', 'shm_bytes')):
                try:
                    result[key] = database.with_name(database.name + suffix).stat().st_size
                except FileNotFoundError:
                    pass
            with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.25)) as connection:
                result['user_count'] = connection.execute('SELECT COUNT(*) FROM users').fetchone()[0]
                try:
                    result['online_count'] = connection.execute(
                        'SELECT COUNT(*) FROM player_status WHERE is_online=1 AND joinable=1 AND last_seen>=?',
                        (int(time.time()) - ONLINE_WINDOW_SECONDS,),
                    ).fetchone()[0]
                except sqlite3.OperationalError:
                    pass
                result['available'] = True
        except (OSError, sqlite3.Error):
            self.app.logger.warning('读取游戏数据库监控指标失败')
        return result

    def _faults(self, now):
        if now - self.logs_cached_at >= 5:
            units = [unit for unit, _ in monitor_units()]
            command = ['journalctl', '--since', '5 minutes ago', '--no-pager', '--output=json', '-n', '200']
            for unit in units:
                command.extend(['--unit', unit])
            journal_counts = {unit: 0 for unit in units}
            file_counts = {unit: 0 for unit in units}
            authorization_count = 0
            journal_available = False
            file_available = False
            try:
                result = subprocess.run(command, capture_output=True, text=True, timeout=2, check=False)
                if result.returncode == 0:
                    journal_available = True
                    for line in result.stdout.splitlines()[-200:]:
                        try:
                            entry = json.loads(line)
                        except ValueError:
                            continue
                        message = str(entry.get('MESSAGE', ''))
                        priority = self._integer(entry.get('PRIORITY'))
                        unit = str(entry.get('_SYSTEMD_UNIT', '')).removesuffix('.service')
                        if priority is not None and priority <= 3 and unit in journal_counts:
                            journal_counts[unit] += 1
                        lowered = message.lower()
                        if 'authorization' in lowered or 'heartbeat denied' in lowered:
                            authorization_count += 1
            except (OSError, subprocess.TimeoutExpired):
                pass
            log_units = {
                '账号服务': 'sky-xysky',
                'QWD 房间管理': 'xysky-qwd',
            }
            for label, path in self.app.config['LOG_FILES'].items():
                try:
                    with open(path, 'rb') as log:
                        log.seek(0, os.SEEK_END)
                        size = log.tell()
                        log.seek(max(0, size - 524288))
                        lines = log.read().decode('utf-8', errors='replace').splitlines()
                except OSError:
                    continue
                file_available = True
                unit = log_units.get(label)
                if unit is None:
                    continue
                file_counts[unit] += sum(1 for line in lines if self._error_line(line))
                authorization_count += sum(1 for line in lines if 'authorization' in line.lower() or 'heartbeat denied' in line.lower())
            by_unit = {unit: max(journal_counts.get(unit, 0), file_counts.get(unit, 0))
                       for unit in set(journal_counts) | set(file_counts)}
            available = journal_available or file_available
            self.logs_cached = {'available': available, 'window_seconds': 300,
                                'error_count': sum(by_unit.values()) if available else None,
                                'authorization_count': authorization_count if available else None,
                                'by_unit': by_unit}
            self.logs_cached_at = now
        return self.logs_cached

    @staticmethod
    def _error_line(line):
        lowered = line.lower()
        return any(token in lowered for token in (
            '[error]', '[fatal]', '[panic]', 'traceback (most recent call last)',
            'unhandled rejection', 'uncaught exception',
        ))

    @staticmethod
    def _integer(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None


def ensure_new_player_bundle_schema(database):
    path = Path(database).resolve().as_uri()
    with closing(sqlite3.connect(f'{path}?mode=rw', uri=True, timeout=10)) as writer, writer:
        writer.execute('BEGIN IMMEDIATE')
        writer.execute('CREATE TABLE IF NOT EXISTS new_player_bundle_settings (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))')
        writer.execute('INSERT OR IGNORE INTO new_player_bundle_settings(id,enabled) VALUES (1,0)')
        writer.execute('CREATE TABLE IF NOT EXISTS new_player_bundle_items (unlock_id TEXT PRIMARY KEY)')
        writer.execute('CREATE TABLE IF NOT EXISTS new_player_bundle_world (unlock_id TEXT NOT NULL, unlock_type TEXT NOT NULL, PRIMARY KEY(unlock_id,unlock_type))')
        writer.execute('CREATE TABLE IF NOT EXISTS new_player_bundle_wings (name TEXT PRIMARY KEY)')
        writer.execute('CREATE TABLE IF NOT EXISTS new_player_bundle_collectibles (collectible_id TEXT PRIMARY KEY, max_level INTEGER NOT NULL)')
        writer.execute('CREATE TABLE IF NOT EXISTS new_player_bundle_grants (user_id TEXT PRIMARY KEY, outfit_applied INTEGER NOT NULL DEFAULT 0)')
        writer.execute('DROP TRIGGER IF EXISTS new_player_bundle_after_user_insert')
        writer.execute('''CREATE TRIGGER new_player_bundle_after_user_insert
            AFTER INSERT ON users
            WHEN COALESCE((SELECT enabled FROM new_player_bundle_settings WHERE id=1),0)=1
            BEGIN
                INSERT OR IGNORE INTO new_player_bundle_grants(user_id) VALUES (NEW.user_id);
                INSERT OR IGNORE INTO item_unlocks(user_id,unlock_id,unlock_type,source,ack,unlocked_at)
                    SELECT NEW.user_id,unlock_id,'outfit','spirit_unlock',1,unixepoch() FROM new_player_bundle_items;
                INSERT OR IGNORE INTO world_unlocks(user_id,unlock_id,unlock_type,source,ack,unlocked_at)
                    SELECT NEW.user_id,unlock_id,unlock_type,'status_service',1,unixepoch() FROM new_player_bundle_world;
                INSERT OR IGNORE INTO wing_buffs(user_id,name,collected,deposited,deposit_id,last_conversion,collected_at)
                    SELECT NEW.user_id,name,1,0,0,unixepoch(),unixepoch() FROM new_player_bundle_wings;
                INSERT OR IGNORE INTO wing_buffs(user_id,name,collected,deposited,deposit_id,last_conversion,collected_at)
                    VALUES (NEW.user_id,
                        's_' || char(97 + abs(random() % 26)) || char(97 + abs(random() % 26)) ||
                        char(97 + abs(random() % 26)) || char(97 + abs(random() % 26)),
                        1,0,0,unixepoch(),unixepoch());
                INSERT OR IGNORE INTO collectibles(user_id,collectible_id,used,carrying,level,permanent_level,updated_at)
                    SELECT NEW.user_id,collectible_id,0,0,max_level,max_level,unixepoch() FROM new_player_bundle_collectibles;
                UPDATE outfits SET outfit_data=json_set(outfit_data,'$.hair.id',298050356,'$.mask.id',570479295),updated_at=unixepoch()
                    WHERE user_id=NEW.user_id;
                UPDATE new_player_bundle_grants SET outfit_applied=1
                    WHERE user_id=NEW.user_id AND EXISTS (SELECT 1 FROM outfits WHERE user_id=NEW.user_id);
            END''')
        writer.execute('''CREATE TRIGGER IF NOT EXISTS new_player_bundle_after_outfit_insert
            AFTER INSERT ON outfits
            WHEN EXISTS (SELECT 1 FROM new_player_bundle_grants WHERE user_id=NEW.user_id AND outfit_applied=0)
            BEGIN
                UPDATE outfits SET outfit_data=json_set(NEW.outfit_data,'$.hair.id',298050356,'$.mask.id',570479295),updated_at=unixepoch()
                    WHERE user_id=NEW.user_id;
                UPDATE new_player_bundle_grants SET outfit_applied=1 WHERE user_id=NEW.user_id;
            END''')


def ensure_chat_messages_schema(database):
    path = Path(database).resolve().as_uri()
    with closing(sqlite3.connect(f'{path}?mode=rw', uri=True, timeout=10)) as writer, writer:
        writer.execute('BEGIN IMMEDIATE')
        writer.execute('''CREATE TABLE IF NOT EXISTS player_chat_archive (
            message_id TEXT PRIMARY KEY,
            sender_id TEXT NOT NULL,
            recipient_id TEXT NOT NULL,
            channel TEXT,
            level_id TEXT,
            message TEXT NOT NULL,
            sent_at INTEGER NOT NULL,
            stored_at INTEGER NOT NULL
        )''')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_chat_messages_time ON player_chat_archive(sent_at DESC, message_id DESC)')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_chat_messages_sender_time ON player_chat_archive(sender_id, sent_at DESC, message_id DESC)')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_chat_messages_recipient_time ON player_chat_archive(recipient_id, sent_at DESC, message_id DESC)')


def normalize_moderation_text(value):
    text = unicodedata.normalize('NFKC', str(value or '')).lower()
    return re.sub(r'[\s\W_]+', '', text, flags=re.UNICODE)


def ensure_moderation_schema(database, terms_file):
    path = Path(database).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as writer, writer:
        writer.execute('BEGIN IMMEDIATE')
        writer.execute('''CREATE TABLE IF NOT EXISTS moderation_terms (
            term_id INTEGER PRIMARY KEY AUTOINCREMENT,
            term TEXT NOT NULL UNIQUE,
            normalized TEXT NOT NULL,
            category TEXT NOT NULL,
            severity TEXT NOT NULL,
            match_mode TEXT NOT NULL DEFAULT 'contains',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER NOT NULL
        )''')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_moderation_terms_normalized ON moderation_terms(normalized)')
        writer.execute('''CREATE TABLE IF NOT EXISTS moderation_hits (
            hit_id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id TEXT NOT NULL,
            sender_id TEXT NOT NULL,
            recipient_id TEXT,
            channel TEXT,
            level_id TEXT,
            message TEXT NOT NULL,
            sent_at INTEGER NOT NULL,
            term_id INTEGER NOT NULL,
            matched_term TEXT NOT NULL,
            category TEXT NOT NULL,
            severity TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(message_id, term_id)
        )''')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_moderation_hits_sender_time ON moderation_hits(sender_id, sent_at DESC, hit_id DESC)')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_moderation_hits_message ON moderation_hits(message_id)')
        writer.execute('''CREATE TABLE IF NOT EXISTS moderation_cases (
            case_id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_id TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'pending',
            max_severity TEXT NOT NULL DEFAULT 'P2',
            hit_count INTEGER NOT NULL DEFAULT 0,
            first_hit_at INTEGER NOT NULL,
            last_hit_at INTEGER NOT NULL,
            claimed_by TEXT,
            claimed_at INTEGER,
            claim_expires_at INTEGER,
            resolved_by TEXT,
            resolved_at INTEGER,
            resolution TEXT,
            ban_until INTEGER,
            note TEXT
        )''')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_moderation_cases_status ON moderation_cases(status, last_hit_at DESC)')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_moderation_cases_severity ON moderation_cases(max_severity, last_hit_at DESC)')
        try:
            with open(terms_file, encoding='utf-8') as source:
                payload = json.load(source)
            rows = payload if isinstance(payload, list) else payload.get('terms', [])
            now = int(time.time())
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get('term'), str):
                    continue
                severity = row.get('severity')
                if severity not in MODERATION_SEVERITY_LABELS:
                    continue
                term = row['term'].strip()[:128]
                normalized = normalize_moderation_text(term)
                if not normalized:
                    continue
                match_mode = row.get('match_mode') or row.get('matchMode')
                if match_mode not in ('contains', 'latin'):
                    match_mode = 'latin' if re.fullmatch(r'[a-z0-9+#]+', normalized) else 'contains'
                writer.execute(
                    'INSERT OR IGNORE INTO moderation_terms(term,normalized,category,severity,match_mode,enabled,created_at) VALUES (?,?,?,?,?,1,?)',
                    (term, normalized, str(row.get('category') or 'other')[:32], severity, match_mode, now),
                )
        except (FileNotFoundError, ValueError, TypeError):
            pass


def ensure_admin_insights_schema(database):
    path = Path(database).resolve().as_uri()
    with closing(sqlite3.connect(f'{path}?mode=rwc', uri=True, timeout=10)) as writer, writer:
        writer.execute('BEGIN IMMEDIATE')
        writer.execute('''CREATE TABLE IF NOT EXISTS admin_audit_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            summary TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL
        )''')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_admin_audit_user_time ON admin_audit_events(user_id, created_at DESC, event_id DESC)')
        writer.execute('''CREATE TABLE IF NOT EXISTS report_decisions (
            report_id INTEGER PRIMARY KEY,
            decision TEXT NOT NULL,
            actor TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL
        )''')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_report_decisions_decision ON report_decisions(decision)')


def ensure_admin_accounts_schema(database):
    path = Path(database).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as writer, writer:
        writer.execute("""CREATE TABLE IF NOT EXISTS admin_accounts (
            account_id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            display_name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'sub',
            permissions TEXT NOT NULL DEFAULT '[]',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER NOT NULL,
            created_by TEXT NOT NULL DEFAULT '',
            last_login_at INTEGER
        )""")


def ensure_ban_requests_schema(database):
    path = Path(database).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as writer, writer:
        writer.execute("""CREATE TABLE IF NOT EXISTS ban_requests (
            request_id INTEGER PRIMARY KEY AUTOINCREMENT,
            requester TEXT NOT NULL,
            target_user TEXT NOT NULL,
            reason TEXT NOT NULL,
            hours INTEGER,
            source TEXT NOT NULL DEFAULT 'user',
            source_ref TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at INTEGER NOT NULL,
            decided_by TEXT,
            decided_at INTEGER,
            decision_note TEXT,
            infraction_id INTEGER
        )""")
        writer.execute('CREATE INDEX IF NOT EXISTS idx_ban_requests_status ON ban_requests(status, created_at DESC)')


def ensure_walrus_schema(database):
    path = Path(database).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as writer, writer:
        writer.execute('''CREATE TABLE IF NOT EXISTS walrus_rule (
            id INTEGER PRIMARY KEY CHECK(id=1),
            enabled INTEGER NOT NULL DEFAULT 0,
            window_hours INTEGER NOT NULL DEFAULT 24,
            threshold INTEGER NOT NULL DEFAULT 3,
            base_mute_hours INTEGER NOT NULL DEFAULT 24,
            step_mute_hours INTEGER NOT NULL DEFAULT 24,
            repeat_window_days INTEGER NOT NULL DEFAULT 30,
            warning_subject TEXT NOT NULL DEFAULT '',
            warning_body TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL DEFAULT 0,
            updated_by TEXT NOT NULL DEFAULT ''
        )''')
        existing_columns = {row[1] for row in writer.execute('PRAGMA table_info(walrus_rule)')}
        if 'reminder_subject' not in existing_columns:
            writer.execute("ALTER TABLE walrus_rule ADD COLUMN reminder_subject TEXT NOT NULL DEFAULT ''")
        if 'reminder_body' not in existing_columns:
            writer.execute("ALTER TABLE walrus_rule ADD COLUMN reminder_body TEXT NOT NULL DEFAULT ''")
        if 'split_enabled' not in existing_columns:
            writer.execute('ALTER TABLE walrus_rule ADD COLUMN split_enabled INTEGER NOT NULL DEFAULT 1')
        if 'split_gap_seconds' not in existing_columns:
            writer.execute('ALTER TABLE walrus_rule ADD COLUMN split_gap_seconds INTEGER NOT NULL DEFAULT 30')
        writer.execute(
            'INSERT OR IGNORE INTO walrus_rule(id,enabled,window_hours,threshold,base_mute_hours,step_mute_hours,repeat_window_days,warning_subject,warning_body,reminder_subject,reminder_body,split_enabled,split_gap_seconds,updated_at,updated_by) '
            'VALUES (1,0,24,3,24,24,30,?,?,?,?,1,30,0,?)',
            (WALRUS_DEFAULT_SUBJECT, WALRUS_DEFAULT_BODY, WALRUS_DEFAULT_REMINDER_SUBJECT, WALRUS_DEFAULT_REMINDER_BODY, 'system'))
        writer.execute('''CREATE TABLE IF NOT EXISTS walrus_triggers (
            trigger_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            triggered_at INTEGER NOT NULL,
            window_start INTEGER NOT NULL,
            window_end INTEGER NOT NULL,
            abuse_count INTEGER NOT NULL,
            offense_level INTEGER NOT NULL,
            mute_hours INTEGER NOT NULL,
            mute_until INTEGER NOT NULL,
            warning_sent INTEGER NOT NULL DEFAULT 0,
            warning_error TEXT NOT NULL DEFAULT '',
            mute_error TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'muted',
            unmuted_at INTEGER,
            unmuted_by TEXT,
            note TEXT NOT NULL DEFAULT ''
        )''')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_walrus_triggers_user_time ON walrus_triggers(user_id, triggered_at DESC)')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_walrus_triggers_status_time ON walrus_triggers(status, triggered_at DESC)')
        writer.execute('''CREATE TABLE IF NOT EXISTS walrus_notices (
            notice_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            message_id TEXT NOT NULL UNIQUE,
            sent_at INTEGER NOT NULL DEFAULT 0,
            kind TEXT NOT NULL DEFAULT 'reminder',
            warning_sent INTEGER NOT NULL DEFAULT 0,
            warning_error TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL
        )''')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_walrus_notices_user_time ON walrus_notices(user_id, created_at DESC)')
        writer.execute('CREATE TABLE IF NOT EXISTS walrus_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        writer.execute('''CREATE TABLE IF NOT EXISTS walrus_split_hits (
            split_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            first_message_id TEXT NOT NULL,
            last_message_id TEXT NOT NULL,
            matched_term TEXT NOT NULL DEFAULT '',
            term_id INTEGER NOT NULL DEFAULT 0,
            message_ids TEXT NOT NULL DEFAULT '',
            occurred_at INTEGER NOT NULL,
            sent_at INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            UNIQUE(user_id,last_message_id)
        )''')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_walrus_split_user_time ON walrus_split_hits(user_id, occurred_at DESC)')
        writer.execute('CREATE INDEX IF NOT EXISTS idx_walrus_split_time ON walrus_split_hits(occurred_at)')


def ensure_season_vote_schema(database):
    path = Path(database).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as writer, writer:
        writer.execute("""CREATE TABLE IF NOT EXISTS season_votes (
            vote_id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_id TEXT NOT NULL,
            season INTEGER NOT NULL,
            vote_date TEXT NOT NULL,
            ip_hash TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(player_id, vote_date),
            UNIQUE(ip_hash, vote_date)
        )""")
        writer.execute('CREATE INDEX IF NOT EXISTS idx_season_votes_date ON season_votes(vote_date, season)')


def ensure_trend_schema(database):
    path = Path(database).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as writer, writer:
        writer.execute('''CREATE TABLE IF NOT EXISTS admin_metric_samples (
            sample_at INTEGER PRIMARY KEY,
            user_count INTEGER NOT NULL,
            online_count INTEGER NOT NULL,
            candles_total INTEGER NOT NULL,
            wax_total INTEGER NOT NULL,
            season_candle_total INTEGER NOT NULL,
            prestige_total INTEGER NOT NULL
        )''')


def official_metrics(timeout=20):
    try:
        data = OfficialClient().call('metrics', timeout=timeout)
        if not isinstance(data, dict): return None
        totals = data.get('currencyTotals')
        if not isinstance(totals, dict): return None
        return {
            'user_count': int(data['userCount']),
            'online_count': int(data['onlineCount']),
            'candles_total': int(totals.get('candles', 0)),
            'wax_total': int(totals.get('wax', 0)),
            'season_candle_total': int(totals.get('season_candle', 0)),
            'prestige_total': int(totals.get('prestige', 0)),
        }
    except (OfficialApiError, OSError, TypeError, ValueError, KeyError) as error:
        logging.getLogger(__name__).warning('官方趋势指标读取失败: %s', error)
        return None


def sample_admin_metrics(database='/opt/xysky/data/db/sky.db', trend_database='/opt/xysky-admin/state/trends.db', now=None):
    now = int(time.time()) if now is None else int(now)
    sample_at = now // 300 * 300
    metrics = official_metrics()
    if metrics is None:
        logging.getLogger(__name__).warning('跳过趋势采样：官方指标不可用')
        return None
    ensure_trend_schema(trend_database)
    path = Path(trend_database).resolve()
    with closing(sqlite3.connect(path, timeout=5)) as writer, writer:
        writer.execute('BEGIN IMMEDIATE')
        writer.execute(
            'INSERT INTO admin_metric_samples(sample_at,user_count,online_count,candles_total,wax_total,season_candle_total,prestige_total) '
            'VALUES (?,?,?,?,?,?,?) ON CONFLICT(sample_at) DO UPDATE SET '
            'user_count=excluded.user_count,online_count=excluded.online_count,candles_total=excluded.candles_total,'
            'wax_total=excluded.wax_total,season_candle_total=excluded.season_candle_total,prestige_total=excluded.prestige_total',
            (sample_at, metrics['user_count'], metrics['online_count'], metrics['candles_total'], metrics['wax_total'], metrics['season_candle_total'], metrics['prestige_total']),
        )
        writer.execute('DELETE FROM admin_metric_samples WHERE sample_at<?', (now - 90 * 86400,))
    return sample_at


def compact_duration(seconds):
    seconds = max(0, int(seconds))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    if days:
        return f'{days} 天' + (f' {hours} 小时' if hours else '')
    if hours:
        return f'{hours} 小时' + (f' {minutes} 分钟' if minutes else '')
    if minutes:
        return f'{minutes} 分钟'
    return f'{seconds} 秒'


def infraction_state(row, now):
    if row.get('status') != 'active':
        return 'revoked'
    expires_at = row.get('expires_at')
    if expires_at and int(expires_at) <= now:
        return 'expired'
    return 'active'


def infraction_expiry_text(row, now):
    expires_at = row.get('expires_at')
    if not expires_at or int(expires_at) >= 253402300799:
        return '永久'
    if int(expires_at) <= now:
        return '已过期'
    return compact_duration(int(expires_at) - now)


def request_id_from_key(key):
    digest = hashlib.sha256(str(key).encode('utf-8')).hexdigest()
    return f'{digest[:8]}-{digest[8:12]}-{digest[12:16]}-{digest[16:20]}-{digest[20:32]}'


def detect_split_violation(messages, terms, hit_ids):
    """检测跨多条连续消息拼接后命中的词库词条；仅用于海象预警，不写入消息审核。"""
    norms = [normalize_moderation_text(item.get('message')) for item in messages]
    ends = []
    total_len = 0
    for norm in norms:
        total_len += len(norm)
        ends.append(total_len)
    total = ''.join(norms)
    if not total:
        return None
    last_idx = len(messages) - 1
    for term in terms:
        tn = term.get('normalized') or ''
        if len(tn) < 2 or len(tn) > len(total):
            continue
        pos = total.find(tn)
        while pos != -1:
            finish = pos + len(tn)
            start_idx = next((i for i, end in enumerate(ends) if pos < end), None)
            end_idx = next((i for i, end in enumerate(ends) if finish - 1 < end), None)
            if start_idx is not None and end_idx == last_idx and start_idx < end_idx:
                actual = messages[start_idx:]
                if not any(item.get('message_id') in hit_ids for item in actual):
                    return term, actual
            pos = total.find(tn, pos + 1)
    return None


def insert_admin_audit(connection, user_id, actor, action, summary, details=None):
    database = Path(current_app.config['ADMIN_STATE_DB']).resolve()
    with closing(sqlite3.connect(database, timeout=3)) as writer, writer:
        writer.execute(
            'INSERT INTO admin_audit_events(user_id,actor,action,summary,details_json,created_at) VALUES (?,?,?,?,?,?)',
            (user_id or '', actor, action, summary,
             json.dumps(details or {}, ensure_ascii=False, separators=(',', ':'), allow_nan=False), int(time.time())),
        )


def save_report_decision(report_id, decision, actor, reason=''):
    database = Path(current_app.config['ADMIN_STATE_DB']).resolve()
    with closing(sqlite3.connect(database, timeout=3)) as writer, writer:
        writer.execute(
            'INSERT INTO report_decisions(report_id,decision,actor,reason,created_at) VALUES (?,?,?,?,?) '
            'ON CONFLICT(report_id) DO UPDATE SET decision=excluded.decision,actor=excluded.actor,reason=excluded.reason,created_at=excluded.created_at',
            (report_id, decision, actor, reason, int(time.time())),
        )


def qwd_debug_call(path, payload=None, timeout=5):
    host = os.environ.get('QWD_MONITOR_HOST', '127.0.0.1')
    port = env_int('QWD_MONITOR_PORT', 1131)
    token = os.environ.get('QWD_DEBUG_TOKEN', '').strip()
    headers = {'Accept': 'application/json'}
    if token:
        headers['x-debug-token'] = token
    body = None
    method = 'GET'
    if payload is not None:
        method = 'POST'
        body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        status = response.status
    finally:
        connection.close()
    try:
        data = json.loads(raw.decode('utf-8')) if raw else None
    except (UnicodeDecodeError, ValueError):
        data = None
    return status, data


def qwd_allocation_status():
    result = {'available': False, 'error': None, 'mode': 'auto',
              'main_host': '47.109.156.100', 'sub_host': '211.101.233.77',
              'target_host': None, 'counts': {}}
    try:
        status, payload = qwd_debug_call('/debug/allocation', timeout=2)
    except (OSError, http.client.HTTPException) as error:
        result['error'] = f'QWD 连接失败: {error}'
        return result
    if status != 200 or not isinstance(payload, dict):
        message = 'QWD 未授权' if status == 401 else f'QWD HTTP {status}'
        data = payload.get('data') if isinstance(payload, dict) else None
        if isinstance(data, dict) and isinstance(data.get('message'), str):
            message = data['message']
        result['error'] = message
        return result
    data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
    mode = data.get('mode')
    if mode not in ('auto', 'main', 'sub'):
        mode = 'auto'
    result.update({'available': True, 'mode': mode,
                   'main_host': str(data.get('mainHost') or result['main_host']),
                   'sub_host': str(data.get('subHost') or result['sub_host']),
                   'target_host': data.get('targetHost') if isinstance(data.get('targetHost'), str) else None,
                   'counts': data.get('counts') if isinstance(data.get('counts'), dict) else {}})
    return result


def qwd_nodes_snapshot():
    snapshot = {'available': False, 'error': None, 'nodes': [], 'recommendations': [],
                'allocation': {'available': False, 'error': 'QWD 不可用', 'mode': 'auto',
                               'main_host': '47.109.156.100', 'sub_host': '211.101.233.77',
                               'target_host': None, 'counts': {}},
                'summary': {'nodes': 0, 'healthy': 0, 'rooms': 0, 'players': 0, 'capacity': 0},
                'sampled_at': int(time.time())}
    try:
        status, payload = qwd_debug_call('/debug/allnode', timeout=2)
    except (OSError, http.client.HTTPException) as error:
        snapshot['error'] = f'QWD 连接失败: {error}'
        return snapshot
    if status != 200 or not isinstance(payload, dict):
        message = 'QWD 未授权' if status == 401 else f'QWD HTTP {status}'
        data = payload.get('data') if isinstance(payload, dict) else None
        if isinstance(data, dict) and isinstance(data.get('message'), str):
            message = data['message']
        snapshot['error'] = message
        return snapshot
    data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
    raw_nodes = data.get('nodes') if isinstance(data.get('nodes'), list) else []
    nodes = []
    total_rooms = 0
    total_players = 0
    total_capacity = 0
    healthy = 0
    for raw_node in raw_nodes:
        if not isinstance(raw_node, dict):
            continue
        raw_rooms = raw_node.get('rooms') if isinstance(raw_node.get('rooms'), list) else []
        rooms = []
        node_players = 0
        for raw_room in raw_rooms:
            if not isinstance(raw_room, dict):
                continue
            raw_players = raw_room.get('players') if isinstance(raw_room.get('players'), list) else []
            players = []
            for raw_player in raw_players:
                if not isinstance(raw_player, dict):
                    continue
                telemetry = raw_player.get('telemetry') if isinstance(raw_player.get('telemetry'), dict) else {}
                position = telemetry.get('position')
                players.append({
                    'player_id': str(raw_player.get('playerId') or ''),
                    'session_id': str(telemetry.get('sessionId') or ''),
                    'level_id': telemetry.get('levelId'),
                    'lv_seq': telemetry.get('lvSeq'),
                    'status': str(telemetry.get('status') or ''),
                    'is_host': bool(telemetry.get('isHost')),
                    'position': position if isinstance(position, list) else None,
                    'updated_at': raw_player.get('updatedAt'),
                })
            players.sort(key=lambda item: item['player_id'])
            player_count = raw_room.get('playerCount')
            if isinstance(player_count, bool) or not isinstance(player_count, int):
                player_count = len(players)
            room = {
                'room_id': str(raw_room.get('roomId') or ''),
                'udp_host': str(raw_room.get('udpHost') or ''),
                'udp_port': raw_room.get('udpPort'),
                'capacity': raw_room.get('capacity'),
                'player_count': max(0, player_count),
                'draining': bool(raw_room.get('draining')),
                'version': raw_room.get('version'),
                'players': players,
            }
            rooms.append(room)
            node_players += room['player_count']
            if isinstance(room.get('capacity'), int) and not isinstance(room.get('capacity'), bool):
                total_capacity += room['capacity']
        rooms.sort(key=lambda item: (item['udp_port'] is None, item['udp_port'] or 0, item['room_id']))
        connected = bool(raw_node.get('connected'))
        draining = bool(raw_node.get('draining'))
        node_id = str(raw_node.get('nodeId') or '')
        node_label = node_id
        if not node_label and rooms:
            first_room = rooms[0]
            if first_room.get('udp_host') and first_room.get('udp_port') is not None:
                node_label = f"{first_room['udp_host']}:{first_room['udp_port']}"
            else:
                node_label = first_room.get('room_id') or ''
        if not node_label:
            node_label = '未知节点'
        if connected and not draining:
            healthy += 1
        total_rooms += len(rooms)
        total_players += node_players
        nodes.append({
            'node_id': node_id,
            'node_label': node_label,
            'connected': connected,
            'draining': draining,
            'load': raw_node.get('load'),
            'capacity': raw_node.get('capacity'),
            'protocol_version': raw_node.get('protocolVersion'),
            'last_seen_at': raw_node.get('lastSeenAt'),
            'room_count': len(rooms),
            'player_count': node_players,
            'rooms': rooms,
        })
    nodes.sort(key=lambda item: item['node_label'])
    # Cross-server aggregation: group nodes by UDP host.
    servers = {}
    for item in nodes:
        host = ''
        for room in item.get('rooms') or []:
            if room.get('udp_host'):
                host = room['udp_host']
                break
        if not host:
            host = 'unknown'
        entry = servers.setdefault(host, {'host': host, 'nodes': 0, 'healthy': 0,
                                          'rooms': 0, 'players': 0, 'capacity': 0})
        entry['nodes'] += 1
        if item.get('connected') and not item.get('draining'):
            entry['healthy'] += 1
        entry['rooms'] += item.get('room_count') or 0
        entry['players'] += item.get('player_count') or 0
        if isinstance(item.get('capacity'), int) and not isinstance(item.get('capacity'), bool):
            entry['capacity'] += item['capacity']
    servers = sorted(servers.values(), key=lambda row: (-row['nodes'], row['host']))
    allocation = qwd_allocation_status()
    snapshot.update({
        'available': True,
        'nodes': nodes,
        'servers': servers,
        'allocation': allocation,
        'recommendations': qwd_merge_recommendations(nodes),
        'summary': {'nodes': len(nodes), 'healthy': healthy,
                    'rooms': total_rooms, 'players': total_players,
                    'capacity': total_capacity},
    })
    return snapshot


def qwd_merge_recommendations(nodes, limit=3):
    rooms = []
    for node in nodes:
        for room in node.get('rooms') or []:
            if room.get('draining'):
                continue
            player_count = room.get('player_count')
            capacity = room.get('capacity')
            if not isinstance(player_count, int) or isinstance(player_count, bool):
                continue
            if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity <= 0:
                continue
            if player_count <= 0 or player_count >= capacity:
                continue
            levels = set()
            for player in room.get('players') or []:
                level = player.get('level_id')
                if isinstance(level, int) and not isinstance(level, bool):
                    levels.add(level)
            rooms.append({
                'node_label': node.get('node_label') or node.get('node_id') or '未知节点',
                'room_id': room.get('room_id') or '',
                'player_count': player_count,
                'capacity': capacity,
                'levels': levels,
            })

    sources = sorted(rooms, key=lambda item: (item['player_count'], item['room_id']))
    used = set()
    recommendations = []
    for source in sources:
        if source['room_id'] in used:
            continue
        candidates = []
        for target in rooms:
            if target['room_id'] == source['room_id'] or target['room_id'] in used:
                continue
            if target['player_count'] <= 0:
                continue
            if target['player_count'] < source['player_count']:
                continue
            if target['player_count'] + source['player_count'] > target['capacity']:
                continue
            same_level = bool(source['levels']) and bool(target['levels']) and source['levels'].issubset(target['levels'])
            level_overlap = bool(source['levels'] & target['levels'])
            candidates.append({
                'target': target,
                'same_level': same_level,
                'level_overlap': level_overlap,
            })
        if not candidates:
            continue
        candidates.sort(key=lambda item: (
            0 if item['same_level'] else 1 if item['level_overlap'] else 2,
            -item['target']['player_count'],
            item['target']['capacity'] - item['target']['player_count'] - source['player_count'],
            item['target']['room_id'],
        ))
        best = candidates[0]
        target = best['target']
        recommendations.append({
            'source_room_id': source['room_id'],
            'source_node_label': source['node_label'],
            'source_player_count': source['player_count'],
            'source_capacity': source['capacity'],
            'target_room_id': target['room_id'],
            'target_node_label': target['node_label'],
            'target_player_count': target['player_count'],
            'target_capacity': target['capacity'],
            'resulting_count': target['player_count'] + source['player_count'],
            'same_level': best['same_level'],
            'level_overlap': best['level_overlap'],
        })
        used.add(source['room_id'])
        used.add(target['room_id'])
        if len(recommendations) >= limit:
            break
    return recommendations


def create_app(config=None):
    app = Flask(__name__)
    log_dir = env_path('XYSKY_LOG_DIR', '/opt/xysky')
    app.config.update(
        DATABASE=env_path('XYSKY_DATABASE', '/opt/xysky/data/db/sky.db'),
        TREND_DATABASE=env_path('XYSKY_TREND_DATABASE', '/opt/xysky-admin/state/trends.db'),
        CHAT_ARCHIVE_DB=env_path('XYSKY_CHAT_ARCHIVE_DB', '/opt/xysky-admin/state/chat_archive.db'),
        BEHAVIOR_DB=env_path('XYSKY_BEHAVIOR_DB', '/opt/xysky-admin/state/behavior_watch.db'),
        SEASON_VOTE_DB=env_path('XYSKY_SEASON_VOTE_DB', '/opt/xysky-admin/state/season_vote.db'),
        SEASON_VOTE_MIN=env_int('XYSKY_SEASON_VOTE_MIN', 8),
        SEASON_VOTE_MAX=env_int('XYSKY_SEASON_VOTE_MAX', 32),
        ADMIN_STATE_DB=env_path('XYSKY_ADMIN_STATE_DB', '/opt/xysky-admin/state/admin.db'),
        ITEM_CATALOG=env_path('XYSKY_ITEM_CATALOG', '/opt/xysky/data/clients/all_items.json'),
        CONSUMABLE_DEFS=env_path('XYSKY_CONSUMABLE_DEFS', '/opt/xysky/data/server/consumable_defs.json'),
        BUFF_DEFS=env_path('XYSKY_BUFF_DEFS', '/opt/xysky/data/server/buff_defs.json'),
        CURRENCY_DEFS=env_path('XYSKY_CURRENCY_DEFS', '/opt/xysky/data/server/currency_defs.json'),
        QUEST_DEFS=env_path('XYSKY_QUEST_DEFS', '/opt/xysky/data/server/quest_defs.json'),
        LOCALIZABLE_STRINGS=env_path('XYSKY_LOCALIZABLE_STRINGS', '/opt/xysky/data/clients/lang/163/zh_cn/Localizable.strings'),
        MAP_DEFS=env_path('XYSKY_MAP_DEFS', '/opt/xysky/data/server/map_defs.json'),
        COLLECT_DEFS=env_path('XYSKY_COLLECT_DEFS', '/opt/xysky/data/clients/CollectibleDefs.json'),
        UNLOCK_PRESET=env_path('XYSKY_UNLOCK_PRESET', '/opt/xysky-admin/unlock_preset.json'),
        SEASON_FILE=env_path('XYSKY_SEASON_FILE', '/opt/xysky/data/events/season.yaml'),
        SEASONS_JSON=env_path('XYSKY_SEASONS_JSON', '/opt/xysky/data/server/seasons.json'),
        EVENT_DIR=env_path('XYSKY_EVENT_DIR', '/opt/xysky/data/events'),
        SEASON_RELOAD_STATE=env_path('XYSKY_SEASON_RELOAD_STATE', '/opt/xysky-admin/state/season_reload.json'),
        MOTD_FILE=env_path('XYSKY_MOTD_FILE', '/opt/xysky/data/server/motd.json'),
        PLUGIN_DIR=env_path('XYSKY_PLUGIN_DIR', '/opt/xysky/plugins'),
        WAX_YIELD_FILE=env_path('XYSKY_WAX_YIELD_FILE', '/opt/xysky/data/server/wax_yield.json'),
        ADMIN_BRIDGE_SECRET_FILE=env_path('ADMIN_BRIDGE_SECRET_FILE', '/opt/xysky/data/server/admin_bridge.json'),
        ADMIN_BRIDGE_HOST=env_path('ADMIN_BRIDGE_HOST', '127.0.0.1'),
        ADMIN_BRIDGE_PORT=env_int('ADMIN_BRIDGE_PORT', 18080),
        BUILD_VERSION_FILE=env_path('XYSKY_BUILD_VERSION_FILE', '/opt/xysky/data/server/build_version.json'),
        MODERATION_TERMS_FILE=env_path('XYSKY_MODERATION_TERMS_FILE', '/opt/xysky-admin/moderation_terms.json'),
        MODERATION_CASE_LEASE=env_int('XYSKY_MODERATION_CASE_LEASE', 1800),
        BEHAVIOR_CASE_LEASE=env_int('XYSKY_BEHAVIOR_CASE_LEASE', 1800),
        CINEMA_MEDIA_ROOT=env_path('XYSKY_CINEMA_MEDIA_ROOT', '/var/www/skyline-home/assets/media'),
        CINEMA_MEDIA_BASE=env_path('XYSKY_CINEMA_MEDIA_BASE', 'https://media.example.com/assets/media'),
        CINEMA_OFFICIAL_BACKUP=env_path('XYSKY_CINEMA_OFFICIAL_BACKUP', '/opt/xysky-admin/state/cinema_official_video_defs.json'),
        WALRUS_AUTO_START=env_path('XYSKY_WALRUS_SCAN', 'true').lower() not in ('0', 'false', 'no'),
        WALRUS_SCAN_INTERVAL=env_int('XYSKY_WALRUS_SCAN_INTERVAL', 15),
        LOG_FILES={
            '账号服务': f'{log_dir}/xysky.log',
            'QWD 房间管理': f'{log_dir}/qwd/qwd.log',
        },
        SESSION_COOKIE_SECURE=env_path('SESSION_COOKIE_SECURE', 'true').lower() not in ('0', 'false', 'no'),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict',
        MAX_CONTENT_LENGTH=16384,
        PERMANENT_SESSION_LIFETIME=env_int('SESSION_LIFETIME_SECONDS', 3600),
    )
    if config is None:
        with open(os.environ.get('XYSKY_ADMIN_CONFIG', '/opt/xysky-admin/settings.json'), encoding='utf-8') as f:
            app.config.update(json.load(f))
    else:
        app.config.update(config)
    if not app.config.get('SECRET_KEY') or not app.config.get('ADMIN_USER') or not app.config.get('PASSWORD_HASH'):
        raise RuntimeError('后台认证配置不完整')
    xysky_active = xysky_service_active()
    if xysky_active:
        app.logger.info('XYSKY 正在运行，跳过主数据库建表/触发器初始化；请停机后执行维护脚本')
    else:
        ensure_new_player_bundle_schema(app.config['DATABASE'])
        ensure_chat_messages_schema(app.config['DATABASE'])
    ensure_admin_insights_schema(app.config['ADMIN_STATE_DB'])
    ensure_admin_accounts_schema(app.config['ADMIN_STATE_DB'])
    ensure_ban_requests_schema(app.config['ADMIN_STATE_DB'])
    ensure_walrus_schema(app.config['ADMIN_STATE_DB'])
    ensure_season_vote_schema(app.config['SEASON_VOTE_DB'])
    ensure_trend_schema(app.config['TREND_DATABASE'])
    try:
        ensure_moderation_schema(app.config['CHAT_ARCHIVE_DB'], app.config['MODERATION_TERMS_FILE'])
    except (OSError, ValueError, TypeError, sqlite3.Error) as error:
        app.logger.warning('消息审核表初始化失败: %s', error)

    attempts = {}
    attempts_lock = threading.Lock()
    monitor = MonitorSampler(app)
    official_client = OfficialClient(app.config['ADMIN_BRIDGE_SECRET_FILE'],
                                      host=app.config['ADMIN_BRIDGE_HOST'],
                                      port=app.config['ADMIN_BRIDGE_PORT'])

    def official_call(action, payload=None, timeout=8):
        try:
            return official_client.call(action, payload, timeout=timeout)
        except OfficialApiError as error:
            raise RuntimeError(str(error)) from error

    walrus_lock = threading.Lock()

    def walrus_rule():
        with closing(sqlite3.connect(Path(app.config['ADMIN_STATE_DB']).resolve(), timeout=5)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute('SELECT * FROM walrus_rule WHERE id=1').fetchone()
        if row is None:
            return {'id': 1, 'enabled': 0, 'window_hours': 24, 'threshold': 3,
                    'base_mute_hours': 24, 'step_mute_hours': 24, 'repeat_window_days': 30,
                    'warning_subject': WALRUS_DEFAULT_SUBJECT, 'warning_body': WALRUS_DEFAULT_BODY,
                    'reminder_subject': WALRUS_DEFAULT_REMINDER_SUBJECT, 'reminder_body': WALRUS_DEFAULT_REMINDER_BODY,
                    'split_enabled': True, 'split_gap_seconds': 30,
                    'updated_at': 0, 'updated_by': ''}
        rule = dict(row)
        rule['enabled'] = bool(rule.get('enabled'))
        rule['window_hours'] = max(1, min(720, int(rule.get('window_hours') or 24)))
        rule['threshold'] = max(1, min(100, int(rule.get('threshold') or 3)))
        rule['base_mute_hours'] = max(1, min(8760, int(rule.get('base_mute_hours') or 24)))
        rule['step_mute_hours'] = max(0, min(8760, int(rule.get('step_mute_hours') or 0)))
        rule['repeat_window_days'] = max(1, min(365, int(rule.get('repeat_window_days') or 30)))
        rule['warning_subject'] = rule.get('warning_subject') or WALRUS_DEFAULT_SUBJECT
        rule['warning_body'] = rule.get('warning_body') or WALRUS_DEFAULT_BODY
        rule['reminder_subject'] = rule.get('reminder_subject') or WALRUS_DEFAULT_REMINDER_SUBJECT
        rule['reminder_body'] = rule.get('reminder_body') or WALRUS_DEFAULT_REMINDER_BODY
        rule['split_enabled'] = True if rule.get('split_enabled') is None else bool(rule.get('split_enabled'))
        rule['split_gap_seconds'] = max(3, min(300, int(rule.get('split_gap_seconds') or 30)))
        return rule

    def walrus_format_warning(rule, count, window_hours, hours, until, level):
        until_text = datetime.fromtimestamp(int(until), BEIJING_TZ).strftime('%Y-%m-%d %H:%M')
        replacements = {'{count}': str(count), '{window}': str(window_hours), '{hours}': str(hours),
                        '{until}': until_text, '{level}': str(level)}
        subject = str(rule.get('warning_subject') or WALRUS_DEFAULT_SUBJECT)[:120]
        body = str(rule.get('warning_body') or WALRUS_DEFAULT_BODY)
        for key, value in replacements.items():
            subject = subject.replace(key, value)
            body = body.replace(key, value)
        return subject, body[:1200]

    def walrus_format_reminder(rule, count, window_hours, threshold):
        replacements = {'{count}': str(count), '{window}': str(window_hours), '{threshold}': str(threshold)}
        subject = str(rule.get('reminder_subject') or WALRUS_DEFAULT_REMINDER_SUBJECT)[:120]
        body = str(rule.get('reminder_body') or WALRUS_DEFAULT_REMINDER_BODY)
        for key, value in replacements.items():
            subject = subject.replace(key, value)
            body = body.replace(key, value)
        return subject, body[:1200]

    def walrus_window_count(archive, state_db, uid, window_start, now):
        abuse = int(archive.execute(
            "SELECT COUNT(DISTINCT message_id) FROM moderation_hits WHERE category='abuse' AND sender_id=? AND sent_at>=? AND sent_at<=?",
            (uid, window_start, now)).fetchone()[0])
        split = int(state_db.execute(
            'SELECT COUNT(*) FROM walrus_split_hits WHERE user_id=? AND occurred_at>=? AND occurred_at<=?',
            (uid, window_start, now)).fetchone()[0])
        return abuse + split

    def walrus_after_trigger_count(archive, state_db, uid, last_at, now):
        abuse = int(archive.execute(
            "SELECT COUNT(DISTINCT message_id) FROM moderation_hits WHERE category='abuse' AND sender_id=? AND sent_at>? AND sent_at<=?",
            (uid, last_at, now)).fetchone()[0])
        split = int(state_db.execute(
            'SELECT COUNT(*) FROM walrus_split_hits WHERE user_id=? AND occurred_at>? AND occurred_at<=?',
            (uid, last_at, now)).fetchone()[0])
        return abuse + split

    def walrus_send_reminder(uid, notice_key, sent_at, rule, count, window_hours, threshold, now, state_db):
        if state_db.execute('SELECT 1 FROM walrus_notices WHERE message_id=?', (notice_key,)).fetchone():
            return 0
        subject, body = walrus_format_reminder(rule, count, window_hours, threshold)
        warning_sent = 0
        warning_error = ''
        try:
            official_call('message-send', {
                'toUserId': uid,
                'requestId': request_id_from_key(f'walrus-notice:{notice_key}'),
                'subject': subject, 'body': body,
                'expiresAt': now + 30 * 86400,
            }, timeout=10)
            warning_sent = 1
        except RuntimeError as error:
            warning_error = str(error)[:300]
            app.logger.warning('海象预警提醒邮件发送失败 user=%s notice=%s error=%s', uid, notice_key, error)
        state_db.execute(
            'INSERT OR IGNORE INTO walrus_notices(user_id,message_id,sent_at,kind,warning_sent,warning_error,created_at) '
            'VALUES (?,?,?,?,?,?,?)',
            (uid, notice_key, sent_at, 'split_reminder' if notice_key.startswith('split:') else 'reminder',
             warning_sent, warning_error, now))
        state_db.commit()
        return 1 if warning_sent else 0

    def _walrus_evaluate(now=None):
        now = int(now or time.time())
        rule = walrus_rule()
        window_hours = rule['window_hours']
        threshold = rule['threshold']
        split_enabled = rule['split_enabled']
        split_gap = rule['split_gap_seconds']
        window_start = now - window_hours * 3600
        archive_path = Path(app.config['CHAT_ARCHIVE_DB']).resolve()
        if not archive_path.is_file():
            return {'enabled': bool(rule['enabled']), 'triggered': [], 'notices': 0}
        archive_uri = 'file:' + quote(str(archive_path), safe='/') + '?mode=ro'
        database_uri = 'file:' + quote(str(Path(app.config['DATABASE']).resolve()), safe='/') + '?mode=ro'
        state_path = Path(app.config['ADMIN_STATE_DB']).resolve()
        triggered = []
        notices_sent = 0
        try:
            with closing(sqlite3.connect(archive_uri, uri=True, timeout=5)) as archive:
                archive.row_factory = sqlite3.Row
                with closing(sqlite3.connect(state_path, timeout=8)) as state_db:
                    state_db.row_factory = sqlite3.Row
                    max_hit = int(archive.execute("SELECT COALESCE(MAX(hit_id),0) FROM moderation_hits WHERE category='abuse'").fetchone()[0])
                    max_stored = int(archive.execute("SELECT COALESCE(MAX(stored_at),0) FROM chat_archive").fetchone()[0])
                    meta_hit = state_db.execute("SELECT value FROM walrus_meta WHERE key='last_abuse_hit_id'").fetchone()
                    if meta_hit is None:
                        state_db.execute("INSERT OR REPLACE INTO walrus_meta(key,value) VALUES('last_abuse_hit_id',?)", (str(max_hit),))
                        state_db.commit()
                        last_hit = max_hit
                    else:
                        last_hit = int(meta_hit['value'] or 0)
                    meta_split = state_db.execute("SELECT value FROM walrus_meta WHERE key='last_split_stored_at'").fetchone()
                    if meta_split is None:
                        state_db.execute("INSERT OR REPLACE INTO walrus_meta(key,value) VALUES('last_split_stored_at',?)", (str(max_stored),))
                        state_db.commit()
                        last_split = max_stored
                    else:
                        last_split = int(meta_split['value'] or 0)
                    if not rule['enabled']:
                        if last_hit < max_hit:
                            state_db.execute("UPDATE walrus_meta SET value=? WHERE key='last_abuse_hit_id'", (str(max_hit),))
                        if last_split < max_stored:
                            state_db.execute("UPDATE walrus_meta SET value=? WHERE key='last_split_stored_at'", (str(max_stored),))
                        state_db.commit()
                        return {'enabled': False, 'triggered': [], 'notices': 0}

                    def known_users(uids):
                        out = {}
                        if not uids:
                            return out
                        with closing(sqlite3.connect(database_uri, uri=True, timeout=5)) as users_db:
                            for uid in uids:
                                row = users_db.execute('SELECT user_group FROM users WHERE user_id=?', (uid,)).fetchone()
                                if row is not None:
                                    out[uid] = str(row[0] or '')
                        return out

                    # 1) 单条消息命中辱骂词库：每次新消息都提醒一次
                    new_hits = archive.execute(
                        "SELECT sender_id,message_id,MIN(hit_id) AS first_hit,MAX(hit_id) AS last_hit,MAX(sent_at) AS sent_at "
                        "FROM moderation_hits WHERE category='abuse' AND hit_id>? "
                        "GROUP BY message_id,sender_id ORDER BY first_hit LIMIT 30", (last_hit,)).fetchall()
                    if new_hits:
                        known = known_users({str(r['sender_id'] or '') for r in new_hits})
                        max_processed = last_hit
                        for hit in new_hits:
                            uid = str(hit['sender_id'] or '').strip()
                            message_id = str(hit['message_id'] or '').strip()
                            max_processed = max(max_processed, int(hit['last_hit'] or 0))
                            if not uid or not message_id or uid not in known or known[uid].lower() in ('admin', 'system', 'bot', 'service'):
                                continue
                            count = walrus_window_count(archive, state_db, uid, window_start, now)
                            notices_sent += walrus_send_reminder(
                                uid, message_id, int(hit['sent_at'] or now), rule, count, window_hours, threshold, now, state_db)
                        if max_processed > last_hit:
                            state_db.execute("UPDATE walrus_meta SET value=? WHERE key='last_abuse_hit_id'", (str(max_processed),))
                            state_db.commit()

                    # 2) 断句检测：把同一玩家短时间内连续发送的消息拼接后匹配词库，仅用于海象
                    if split_enabled:
                        new_msgs = archive.execute(
                            "SELECT message_id,sender_id,message,sent_at,stored_at,channel,level_id FROM chat_archive "
                            "WHERE stored_at>? ORDER BY stored_at, sent_at, message_id LIMIT 300", (last_split,)).fetchall()
                        if new_msgs:
                            max_processed_split = max(last_split, max(int(m['stored_at'] or 0) for m in new_msgs))
                            known = known_users({str(m['sender_id'] or '') for m in new_msgs})
                            by_sender = {}
                            for m in new_msgs:
                                uid = str(m['sender_id'] or '').strip()
                                if uid and uid in known and known[uid].lower() not in ('admin', 'system', 'bot', 'service'):
                                    by_sender.setdefault(uid, []).append(m)
                            if by_sender:
                                split_terms = [dict(r) for r in archive.execute(
                                    "SELECT term_id,term,normalized,category FROM moderation_terms WHERE enabled=1").fetchall()]
                                split_terms = [t for t in split_terms if t.get('normalized') and len(t['normalized']) >= 2]
                                split_terms.sort(key=lambda t: -len(t['normalized']))
                                if split_terms:
                                    for uid, msgs in by_sender.items():
                                        new_ids = {m['message_id'] for m in msgs}
                                        lo = min(int(m['sent_at'] or 0) for m in msgs) - split_gap * 10
                                        hi = max(int(m['sent_at'] or 0) for m in msgs)
                                        ctx = [dict(r) for r in archive.execute(
                                            "SELECT message_id,sender_id,message,sent_at,channel,level_id FROM chat_archive "
                                            "WHERE sender_id=? AND sent_at>=? AND sent_at<=? ORDER BY sent_at, message_id",
                                            (uid, lo, hi + 5)).fetchall()]
                                        if len(ctx) < 2:
                                            continue
                                        hit_ids = {r['message_id'] for r in archive.execute(
                                            "SELECT DISTINCT message_id FROM moderation_hits WHERE sender_id=? AND sent_at>=? AND sent_at<=?",
                                            (uid, lo, hi + 5)).fetchall()}
                                        for j in range(1, len(ctx)):
                                            end_msg = ctx[j]
                                            if end_msg['message_id'] not in new_ids:
                                                continue
                                            if state_db.execute('SELECT 1 FROM walrus_split_hits WHERE user_id=? AND last_message_id=?',
                                                                (uid, end_msg['message_id'])).fetchone():
                                                continue
                                            matched = None
                                            for k in range(2, min(6, j + 1) + 1):
                                                span = ctx[j - k + 1:j + 1]
                                                valid = True
                                                for left, right in zip(span, span[1:]):
                                                    if (str(right['channel']) != str(left['channel'])
                                                            or str(right['level_id'] or '') != str(left['level_id'] or '')
                                                            or int(right['sent_at'] or 0) - int(left['sent_at'] or 0) > split_gap):
                                                        valid = False
                                                        break
                                                if not valid:
                                                    break
                                                found = detect_split_violation(span, split_terms, hit_ids)
                                                if found:
                                                    matched = found
                                                    break
                                            if not matched:
                                                continue
                                            term, actual = matched
                                            first_id = actual[0]['message_id']
                                            last_id = actual[-1]['message_id']
                                            last_at = int(actual[-1]['sent_at'] or 0)
                                            message_ids = ','.join(str(m['message_id']) for m in actual)
                                            cursor = state_db.execute(
                                                'INSERT OR IGNORE INTO walrus_split_hits(user_id,first_message_id,last_message_id,matched_term,term_id,message_ids,occurred_at,sent_at,created_at) '
                                                'VALUES (?,?,?,?,?,?,?,?,?)',
                                                (uid, first_id, last_id, term.get('term') or term.get('normalized'),
                                                 int(term.get('term_id') or 0), message_ids, last_at, last_at, now))
                                            if cursor.rowcount:
                                                state_db.commit()
                                                notice_key = f'split:{uid}:{last_id}'
                                                count = walrus_window_count(archive, state_db, uid, window_start, now)
                                                notices_sent += walrus_send_reminder(
                                                    uid, notice_key, last_at, rule, count, window_hours, threshold, now, state_db)
                            if max_processed_split > last_split:
                                state_db.execute("UPDATE walrus_meta SET value=? WHERE key='last_split_stored_at'", (str(max_processed_split),))
                                state_db.commit()
                    else:
                        if last_split < max_stored:
                            state_db.execute("UPDATE walrus_meta SET value=? WHERE key='last_split_stored_at'", (str(max_stored),))
                            state_db.commit()

                    # 3) 汇总辱骂命中 + 断句命中，决定是否触发递增禁言
                    abuse_rows = archive.execute(
                        "SELECT sender_id, COUNT(DISTINCT message_id) AS cnt, MAX(sent_at) AS last_at "
                        "FROM moderation_hits WHERE category='abuse' AND sent_at>=? AND sent_at<=? GROUP BY sender_id",
                        (window_start, now)).fetchall()
                    split_rows = state_db.execute(
                        'SELECT user_id, COUNT(*) AS cnt, MAX(occurred_at) AS last_at FROM walrus_split_hits '
                        'WHERE occurred_at>=? AND occurred_at<=? GROUP BY user_id', (window_start, now)).fetchall()
                    counts = {}
                    for row in abuse_rows:
                        uid = str(row['sender_id'] or '')
                        counts.setdefault(uid, {'abuse': 0, 'split': 0})['abuse'] = int(row['cnt'] or 0)
                    for row in split_rows:
                        uid = str(row['user_id'] or '')
                        counts.setdefault(uid, {'abuse': 0, 'split': 0})['split'] = int(row['cnt'] or 0)
                    known = known_users(set(counts))
                    candidates = []
                    for uid, parts in counts.items():
                        if not uid or uid not in known or known[uid].lower() in ('admin', 'system', 'bot', 'service'):
                            continue
                        last_trigger = state_db.execute(
                            'SELECT triggered_at FROM walrus_triggers WHERE user_id=? ORDER BY triggered_at DESC, trigger_id DESC LIMIT 1',
                            (uid,)).fetchone()
                        last_at = int(last_trigger['triggered_at']) if last_trigger else 0
                        if last_at >= window_start:
                            count = 0 if last_at >= now else walrus_after_trigger_count(archive, state_db, uid, last_at, now)
                        else:
                            count = parts['abuse'] + parts['split']
                        if count >= threshold:
                            candidates.append((count, uid))
                    candidates.sort(key=lambda item: -item[0])
                    if not candidates:
                        return {'enabled': True, 'triggered': triggered, 'notices': notices_sent}
                    try:
                        mutes_data = official_call('mute-list')
                    except RuntimeError:
                        mutes_data = {'mutes': []}
                    current_mutes = {str(item.get('userId') or ''): item for item in (mutes_data.get('mutes') or []) if isinstance(item, dict)}
                    for count, uid in candidates[:20]:
                        if len(triggered) >= 10:
                            break
                        repeat_start = now - rule['repeat_window_days'] * 86400
                        prior = state_db.execute(
                            'SELECT COUNT(*) FROM walrus_triggers WHERE user_id=? AND triggered_at>=? AND triggered_at<?',
                            (uid, repeat_start, now)).fetchone()[0]
                        level = int(prior) + 1
                        hours = min(rule['base_mute_hours'] + rule['step_mute_hours'] * (level - 1), 8760)
                        until = now + hours * 3600
                        existing_until = int(current_mutes.get(uid, {}).get('until') or 0)
                        if existing_until > until:
                            until = existing_until
                        until = min(until, now + 10 * 365 * 86400 - 3600)
                        reason = f'海象预警：{window_hours}小时内辱骂{count}次（第{level}次递增处罚）'[:200]
                        try:
                            official_call('mute-set', {'userId': uid, 'until': until, 'reason': reason, 'actor': '海象预警'}, timeout=10)
                        except RuntimeError as error:
                            app.logger.warning('海象预警禁言失败 user=%s error=%s', uid, error)
                            continue
                        current_mutes[uid] = {'userId': uid, 'until': until, 'reason': reason, 'by': '海象预警'}
                        cursor = state_db.execute(
                            'INSERT INTO walrus_triggers(user_id,triggered_at,window_start,window_end,abuse_count,offense_level,mute_hours,mute_until,status) '
                            'VALUES (?,?,?,?,?,?,?,?,?)',
                            (uid, now, window_start, now, count, level, hours, until, 'muted'))
                        trigger_id = cursor.lastrowid
                        state_db.commit()
                        subject, body = walrus_format_warning(rule, count, window_hours, hours, until, level)
                        warning_sent = 0
                        warning_error = ''
                        try:
                            official_call('message-send', {
                                'toUserId': uid, 'requestId': request_id_from_key(f'walrus:{trigger_id}'),
                                'subject': subject, 'body': body,
                                'expiresAt': now + 30 * 86400,
                            }, timeout=10)
                            warning_sent = 1
                        except RuntimeError as error:
                            warning_error = str(error)[:300]
                            app.logger.warning('海象预警警告发送失败 user=%s error=%s', uid, error)
                        state_db.execute('UPDATE walrus_triggers SET warning_sent=?, warning_error=? WHERE trigger_id=?',
                                         (warning_sent, warning_error, trigger_id))
                        state_db.commit()
                        triggered.append({'userId': uid, 'count': count, 'level': level, 'hours': hours, 'until': until,
                                          'triggerId': trigger_id, 'warningSent': bool(warning_sent)})
        except sqlite3.Error as error:
            app.logger.warning('海象预警读取数据失败：%s', error)
            return {'enabled': True, 'triggered': triggered, 'notices': notices_sent}
        return {'enabled': True, 'triggered': triggered, 'notices': notices_sent}

    def walrus_evaluate(now=None):
        with walrus_lock:
            return _walrus_evaluate(now)

    def walrus_scan_loop():
        interval = max(5, int(app.config.get('WALRUS_SCAN_INTERVAL', 15)))
        while True:
            try:
                with app.app_context():
                    result = walrus_evaluate()
                    if result.get('triggered') or result.get('notices'):
                        app.logger.info('海象预警：提醒 %d 条，触发处罚 %d 条', result.get('notices', 0), len(result.get('triggered') or []))
            except Exception:
                try:
                    app.logger.exception('海象预警后台扫描异常')
                except Exception:
                    pass
            time.sleep(interval)

    def db():
        if 'db' not in g:
            path = quote(str(Path(app.config['DATABASE']).resolve()), safe='/')
            g.db = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=3)
            g.db.row_factory = sqlite3.Row
        return g.db

    def audit_db():
        if 'audit_db' not in g:
            path = Path(app.config['ADMIN_STATE_DB']).resolve()
            g.audit_db = sqlite3.connect(f'file:{quote(str(path), safe="/")}?mode=ro', uri=True, timeout=3)
            g.audit_db.row_factory = sqlite3.Row
        return g.audit_db

    def report_decisions():
        if 'report_decisions' not in g:
            try:
                g.report_decisions = {row['report_id']: row['decision'] for row in audit_db().execute(
                    'SELECT report_id, decision FROM report_decisions').fetchall()}
            except sqlite3.Error:
                g.report_decisions = {}
        return g.report_decisions

    def chat_archive_db():
        if 'chat_archive_db' not in g:
            path = Path(app.config['CHAT_ARCHIVE_DB'])
            if not path.is_file():
                g.chat_archive_db = None
            else:
                uri = quote(str(path.resolve()), safe='/')
                g.chat_archive_db = sqlite3.connect(f'file:{uri}?mode=ro', uri=True, timeout=3)
                g.chat_archive_db.row_factory = sqlite3.Row
        return g.chat_archive_db

    def moderation_connection(write=False):
        path = Path(app.config['CHAT_ARCHIVE_DB']).resolve()
        if write:
            connection = sqlite3.connect(path, timeout=5)
        else:
            if not path.is_file():
                return None
            uri = quote(str(path), safe='/')
            connection = sqlite3.connect(f'file:{uri}?mode=ro', uri=True, timeout=3)
        connection.row_factory = sqlite3.Row
        return connection

    def behavior_connection(write=False):
        path = Path(app.config['BEHAVIOR_DB']).resolve()
        if not path.is_file():
            return None
        if write:
            connection = sqlite3.connect(path, timeout=5)
        else:
            uri = quote(str(path), safe='/')
            connection = sqlite3.connect(f'file:{uri}?mode=ro', uri=True, timeout=3)
        connection.row_factory = sqlite3.Row
        return connection

    def behavior_summaries(player_ids):
        """Return 7-day behavior summary keyed by player id (reports included)."""
        unique = [str(item) for item in dict.fromkeys(player_ids) if item]
        if not unique:
            return {}
        now = int(time.time())
        cutoff = now - BEHAVIOR_WINDOW_SECONDS
        placeholders = ','.join('?' for _ in unique)
        summaries = {player_id: {'score': 0, 'level': 'none', 'events': 0, 'reports': 0,
                                 'categories': [], 'status': None, 'last_at': None, 'flags': 0}
                     for player_id in unique}
        reports = db().execute(
            f'SELECT offender_id, COUNT(*) FROM player_reports WHERE created_at>=? AND offender_id IN ({placeholders}) GROUP BY offender_id',
            (cutoff, *unique),
        ).fetchall()
        for row in reports:
            summaries[row[0]]['reports'] = int(row[1])
        connection = behavior_connection()
        if connection is not None:
            with closing(connection):
                for row in connection.execute(
                    f'SELECT player_id, category, COUNT(*) AS count, SUM(weight) AS weight, MAX(occurred_at) AS last_at '
                    f'FROM behavior_events WHERE occurred_at>=? AND player_id IN ({placeholders}) '
                    'GROUP BY player_id, category ORDER BY weight DESC',
                    (cutoff, *unique),
                ).fetchall():
                    summary = summaries[row['player_id']]
                    summary['score'] += int(row['weight'] or 0)
                    summary['events'] += int(row['count'] or 0)
                    summary['categories'].append({'category': row['category'], 'count': int(row['count'] or 0),
                                                  'weight': int(row['weight'] or 0)})
                    if row['last_at'] and (summary['last_at'] is None or row['last_at'] > summary['last_at']):
                        summary['last_at'] = row['last_at']
                for row in connection.execute(
                    f'SELECT player_id, status, risk_level, last_seen_at FROM behavior_cases WHERE player_id IN ({placeholders})',
                    unique,
                ).fetchall():
                    summary = summaries[row['player_id']]
                    summary['status'] = row['status']
                    if row['last_seen_at'] and (summary['last_at'] is None or row['last_seen_at'] > summary['last_at']):
                        summary['last_at'] = row['last_seen_at']
                for row in connection.execute(
                    f"SELECT player_id, COUNT(*) FROM behavior_events WHERE category='manual_flag' AND occurred_at>=? AND player_id IN ({placeholders}) GROUP BY player_id",
                    (cutoff, *unique),
                ).fetchall():
                    summaries[row[0]]['flags'] = int(row[1])
        for summary in summaries.values():
            total = summary['score'] + summary['reports'] * BEHAVIOR_LEVEL_WEIGHTS['report']
            summary['total_score'] = total
            summary['level'] = next((level for level, limit in BEHAVIOR_LEVEL_THRESHOLDS if total >= limit), 'none')
        return summaries

    def admin_accounts_connection(write=False):
        path = Path(app.config['ADMIN_STATE_DB']).resolve()
        if write:
            connection = sqlite3.connect(path, timeout=5)
        else:
            uri = quote(str(path), safe='/')
            connection = sqlite3.connect(f'file:{uri}?mode=ro', uri=True, timeout=3)
        connection.row_factory = sqlite3.Row
        return connection

    def admin_permissions(value):
        try:
            rows = json.loads(value or '[]')
        except (TypeError, ValueError):
            return []
        if not isinstance(rows, list):
            return []
        return [item for item in rows if item in ADMIN_PERMISSIONS]

    def current_admin():
        return session.get('admin_user') or app.config['ADMIN_USER']

    def current_role():
        return session.get('admin_role') or ('admin' if not session.get('admin_id') else 'sub')

    def current_permissions():
        if current_role() == 'admin':
            return set(ADMIN_PERMISSIONS)
        # 总览对所有已登录账号开放，避免子账号登录后直接 403
        return set(session.get('admin_perms') or []) | {'dashboard'}

    def can(module):
        return module in current_permissions()

    PRIVACY_USER = '违规用户'
    PRIVACY_UUID_RE = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')

    def privacy_masking():
        # 默认只对主管理员展示真实身份；所有子账号（含后续新增）统一脱敏
        return current_role() != 'admin'

    def privacy_text(value):
        if not privacy_masking() or not isinstance(value, str):
            return value
        return PRIVACY_UUID_RE.sub(PRIVACY_USER, value)

    def privacy_hidden_id(value):
        if not privacy_masking() or not isinstance(value, str):
            return value
        return PRIVACY_UUID_RE.sub('已隐藏', value)

    def required_permission(path):
        for prefix, module in PERMISSION_PREFIXES:
            if path == prefix or path.startswith(prefix if prefix.endswith('/') else prefix + '/') or path == prefix.rstrip('/'):
                return module
        if path.startswith('/admin'):
            return None
        return 'dashboard'

    def ban_requests_connection(write=False):
        path = Path(app.config['ADMIN_STATE_DB']).resolve()
        if write:
            connection = sqlite3.connect(path, timeout=5)
        else:
            uri = quote(str(path), safe='/')
            connection = sqlite3.connect(f'file:{uri}?mode=ro', uri=True, timeout=3)
        connection.row_factory = sqlite3.Row
        return connection

    def close_moderation_case(case_id, actor, resolution, note, ban_until=None):
        connection = moderation_connection(write=True)
        if connection is None:
            return False
        with closing(connection) as writer, writer:
            cursor = writer.execute(
                "UPDATE moderation_cases SET status='resolved',resolved_by=?,resolved_at=?,resolution=?,note=?,ban_until=? "
                "WHERE case_id=? AND status IN ('pending','claimed')",
                (actor, int(time.time()), resolution, note, ban_until, case_id))
        return bool(cursor.rowcount)

    def reopen_moderation_case(case_id, note):
        connection = moderation_connection(write=True)
        if connection is None:
            return False
        with closing(connection) as writer, writer:
            cursor = writer.execute(
                "UPDATE moderation_cases SET status='pending',claimed_by=NULL,claimed_at=NULL,claim_expires_at=NULL,"
                "resolved_by=NULL,resolved_at=NULL,resolution=NULL,ban_until=NULL,note=? WHERE case_id=?",
                (note, case_id))
        return bool(cursor.rowcount)

    def submit_ban_request(target_user, reason, hours, source='user', source_ref=None):
        connection = ban_requests_connection(write=True)
        if connection is None:
            raise RuntimeError('申请库不可用')
        with closing(connection) as writer, writer:
            pending = writer.execute(
                "SELECT request_id FROM ban_requests WHERE target_user=? AND status='pending'", (target_user,)).fetchone()
            if pending is not None:
                raise RuntimeError(f'该玩家已有待审批的封禁申请（#{pending[0]}）')
            cursor = writer.execute(
                'INSERT INTO ban_requests(requester,target_user,reason,hours,source,source_ref,status,created_at) '
                "VALUES (?,?,?,?,?,?,'pending',?)",
                (current_admin(), target_user, reason, hours, source, None if source_ref is None else str(source_ref),
                 int(time.time())))
        insert_admin_audit(None, target_user, current_admin(), 'ban_request', '提交封禁申请',
                           {'request_id': cursor.lastrowid, 'hours': hours, 'source': source, 'source_ref': source_ref})
        return cursor.lastrowid

    def execute_ban(target_user, reason, hours):
        expires_at = 253402300799 if hours in (None, 0, 'permanent') else int(time.time()) + int(hours) * 3600
        result = official_call('infraction-create', {'userId': target_user, 'infractionType': 'ban', 'reason': reason,
                                                     'expiresAt': expires_at,
                                                     'extra': {'access_type': 'login', 'client_reason': reason, 'total_points': 0}})
        infraction_id = None
        if isinstance(result, dict):
            infraction_id = result.get('id') or result.get('infractionId') or result.get('infraction_id')
        return expires_at, infraction_id

    def audit_moderation(player_id, action, summary, details=None):
        try:
            insert_admin_audit(None, player_id, current_admin(), action, summary, details)
        except sqlite3.Error as error:
            app.logger.warning('消息审核审计写入失败 player=%s action=%s error=%s', player_id, action, error)

    app.jinja_env.finalize = lambda value: '—' if value is None else value

    @app.teardown_appcontext
    def close_db(error):
        connection = g.pop('db', None)
        if connection is not None:
            connection.close()
        audit = g.pop('audit_db', None)
        if audit is not None:
            audit.close()
        archive = g.pop('chat_archive_db', None)
        if archive is not None:
            archive.close()

    def unlock_candidates():
        with open(app.config['ITEM_CATALOG'], encoding='utf-8') as f:
            catalog = json.load(f)
        with open(app.config['MAP_DEFS'], encoding='utf-8') as f:
            map_defs = json.load(f)['get_map_defs']
        with open(app.config['COLLECT_DEFS'], encoding='utf-8') as f:
            collect_defs = json.load(f)
        with open(app.config['UNLOCK_PRESET'], encoding='utf-8') as f:
            preset = json.load(f)
        item_names = [item['name'] for item in catalog if isinstance(item, dict) and item.get('name')]
        wing_names = [item['name'] for item in map_defs if item.get('type') == 'wing_buff' and item.get('name')]
        collect_rows = [(item['name'], item['max_level']) for item in collect_defs
                        if isinstance(item.get('name'), str) and isinstance(item.get('max_level'), int) and item.get('max_level') >= 1]
        world_entries = preset['world_entries']
        map_levels = {
            f"first_loaded_{item['level']}"
            for item in map_defs
            if isinstance(item.get('level'), str) and item['level'] != 'Credits'
        }
        level_flags = [(name, 'level') for name in dict.fromkeys([*preset['level_flags'], *sorted(map_levels)])]
        if not all((item_names, wing_names, collect_rows, world_entries, level_flags)):
            raise ValueError('解锁配置缺少必要数据')
        if any(not isinstance(name, str) or not name or kind not in ('dummy', 'emote', 'ad_spirit')
               for name, kind in world_entries):
            raise ValueError('星盘解锁类型不匹配')
        if any(not isinstance(name, str) or not name or any(marker in name for marker in
               ('XXDepositing', 'Orbit', 'Credits', 'CandleSpaceEnd')) for name, _ in level_flags):
            raise ValueError('关卡进度标记不匹配')
        return {
            'items': item_names,
            'wings': wing_names,
            'collects': collect_rows,
            'world': world_entries + level_flags,
        }

    def progress_options(kind, query):
        if kind not in ('item', 'world', 'collectible'):
            abort(400)
        if not query:
            return []
        needle = query.casefold()
        if kind == 'item':
            with open(app.config['ITEM_CATALOG'], encoding='utf-8') as source:
                catalog = json.load(source)
            rows = [
                {'id': item['name'], 'label': f"{item['name']} · {item.get('type', '物品')} · {item.get('id', '无ID')}", 'max_level': None}
                for item in catalog
                if isinstance(item, dict) and isinstance(item.get('name'), str) and item['name']
                and needle in (item['name'] + str(item.get('type', '')) + str(item.get('id', ''))).casefold()
            ]
        elif kind == 'world':
            candidates = unlock_candidates()['world']
            rows = [
                {'id': name, 'label': f'{name} · {unlock_type}', 'unlock_type': unlock_type, 'max_level': None}
                for name, unlock_type in candidates if needle in name.casefold()
            ]
        else:
            candidates = unlock_candidates()['collects']
            rows = [
                {'id': name, 'label': f'{name} · 最高等级 {max_level}', 'max_level': max_level}
                for name, max_level in candidates if needle in name.casefold()
            ]
        return rows[:50]

    def progress_record_hash(kind, progress_id, row):
        return hashlib.sha256(json.dumps([kind, progress_id, list(row) if row else None], ensure_ascii=False).encode('utf-8')).hexdigest()

    def wing_inventory(connection, user_id):
        rows = connection.execute(
            'SELECT name,collected,deposited,deposit_id,last_conversion,collected_at FROM wing_buffs WHERE user_id=? ORDER BY name',
            (user_id,),
        ).fetchall()
        with open(app.config['MAP_DEFS'], encoding='utf-8') as source:
            definitions = json.load(source)['get_map_defs']
        names = {item['name'] for item in definitions
                 if item.get('type') == 'wing_buff' and isinstance(item.get('name'), str) and item['name']}
        existing = {row[0] for row in rows if row[0]}
        deposited = {row[0] for row in rows if row[2]}
        active = {row[0] for row in rows if row[0] and row[1] and not row[2]}
        available = (names | existing) - deposited
        return {
            'count': len(active),
            'maximum': len(available),
            'hash': hashlib.sha256(json.dumps([user_id, [list(row) for row in rows], sorted(names)]).encode()).hexdigest(),
            'active': active,
            'available': available,
            'existing': existing,
        }

    @app.context_processor
    def inject_csrf():
        def csrf_token():
            if 'csrf_token' not in session:
                session['csrf_token'] = secrets.token_urlsafe(32)
            return session['csrf_token']
        return {'csrf_token': csrf_token, 'ops_forms': OFFICIAL_FORMS, 'ops_choices': choices}

    @app.before_request
    def refresh_account_session():
        if not session.get('authenticated'):
            return None
        account_id = session.get('admin_id')
        if not account_id:
            return None
        connection = admin_accounts_connection()
        row = None
        if connection is not None:
            with closing(connection):
                row = connection.execute(
                    'SELECT account_id, username, role, permissions, enabled FROM admin_accounts WHERE account_id=?',
                    (account_id,)).fetchone()
        if row is None or not row['enabled']:
            session.clear()
            return redirect(url_for('login'))
        session['admin_user'] = row['username']
        session['admin_role'] = row['role']
        session['admin_perms'] = admin_permissions(row['permissions'])
        return None

    @app.before_request
    def enforce_permissions():
        path = request.path
        if path.startswith('/static/') or path in PUBLIC_PATHS:
            return None
        if not session.get('authenticated'):
            return None
        required = required_permission(path)
        if required == 'admins':
            if current_role() != 'admin':
                abort(403)
            return None
        if required is None:
            abort(403)
        if required not in current_permissions():
            abort(403)
        return None

    @app.context_processor
    def inject_permissions():
        allowed = current_permissions() if session.get('authenticated') else set()
        endpoints = {endpoint for endpoint, module in NAV_ENDPOINT_MODULES.items() if module in allowed}
        if session.get('authenticated') and current_role() == 'admin':
            endpoints.update(('online_notice', 'walrus_alert'))
        return {'allowed_modules': allowed, 'allowed_endpoints': endpoints,
                'is_super_admin': current_role() == 'admin'}

    @app.errorhandler(403)
    def forbidden(error):
        if not session.get('authenticated'):
            return redirect(url_for('login'))
        return render_template('forbidden.html', module_path=request.path), 403

    @app.before_request
    def protect_post():
        if request.method == 'POST' and request.path not in ('/vote', '/admin/cinema/upload'):
            expected = session.get('csrf_token', '')
            received = request.form.get('csrf_token', '')
            if not expected or not hmac.compare_digest(expected, received):
                abort(400)

    @app.after_request
    def security_headers(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        return response

    @app.template_filter('date_time')
    def date_time(value):
        if value is None or value == '':
            return '暂无'
        try:
            value = int(value)
            if value > 100_000_000_000:
                value //= 1000
            return datetime.fromtimestamp(value).strftime('%Y-%m-%d %H:%M:%S')
        except (ValueError, TypeError, OverflowError, OSError):
            return '暂无'

    @app.template_filter('human_bytes')
    def human_bytes(value):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return '不可用'
        if value < 1024:
            return f'{int(value)} B'
        units = ('KB', 'MB', 'GB', 'TB')
        index = -1
        while value >= 1024 and index < len(units) - 1:
            value /= 1024
            index += 1
        return f'{value:.1f} {units[index]}'

    @app.template_filter('human_rate')
    def human_rate(value):
        text = human_bytes(value)
        return text if text == '不可用' else f'{text}/s'

    @app.template_filter('duration')
    def duration(value):
        try:
            seconds = max(0, int(float(value)))
        except (TypeError, ValueError):
            return '不可用'
        days, seconds = divmod(seconds, 86400)
        hours, seconds = divmod(seconds, 3600)
        minutes, seconds = divmod(seconds, 60)
        parts = []
        if days: parts.append(f'{days} 天')
        if hours: parts.append(f'{hours} 小时')
        if minutes: parts.append(f'{minutes} 分')
        parts.append(f'{seconds} 秒')
        return ' '.join(parts)

    @app.errorhandler(sqlite3.Error)
    def database_error(error):
        app.logger.error('数据库操作失败: %s path=%s detail=%s', type(error).__name__, request.path, error)
        return '数据库暂时不可用，请稍后重试。', 503

    def login_required(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get('authenticated'):
                return redirect(url_for('login'))
            return view(*args, **kwargs)
        return wrapped

    @app.route('/')
    def index():
        return redirect(url_for('dashboard'))

    @app.route('/admin/login', methods=['GET', 'POST'])
    def login():
        if session.get('authenticated'):
            return redirect(url_for('dashboard'))
        if request.method == 'POST':
            now = time.monotonic()
            address = request.remote_addr or 'unknown'
            with attempts_lock:
                for key in list(attempts):
                    while attempts[key] and attempts[key][0] <= now - 300:
                        attempts[key].popleft()
                    if not attempts[key]:
                        del attempts[key]
                if len(attempts) >= 1000 and address not in attempts:
                    abort(429)
                history = attempts.setdefault(address, deque())
                if len(history) >= 5:
                    abort(429)
                history.append(now)
            username = request.form.get('username', '').strip()[:64]
            password = request.form.get('password', '')
            account = None
            connection = admin_accounts_connection()
            if connection is not None:
                with closing(connection):
                    account = connection.execute(
                        'SELECT account_id, username, password_hash, role, permissions, enabled FROM admin_accounts WHERE username=?',
                        (username,)).fetchone()
            if account is not None:
                if account['enabled'] and check_password_hash(account['password_hash'], password):
                    with attempts_lock:
                        attempts.pop(address, None)
                    session.clear()
                    session['authenticated'] = True
                    session['admin_id'] = account['account_id']
                    session['admin_user'] = account['username']
                    session['admin_role'] = account['role']
                    session['admin_perms'] = admin_permissions(account['permissions'])
                    session.permanent = True
                    writer = admin_accounts_connection(write=True)
                    if writer is not None:
                        with closing(writer) as writer_conn, writer_conn:
                            writer_conn.execute('UPDATE admin_accounts SET last_login_at=? WHERE account_id=?',
                                                (int(time.time()), account['account_id']))
                    return redirect(url_for('dashboard'))
            elif (hmac.compare_digest(username.encode('utf-8'), app.config['ADMIN_USER'].encode('utf-8'))
                  and check_password_hash(app.config['PASSWORD_HASH'], password)):
                with attempts_lock:
                    attempts.pop(address, None)
                session.clear()
                session['authenticated'] = True
                session['admin_id'] = 0
                session['admin_user'] = app.config['ADMIN_USER']
                session['admin_role'] = 'admin'
                session['admin_perms'] = list(ADMIN_PERMISSIONS)
                session.permanent = True
                return redirect(url_for('dashboard'))
            flash('用户名或密码错误。', 'error')
        return render_template('login.html')

    @app.post('/admin/logout')
    @login_required
    def logout():
        session.clear()
        return redirect(url_for('login'))

    def overview_payload():
        connection = db()
        online_since = int(time.time()) - ONLINE_WINDOW_SECONDS
        user_count = connection.execute('SELECT COUNT(*) FROM users').fetchone()[0]
        recent_users = [dict(row) for row in connection.execute(
            'SELECT u.user_id, u.username, u.last_login, '
            'CASE WHEN p.is_online = 1 AND p.last_seen >= ? THEN 1 ELSE 0 END AS is_online '
            'FROM users u LEFT JOIN player_status p ON p.user_id=u.user_id '
            'ORDER BY COALESCE(u.last_login, 0) DESC LIMIT 5',
            (online_since,),
        ).fetchall()]
        online_count = None
        try:
            online_data = official_call('online')
            value = online_data.get('count') if isinstance(online_data, dict) else None
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise RuntimeError('官方在线人数格式无效')
            online_count = value
            official_ok = True
        except (RuntimeError, TypeError, ValueError):
            official_ok = False
        stat = os.stat(app.config['DATABASE'])
        summary = {
            'user_count': user_count,
            'online_count': online_count,
            'db_size': f'{stat.st_size / 1024 / 1024:.1f} MB',
            'last_update': int(stat.st_mtime),
        }
        _, maintenance = maintenance_config()
        snapshot = monitor.snapshot()
        qwd = snapshot.get('qwd') or {}
        rooms = qwd.get('rooms') or []
        # 跨服务器节点：主 QWD 统一调度，按服务器聚合
        node_snapshot = qwd_nodes_snapshot()
        node_summary = node_snapshot.get('summary') or {}
        if node_snapshot.get('available'):
            qwd_rooms = node_summary.get('rooms', len(rooms))
            qwd_healthy = node_summary.get('healthy')
            qwd_nodes = node_summary.get('nodes')
            qwd_servers = node_snapshot.get('servers') or []
        else:
            qwd_rooms = len(rooms)
            qwd_healthy = qwd.get('healthy')
            qwd_nodes = qwd.get('nodes')
            qwd_servers = []
        return {
            'summary': summary,
            'recent_users': recent_users,
            'maintenance_mode': maintenance['maintenance_mode'],
            'maintenance_msg': maintenance['maintenance_msg'],
            'official_ok': official_ok,
            'qwd_rooms': qwd_rooms,
            'qwd_healthy': qwd_healthy,
            'qwd_nodes': qwd_nodes,
            'qwd_servers': qwd_servers,
            'online_source': '实时在线',
            'monitor': snapshot,
        }

    def maintenance_config():
        path = Path(app.config['BUILD_VERSION_FILE'])
        try:
            config = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            app.logger.exception('读取客户端维护模式配置失败')
            abort(503)
        if not isinstance(config, dict) or not isinstance(config.get('maintenance_mode'), bool) or not isinstance(config.get('maintenance_msg'), str):
            app.logger.error('客户端维护模式配置格式无效')
            abort(503)
        return path, config

    def write_maintenance_config(path, config):
        payload = json.dumps(config, ensure_ascii=False, indent=2).encode('utf-8') + b'\n'
        original = path.read_bytes()
        backup = path.with_name(path.name + '.backup.' + uuid.uuid4().hex)
        fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'wb') as output:
            output.write(original)
            output.flush()
            os.fsync(output.fileno())
        fd, temporary = tempfile.mkstemp(prefix='.build-version-', dir=path.parent)
        try:
            os.fchmod(fd, path.stat().st_mode & 0o777)
            with os.fdopen(fd, 'wb') as output:
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
            directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return original, backup

    @app.route('/admin/service/<name>/restart', methods=['GET', 'POST'])
    @login_required
    def restart_service(name):
        if name not in {service[0] for service in SERVICES}:
            abort(404)
        if request.method == 'GET':
            return render_template('restart.html', name=name)
        try:
            result = subprocess.run(['systemctl', 'restart', name], capture_output=True, timeout=30)
            check = subprocess.run(['systemctl', 'is-active', '--quiet', name], capture_output=True, timeout=5) if result.returncode == 0 else None
            if check is not None and check.returncode == 0:
                app.logger.info('管理员重启服务 %s 成功', name)
                flash('服务已重启并处于运行状态。', 'success')
            else:
                app.logger.error('管理员重启服务 %s 失败', name)
                flash('服务重启失败，请检查服务日志。', 'error')
        except (OSError, subprocess.TimeoutExpired):
            app.logger.exception('管理员重启服务 %s 出错', name)
            flash('服务重启请求出错或超时，请检查服务状态。', 'error')
        return redirect(url_for('dashboard'))

    @app.get('/admin/')
    @login_required
    def dashboard():
        payload = overview_payload()
        return render_template('overview.html', **payload, monitor_snapshot=payload['monitor'])

    @app.get('/admin/api/overview')
    @login_required
    def overview_data():
        payload = overview_payload()
        return jsonify({
            'summary': payload['summary'],
            'official_ok': payload['official_ok'],
            'qwd_rooms': payload['qwd_rooms'],
            'qwd_healthy': payload['qwd_healthy'],
            'qwd_nodes': payload['qwd_nodes'],
            'qwd_servers': payload['qwd_servers'],
            'online_source': payload['online_source'],
            'monitor': payload['monitor'],
        })

    @app.get('/admin/monitor')
    @login_required
    def monitor_page():
        return render_template('monitor.html', monitor_snapshot=monitor.snapshot())

    @app.get('/admin/api/monitor')
    @login_required
    def monitor_data():
        return jsonify(monitor.snapshot())

    @app.get('/admin/nodes')
    @login_required
    def nodes_page():
        snapshot = qwd_nodes_snapshot()
        return render_template('nodes.html',
                               servers=snapshot.get('servers') or [],
                               nodes_summary=snapshot.get('summary') or {},
                               allocation=snapshot.get('allocation') or {},
                               nodes_error=snapshot.get('error'))

    @app.get('/admin/api/nodes')
    @login_required
    def nodes_data():
        return jsonify(qwd_nodes_snapshot())

    @app.post('/admin/api/nodes/merge')
    @login_required
    def nodes_merge():
        source_room_id = request.form.get('source_room_id', '').strip()
        target_room_id = request.form.get('target_room_id', '').strip()
        if not source_room_id or not target_room_id:
            return jsonify({'ok': False, 'error': '请选择源房间和目标房间'}), 400
        if len(source_room_id) > 128 or len(target_room_id) > 128:
            return jsonify({'ok': False, 'error': '房间 ID 过长'}), 400
        if source_room_id == target_room_id:
            return jsonify({'ok': False, 'error': '源房间和目标房间不能相同'}), 400
        snapshot = qwd_nodes_snapshot()
        if not snapshot.get('available'):
            return jsonify({'ok': False, 'error': snapshot.get('error') or 'QWD 不可用'}), 502
        rooms = {}
        for node in snapshot.get('nodes') or []:
            for room in node.get('rooms') or []:
                rooms[room.get('room_id')] = (node, room)
        source = rooms.get(source_room_id)
        target = rooms.get(target_room_id)
        if source is None or target is None:
            return jsonify({'ok': False, 'error': '房间不存在或已销毁，请刷新后重试'}), 404
        source_node, source_room = source
        target_node, target_room = target
        if source_room.get('draining') or target_room.get('draining'):
            return jsonify({'ok': False, 'error': '排空中的房间不能作为合并源或目标'}), 409
        if source_room.get('player_count', 0) <= 0:
            return jsonify({'ok': False, 'error': '源房间没有玩家'}), 409
        player_ids = [player.get('player_id') for player in source_room.get('players') or []
                      if player.get('player_id')]
        if len(player_ids) != source_room.get('player_count'):
            return jsonify({'ok': False, 'error': '玩家列表不完整，暂不执行合并，请稍后刷新重试'}), 409
        capacity = target_room.get('capacity')
        target_count = target_room.get('player_count', 0)
        if isinstance(capacity, int) and not isinstance(capacity, bool) and target_count + len(player_ids) > capacity:
            return jsonify({'ok': False,
                            'error': f'目标房间容量不足：{target_count}/{capacity}，需要再容纳 {len(player_ids)} 人'}), 409
        payload = {
            'sourceRoomId': source_room_id,
            'targetRoomId': target_room_id,
            'playerIds': player_ids,
            'reason': 'admin console force merge',
        }
        try:
            status, result = qwd_debug_call('/debug/move', payload=payload, timeout=20)
        except (OSError, http.client.HTTPException) as error:
            return jsonify({'ok': False, 'error': f'QWD 连接失败: {error}'}), 502
        if status != 200:
            message = f'QWD HTTP {status}'
            data = result.get('data') if isinstance(result, dict) else None
            if isinstance(data, dict) and isinstance(data.get('message'), str):
                message = data['message']
            return jsonify({'ok': False, 'error': message}), 502
        code = result.get('code') if isinstance(result, dict) else None
        if code not in (0, None):
            data = result.get('data') if isinstance(result, dict) else None
            message = data.get('message') if isinstance(data, dict) else None
            return jsonify({'ok': False, 'error': message or f'QWD 拒绝合并（code={code}）'}), 409
        app.logger.info('QWD force merge %s -> %s players=%s node=%s', source_room_id,
                        target_room_id, len(player_ids), source_node.get('node_label'))
        return jsonify({'ok': True, 'moved': len(player_ids),
                        'source_room_id': source_room_id,
                        'target_room_id': target_room_id,
                        'target_node_id': target_node.get('node_id')})

    @app.post('/admin/api/nodes/allocation')
    @login_required
    def nodes_allocation():
        mode = request.form.get('mode', '').strip()
        if mode not in ('auto', 'main', 'sub'):
            return jsonify({'ok': False, 'error': '无效的分配模式'}), 400
        try:
            status, result = qwd_debug_call('/debug/allocation', payload={'mode': mode}, timeout=25)
        except (OSError, http.client.HTTPException) as error:
            return jsonify({'ok': False, 'error': f'QWD 连接失败: {error}'}), 502
        if status != 200 or not isinstance(result, dict):
            message = 'QWD 未授权' if status == 401 else f'QWD HTTP {status}'
            data = result.get('data') if isinstance(result, dict) else None
            if isinstance(data, dict) and isinstance(data.get('message'), str):
                message = data['message']
            return jsonify({'ok': False, 'error': message}), 502
        code = result.get('code')
        if code not in (0, None):
            data = result.get('data') if isinstance(result.get('data'), dict) else {}
            return jsonify({'ok': False, 'error': data.get('message') or f'QWD 拒绝切换分配模式（code={code}）'}), 409
        data = result.get('data') if isinstance(result.get('data'), dict) else {}
        allocation = {'available': True, 'mode': data.get('mode', mode),
                      'main_host': data.get('mainHost', '47.109.156.100'),
                      'sub_host': data.get('subHost', '211.101.233.77'),
                      'target_host': data.get('targetHost')}
        app.logger.info('QWD allocation mode -> %s reassigned=%s', mode, data.get('reassigned'))
        return jsonify({'ok': True, 'allocation': allocation, 'reassigned': data.get('reassigned')})

    @app.get('/admin/trends')
    @login_required
    def trends_page():
        return render_template('trends.html')

    @app.get('/admin/api/trends')
    @login_required
    def trends_data():
        ranges = {'24h': 24 * 3600, '7d': 7 * 86400, '30d': 30 * 86400}
        selected = request.args.get('range', '24h')
        if selected not in ranges:
            abort(400)
        now = int(time.time())
        trend_path = Path(app.config['TREND_DATABASE']).resolve()
        with closing(sqlite3.connect(trend_path, timeout=3)) as trend_db:
            trend_db.row_factory = sqlite3.Row
            rows = trend_db.execute(
                'SELECT sample_at,user_count,online_count,candles_total,wax_total,season_candle_total,prestige_total '
                'FROM admin_metric_samples WHERE sample_at>=? AND sample_at<=? ORDER BY sample_at',
                (now - ranges[selected], now),
            ).fetchall()
        return jsonify({'range': selected, 'sample_interval_seconds': 300,
                        'points': [dict(row) for row in rows]})

    @app.post('/admin/maintenance')
    @login_required
    def maintenance():
        enabled = request.form.get('enabled') == '1'
        message = request.form.get('message', '').replace('\r\n', '\n').replace('\r', '\n').strip()
        if len(message) > 512 or any(ord(char) < 32 and char not in '\n\t' for char in message):
            flash('维护提示最多 512 个字符，且仅允许换行与制表符作为控制字符。', 'error')
            return redirect(url_for('dashboard'))
        path, current = maintenance_config()
        updated = dict(current)
        updated['maintenance_mode'] = enabled
        updated['maintenance_msg'] = message
        if updated == current:
            flash('维护模式配置没有变化。', 'info')
            return redirect(url_for('dashboard'))
        lock_path = path.with_name(path.name + '.lock')
        try:
            with open(lock_path, 'a', encoding='utf-8') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                current = json.loads(path.read_text(encoding='utf-8'))
                if not isinstance(current, dict) or not isinstance(current.get('maintenance_mode'), bool) or not isinstance(current.get('maintenance_msg'), str):
                    raise ValueError('维护模式配置格式无效')
                updated = dict(current)
                updated['maintenance_mode'] = enabled
                updated['maintenance_msg'] = message
                if updated == current:
                    flash('维护模式配置没有变化。', 'info')
                    return redirect(url_for('dashboard'))
                original, backup = write_maintenance_config(path, updated)
                result = subprocess.run(['systemctl', 'restart', 'sky-xysky'], capture_output=True, timeout=30)
                check = subprocess.run(['systemctl', 'is-active', '--quiet', 'sky-xysky'], capture_output=True, timeout=5) if result.returncode == 0 else None
                if check is None or check.returncode != 0:
                    fd, temporary = tempfile.mkstemp(prefix='.build-version-rollback-', dir=path.parent)
                    try:
                        os.fchmod(fd, path.stat().st_mode & 0o777)
                        with os.fdopen(fd, 'wb') as output:
                            output.write(original)
                            output.flush()
                            os.fsync(output.fileno())
                        os.replace(temporary, path)
                    finally:
                        if os.path.exists(temporary):
                            os.unlink(temporary)
                    subprocess.run(['systemctl', 'restart', 'sky-xysky'], capture_output=True, timeout=30)
                    raise RuntimeError('账号服务重启失败，维护模式配置已恢复。')
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
            app.logger.exception('更新客户端维护模式失败')
            flash('维护模式保存失败，客户端状态未改变。', 'error')
            return redirect(url_for('dashboard'))
        app.logger.info('管理员更新客户端维护模式 enabled=%s backup=%s', enabled, backup.name)
        flash('维护模式已启用；客户端下次检查版本时会进入维护提示。' if enabled else '维护模式已关闭；客户端下次检查版本时可继续进入游戏。', 'success')
        return redirect(url_for('dashboard'))

    @app.get('/admin/users')
    @login_required
    def users():
        search = request.args.get('search', '').strip()[:120]
        try:
            page = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page = 1
        escaped = search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        pattern = f'%{escaped}%'
        where = "WHERE u.user_id LIKE ? ESCAPE '\\' OR COALESCE(u.username, '') LIKE ? ESCAPE '\\'"
        connection = db()
        online_since = int(time.time()) - ONLINE_WINDOW_SECONDS
        total = connection.execute(f'SELECT COUNT(*) FROM users u {where}', (pattern, pattern)).fetchone()[0]
        pages = max(1, math.ceil(total / PAGE_SIZE))
        page = min(page, pages)
        rows = connection.execute(
            'SELECT u.user_id, u.username, u.client_version, u.last_login, '
            'CASE WHEN p.is_online = 1 AND p.last_seen >= ? THEN 1 ELSE 0 END AS is_online, '
            'p.level_id, p.last_seen, c.candles, c.hearts, c.wax '
            'FROM users u LEFT JOIN player_status p ON p.user_id=u.user_id '
            'LEFT JOIN currency c ON c.user_id=u.user_id '
            f'{where} ORDER BY COALESCE(u.last_login, 0) DESC LIMIT ? OFFSET ?',
            (online_since, pattern, pattern, PAGE_SIZE, (page - 1) * PAGE_SIZE),
        ).fetchall()
        return render_template('users.html', users=rows, search=search, page=page, pages=pages, total=total)

    @app.get('/admin/user/<user_id>')
    @login_required
    def user_detail(user_id):
        if len(user_id) > 128:
            abort(404)
        connection = db()
        online_since = int(time.time()) - ONLINE_WINDOW_SECONDS
        user = connection.execute(
            'SELECT u.user_id, u.username, u.email, u.device_name, u.client_version, '
            'u.created_at, u.last_login, '
            'CASE WHEN p.is_online = 1 AND p.last_seen >= ? THEN 1 ELSE 0 END AS is_online, '
            'p.level_id, p.last_seen, c.candles, c.hearts, c.wax, c.season_candle, c.prestige '
            'FROM users u LEFT JOIN player_status p ON p.user_id=u.user_id '
            'LEFT JOIN currency c ON c.user_id=u.user_id WHERE u.user_id=?',
            (online_since, user_id),
        ).fetchone()
        if user is None:
            abort(404)
        wings = wing_inventory(connection, user_id)
        progress_kind = request.args.get('progress_kind', 'item')
        progress_query = request.args.get('progress_query', '').strip()[:120]
        progress_results = []
        try:
            progress_options_list = progress_options(progress_kind, progress_query)
            if progress_options_list:
                table = {'item': 'item_unlocks', 'world': 'world_unlocks', 'collectible': 'collectibles'}[progress_kind]
                key = 'unlock_id' if progress_kind != 'collectible' else 'collectible_id'
                columns = {
                    'item': 'unlock_type,source,ack',
                    'world': 'unlock_type,source,ack',
                    'collectible': 'used,carrying,level,permanent_level',
                }[progress_kind]
                current_rows = {
                    row[0]: row[1:]
                    for row in connection.execute(f'SELECT {key},{columns} FROM {table} WHERE user_id=?', (user_id,)).fetchall()
                }
                for item in progress_options_list:
                    row = current_rows.get(item['id'])
                    item.update(
                        current_row=row,
                        record_hash=progress_record_hash(progress_kind, item['id'], row),
                        unlocked=bool(row) if progress_kind != 'collectible' else False,
                    )
                    if progress_kind == 'collectible':
                        item['level'] = row[2] if row else 0
                        item['permanent_level'] = row[3] if row else 0
                    progress_results.append(item)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            app.logger.exception('读取玩家进度选项失败 user_id=%s', user_id)
            progress_results = []
            flash('进度目录暂时不可用，请检查服务数据文件。', 'error')
        counts = {}
        for key, table in (('unlock_count', 'item_unlocks'), ('collectible_count', 'collectibles'),
                           ('wing_count', 'wing_buffs'), ('friend_count', 'friendships')):
            counts[key] = connection.execute(f'SELECT COUNT(*) FROM {table} WHERE user_id=?', (user_id,)).fetchone()[0]
        infractions = connection.execute(
            "SELECT id, reason, created_at, expires_at FROM infractions WHERE user_id=? "
            "AND access_type='login' AND status='active' AND (expires_at IS NULL OR expires_at>?) ORDER BY created_at DESC",
            (user_id, int(time.time())),
        ).fetchall()
        friends = connection.execute(
            'SELECT f.friend_id, COALESCE(u.username, f.friend_id) AS username, f.custom_name, f.relationship_level, '
            'f.abilities, f.hints, f.given, f.recvd, f.soft_deleted, f.blocked, f.created_at, '
            '(SELECT COUNT(*) FROM free_gifts g WHERE (g.from_user_id=f.user_id AND g.to_user_id=f.friend_id) '
            'OR (g.from_user_id=f.friend_id AND g.to_user_id=f.user_id)) AS gift_count '
            'FROM friendships f LEFT JOIN users u ON u.user_id=f.friend_id WHERE f.user_id=? '
            'ORDER BY f.soft_deleted, f.blocked, f.created_at DESC',
            (user_id,),
        ).fetchall()
        devices = connection.execute(
            'SELECT device_id, device_name, platform, os_version, install_source, created_at FROM devices '
            'WHERE user_id=? ORDER BY created_at DESC',
            (user_id,),
        ).fetchall()
        sessions = connection.execute(
            'SELECT s.session_id, s.device_id, s.created_at, s.expires_at, d.device_name, d.platform '
            'FROM sessions s LEFT JOIN devices d ON d.device_id=s.device_id WHERE s.user_id=? ORDER BY s.created_at DESC',
            (user_id,),
        ).fetchall()
        outfit_row = connection.execute('SELECT outfit_data FROM outfits WHERE user_id=?', (user_id,)).fetchone()
        outfit_raw = outfit_row['outfit_data'] if outfit_row else None
        try:
            outfit = json.loads(outfit_raw) if outfit_raw else None
        except (ValueError, TypeError):
            outfit = None
        slots = ('body', 'wing', 'hair', 'mask', 'neck', 'feet', 'horn', 'face', 'prop', 'hat')
        if not isinstance(outfit, dict) or not all(isinstance(outfit.get(slot), dict) and isinstance(outfit[slot].get('id'), int) for slot in slots):
            outfit = None
        outfit_hash = hashlib.sha256(outfit_raw.encode('utf-8')).hexdigest() if outfit else None
        outfit_height = outfit.get('height') if isinstance(outfit, dict) else None
        height_hash = hashlib.sha256(outfit_raw.encode('utf-8')).hexdigest() if outfit_raw else None
        outfit_scale = outfit.get('scale') if isinstance(outfit, dict) else None
        scale_hash = hashlib.sha256(outfit_raw.encode('utf-8')).hexdigest() if outfit_raw else None
        audit_labels = {
            'currency': '货币修改', 'item_grant': '物品发放', 'progress': '进度修改',
            'unlock_all': '一键补齐进度', 'outfit': '装扮修改', 'height': '身高修改', 'scale': '体型修改',
            'wings': '光翼修改', 'friendship': '好友关系', 'session_revoke': '会话失效',
            'ban': '登录限制', 'unban': '解除限制', 'mail': '邮件发放', 'magic': '魔法发放',
            'moderation': '内容审核',
        }
        audit_type = request.args.get('audit_type', '')
        if audit_type and audit_type not in audit_labels:
            abort(400)
        try:
            audit_page = max(1, int(request.args.get('audit_page', '1')))
        except ValueError:
            audit_page = 1
        audit_where = 'WHERE user_id=?' + (' AND action=?' if audit_type else '')
        audit_params = (user_id, audit_type) if audit_type else (user_id,)
        audit = audit_db()
        audit_count = audit.execute('SELECT COUNT(*) FROM admin_audit_events ' + audit_where, audit_params).fetchone()[0]
        audit_pages = max(1, math.ceil(audit_count / 50))
        audit_page = min(audit_page, audit_pages)
        audit_rows = audit.execute(
            'SELECT event_id,actor,action,summary,details_json,created_at FROM admin_audit_events '
            + audit_where + ' ORDER BY created_at DESC,event_id DESC LIMIT 50 OFFSET ?',
            (*audit_params, (audit_page - 1) * 50),
        ).fetchall()
        timeline = []
        for row in audit_rows:
            event = dict(row)
            try:
                event['details'] = json.loads(event.pop('details_json'))
            except (ValueError, TypeError):
                event['details'] = {}
            timeline.append(event)
        return render_template('user.html', user=user, counts=counts, infractions=infractions, friends=friends, devices=devices,
                               behavior=behavior_summaries([user_id]).get(user_id, {}),
                               behavior_category_labels=BEHAVIOR_CATEGORY_LABELS,
                               behavior_level_labels=MODERATION_SEVERITY_LABELS,
                               sessions=sessions, outfit=outfit, outfit_hash=outfit_hash, outfit_slots=slots, wings=wings,
                               timeline=timeline, audit_types=tuple(audit_labels), audit_labels=audit_labels, audit_type=audit_type,
                               audit_page=audit_page, audit_pages=audit_pages, audit_count=audit_count,
                               outfit_height=outfit_height, height_hash=height_hash,
                               outfit_scale=outfit_scale, scale_hash=scale_hash,
                               progress_kind=progress_kind, progress_query=progress_query, progress_results=progress_results)

    @app.post('/admin/user/<user_id>/progress')
    @login_required
    def update_user_progress(user_id):
        if len(user_id) > 128:
            abort(404)
        kind = request.form.get('progress_kind', '')
        progress_id = request.form.get('progress_id', '').strip()
        action = request.form.get('action', '')
        expected_hash = request.form.get('progress_hash', '')
        if len(progress_id) > 256 or not progress_id or re.fullmatch(r'[0-9a-f]{64}', expected_hash) is None:
            abort(400)
        if kind not in ('item', 'world', 'collectible'):
            abort(400)
        try:
            options = {item['id']: item for item in progress_options(kind, progress_id)}
            option = options.get(progress_id)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            app.logger.exception('读取进度目录失败')
            abort(503)
        if option is None or action not in ('unlock', 'remove', 'save_collectible'):
            abort(400)
        if (kind == 'collectible') != (action == 'save_collectible'):
            abort(400)
        if kind != 'collectible' and action == 'save_collectible':
            abort(400)
        if kind == 'collectible':
            try:
                level = int(request.form['level'])
                permanent_level = int(request.form['permanent_level'])
            except (KeyError, ValueError):
                abort(400)
            maximum = option['max_level']
            if not 0 <= level <= maximum or not 0 <= permanent_level <= maximum:
                abort(400)
        table, key, columns = {
            'item': ('item_unlocks', 'unlock_id', 'unlock_type,source,ack'),
            'world': ('world_unlocks', 'unlock_id', 'unlock_type,source,ack'),
            'collectible': ('collectibles', 'collectible_id', 'used,carrying,level,permanent_level'),
        }[kind]
        row = db().execute(f'SELECT {columns} FROM {table} WHERE user_id=? AND {key}=?', (user_id, progress_id)).fetchone()
        if not hmac.compare_digest(progress_record_hash(kind, progress_id, row), expected_hash):
            flash('玩家进度已发生变化，请刷新后重试。', 'error')
            return redirect(url_for('user_detail', user_id=user_id, progress_kind=kind, progress_query=progress_id))
        try:
            result = official_call('progress-operation', {
                'userId': user_id, 'kind': kind, 'progressId': progress_id, 'action': action,
                'unlockType': option.get('unlock_type') if kind == 'world' else None,
                'level': level if kind == 'collectible' else None,
                'permanentLevel': permanent_level if kind == 'collectible' else None,
            })
            insert_admin_audit(None, user_id, current_admin(), 'progress', '修改玩家进度',
                               {'kind': kind, 'progress_id': progress_id, 'action': action,
                                'level': level if kind == 'collectible' else None,
                                'permanent_level': permanent_level if kind == 'collectible' else None})
        except (OSError, sqlite3.Error, RuntimeError) as error:
            app.logger.exception('管理员修改玩家进度失败 user_id=%s kind=%s', user_id, kind)
            flash(f'进度保存失败：{error}', 'error')
            return redirect(url_for('user_detail', user_id=user_id, progress_kind=kind, progress_query=progress_id))
        changed = bool(result.get('changed', True)) if isinstance(result, dict) else True
        app.logger.info('管理员通过官方接口修改玩家进度 user_id=%s kind=%s progress_id=%s action=%s',
                        user_id, kind, progress_id, action)
        flash('收藏品等级已保存。' if kind == 'collectible' else ('进度项已添加。' if action == 'unlock' and changed else '进度项已移除。' if changed else '玩家进度没有变化。'), 'success')
        return redirect(url_for('user_detail', user_id=user_id, progress_kind=kind, progress_query=progress_id))

    @app.post('/admin/user/<user_id>/height')
    @login_required
    def update_height(user_id):
        if len(user_id) > 128:
            abort(404)
        try:
            raw_height = request.form['height'].strip()
            if len(raw_height) > 64:
                abort(400)
            height = float(raw_height)
        except (KeyError, ValueError):
            abort(400)
        if not math.isfinite(height):
            abort(400)
        expected_hash = request.form.get('height_hash', '')
        if re.fullmatch(r'[0-9a-f]{64}', expected_hash) is None:
            abort(400)
        try:
            official_call('height-set', {'userId': user_id, 'height': height, 'expectedHash': expected_hash})
        except RuntimeError as error:
            app.logger.warning('管理员通过官方接口更新身高失败 user_id=%s error=%s', user_id, error)
            flash(f'身高保存失败：{error}', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        app.logger.info('管理员通过官方接口更新玩家身高 user_id=%s height=%s', user_id, height)
        flash('身高已保存；请重新登录游戏查看。', 'success')
        return redirect(url_for('user_detail', user_id=user_id))

    @app.post('/admin/user/<user_id>/scale')
    @login_required
    def update_scale(user_id):
        if len(user_id) > 128:
            abort(404)
        try:
            raw_scale = request.form['scale'].strip()
            if len(raw_scale) > 64:
                abort(400)
            scale = float(raw_scale)
        except (KeyError, ValueError):
            abort(400)
        if not math.isfinite(scale) or not -0.09 <= scale <= 0.09:
            abort(400)
        expected_hash = request.form.get('scale_hash', '')
        if re.fullmatch(r'[0-9a-f]{64}', expected_hash) is None:
            abort(400)
        try:
            data = official_call('player-data', {'userId': user_id})
            raw_outfit = (data or {}).get('outfit') or {}
            outfit_raw = raw_outfit.get('outfit_data', raw_outfit.get('outfitData')) if isinstance(raw_outfit, dict) else None
            outfit = json.loads(outfit_raw) if isinstance(outfit_raw, str) else outfit_raw
            if not isinstance(outfit, dict):
                abort(404)
            outfit['scale'] = scale
            outfit['refreshversion'] = int(outfit.get('refreshversion', 0)) + 1
            official_call('outfit-save', {'userId': user_id, 'outfit': outfit})
        except (RuntimeError, ValueError, TypeError) as error:
            app.logger.warning('管理员通过官方接口更新体型失败 user_id=%s error=%s', user_id, error)
            flash(f'体型保存失败：{error}', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        app.logger.info('管理员通过官方接口更新玩家体型 user_id=%s scale=%s', user_id, scale)
        flash('体型值已保存；请重新登录游戏查看效果。', 'success')
        return redirect(url_for('user_detail', user_id=user_id))

    @app.post('/admin/user/<user_id>/friend/<friend_id>')
    @login_required
    def update_friend_relationship(user_id, friend_id):
        action = request.form.get('action')
        updates = {
            'block': ('blocked', 1, '已屏蔽好友关系。'),
            'unblock': ('blocked', 0, '已解除好友屏蔽。'),
            'remove': ('soft_deleted', 1, '已移除好友关系。'),
            'restore': ('soft_deleted', 0, '已恢复好友关系。'),
        }
        if len(user_id) > 128 or len(friend_id) > 128 or user_id == friend_id or action not in updates:
            abort(400)
        operations = {
            'block': ('block', {'blocked': True}),
            'unblock': ('block', {'blocked': False}),
            'remove': ('delete', {}),
            'restore': ('restore', {}),
        }
        operation, extra = operations[action]
        message = updates[action][2]
        try:
            official_call('friend-operation', {'userId': user_id, 'friendId': friend_id,
                                               'action': operation, **extra})
        except RuntimeError as error:
            app.logger.warning('管理员通过官方接口更新好友关系失败 user_id=%s action=%s error=%s', user_id, action, error)
            flash(f'好友关系保存失败：{error}', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        app.logger.info('管理员通过官方接口更新好友关系 user_id=%s action=%s', user_id, action)
        flash(message, 'success')
        return redirect(url_for('user_detail', user_id=user_id))

    @app.post('/admin/user/<user_id>/session/<session_id>/revoke')
    @login_required
    def revoke_session(user_id, session_id):
        if len(user_id) > 128 or len(session_id) > 128:
            abort(404)
        if xysky_service_active():
            flash('单会话失效需要停机维护；可改用“失效全部会话”。', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        path = quote(str(Path(app.config['DATABASE']).resolve()), safe='/')
        with closing(sqlite3.connect(f'file:{path}?mode=rw', uri=True, timeout=3)) as writer, writer:
            writer.execute('BEGIN IMMEDIATE')
            changed = writer.execute('DELETE FROM sessions WHERE user_id=? AND session_id=?', (user_id, session_id)).rowcount
            if changed:
                insert_admin_audit(writer, user_id, current_admin(), 'session_revoke', '失效玩家会话')
        if not changed:
            abort(404)
        app.logger.info('管理员失效玩家会话 user_id=%s', user_id)
        flash('会话已失效，玩家下次请求需要重新登录。', 'success')
        return redirect(url_for('user_detail', user_id=user_id))

    @app.post('/admin/user/<user_id>/sessions/revoke')
    @login_required
    def revoke_all_sessions(user_id):
        if len(user_id) > 128:
            abort(404)
        try:
            official_call('session-revoke-all', {'userId': user_id})
            insert_admin_audit(None, user_id, current_admin(), 'session_revoke', '失效全部玩家会话')
        except (OSError, sqlite3.Error, RuntimeError) as error:
            app.logger.warning('管理员通过官方接口失效全部玩家会话失败 user_id=%s error=%s', user_id, error)
            flash(f'会话失效失败：{error}', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        app.logger.info('管理员通过官方接口失效全部玩家会话 user_id=%s', user_id)
        flash('已失效全部会话。', 'success')
        return redirect(url_for('user_detail', user_id=user_id))

    def season_reload_markers():
        try:
            data = json.loads(Path(app.config['SEASON_RELOAD_STATE']).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def season_reload_mtime(markers, name):
        try:
            return float(markers.get(name, 0))
        except (TypeError, ValueError):
            return 0

    def record_season_reload(name, mtime):
        markers = season_reload_markers()
        markers[name] = mtime
        state_path = Path(app.config['SEASON_RELOAD_STATE'])
        try:
            state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(prefix='.season-reload-', dir=state_path.parent)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as output:
                    json.dump(markers, output, ensure_ascii=False)
                    output.flush()
                    os.fsync(output.fileno())
                os.chmod(temp, 0o600)
                os.replace(temp, state_path)
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)
        except OSError:
            app.logger.warning('季节热重载标记写入失败')

    def season_event_matches(doc, text, params):
        if not isinstance(doc, dict) or not isinstance(doc.get('collections'), list):
            return False
        def flag(value):
            return value is not False and str(value).lower() not in ('false', '0', 'no')
        def find_collection(collection_id):
            return next((item for item in doc['collections'] if item.get('id') == collection_id), None)
        action = params.get('action')
        if action == 'collection':
            item = find_collection(params.get('collection'))
            return item is not None and flag(item.get('enabled')) == (params.get('enabled') == 'true')
        if action == 'event':
            item = find_collection(params.get('collection'))
            event = next((row for row in (item or {}).get('events') or [] if row.get('id') == params.get('selected')), None)
            return event is not None and flag(event.get('enabled')) == (params.get('enabled') == 'true')
        try:
            target = next((item for item in season_editor.main_windows(text) if item['id'] == params.get('selected')), None)
        except ValueError:
            return False
        if target is None:
            return False
        item = find_collection(target['owner'])
        event = next((row for row in (item or {}).get('events') or [] if row.get('id') == target['id']), None)
        if event is None:
            return False
        written = season_editor.event_snapshot(text, params.get('selected'))
        if written is None:
            return False
        loaded = {'anchor': event.get('anchor'), 'offset': event.get('offset'),
                  'at': event.get('at'), 'duration': int(event.get('duration') or 0)}
        return written == loaded
    @app.get('/admin/tasks/seasons')
    @login_required
    def seasons():
        files = sorted(Path(app.config['EVENT_DIR']).glob('*.y*ml'))
        collection_rows = []
        main_seasons = []
        versions = {}
        selected_source = request.args.get('source', Path(app.config['SEASON_FILE']).name)
        for path in files:
            if path.name != selected_source:
                continue
            try:
                text = path.read_text(encoding='utf-8')
                versions[path.name] = hashlib.sha256(text.encode('utf-8')).hexdigest()
                collection_rows = season_editor.collections(text)
                if path.name == Path(app.config['SEASON_FILE']).name:
                    main_seasons = season_editor.main_windows(text)
            except (OSError, ValueError):
                app.logger.exception('读取事件配置失败 file=%s', path.name)
                flash(f'无法解析 {path.name}，请检查配置。', 'error')
        now = datetime.now(timezone.utc)

        def duration_label(minutes):
            minutes = max(1, int(minutes))
            if minutes % 1440 == 0:
                return f'{minutes // 1440} 天'
            if minutes >= 60:
                return f'{minutes // 60} 小时 {minutes % 60} 分'
            return f'{minutes} 分钟'

        for item in main_seasons:
            item['placeholder'] = item['start'].year <= 2001
            if item['enabled'] is False or not item['collection_enabled']:
                state = 'disabled'
            elif item['placeholder']:
                state = 'unset'
            elif now < item['start']:
                state = 'upcoming'
            elif now >= item['end']:
                state = 'ended'
            else:
                state = 'active'
            item['state'] = state
            item['active'] = state == 'active'
            item['name'] = SEASON_NAMES.get(item['id'], item['id'])
            item['duration_label'] = duration_label(item['duration'])
            item['task_ready'] = bool(item['task_collection'] and item['task_collection_enabled'])
            item['task_label'] = item['task_collection'] or '未关联任务集合'
        priority = {'active': 0, 'upcoming': 1, 'ended': 2, 'disabled': 3, 'unset': 4}
        main_seasons.sort(key=lambda item: (
            priority[item['state']],
            -item['start'].timestamp() if item['state'] in ('ended', 'disabled', 'unset') else item['start'].timestamp(),
        ))
        active_items = [item for item in main_seasons if item['state'] == 'active']
        upcoming_items = [item for item in main_seasons if item['state'] == 'upcoming']
        scheduled_items = [item for item in main_seasons if not item['placeholder']]
        placeholder_items = [item for item in main_seasons if item['placeholder']]
        collection_titles = {row['id']: row['title'] for row in collection_rows}
        try:
            status = subprocess.run(['systemctl', 'show', 'sky-xysky', '-p', 'ActiveEnterTimestamp', '--value'], capture_output=True, text=True, timeout=3, check=True).stdout.strip()
            started = datetime.strptime(status, '%a %Y-%m-%d %H:%M:%S %Z').replace(tzinfo=timezone(timedelta(hours=8))).timestamp()
            markers = season_reload_markers()
            pending_restart = any(path.name in versions and path.stat().st_mtime > started
                                  and path.stat().st_mtime > season_reload_mtime(markers, path.name) for path in files)
        except (ValueError, OSError, subprocess.SubprocessError):
            pending_restart = True
        if selected_source not in {path.name for path in files}:
            abort(404)
        return render_template('seasons.html', event_files=[path.name for path in files], selected_source=selected_source,
                               collections=collection_rows, main_seasons=main_seasons, scheduled_items=scheduled_items,
                               placeholder_items=placeholder_items, active_items=active_items, upcoming_items=upcoming_items,
                               pending_restart=pending_restart, config_hash=versions.get(selected_source),
                               can_manage_main=selected_source == Path(app.config['SEASON_FILE']).name,
                               collection_titles=collection_titles, season_names=SEASON_NAMES)

    @app.get('/admin/seasons')
    @login_required
    def seasons_legacy():
        source = request.args.get('source')
        return redirect(url_for('seasons', source=source) if source else url_for('seasons'))

    @app.post('/admin/seasons/preview')
    @login_required
    def season_preview():
        source = request.form.get('source', Path(app.config['SEASON_FILE']).name)
        path = (Path(app.config['EVENT_DIR']) / source).resolve()
        if Path(source).name != source or not path.is_file() or path.parent != Path(app.config['EVENT_DIR']).resolve():
            abort(404)
        try:
            text = path.read_text(encoding='utf-8')
            digest = hashlib.sha256(text.encode()).hexdigest()
            if not hmac.compare_digest(digest, request.form.get('config_hash', '')):
                flash('配置已变化，请刷新后重试。', 'error')
                return redirect(url_for('seasons'))
            params = {key: request.form.get(key, '') for key in ('action', 'selected', 'start', 'end', 'collection', 'enabled')}
            params = normalize_season_window(params)
            changed = apply_season_change(text, params)
            diff = ''.join(difflib.unified_diff(text.splitlines(keepends=True), changed.splitlines(keepends=True), fromfile='当前配置', tofile='拟保存配置'))
            params['source'] = source
            return render_template('season_preview.html', diff=diff, params=params, config_hash=digest,
                                   season_name=SEASON_NAMES.get(params.get('selected'), params.get('selected')))
        except (OSError, ValueError) as exc:
            flash(str(exc), 'error')
            return redirect(url_for('seasons'))

    def sync_season_ids(selected):
        match = re.fullmatch(r'season_(\d+)', selected or '')
        if not match:
            raise ValueError('赛季 ID 无效')
        number = int(match.group(1))
        previous = max(0, number - 1)
        path = Path(app.config['SEASONS_JSON'])
        try:
            backup = path.with_name(path.name + '.backup.' + uuid.uuid4().hex)
            backup.write_text(path.read_text(encoding='utf-8'), encoding='utf-8')
        except OSError:
            pass
        official_call('season-ids', {'current': number, 'last': previous}, timeout=15)
        return number, previous

    def apply_season_change(text, params):
        if params.get('action') != 'select':
            return season_editor.apply(text, **params)
        working = text
        selected = params.get('selected')
        now = datetime.now(timezone.utc)
        for item in season_editor.main_windows(working):
            if item['id'] == selected:
                continue
            if item['end'] > now:
                working = season_editor.apply(working, 'clear', selected=item['id'])
        return season_editor.apply(working, **params)

    def normalize_season_window(params):
        if params.get('action') != 'select':
            return params
        try:
            start = datetime.fromisoformat(params.get('start', ''))
            end = datetime.fromisoformat(params.get('end', ''))
        except (TypeError, ValueError):
            return params
        now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
        if start <= now:
            duration = end - start
            if duration.total_seconds() <= 0:
                duration = timedelta(days=7)
            start = now + timedelta(minutes=1)
            end = start + duration
            adjusted = dict(params)
            adjusted['start'] = start.strftime('%Y-%m-%dT%H:%M')
            adjusted['end'] = end.strftime('%Y-%m-%dT%H:%M')
            flash('开始时间早于当前时间，已自动调整为 1 分钟后，避免客户端不播放开场动画。', 'info')
            return adjusted
        return params

    @app.post('/admin/seasons/save')
    @login_required
    def season_save():
        source = request.form.get('source', Path(app.config['SEASON_FILE']).name)
        path = (Path(app.config['EVENT_DIR']) / source).resolve()
        if Path(source).name != source or not path.is_file() or path.parent != Path(app.config['EVENT_DIR']).resolve():
            abort(404)
        params = {key: request.form.get(key, '') for key in ('action', 'selected', 'start', 'end', 'collection', 'enabled')}
        params = normalize_season_window(params)
        try:
            with open(str(path) + '.lock', 'a', encoding='utf-8') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                text = path.read_text(encoding='utf-8')
                if not hmac.compare_digest(hashlib.sha256(text.encode()).hexdigest(), request.form.get('config_hash', '')):
                    flash('配置已变化，请重新预览。', 'error')
                    return redirect(url_for('seasons'))
                updated = apply_season_change(text, params)
                if updated == text:
                    flash('配置没有变化。')
                    return redirect(url_for('seasons'))
                backup = path.parent / (path.name + '.backup.' + uuid.uuid4().hex)
                fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, 'w', encoding='utf-8') as output:
                    output.write(text)
                    output.flush()
                    os.fsync(output.fileno())
                fd, temp = tempfile.mkstemp(prefix='.season-', dir=path.parent)
                try:
                    os.fchmod(fd, path.stat().st_mode & 0o777)
                    with os.fdopen(fd, 'w', encoding='utf-8') as output:
                        output.write(updated)
                        output.flush()
                        os.fsync(output.fileno())
                    os.replace(temp, path)
                finally:
                    if os.path.exists(temp):
                        os.unlink(temp)
            reload_ok = False
            reload_error = None
            try:
                official_call('event-reload', {}, timeout=15)
                event_data = official_call('event', {}, timeout=15)
                reload_ok = season_event_matches(event_data.get('doc') or {}, updated, params)
            except RuntimeError as exc:
                reload_error = str(exc)
            if reload_ok:
                record_season_reload(path.name, path.stat().st_mtime)
                app.logger.info('管理员修改季节排期 action=%s selected=%s backup=%s reload_ok=True', params['action'], params['selected'], backup.name)
                flash('配置已保存并备份，事件引擎已重载。', 'success')
                if params.get('action') == 'select':
                    try:
                        number, previous = sync_season_ids(params.get('selected'))
                        subprocess.run(['systemctl', 'restart', 'xysky-motd-proxy'], timeout=15, check=False)
                        flash(f'已同步 seasons.json：current={number} / last={previous}，官方静态数据接口已热更新，代理赛季下发已重置。', 'success')
                    except (OSError, ValueError, RuntimeError) as exc:
                        app.logger.exception('同步赛季 ID 失败')
                        flash(f'seasons.json 同步失败：{exc}', 'error')
                    else:
                        app.logger.info('管理员切换赛季 selected=%s current=%s last=%s', params.get('selected'), number, previous)
            else:
                restored = False
                try:
                    fd, temp = tempfile.mkstemp(prefix='.season-rollback-', dir=path.parent)
                    try:
                        os.fchmod(fd, path.stat().st_mode & 0o777)
                        with os.fdopen(fd, 'w', encoding='utf-8') as output:
                            output.write(text)
                            output.flush()
                            os.fsync(output.fileno())
                        os.replace(temp, path)
                    finally:
                        if os.path.exists(temp):
                            os.unlink(temp)
                    official_call('event-reload', {}, timeout=15)
                    restored = True
                except (OSError, RuntimeError):
                    app.logger.exception('季节配置重载失败，回滚配置也失败')
                app.logger.info('管理员修改季节排期 action=%s selected=%s backup=%s reload_ok=False rollback=%s reload_error=%s', params['action'], params['selected'], backup.name, restored, reload_error)
                if restored:
                    flash('事件引擎未接受新配置，已回滚到保存前内容并重新加载；请检查事件日志。', 'error')
                else:
                    flash('事件引擎未接受新配置，回滚也失败，请人工检查 season.yaml 与事件日志。', 'error')
        except (OSError, ValueError) as exc:
            app.logger.error('季节配置保存失败: %s', type(exc).__name__)
            flash('季节配置保存失败，请检查配置及权限。', 'error')
        return redirect(url_for('seasons'))

    @app.route('/admin/items', methods=['GET', 'POST'])
    @login_required
    def items():
        try:
            with open(app.config['ITEM_CATALOG'], encoding='utf-8') as f:
                catalog = json.load(f)
        except (OSError, ValueError):
            return '物品目录暂时不可用。', 503
        if request.method == 'POST' and request.form.get('action') == 'new_player_bundle':
            enabled_value = request.form.get('enabled')
            if enabled_value not in (None, '1'):
                abort(400)
            enabled = enabled_value == '1'
            if xysky_service_active():
                flash('注册礼包功能需要停机维护后修改。', 'error')
                return redirect(url_for('items'))
            try:
                candidates = unlock_candidates()
                by_name = {item.get('name'): item for item in catalog if isinstance(item, dict)}
                if enabled and (by_name.get('CharSkyKid_Hair_AP05Director_01', {}).get('id') != WHITEBIRD_HAIR_ID
                                or by_name.get('CharSkyKid_Mask_AP05Musician_01', {}).get('id') != WHITEBIRD_MASK_ID):
                    raise ValueError('白鸟毕业装扮与当前客户端物品目录不匹配')
                path = Path(app.config['DATABASE']).resolve().as_uri()
                with closing(sqlite3.connect(f'{path}?mode=rw', uri=True, timeout=5)) as writer, writer:
                    writer.execute('BEGIN IMMEDIATE')
                    for table in ('items', 'world', 'wings', 'collectibles'):
                        writer.execute(f'DELETE FROM new_player_bundle_{table}')
                    writer.executemany('INSERT INTO new_player_bundle_items(unlock_id) VALUES (?)', ((name,) for name in candidates['items']))
                    writer.executemany('INSERT INTO new_player_bundle_world(unlock_id,unlock_type) VALUES (?,?)', dict.fromkeys(tuple(row) for row in candidates['world']))
                    writer.executemany('INSERT INTO new_player_bundle_wings(name) VALUES (?)', ((name,) for name in candidates['wings']))
                    writer.executemany('INSERT INTO new_player_bundle_collectibles(collectible_id,max_level) VALUES (?,?)', candidates['collects'])
                    writer.execute('UPDATE new_player_bundle_settings SET enabled=? WHERE id=1', (int(enabled),))
            except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error):
                app.logger.exception('保存新注册玩家满级白鸟套开关失败')
                flash('保存失败：检查数据库及白鸟毕业装扮目录。', 'error')
                return redirect(url_for('items'))
            app.logger.info('管理员修改新注册玩家满级白鸟套开关 enabled=%s', enabled)
            flash('新注册玩家满级白鸟套已开启。' if enabled else '新注册玩家满级白鸟套已关闭。', 'success')
            return redirect(url_for('items'))
        if request.method == 'POST':
            user_id = request.form.get('user_id', '').strip()
            item_name = request.form.get('item', '').strip()
            selected = next((item for item in catalog if item.get('name') == item_name), None)
            if len(user_id) > 128 or selected is None:
                abort(400)
            try:
                official_call('unlock', {'userId': user_id, 'unlockId': item_name,
                                         'unlockType': selected.get('type', 'outfit'), 'operation': 'add'})
            except RuntimeError as error:
                app.logger.warning('管理员通过官方接口发放装扮失败 user_id=%s item=%s error=%s', user_id, item_name, error)
                flash(f'装扮发放失败：{error}', 'error')
                return redirect(url_for('items'))
            app.logger.info('管理员通过官方接口发放装扮 user_id=%s item=%s', user_id, item_name)
            flash('装扮解锁已添加。', 'success')
            return redirect(url_for('items'))
        query = request.args.get('search', '').strip()[:120]
        rows = [item for item in catalog if query and query.casefold() in (str(item.get('name', '')) + str(item.get('id', ''))).casefold()][:100]
        bundle_enabled = db().execute('SELECT enabled FROM new_player_bundle_settings WHERE id=1').fetchone()[0]
        return render_template('items.html', items=rows, search=query, user_id=request.args.get('user_id', '')[:128], bundle_enabled=bool(bundle_enabled))

    @app.post('/admin/user/<user_id>/apply_unlocks')
    @login_required
    def apply_unlocks(user_id):
        if len(user_id) > 128:
            abort(404)
        if request.form.get('confirm') != 'yes':
            flash('请先勾选确认，再执行一键解锁。', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        try:
            candidates = unlock_candidates()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            app.logger.exception('读取解锁配置失败')
            flash('解锁配置暂时不可用，请检查数据文件。', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        items = list(candidates['items'])
        worlds = [{'unlockId': name, 'unlockType': kind} for name, kind in candidates['world']]
        wings = list(candidates['wings'])
        collectibles = [{'collectibleId': name, 'level': level} for name, level in candidates['collects']]
        total = max(len(items), len(worlds), len(wings), len(collectibles))
        changed = 0
        try:
            for start in range(0, total, 200):
                result = official_call('unlock-batch', {
                    'userId': user_id,
                    'items': items[start:start + 200],
                    'worlds': worlds[start:start + 200],
                    'wings': wings[start:start + 200],
                    'collectibles': collectibles[start:start + 200],
                })
                changed += int(result.get('changed', 0)) if isinstance(result, dict) else 0
            insert_admin_audit(None, user_id, current_admin(), 'unlock_all', '一键补齐玩家预设进度', {'changed': changed})
        except (OSError, sqlite3.Error, RuntimeError) as error:
            app.logger.exception('管理员通过官方接口一键解锁物品进度失败 user_id=%s', user_id)
            flash(f'一键解锁失败：{error}', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        app.logger.info('管理员通过官方接口一键解锁物品进度 user_id=%s changed=%d', user_id, changed)
        if changed:
            flash(f'物品进度已写入，共补齐或提升 {changed} 条记录。请重新登录游戏查看。', 'success')
        else:
            flash('当前玩家已拥有预设中的进度，无需重复解锁。', 'success')
        return redirect(url_for('user_detail', user_id=user_id))

    @app.post('/admin/user/<user_id>/outfit')
    @login_required
    def update_outfit(user_id):
        slots = ('body', 'wing', 'hair', 'mask', 'neck', 'feet', 'horn', 'face', 'prop', 'hat')
        if len(user_id) > 128:
            abort(404)
        try:
            ids = {slot: int(request.form[slot]) for slot in slots}
            with open(app.config['ITEM_CATALOG'], encoding='utf-8') as f:
                catalog = json.load(f)
        except (KeyError, ValueError, OSError):
            abort(400)
        allowed = {(item['type'], item['id']) for item in catalog if isinstance(item, dict) and 'type' in item and 'id' in item}
        if any((slot, value) not in allowed for slot, value in ids.items()):
            flash('装扮 ID 与对应槽位不匹配，请使用当前版本物品目录中的 ID。', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        try:
            data = official_call('player-data', {'userId': user_id})
            raw_outfit = (data or {}).get('outfit') or {}
            outfit_raw = raw_outfit.get('outfit_data', raw_outfit.get('outfitData')) if isinstance(raw_outfit, dict) else None
            outfit = json.loads(outfit_raw) if isinstance(outfit_raw, str) else outfit_raw
            if not isinstance(outfit, dict) or not all(isinstance(outfit.get(slot), dict) for slot in slots):
                abort(404)
            if not hmac.compare_digest(hashlib.sha256(outfit_raw if isinstance(outfit_raw, str) else json.dumps(outfit_raw, ensure_ascii=False)).hexdigest(), request.form.get('outfit_hash', '')):
                flash('玩家装扮已发生变化，请刷新后重新填写。', 'error')
                return redirect(url_for('user_detail', user_id=user_id))
            for slot, value in ids.items():
                outfit[slot]['id'] = value
            official_call('outfit-save', {'userId': user_id, 'outfit': outfit})
        except (RuntimeError, ValueError, TypeError) as error:
            app.logger.warning('管理员通过官方接口更新装扮失败 user_id=%s error=%s', user_id, error)
            flash(f'装扮保存失败：{error}', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        app.logger.info('管理员通过官方接口更新玩家装扮 user_id=%s', user_id)
        flash('装扮已保存；请重新登录确认。', 'success')
        return redirect(url_for('user_detail', user_id=user_id))

    @app.post('/admin/user/<user_id>/wings')
    @login_required
    def update_wings(user_id):
        if len(user_id) > 128:
            abort(404)
        try:
            count = int(request.form['wing_count'])
        except (KeyError, ValueError):
            abort(400)
        expected_hash = request.form.get('wing_hash', '')
        if count < 0 or re.fullmatch(r'[0-9a-f]{64}', expected_hash) is None:
            abort(400)
        wings = wing_inventory(db(), user_id)
        if not hmac.compare_digest(wings['hash'], expected_hash):
            flash('玩家光翼已发生变化，请刷新后重新填写。', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        if count > wings['maximum']:
            flash(f"光翼数量须在 0 至 {wings['maximum']} 之间。", 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        try:
            official_call('wing-set', {'userId': user_id, 'count': count,
                                       'names': sorted(wings['available'] - wings['active'])})
        except RuntimeError as error:
            app.logger.warning('管理员通过官方接口更新光翼失败 user_id=%s error=%s', user_id, error)
            flash(f'光翼保存失败：{error}', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        app.logger.info('管理员通过官方接口更新玩家光翼 user_id=%s current=%d', user_id, count)
        flash(f'光翼数量已保存为 {count}。请重新登录查看。', 'success')
        return redirect(url_for('user_detail', user_id=user_id))

    @app.post('/admin/user/<user_id>/currency')
    @login_required
    def update_currency(user_id):
        fields = ('candles', 'hearts', 'wax', 'season_candle', 'prestige')
        if len(user_id) > 128:
            abort(404)
        try:
            values = [int(request.form[field]) for field in fields]
            previous = [int(request.form['old_' + field]) for field in fields]
        except (KeyError, ValueError):
            abort(400)
        if any(value < 0 or value > 2_147_483_647 for value in values + previous):
            abort(400)
        changes = {field: {'previous': old, 'current': new} for field, old, new in zip(fields, previous, values) if old != new}
        try:
            for field, old, new in zip(fields, previous, values):
                if old != new:
                    official_call('currency', {'userId': user_id, 'field': field, 'operation': 'set', 'amount': new})
        except RuntimeError as error:
            app.logger.warning('管理员通过官方接口更新货币失败 user_id=%s error=%s', user_id, error)
            flash(f'货币保存失败：{error}', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        app.logger.info('管理员通过官方接口更新玩家货币 user_id=%s fields=%s', user_id, ','.join(changes))
        flash('货币已保存。', 'success')
        return redirect(url_for('user_detail', user_id=user_id))

    @app.post('/admin/user/<user_id>/ban')
    @login_required
    def ban_user(user_id):
        reason = request.form.get('reason', '').strip()
        try:
            hours = int(request.form.get('hours', '0'))
        except ValueError:
            hours = 0
        if len(user_id) > 128 or not reason or len(reason) > 200 or not 1 <= hours <= 8760:
            abort(400)
        if current_role() != 'admin':
            try:
                submit_ban_request(user_id, reason, hours, source='user')
            except RuntimeError as error:
                flash(f'提交封禁申请失败：{error}', 'error')
                return redirect(url_for('user_detail', user_id=user_id))
            flash('已提交封禁申请，等待主管理员确认后才会生效。', 'info')
            return redirect(url_for('user_detail', user_id=user_id))
        expires_at = int(time.time()) + hours * 3600
        try:
            official_call('infraction-create', {'userId': user_id, 'infractionType': 'ban', 'reason': reason,
                                                'expiresAt': expires_at,
                                                'extra': {'access_type': 'login', 'client_reason': reason, 'total_points': 0}})
        except RuntimeError as error:
            app.logger.warning('管理员通过官方接口设置登录限制失败 user_id=%s error=%s', user_id, error)
            flash(f'登录限制保存失败：{error}', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        app.logger.info('管理员通过官方接口设置登录限制 user_id=%s duration_hours=%d', user_id, hours)
        flash('登录限制已保存。', 'success')
        return redirect(url_for('user_detail', user_id=user_id))

    @app.post('/admin/user/<user_id>/unban/<int:infraction_id>')
    @login_required
    def unban_user(user_id, infraction_id):
        if len(user_id) > 128:
            abort(404)
        try:
            official_call('infraction-revoke', {'id': infraction_id})
        except RuntimeError as error:
            app.logger.warning('管理员通过官方接口解除登录限制失败 user_id=%s error=%s', user_id, error)
            flash(f'解除登录限制失败：{error}', 'error')
            return redirect(url_for('user_detail', user_id=user_id))
        app.logger.info('管理员通过官方接口解除登录限制 user_id=%s infraction_id=%d', user_id, infraction_id)
        flash('登录限制已解除。', 'success')
        return redirect(url_for('user_detail', user_id=user_id))

    magic_broadcast_signer = URLSafeTimedSerializer(app.secret_key, salt='xysky-magic-mail-preview')

    def magic_catalog():
        with open(app.config['CONSUMABLE_DEFS'], encoding='utf-8') as source:
            definitions = json.load(source)['get_consumable_defs']
        spells = [item for item in definitions if isinstance(item, dict)
                  and item.get('category') == 'spell' and type(item.get('id')) is int
                  and isinstance(item.get('name'), str) and item['name']]
        if not spells:
            raise ValueError('魔法道具定义为空')
        with open(app.config['LOCALIZABLE_STRINGS'], encoding='utf-8') as source:
            text = source.read()
        localized = {
            key: json.loads('"' + value + '"')
            for key, value in re.findall(r'^\s*"consumable_name_([^" ]+)"\s*=\s*"((?:\\.|[^"\\])*)";', text, re.M)
        }
        fallback = {
            'hairtint_amaranthpink': '苋红粉染发剂', 'hairtint_aquamarine': '海蓝染发剂',
            'hairtint_black': '黑色染发剂', 'hairtint_blue': '淡蓝染发剂', 'hairtint_cerulean': '天蓝染发剂',
            'hairtint_cyan': '青色染发剂', 'hairtint_green': '绿色染发剂', 'hairtint_magenta': '桃红染发剂',
            'hairtint_mayablue': '玛雅蓝染发剂', 'hairtint_orange': '橙色染发剂', 'hairtint_pink': '粉色染发剂',
            'hairtint_psblue': 'PS蓝染发剂', 'hairtint_purple': '紫色染发剂', 'hairtint_red': '红色染发剂',
            'hairtint_slate': '石板灰染发剂', 'hairtint_softgreen': '柔绿色染发剂',
            'hairtint_softorange': '柔橙色染发剂', 'hairtint_softred': '柔红色染发剂',
            'hairtint_twitchroyal': 'Twitch皇家紫染发剂', 'hairtint_yellow': '黄色染发剂',
            'message_sunflower': '向日葵留言纸船', 'message_vgflower': 'Vgflower留言纸船',
            'personality_message_boat': '个性留言纸船', 'trail_psblue': 'PS蓝尾迹', 'trail_pscircle': 'PS圆形尾迹',
            'trail_pscross': 'PS十字尾迹', 'trail_pssquare': 'PS方形尾迹', 'trail_pstriangle': 'PS三角尾迹',
            'trail_twitchroyal': 'Twitch皇家紫尾迹', 'trail_twitchtgc': 'Twitch TGC蓝尾迹'
        }
        for item in spells:
            item['display_name'] = localized.get(item['name'], fallback.get(item['name'], item['name']))
        return spells

    @app.route('/admin/magic', methods=['GET', 'POST'])
    @login_required
    def magic_mail():
        try:
            spells = magic_catalog()
        except (OSError, ValueError, KeyError, TypeError):
            app.logger.exception('读取魔法道具定义失败')
            abort(503)
        spell_by_id = {str(item['id']): item for item in spells}
        if request.method == 'GET':
            return render_template('magic.html', spells=spells, count=db().execute('SELECT COUNT(*) FROM users').fetchone()[0],
                                   subject='', body='', days=30, quantity=1)

        action = request.form.get('action')
        if action not in ('send_one', 'preview_all', 'send_all'):
            abort(400)
        spell = spell_by_id.get(request.form.get('spell_id', ''))
        subject = request.form.get('subject', '').strip()
        body = request.form.get('body', '').replace('\r\n', '\n').replace('\r', '\n').strip()
        recipient = request.form.get('recipient', '').strip()
        try:
            quantity = int(request.form.get('quantity', ''))
            days = int(request.form.get('days', ''))
        except ValueError:
            quantity = days = 0
        valid = (spell is not None and 1 <= quantity <= 999 and 1 <= days <= 365
                 and bool(subject) and len(subject) <= 120 and bool(body) and len(body) <= 4000)
        if action == 'send_one':
            valid = valid and bool(recipient) and len(recipient) <= 128
        if not valid:
            if action == 'send_all':
                abort(400)
            flash('请填写有效的收件人、魔法道具、数量、标题、正文和有效期。', 'error')
            return render_template('magic.html', spells=spells,
                                   count=db().execute('SELECT COUNT(*) FROM users').fetchone()[0],
                                   subject=subject, body=body, days=days or request.form.get('days', ''),
                                   quantity=quantity or request.form.get('quantity', 1), recipient=recipient), 400
        if action == 'preview_all':
            recipient = ''

        content = hashlib.sha256(json.dumps([session['csrf_token'], recipient, spell['id'], quantity,
                                             subject, body, days], ensure_ascii=False).encode()).hexdigest()

        if action == 'send_one':
            try:
                result = official_call('magic-send', {
                    'userIds': [recipient], 'messageIds': [str(uuid.uuid4())],
                    'spellId': spell['id'], 'quantity': quantity, 'days': days,
                    'subject': subject, 'body': body,
                })
                insert_admin_audit(None, recipient, current_admin(), 'magic', '发放魔法并发送通知',
                                   {'spell_id': spell['id'], 'quantity': quantity})
            except RuntimeError as error:
                app.logger.warning('管理员通过官方接口发放魔法失败 user_id=%s error=%s', recipient, error)
                flash(f'魔法发送失败：{error}', 'error')
                return redirect(url_for('magic_mail'))
            app.logger.info('管理员通过官方接口发放魔法并发送通知 user_id=%s spell_id=%d quantity=%d', recipient, spell['id'], quantity)
            flash(f'已向玩家 {recipient} 发放 {spell["name"]} × {quantity}，并发送通知邮件。', 'success')
            return redirect(url_for('magic_mail'))

        if action == 'preview_all':
            recipients, roster = broadcast_recipients(db())
            if not recipients:
                flash('当前没有收件人，无法预览发送。', 'error')
                return render_template('magic.html', spells=spells, count=0, subject=subject, body=body,
                                       days=days, quantity=quantity, selected_spell=spell['id']), 409
            preview = magic_broadcast_signer.dumps([str(uuid.uuid4()), content, roster])
            return render_template('magic.html', spells=spells, count=len(recipients), subject=subject, body=body,
                                   days=days, quantity=quantity, selected_spell=spell['id'], preview=preview)

        try:
            batch_id, expected_content, expected_roster = magic_broadcast_signer.loads(
                request.form.get('preview', ''), max_age=900)
        except BadSignature:
            flash('预览无效或已过期，请重新预览。', 'error')
            return redirect(url_for('magic_mail'))
        if not hmac.compare_digest(content, expected_content):
            abort(400)
        batch = uuid.UUID(batch_id)
        recipients, roster = broadcast_recipients(db())
        if roster != expected_roster or not recipients:
            flash('收件名单已变化或没有收件人，请重新预览。', 'error')
            return render_template('magic.html', spells=spells, count=len(recipients), subject=subject,
                                   body=body, days=days, quantity=quantity, selected_spell=spell['id']), 409
        delivered = 0
        try:
            for start in range(0, len(recipients), 200):
                ids = recipients[start:start + 200]
                result = official_call('magic-send', {
                    'userIds': ids, 'messageIds': [str(uuid.uuid5(batch, user_id)) for user_id in ids],
                    'spellId': spell['id'], 'quantity': quantity, 'days': days,
                    'subject': subject, 'body': body,
                })
                delivered += int(result.get('delivered', 0)) if isinstance(result, dict) else 0
                insert_admin_audit(None, ids[0], current_admin(), 'magic', '全服发放魔法并发送通知',
                                   {'spell_id': spell['id'], 'quantity': quantity, 'batch': str(batch), 'count': len(ids)})
        except RuntimeError as error:
            app.logger.exception('管理员通过官方接口全服发放魔法失败 batch=%s', batch)
            flash(f'全服魔法发送失败：{error}', 'error')
            return redirect(url_for('magic_mail'))
        if delivered:
            app.logger.info('管理员通过官方接口全服发放魔法并发送通知 batch=%s spell_id=%d quantity=%d count=%d',
                            batch, spell['id'], quantity, delivered)
            flash(f'已向 {delivered} 位玩家发放 {spell["name"]} × {quantity}，并发送通知邮件。', 'success')
        else:
            flash('该批魔法邮件已经投递，未重复发送。', 'info')
        return redirect(url_for('magic_mail'))

    @app.route('/admin/mail', methods=['GET', 'POST'])
    @login_required
    def mail():
        connection = db()
        if request.method == 'POST':
            recipient = request.form.get('recipient', '').strip()
            subject = request.form.get('subject', '').strip()
            body = request.form.get('body', '').strip()
            try:
                days = int(request.form.get('days', '30'))
            except ValueError:
                days = 0
            if not recipient or len(recipient) > 128 or not subject or len(subject) > 120 or not body or len(body) > 4000 or not 1 <= days <= 365:
                flash('请填写有效的玩家 ID、标题、正文和 1 至 365 天的有效期。', 'error')
                return redirect(url_for('mail'))
            now = int(time.time())
            try:
                official_call('message-send', {'toUserId': recipient, 'requestId': str(uuid.uuid4()),
                                               'subject': subject, 'body': body,
                                               'expiresAt': now + days * 86400})
            except RuntimeError as error:
                app.logger.warning('管理员通过官方接口发送玩家邮件失败 user_id=%s error=%s', recipient, error)
                flash(f'邮件发送失败：{error}', 'error')
                return redirect(url_for('mail'))
            app.logger.info('管理员通过官方接口发送玩家邮件 user_id=%s', recipient)
            flash('邮件已发送；游戏内展示仍需客户端确认。', 'success')
            return redirect(url_for('mail'))
        messages = connection.execute(
            'SELECT message_id, to_user_id, subject, sent_at, seen_at, expires_at FROM messages '
            "WHERE from_user_id='system' ORDER BY sent_at DESC LIMIT 100"
        ).fetchall()
        return render_template('mail.html', messages=messages)

    @app.route('/admin/wax-yield', methods=['GET', 'POST'])
    @login_required
    def wax_yield_settings():
        path = Path(app.config['WAX_YIELD_FILE'])
        try:
            current = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'multiplier': 5}
            multiplier = current['multiplier']
            if type(multiplier) is not int or not 1 <= multiplier <= 100:
                raise ValueError('烛火倍率配置无效')
        except FileNotFoundError:
            multiplier = 5
        except (OSError, ValueError, KeyError, TypeError):
            app.logger.exception('读取烛火倍率配置失败')
            abort(503)
        if request.method == 'GET':
            return render_template('wax_yield.html', multiplier=multiplier, effective=True)
        try:
            value = int(request.form.get('multiplier', ''))
        except ValueError:
            value = 0
        if not 1 <= value <= 100:
            flash('倍率请输入 1 至 100 的整数。', 'error')
            return render_template('wax_yield.html', multiplier=multiplier, effective=True), 400
        lock_path = path.with_name(path.name + '.lock')
        try:
            with open(lock_path, 'a', encoding='utf-8') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                current_bytes = path.read_bytes() if path.exists() else None
                if current_bytes is not None:
                    backup = path.with_name(path.name + '.backup.' + uuid.uuid4().hex)
                    fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    with os.fdopen(fd, 'wb') as output:
                        output.write(current_bytes); output.flush(); os.fsync(output.fileno())
                try:
                    existing = json.loads(current_bytes.decode('utf-8')) if current_bytes else {}
                except (ValueError, UnicodeDecodeError):
                    existing = {}
                existing['multiplier'] = value
                payload = json.dumps(existing, ensure_ascii=False, indent=2).encode('utf-8')
                fd, temporary = tempfile.mkstemp(prefix='.wax-yield-', dir=path.parent)
                try:
                    os.fchmod(fd, 0o600)
                    with os.fdopen(fd, 'wb') as output:
                        output.write(payload); output.flush(); os.fsync(output.fileno())
                    os.replace(temporary, path)
                finally:
                    if os.path.exists(temporary): os.unlink(temporary)
        except OSError:
            app.logger.exception('保存烛火倍率配置失败')
            flash('倍率配置保存失败，请检查数据目录权限。', 'error')
            return render_template('wax_yield.html', multiplier=value, effective=True), 503
        app.logger.info('管理员保存烛火倍率配置 multiplier=%d effective=1', value)
        flash('倍率配置已保存；后续普通烛火拾取按新倍率结算。', 'success')
        return redirect(url_for('wax_yield_settings'))

    STATIC_FILE_CHOICES = ('motd.json', 'build_version.json', 'shop.json', 'generic_shops.json',
                           'currency_defs.json', 'event_currency_defs.json', 'quest_defs.json',
                           'buff_defs.json', 'consumable_defs.json', 'relationship_abilities.json',
                           'pickup_definitions.json', 'pickup_emitters.generated.json',
                           'pickup_emitter_overrides.json', 'reward_rotation_defs.json', 'vote_groups.json')

    HEIGHT_STEPS = [round(-3.0 + index * 0.1, 2) for index in range(61)]

    def height_presets():
        presets = []
        for value in HEIGHT_STEPS:
            number_value = int(round(value * 10))
            label = '0 号（0.00）' if number_value == 0 else f'{number_value} 号（{value:+.2f}）'
            presets.append({'value': f'{value:.2f}', 'label': label})
        return presets

    def height_preset_value(value):
        clamped = max(-3.0, min(3.0, float(value)))
        return f'{round(clamped * 10) / 10:.2f}'

    def field(name, label, kind='text', default='', options=None, choices=None):
        return {'name': name, 'label': label, 'kind': kind, 'default': default,
                'options': options or [], 'choices': choices}

    def parse_local_datetime(raw, with_milliseconds=False):
        try:
            value = datetime.fromisoformat(raw)
        except ValueError as error:
            raise ValueError('时间格式无效，请重新选择') from error
        if value.tzinfo is None:
            value = value.replace(tzinfo=BEIJING_TZ)
        timestamp = int(value.timestamp())
        return timestamp * 1000 if with_milliseconds else timestamp

    def load_choices():
        result = {'items': [], 'consumables': [], 'buffs': [], 'quests': [], 'players': [], 'currencies': [], 'unlock_types': []}
        try:
            rows = json.loads(Path(app.config['ITEM_CATALOG']).read_text(encoding='utf-8'))
            result['items'] = [(str(r['id']), f"{r.get('name')} · {r.get('type', '')}") for r in rows if r.get('id') is not None]
            result['unlock_types'] = sorted({str(r.get('type')) for r in rows if r.get('type')})
        except (OSError, ValueError, TypeError):
            app.logger.exception('读取物品目录失败')
        try:
            rows = json.loads(Path(app.config['CONSUMABLE_DEFS']).read_text(encoding='utf-8'))['get_consumable_defs']
            result['consumables'] = [(str(r['id']), f"{r.get('name')} · {r.get('category', '')}") for r in rows if r.get('id') is not None]
        except (OSError, ValueError, TypeError, KeyError):
            app.logger.exception('读取消耗品定义失败')
        try:
            rows = json.loads(Path(app.config['BUFF_DEFS']).read_text(encoding='utf-8'))['get_buff_defs']
            result['buffs'] = [(str(r['id']), f"{r.get('name')} · {r.get('effect', '')}") for r in rows if r.get('id') is not None]
        except (OSError, ValueError, TypeError, KeyError):
            app.logger.exception('读取 Buff 定义失败')
        try:
            rows = json.loads(Path(app.config['QUEST_DEFS']).read_text(encoding='utf-8'))['get_quest_defs']
            result['quests'] = [(str(r['id']), f"{r['id']} · {r.get('name') or r.get('category', '')}") for r in rows if r.get('id')]
        except (OSError, ValueError, TypeError, KeyError):
            app.logger.exception('读取任务定义失败')
        try:
            path = quote(str(Path(app.config['DATABASE']).resolve()), safe='/')
            with closing(sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=3)) as connection:
                rows = connection.execute(
                    'SELECT user_id, COALESCE(username, \'\') FROM users '
                    'ORDER BY COALESCE(last_login, 0) DESC LIMIT 300'
                ).fetchall()
            result['players'] = [(str(row[0]), f"{row[1] or '未命名'} · {str(row[0])[:8]}")
                                for row in rows if row[0]]
        except (OSError, sqlite3.Error):
            app.logger.exception('读取玩家列表失败')
        try:
            rows = json.loads(Path(app.config['CURRENCY_DEFS']).read_text(encoding='utf-8'))['currencies']
            result['currencies'] = [(r['dbField'], f"{r.get('name') or r['dbField']}（{r['dbField']}）") for r in rows if r.get('dbField')]
        except (OSError, ValueError, TypeError, KeyError):
            app.logger.exception('读取货币定义失败')
        return result

    choices = load_choices()

    OFFICIAL_FORMS = {
        'user': {'label': '玩家资料与在线状态', 'fields': [field('userId', '玩家', 'player')]},
        'online': {'label': '在线玩家列表', 'fields': []},
        'currency': {'label': '货币增加 / 扣除 / 设置', 'fields': [
            field('userId', '玩家', 'player'), field('operation', '操作', 'select', 'add', ['add', 'deduct', 'set']),
            field('field', '货币字段', 'select', 'candles', choices='currencies'), field('amount', '数量', 'number', '1'),
            field('value', '设置值（仅 set）', 'number', '')]},
        'unlock': {'label': '物品解锁发放 / 移除', 'fields': [
            field('userId', '玩家', 'player'), field('operation', '操作', 'select', 'add', ['add', 'delete']),
            field('unlockId', '物品（可搜索名称）', 'datalist', choices='items'), field('unlockType', '解锁类型', 'text', 'outfit'),
            field('source', '来源', 'text', 'admin')]},
        'consumable': {'label': '消耗品发放 / 设置 / 扣除', 'fields': [
            field('userId', '玩家', 'player'), field('operation', '操作', 'select', 'add', ['add', 'set', 'remove']),
            field('consumableId', '消耗品（可搜索名称）', 'datalist', choices='consumables'), field('amount', '数量', 'number', '1')]},
        'buff': {'label': '玩家 Buff 授予 / 移除', 'fields': [
            field('userId', '玩家', 'player'), field('operation', '操作', 'select', 'add', ['add', 'delete']),
            field('buffId', 'Buff（可搜索名称）', 'datalist', choices='buffs'), field('activeUntil', '生效至（秒时间戳）', 'number', ''),
            field('cooldownUntil', '冷却至（秒时间戳）', 'number', '')]},
        'messages': {'label': '玩家站内消息列表', 'fields': [
            field('userId', '玩家', 'player'), field('limit', '条数', 'number', '50'), field('offset', '偏移', 'number', '0')]},
        'message-send': {'label': '发送站内消息', 'fields': [
            field('toUserId', '收件玩家', 'player'), field('requestId', '请求 ID（唯一）'), field('subject', '标题'), field('body', '正文', 'textarea'),
            field('messageType', '消息类型', 'text', 'update'), field('expiresDays', '有效期（天）', 'number', '30')]},
        'message-update': {'label': '更新站内消息', 'fields': [
            field('messageId', '消息 ID'), field('subject', '标题'), field('body', '正文', 'textarea'),
            field('messageType', '消息类型', 'text', 'update'), field('expiresDays', '有效期（天）', 'number', '30')]},
        'message-delete': {'label': '删除站内消息', 'fields': [field('messageId', '消息 ID')]},
        'ws-send': {'label': 'WebSocket 通知 / 广播', 'fields': [
            field('userId', '目标玩家 ID（留空则广播）'), field('excludeUserId', '排除玩家 ID'),
            field('message', '消息 JSON', 'json', '{\n  "type": "notice",\n  "text": ""\n}')]},
        'chat-messages': {'label': '官方聊天记录查询', 'fields': [
            field('userId', '玩家', 'player'), field('fromMs', '起始毫秒', 'number', ''), field('toMs', '结束毫秒', 'number', ''),
            field('limit', '条数', 'number', '50'), field('offset', '偏移', 'number', '0')]},
        'chat-violation': {'label': '写入聊天违规记录', 'fields': [
            field('messageId', '消息 ID'), field('fromUserId', '发送者', 'player'),
            field('originalMessage', '原始消息', 'textarea'), field('blocked', '是否拦截', 'select', 'true', ['true', 'false']),
            field('violationReason', '违规原因'), field('violationWords', '违规词（逗号分隔）', 'lines')]},
        'reports': {'label': '举报列表与统计', 'fields': [
            field('limit', '条数', 'number', '50'), field('offset', '偏移', 'number', '0')]},
        'infractions': {'label': '违规记录列表（可填玩家 ID 筛选）', 'fields': [field('userId', '玩家 ID（可选）')]},
        'infraction-create': {'label': '创建违规 / 处罚记录', 'fields': [
            field('userId', '玩家', 'player'), field('infractionType', '类型', 'text', 'warning'),
            field('reason', '原因'), field('expiresAt', '到期时间（秒时间戳）', 'number', '')]},
        'infraction-revoke': {'label': '撤销违规记录', 'fields': [field('id', '记录 ID', 'number')]},
        'friends': {'label': '玩家好友列表', 'fields': [field('userId', '玩家', 'player')]},
        'friend-operation': {'label': '好友关系操作', 'fields': [
            field('userId', '玩家', 'player'), field('friendId', '好友', 'player'),
            field('operation', '操作', 'select', 'restore', ['add', 'delete', 'restore', 'block', 'level', 'abilities']),
            field('nickname', '备注名'), field('level', '关系等级', 'number', ''), field('abilities', '能力 ID（逗号分隔）', 'lines')]},
        'social-feeds': {'label': '社交动态列表', 'fields': [
            field('poolType', '池类型', 'text', 'all'), field('poolName', '池名称', 'text', 'default'),
            field('limit', '条数', 'number', '50')]},
        'social-state': {'label': '社交动态状态修改', 'fields': [
            field('socialFeedId', '动态 ID'), field('state', '状态', 'text', 'hidden')]},
        'quests': {'label': '玩家任务查询', 'fields': [
            field('userId', '玩家', 'player'), field('limit', '条数', 'number', '100')]},
        'quest-update': {'label': '更新玩家任务状态', 'fields': [
            field('userId', '玩家', 'player'), field('questId', '任务（可搜索名称或 ID）', 'datalist', choices='quests'),
            field('progress', '进度（可选；填写后同时更新进度）', 'number', ''),
            field('status', '状态', 'datalist', 'completed', ['active', 'completed', 'claimed']),
            field('userData', '任务数据 JSON（高级，可留空）', 'json', '{}')]},
        'quest-detail': {'label': '查询单个任务详情', 'fields': [
            field('userId', '玩家', 'player'), field('questId', '任务实例 ID')]},
        'quest-completions': {'label': '玩家任务完成历史', 'fields': [
            field('userId', '玩家', 'player'), field('names', '任务名（逗号分隔）', 'lines')]},
        'quest-reset': {'label': '重置任务状态', 'fields': [
            field('userId', '玩家', 'player'), field('questId', '任务实例 ID'),
            field('status', '目标状态', 'datalist', 'active', ['active', 'completed', 'claimed', 'failed'])]},
        'quest-collect': {'label': '标记任务奖励已领取', 'fields': [
            field('userId', '玩家', 'player'), field('questId', '任务实例 ID'),
            field('userData', '任务数据 JSON（高级，可留空）', 'json', '{}')]},
        'quest-expire': {'label': '清理玩家过期任务', 'fields': [field('userId', '玩家', 'player')]},
        'quest-fail-dailies': {'label': '失败不在阵容的每日任务', 'fields': [
            field('userId', '玩家', 'player'), field('lineup', '当日阵容任务名（逗号分隔）', 'lines')]},
        'season-progress': {'label': '补季节进度', 'fields': [
            field('userId', '玩家', 'player'), field('seasonId', '季节 ID（如 season_ap32）')]},
        'daily': {'label': '每日任务安排', 'fields': []},
        'daily-schedule': {'label': '查看每日任务阵容', 'fields': []},
        'daily-config': {'label': '更新每日任务配置', 'fields': [field('config', '配置 JSON', 'json', '{}')]},
        'event': {'label': '活动日程与配置', 'fields': []},
        'event-schedule-at': {'label': '查看指定时间的活动安排', 'fields': [
            field('at', '时间（毫秒时间戳，留空为现在）', 'number', '')]},
        'event-preview': {'label': '预览活动配置', 'fields': [
            field('doc', '活动文档 JSON', 'json', '{}'),
            field('at', '预览时间（北京时间，留空为现在）', 'datetime-ms', '')]},
        'event-write': {'label': '写入活动配置（已禁用：多文件不支持整份保存）', 'fields': [field('doc', '活动文档 JSON', 'json', '{}')]},
        'static-read': {'label': '读取静态数据', 'fields': [
            field('filename', '文件', 'select', 'motd.json', list(STATIC_FILE_CHOICES))]},
        'static-write': {'label': '写入静态数据', 'fields': [
            field('filename', '文件', 'select', 'motd.json', list(STATIC_FILE_CHOICES)),
            field('data', '文件内容 JSON', 'json', '{}')]},
        'username': {'label': '修改玩家用户名', 'fields': [
            field('userId', '玩家', 'player'), field('username', '新用户名')]},
        'currency-read': {'label': '查询玩家货币', 'fields': [field('userId', '玩家', 'player')]},
        'inventory': {'label': '查询物品与消耗品', 'fields': [
            field('userId', '玩家', 'player'), field('limit', '条数', 'number', '50'), field('offset', '偏移', 'number', '0')]},
        'player-data': {'label': '查询 Buff 与存档', 'fields': [field('userId', '玩家', 'player')]},
        'outfit-save': {'label': '保存玩家外观', 'fields': [
            field('userId', '玩家', 'player'), field('outfit', '外观 JSON', 'json', '{}')]},
        'userdata-save': {'label': '保存玩家存档', 'fields': [
            field('userId', '玩家', 'player'), field('time', '存档时间（秒）', 'number', ''),
            field('version', '存档版本', 'number', '1'), field('data', '存档 JSON', 'json', '{}')]},
        'social-comments': {'label': '社交动态评论开关', 'fields': [
            field('socialFeedId', '动态 ID'), field('enabled', '允许评论', 'select', 'true', ['true', 'false'])]},
        'daily-refresh': {'label': '刷新每日任务阵容', 'fields': []},
        'event-reload': {'label': '重新加载活动配置', 'fields': []},
        'message-broadcast': {'label': '全服站内消息', 'fields': [
            field('subject', '标题'), field('body', '正文', 'textarea'),
            field('expiresDays', '有效期（天）', 'number', '30')]},
        'messages-status': {'label': '消息已读与领取状态', 'fields': [
            field('userId', '玩家', 'player'), field('limit', '条数', 'number', '50')]},
        'ws-broadcast': {'label': '全服 WebSocket 广播', 'fields': [
            field('excludeUserId', '排除玩家 ID'),
            field('message', '消息 JSON', 'json', '{\n  "type": "notice",\n  "text": ""\n}')]},
        'system-broadcast': {'label': '全服公告广播', 'fields': [
            field('message', '公告内容', 'textarea')]},
        'system-send': {'label': '单人系统通知', 'fields': [
            field('userId', '目标玩家', 'player'),
            field('message', '通知内容', 'textarea')]},
    }

    def build_official_payload(action, form):
        payload = {}
        for item in OFFICIAL_FORMS[action]['fields']:
            raw = form.get(item['name'], '').strip()
            if raw == '':
                continue
            if item['name'] in ('blocked', 'enabled'):
                payload[item['name']] = raw == 'true'
            elif item['kind'] in ('datetime', 'datetime-ms'):
                payload[item['name']] = parse_local_datetime(raw, item['kind'] == 'datetime-ms')
            elif item['kind'] == 'number':
                payload[item['name']] = int(float(raw))
            elif item['kind'] == 'json':
                parsed = json.loads(raw)
                if not isinstance(parsed, (dict, list)):
                    raise ValueError(f'{item["label"]} 必须是 JSON 对象或数组')
                payload[item['name']] = parsed
            elif item['kind'] == 'lines':
                payload[item['name']] = [part.strip() for part in raw.replace('，', ',').split(',') if part.strip()]
            else:
                payload[item['name']] = raw
        if 'expiresDays' in payload:
            days = payload.pop('expiresDays')
            if not isinstance(days, int) or not 1 <= days <= 365:
                raise ValueError('有效期需为 1 到 365 天')
            payload['expiresAt'] = int(time.time()) + days * 86400
        return payload

    @app.route('/admin/official', methods=['GET'])
    @login_required
    def official_operations():
        return redirect(url_for('dashboard'))

    @app.post('/admin/ops/<action>')
    @login_required
    def official_operation(action):
        if action not in OFFICIAL_FORMS:
            abort(404)
        if action == 'chat-messages' and not can('chat_archive'):
            abort(403)
        label = OFFICIAL_FORMS[action]['label']
        target = request.form.get('next', '')
        if not target.startswith('/admin'):
            target = url_for('dashboard')
        try:
            payload = build_official_payload(action, request.form)
            result = official_call(action, payload)
            app.logger.info('管理员通过官方插件执行 action=%s', action)
            session['ops_result'] = {'ok': True, 'action': action, 'label': label, 'data': result}
            flash(f'{label}：执行成功。', 'success')
        except (ValueError, RuntimeError) as error:
            session['ops_result'] = {'ok': False, 'action': action, 'label': label, 'error': str(error)}
            flash(f'{label}：{error}', 'error')
        return redirect(target)

    def official_safe(action, payload=None):
        try:
            return official_call(action, payload), None
        except RuntimeError as error:
            return None, str(error)

    def module_page(title, intro, *, ops=(), cards=None, table=None, items=None, note=None, query=None, form=None, back=None, links=None, tabs=None, tables=None, next_page=None, actions=None, social_tab=None):
        return render_template('module_page.html', module_title=title, module_intro=intro,
                               ops_actions=list(ops), ops_title=f'{title} · 官方接口',
                               cards=cards or [], table=table, items=items or [], note=note,
                               query=query, form=form, back=back, links=links or [], tabs=tabs, tables=tables or [], next_page=next_page,
                               actions=[action for action in (actions or []) if action], social_tab=social_tab)

    def player_arg():
        return request.args.get('player', '').strip()[:128]

    # ---- 季节返场投票 ----

    PLAYER_ID_PATTERN = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')
    vote_signer = URLSafeTimedSerializer(app.secret_key, salt='season-vote')
    vote_attempts = {}
    vote_lock = threading.Lock()

    def vote_connection(write=False):
        path = Path(app.config['SEASON_VOTE_DB']).resolve()
        if not path.is_file():
            return None
        if write:
            connection = sqlite3.connect(path, timeout=5)
        else:
            uri = quote(str(path), safe='/')
            connection = sqlite3.connect(f'file:{uri}?mode=ro', uri=True, timeout=3)
        connection.row_factory = sqlite3.Row
        return connection

    def vote_today(offset=0):
        return (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=offset)).strftime('%Y-%m-%d')

    def vote_client_ip():
        for header in ('CF-Connecting-IP', 'X-Real-IP'):
            value = (request.headers.get(header) or '').strip()
            if value:
                return value[:64]
        forwarded = (request.headers.get('X-Forwarded-For') or '').split(',')[0].strip()
        return (forwarded or request.remote_addr or 'unknown')[:64]

    def vote_ip_hash(ip):
        return hmac.new(app.secret_key.encode('utf-8'), ip.encode('utf-8'), hashlib.sha256).hexdigest()

    def vote_throttle(ip):
        now = time.time()
        with vote_lock:
            bucket = vote_attempts.setdefault(ip, deque())
            while bucket and bucket[0] < now - 60:
                bucket.popleft()
            if len(bucket) >= 6:
                return False
            bucket.append(now)
        return True

    def vote_available_seasons():
        try:
            text = Path(app.config['SEASON_FILE']).read_text(encoding='utf-8')
            ids = [row['id'] for row in season_editor.inventory(text)]
        except (OSError, ValueError, KeyError):
            ids = []
        seasons = []
        for season_id in ids:
            match = re.fullmatch(r'season_(\d{2})', season_id)
            if not match:
                continue
            number = int(match.group(1))
            if app.config['SEASON_VOTE_MIN'] <= number <= app.config['SEASON_VOTE_MAX']:
                seasons.append({'number': number, 'season_id': season_id, 'label': SEASON_NAMES.get(season_id, season_id)})
        seasons.sort(key=lambda item: item['number'])
        return seasons

    def vote_counts(date_text):
        connection = vote_connection()
        if connection is None:
            return {}
        with closing(connection):
            rows = connection.execute('SELECT season, COUNT(*) AS total FROM season_votes WHERE vote_date=? GROUP BY season', (date_text,)).fetchall()
        return {int(row['season']): int(row['total']) for row in rows}

    def vote_winner(date_text):
        counts = vote_counts(date_text)
        if not counts:
            return None
        return max(counts.items(), key=lambda item: (item[1], -item[0]))[0]

    def vote_day_history(days=14):
        start = vote_today(-(days - 1))
        connection = vote_connection()
        if connection is None:
            return []
        with closing(connection):
            rows = connection.execute(
                'SELECT vote_date, season, COUNT(*) AS total FROM season_votes WHERE vote_date>=? '
                'GROUP BY vote_date, season ORDER BY vote_date DESC, season ASC', (start,)).fetchall()
        grouped = {}
        for row in rows:
            entry = grouped.setdefault(row['vote_date'], {'date': row['vote_date'], 'total': 0, 'seasons': []})
            entry['seasons'].append({'season': int(row['season']), 'total': int(row['total'])})
            entry['total'] += int(row['total'])
        return list(grouped.values())

    def vote_totals():
        connection = vote_connection()
        if connection is None:
            return {}
        with closing(connection):
            rows = connection.execute('SELECT season, COUNT(*) AS total FROM season_votes GROUP BY season').fetchall()
        return {int(row['season']): int(row['total']) for row in rows}

    def vote_player_row(player_id):
        try:
            return db().execute('SELECT user_id, username FROM users WHERE user_id=?', (player_id,)).fetchone()
        except sqlite3.Error:
            return None

    def schedule_season_window(season_id, start_text, end_text):
        path = (Path(app.config['EVENT_DIR']) / Path(app.config['SEASON_FILE']).name).resolve()
        params = {'action': 'select', 'selected': season_id, 'start': start_text, 'end': end_text,
                  'collection': '', 'enabled': ''}
        with open(str(path) + '.lock', 'a', encoding='utf-8') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            text = path.read_text(encoding='utf-8')
            updated = season_editor.apply(text, **params)
            if updated == text:
                return True, '排期已经是该时间窗，无需修改', None
            backup = path.parent / (path.name + '.backup.' + uuid.uuid4().hex)
            fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as output:
                output.write(text)
                output.flush()
                os.fsync(output.fileno())
            fd, temp = tempfile.mkstemp(prefix='.season-', dir=path.parent)
            try:
                os.fchmod(fd, path.stat().st_mode & 0o777)
                with os.fdopen(fd, 'w', encoding='utf-8') as output:
                    output.write(updated)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temp, path)
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)
        reload_ok = False
        reload_error = None
        try:
            official_call('event-reload', {}, timeout=15)
            event_data = official_call('event', {}, timeout=15)
            reload_ok = season_event_matches(event_data.get('doc') or {}, updated, params)
        except RuntimeError as exc:
            reload_error = str(exc)
        if reload_ok:
            record_season_reload(path.name, path.stat().st_mtime)
            return True, '排期已提交，事件引擎已重载', backup
        restored = False
        try:
            fd, temp = tempfile.mkstemp(prefix='.season-rollback-', dir=path.parent)
            try:
                os.fchmod(fd, path.stat().st_mode & 0o777)
                with os.fdopen(fd, 'w', encoding='utf-8') as output:
                    output.write(text)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temp, path)
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)
            official_call('event-reload', {}, timeout=15)
            restored = True
        except (OSError, RuntimeError):
            app.logger.exception('季节投票排期回滚失败')
        app.logger.info('季节投票排期失败 season=%s rollback=%s error=%s', season_id, restored, reload_error)
        return False, ('事件引擎未接受排期，已回滚' if restored else '事件引擎未接受排期，回滚失败，请人工检查'), backup

    @app.route('/vote', methods=['GET', 'POST'])
    def season_vote_page():
        today = vote_today()
        seasons = vote_available_seasons()
        error = None
        success = None
        if request.method == 'POST':
            ip = vote_client_ip()
            if not vote_throttle(ip):
                error = '提交过于频繁，请一分钟后再试'
            else:
                try:
                    payload = vote_signer.loads(request.form.get('nonce', ''), max_age=3600)
                    if payload.get('ip') != vote_ip_hash(ip):
                        raise BadSignature('ip')
                except BadSignature:
                    error = '页面已过期，请刷新后重试'
            if not error:
                player_id = request.form.get('player_id', '').strip().lower()[:64]
                try:
                    season = int(request.form.get('season', ''))
                except ValueError:
                    season = -1
                allowed = {item['number'] for item in seasons}
                if not PLAYER_ID_PATTERN.match(player_id):
                    error = '游戏 ID 格式不正确，需要完整的 UUID'
                elif season not in allowed:
                    error = '请选择要返场的季节'
                elif vote_player_row(player_id) is None:
                    error = '该游戏 ID 不存在，请确认后重新填写'
                else:
                    ip_hash = vote_ip_hash(ip)
                    connection = vote_connection(write=True)
                    if connection is None:
                        error = '投票服务暂不可用，请稍后再试'
                    else:
                        with closing(connection) as writer, writer:
                            duplicate_id = writer.execute(
                                'SELECT 1 FROM season_votes WHERE player_id=? AND vote_date=?', (player_id, today)).fetchone()
                            duplicate_ip = writer.execute(
                                'SELECT 1 FROM season_votes WHERE ip_hash=? AND vote_date=?', (ip_hash, today)).fetchone()
                            if duplicate_id:
                                error = '该游戏 ID 今天已经投过票了'
                            elif duplicate_ip:
                                error = '当前网络今天已经投过票了'
                            else:
                                writer.execute(
                                    'INSERT INTO season_votes(player_id,season,vote_date,ip_hash,created_at) VALUES (?,?,?,?,?)',
                                    (player_id, season, today, ip_hash, int(time.time())))
                                success = f'投票成功：{SEASON_NAMES.get(f"season_{season:02d}", f"第 {season} 季")}'
        counts = vote_counts(today)
        ranking = sorted(((item, counts.get(item['number'], 0)) for item in seasons),
                         key=lambda pair: (-pair[1], pair[0]['number']))
        nonce = vote_signer.dumps({'ip': vote_ip_hash(vote_client_ip())})
        return render_template('season_vote.html', today=today, seasons=seasons, ranking=ranking,
                               counts=counts, total=sum(counts.values()), history=vote_day_history(7),
                               nonce=nonce, error=error, success=success)

    @app.get('/admin/season-vote')
    @login_required
    def season_vote_admin():
        try:
            days = max(3, min(30, int(request.args.get('days', '7'))))
        except ValueError:
            days = 7
        today = vote_today()
        tomorrow = vote_today(1)
        seasons = vote_available_seasons()
        labels = {item['number']: item['label'] for item in seasons}
        today_counts = vote_counts(today)
        winner = vote_winner(today)
        totals = vote_totals()
        history = vote_day_history(days)
        schedule_state = None
        tomorrow_season = None
        if winner is not None:
            season_id = f'season_{winner:02d}'
            try:
                text = Path(app.config['SEASON_FILE']).read_text(encoding='utf-8')
                for window in season_editor.main_windows(text):
                    if window['id'] != season_id:
                        continue
                    start_local = window['start']
                    end_local = window['end']
                    tomorrow_season = {
                        'season': winner,
                        'label': labels.get(winner, season_id),
                        'season_id': season_id,
                        'start': start_local.strftime('%Y-%m-%d %H:%M'),
                        'end': end_local.strftime('%Y-%m-%d %H:%M'),
                        'covers_tomorrow': start_local.strftime('%Y-%m-%d') == tomorrow,
                    }
                    break
            except (OSError, ValueError, KeyError):
                tomorrow_season = None
        ranking = sorted(((item, today_counts.get(item['number'], 0), totals.get(item['number'], 0)) for item in seasons),
                         key=lambda row: (-row[1], -row[2], row[0]['number']))
        return render_template('season_vote_admin.html', today=today, tomorrow=tomorrow, days=days,
                               ranking=ranking, history=history, winner=winner, labels=labels,
                               tomorrow_season=tomorrow_season, total_today=sum(today_counts.values()),
                               total_all=sum(totals.values()))

    @app.post('/admin/season-vote/schedule')
    @login_required
    def season_vote_schedule():
        today = vote_today()
        winner = vote_winner(today)
        if winner is None:
            flash('今天还没有任何投票，无法提交排期。', 'error')
            return redirect(url_for('season_vote_admin'))
        season_id = f'season_{winner:02d}'
        start_text = f'{vote_today(1)}T00:00:00'
        end_text = f'{vote_today(2)}T00:00:00'
        try:
            ok, message, backup = schedule_season_window(season_id, start_text, end_text)
        except (OSError, ValueError) as exc:
            app.logger.exception('季节投票排期写入失败 season=%s', season_id)
            flash(f'排期写入失败：{exc}', 'error')
            return redirect(url_for('season_vote_admin'))
        audit_moderation(None, 'season_vote_schedule', '按投票结果提交季节排期',
                         {'season': winner, 'start': start_text, 'end': end_text, 'ok': ok,
                          'backup': backup.name if backup else None})
        flash(f'{message}：第 {winner} 季 · {start_text[:10]} 00:00 起 24 小时', 'success' if ok else 'error')
        return redirect(url_for('season_vote_admin'))

    def admin_account_rows():
        connection = admin_accounts_connection()
        if connection is None:
            return []
        with closing(connection):
            rows = connection.execute(
                'SELECT account_id, username, display_name, role, permissions, enabled, created_at, created_by, last_login_at '
                'FROM admin_accounts ORDER BY account_id').fetchall()
        return [dict(row, perms=admin_permissions(row['permissions'])) for row in rows]

    @app.route('/admin/admins', methods=['GET', 'POST'])
    @login_required
    def admin_accounts():
        error = None
        if request.method == 'POST':
            username = request.form.get('username', '').strip()[:32]
            password = request.form.get('password', '')
            display_name = request.form.get('display_name', '').strip()[:32]
            selected = [item for item in request.form.getlist('permissions') if item in ADMIN_PERMISSIONS]
            if not re.fullmatch(r'[A-Za-z0-9_.-]{3,32}', username):
                error = '账号需为 3-32 位字母、数字、下划线、点或短横线'
            elif hmac.compare_digest(username.encode(), str(app.config['ADMIN_USER']).encode()):
                error = '该账号名已被主管理员占用'
            elif len(password) < 8:
                error = '密码至少 8 位'
            elif not selected:
                error = '请至少分配一个权限'
            if not error:
                connection = admin_accounts_connection(write=True)
                try:
                    with closing(connection) as writer, writer:
                        writer.execute(
                            'INSERT INTO admin_accounts(username,password_hash,display_name,role,permissions,enabled,created_at,created_by) '
                            'VALUES (?,?,?,?,?,1,?,?)',
                            (username, generate_password_hash(password), display_name, 'sub',
                             json.dumps(selected), int(time.time()), current_admin()))
                    insert_admin_audit(None, None, current_admin(), 'admin_account', '创建子账号',
                                       {'username': username, 'permissions': selected})
                    flash(f'子账号 {username} 已创建。', 'success')
                    return redirect(url_for('admin_accounts'))
                except sqlite3.IntegrityError:
                    error = '该账号名已存在'
                except sqlite3.Error as exc:
                    app.logger.warning('创建子账号失败: %s', exc)
                    error = '创建失败，请查看服务日志'
        return render_template('admin_accounts.html', accounts=admin_account_rows(), error=error,
                               permission_labels=ADMIN_PERMISSIONS, permission_hints=ADMIN_PERMISSION_HINTS)

    @app.post('/admin/admins/<int:account_id>/update')
    @login_required
    def admin_account_update(account_id):
        connection = admin_accounts_connection(write=True)
        if connection is None:
            abort(404)
        display_name = request.form.get('display_name', '').strip()[:32]
        selected = [item for item in request.form.getlist('permissions') if item in ADMIN_PERMISSIONS]
        enabled = 1 if request.form.get('enabled') == '1' else 0
        if not selected:
            flash('请至少保留一个权限。', 'error')
            return redirect(url_for('admin_accounts'))
        with closing(connection) as writer, writer:
            cursor = writer.execute(
                'UPDATE admin_accounts SET display_name=?, permissions=?, enabled=? WHERE account_id=? AND role=?',
                (display_name, json.dumps(selected), enabled, account_id, 'sub'))
        if cursor.rowcount:
            insert_admin_audit(None, None, current_admin(), 'admin_account', '更新子账号',
                               {'account_id': account_id, 'permissions': selected, 'enabled': enabled})
            flash('子账号已更新。', 'success')
        else:
            flash('子账号不存在。', 'error')
        return redirect(url_for('admin_accounts'))

    @app.post('/admin/admins/<int:account_id>/password')
    @login_required
    def admin_account_password(account_id):
        password = request.form.get('password', '')
        if len(password) < 8:
            flash('密码至少 8 位。', 'error')
            return redirect(url_for('admin_accounts'))
        connection = admin_accounts_connection(write=True)
        if connection is None:
            abort(404)
        with closing(connection) as writer, writer:
            cursor = writer.execute('UPDATE admin_accounts SET password_hash=? WHERE account_id=? AND role=?',
                                    (generate_password_hash(password), account_id, 'sub'))
        if cursor.rowcount:
            insert_admin_audit(None, None, current_admin(), 'admin_account', '重置子账号密码', {'account_id': account_id})
            flash('密码已重置。', 'success')
        else:
            flash('子账号不存在。', 'error')
        return redirect(url_for('admin_accounts'))

    @app.post('/admin/admins/<int:account_id>/delete')
    @login_required
    def admin_account_delete(account_id):
        connection = admin_accounts_connection(write=True)
        if connection is None:
            abort(404)
        with closing(connection) as writer, writer:
            cursor = writer.execute('DELETE FROM admin_accounts WHERE account_id=? AND role=?', (account_id, 'sub'))
        if cursor.rowcount:
            insert_admin_audit(None, None, current_admin(), 'admin_account', '删除子账号', {'account_id': account_id})
            flash('子账号已删除。', 'success')
        else:
            flash('子账号不存在。', 'error')
        return redirect(url_for('admin_accounts'))

    @app.get('/admin/ban-requests')
    @login_required
    def ban_requests_page():
        connection = ban_requests_connection()
        rows = []
        if connection is not None:
            with closing(connection):
                if current_role() == 'admin':
                    rows = [dict(row) for row in connection.execute(
                        'SELECT * FROM ban_requests ORDER BY CASE status WHEN \'pending\' THEN 0 ELSE 1 END, created_at DESC LIMIT 200').fetchall()]
                else:
                    rows = [dict(row) for row in connection.execute(
                        'SELECT * FROM ban_requests WHERE requester=? ORDER BY created_at DESC LIMIT 100',
                        (current_admin(),)).fetchall()]
        if privacy_masking():
            for row in rows:
                row['target_user'] = PRIVACY_USER
                row['reason'] = privacy_text(row.get('reason'))
                row['decision_note'] = privacy_text(row.get('decision_note'))
        pending = sum(1 for row in rows if row['status'] == 'pending')
        return render_template('ban_requests.html', requests=rows, pending=pending,
                               is_admin=current_role() == 'admin')

    @app.post('/admin/ban-requests/<int:request_id>/approve')
    @login_required
    def ban_request_approve(request_id):
        if current_role() != 'admin':
            abort(403)
        note = request.form.get('note', '').strip()[:200]
        reader = ban_requests_connection()
        if reader is None:
            abort(404)
        with closing(reader):
            row = reader.execute('SELECT * FROM ban_requests WHERE request_id=?', (request_id,)).fetchone()
        if row is None:
            abort(404)
        if row['status'] != 'pending':
            flash('该申请已处理。', 'error')
            return redirect(url_for('ban_requests_page'))
        try:
            expires_at, infraction_id = execute_ban(row['target_user'], row['reason'], row['hours'])
        except RuntimeError as error:
            flash(f'封禁失败：{error}', 'error')
            return redirect(url_for('ban_requests_page'))
        if row['source'] == 'report' and row['source_ref']:
            try:
                save_report_decision(int(row['source_ref']), 'resolved', current_admin(), row['reason'])
            except (sqlite3.Error, ValueError):
                app.logger.warning('封禁审批后更新举报状态失败 request=%s', request_id)
        if row['source'] == 'chat' and row['source_ref']:
            close_moderation_case(int(row['source_ref']), current_admin(), 'ban', note or row['reason'], expires_at)
        writer = ban_requests_connection(write=True)
        with closing(writer) as writer_conn, writer_conn:
            writer_conn.execute(
                "UPDATE ban_requests SET status='approved',decided_by=?,decided_at=?,decision_note=?,infraction_id=? "
                "WHERE request_id=? AND status='pending'",
                (current_admin(), int(time.time()), note, infraction_id, request_id))
        insert_admin_audit(None, row['target_user'], current_admin(), 'ban_request', '批准封禁申请',
                           {'request_id': request_id, 'hours': row['hours'], 'source': row['source']})
        flash('封禁已生效。', 'success')
        return redirect(url_for('ban_requests_page'))

    @app.post('/admin/ban-requests/<int:request_id>/reject')
    @login_required
    def ban_request_reject(request_id):
        if current_role() != 'admin':
            abort(403)
        note = request.form.get('note', '').strip()[:200]
        reader = ban_requests_connection()
        row = None
        if reader is not None:
            with closing(reader):
                row = reader.execute('SELECT * FROM ban_requests WHERE request_id=?', (request_id,)).fetchone()
        if row is None:
            abort(404)
        connection = ban_requests_connection(write=True)
        if connection is None:
            abort(404)
        with closing(connection) as writer, writer:
            cursor = writer.execute(
                "UPDATE ban_requests SET status='rejected',decided_by=?,decided_at=?,decision_note=? WHERE request_id=? AND status='pending'",
                (current_admin(), int(time.time()), note, request_id))
        if cursor.rowcount:
            if row['source'] == 'chat' and row['source_ref']:
                reopen_moderation_case(int(row['source_ref']), f'封禁申请被驳回：{note or "主管理员未说明原因"}')
            insert_admin_audit(None, row['target_user'], current_admin(), 'ban_request', '驳回封禁申请',
                               {'request_id': request_id, 'note': note, 'reopened_case': row['source_ref']})
            flash('已驳回封禁申请，来源案件已重新打开。' if row['source'] == 'chat' else '已驳回封禁申请。', 'info')
        else:
            flash('该申请已处理。', 'error')
        return redirect(url_for('ban_requests_page'))

    UUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')

    def _bind_label(ts):
        try:
            return datetime.fromtimestamp(int(ts)).strftime('%Y-%m-%d %H:%M')
        except (TypeError, ValueError, OverflowError, OSError):
            return '—'

    def _normalize_binds(raw):
        if isinstance(raw, str):
            try:
                raw = json.loads(raw or '[]')
            except ValueError:
                raw = []
        if not isinstance(raw, list):
            return []
        return [b for b in raw if isinstance(b, dict)]

    @app.route('/admin/account-binds', methods=['GET', 'POST'])
    @login_required
    def account_binds():
        query = request.args.get('user_id', '').strip()
        error = None
        if request.method == 'POST':
            action = request.form.get('action', '')
            redirect_uid = request.form.get('user_id', '').strip() or request.form.get('from_user_id', '').strip()
            try:
                if action == 'unbind':
                    uid = request.form.get('user_id', '').strip()
                    btype = request.form.get('type', '').strip()
                    ext = request.form.get('external_id', '').strip()
                    if not UUID_RE.fullmatch(uid):
                        raise RuntimeError('玩家 UUID 格式不正确')
                    if btype not in ('Steam', 'Huawei') or not ext:
                        raise RuntimeError('绑定信息不完整')
                    official_call('bind-unbind', {'userId': uid, 'type': btype, 'externalId': ext})
                    insert_admin_audit(None, uid, current_admin(), 'players', '解绑外部账号',
                                       {'userId': uid, 'type': btype, 'externalId': ext})
                    flash(f'已解绑该 UUID 的 {btype} 账号（{ext[:12]}…）。', 'success')
                    return redirect(url_for('account_binds', user_id=uid))
                elif action == 'move':
                    from_uid = request.form.get('from_user_id', '').strip()
                    to_uid = request.form.get('to_user_id', '').strip()
                    bind_key = request.form.get('bind_key', '')
                    if not UUID_RE.fullmatch(from_uid) or not UUID_RE.fullmatch(to_uid):
                        raise RuntimeError('UUID 格式不正确（需为标准 36 位 UUID）')
                    if '|' not in bind_key:
                        raise RuntimeError('请选择要改绑的账号')
                    btype, ext = bind_key.split('|', 1)
                    if btype not in ('Steam', 'Huawei') or not ext:
                        raise RuntimeError('绑定信息不完整')
                    official_call('bind-move', {'fromUserId': from_uid, 'toUserId': to_uid,
                                                'type': btype, 'externalId': ext})
                    insert_admin_audit(None, to_uid, current_admin(), 'players', '改绑外部账号 UUID',
                                       {'fromUserId': from_uid, 'toUserId': to_uid, 'type': btype, 'externalId': ext})
                    flash(f'已把 {btype} 账号（{ext[:12]}…）从 {from_uid[:8]}… 改绑到 {to_uid[:8]}…。', 'success')
                    return redirect(url_for('account_binds', user_id=to_uid))
                elif action == 'attach':
                    uid = request.form.get('user_id', '').strip()
                    btype = request.form.get('type', '').strip()
                    ext = request.form.get('external_id', '').strip()
                    alias = request.form.get('alias', '').strip()[:64]
                    if not UUID_RE.fullmatch(uid):
                        raise RuntimeError('玩家 UUID 格式不正确')
                    if btype not in ('Steam', 'Huawei') or not ext:
                        raise RuntimeError('请填写账号类型与外部账号 ID')
                    if len(ext) > 128:
                        raise RuntimeError('外部账号 ID 过长')
                    official_call('bind-attach', {'userId': uid, 'type': btype, 'externalId': ext, 'alias': alias})
                    insert_admin_audit(None, uid, current_admin(), 'players', '绑定外部账号',
                                       {'userId': uid, 'type': btype, 'externalId': ext, 'alias': alias})
                    flash(f'已把 {btype} 账号（{ext[:12]}…）绑定到该 UUID。', 'success')
                    return redirect(url_for('account_binds', user_id=uid))
                else:
                    raise RuntimeError('未知操作')
            except RuntimeError as exc:
                flash(f'操作失败：{exc}', 'error')
                if redirect_uid:
                    return redirect(url_for('account_binds', user_id=redirect_uid))
                return redirect(url_for('account_binds'))

        bindings = []
        player_name = ''
        if query:
            if not UUID_RE.fullmatch(query):
                error = '玩家 UUID 格式不正确（应形如 11111111-2222-3333-4444-555555555555）。'
                query = ''
            else:
                data, err = official_safe('binds-read', {'userId': query})
                if err:
                    error = f'查询失败：{err}'
                else:
                    for b in _normalize_binds((data or {}).get('binds')):
                        bindings.append({
                            'type': str(b.get('type') or ''),
                            'external_id': str(b.get('external_id') or ''),
                            'alias': str(b.get('alias') or ''),
                            'bound_label': _bind_label(b.get('bound_at')),
                        })
                    try:
                        row = db().execute('SELECT username FROM users WHERE user_id=?', (query,)).fetchone()
                        player_name = (row['username'] if row else '') or ''
                    except sqlite3.Error:
                        player_name = ''

        # 最近绑定（前 100 条扁平显示）
        recent = []
        try:
            all_data, _all_err = official_safe('binds-all', {})
            flat = []
            for row in (all_data or {}).get('rows') or []:
                uid = str(row.get('userId') or '')
                for b in _normalize_binds(row.get('binds')):
                    flat.append({'user_id': uid, 'type': str(b.get('type') or ''),
                                 'external_id': str(b.get('external_id') or ''),
                                 'alias': str(b.get('alias') or ''),
                                 'bound_at': int(b.get('bound_at') or 0)})
            flat.sort(key=lambda r: -int(r.get('bound_at') or 0))
            names = {}
            uids = sorted({r['user_id'] for r in flat[:200]})
            if uids:
                marks = ','.join('?' * len(uids))
                for row in db().execute(f'SELECT user_id, username FROM users WHERE user_id IN ({marks})', uids):
                    names[row['user_id']] = row['username'] or ''
            for r in flat[:100]:
                r['username'] = names.get(r['user_id'], '')
                r['bound_label'] = _bind_label(r.get('bound_at'))
                recent.append(r)
        except sqlite3.Error:
            pass

        return render_template('account_binds.html', query=query, bindings=bindings, player_name=player_name,
                               recent=recent, error=error)

    @app.get('/admin/players')
    @login_required
    def players_list():
        search = request.args.get('search', '').strip()[:120]
        try:
            page_no = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page_no = 1
        escaped = search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        pattern = f'%{escaped}%'
        where = "WHERE u.user_id LIKE ? ESCAPE '\\' OR COALESCE(u.username, '') LIKE ? ESCAPE '\\'"
        connection = db()
        total = connection.execute(f'SELECT COUNT(*) FROM users u {where}', (pattern, pattern)).fetchone()[0]
        pages = max(1, math.ceil(total / PAGE_SIZE))
        page_no = min(page_no, pages)
        rows = connection.execute(
            'SELECT u.user_id, u.username, u.client_version, u.last_login, '
            'p.is_online, p.level_id FROM users u LEFT JOIN player_status p ON p.user_id=u.user_id '
            f'{where} ORDER BY COALESCE(u.last_login, 0) DESC LIMIT ? OFFSET ?',
            (pattern, pattern, PAGE_SIZE, (page_no - 1) * PAGE_SIZE),
        ).fetchall()
        table = {'headers': ['玩家', 'ID', '客户端', '地图', '最近登录', '状态'], 'rows': [
            [row['username'] or '未命名', row['user_id'], f"v{row['client_version']}" if row['client_version'] else '—',
             row['level_id'] or '—', row['last_login'] or '—', '在线' if row['is_online'] else '离线'] for row in rows],
                 'links': [url_for('player_profile', user_id=row['user_id']) for row in rows]}
        return module_page('玩家搜索', '只读查询玩家库，支持按 ID 或名称搜索。',
                           cards=[{'label': '玩家总数', 'value': total, 'hint': '只读统计'},
                                  {'label': '当前页', 'value': f'{page_no} / {pages}', 'hint': f'每页 {PAGE_SIZE} 条'}],
                           table=table, query={'action': url_for('players_list'), 'fields': [{'name': 'search', 'label': '搜索玩家', 'value': search, 'type': 'search'}]},
                           note='仅读取数据库；不修改官方账号、设备或会话数据。')

    @app.get('/admin/players/profile')
    @login_required
    def players_profile_entry():
        player = player_arg()
        if player:
            return redirect(url_for('player_profile', user_id=player))
        return module_page('玩家资料', '查看玩家完整资料。',
                           query={'action': url_for('players_profile_entry'), 'fields': [{'name': 'player', 'label': '玩家 ID', 'value': ''}]})

    @app.get('/admin/players/<user_id>')
    @login_required
    def player_profile(user_id):
        if len(user_id) > 128:
            abort(404)
        data, error = official_safe('user', {'userId': user_id})
        user = (data or {}).get('user') or {}
        currency = (data or {}).get('currency') or {}
        status = (data or {}).get('status') or {}
        table = {'headers': ['字段', '值'], 'rows': [
            ['玩家 ID', user.get('user_id', user_id)], ['用户名', user.get('username') or '—'],
            ['用户组', (data or {}).get('group') or '—'], ['登录方式', user.get('login_type') or '—'],
            ['设备', user.get('device_name') or '—'], ['客户端版本', user.get('client_version') or '—'],
            ['最近登录', user.get('last_login') or '—'], ['所在地图', status.get('level_id') or '—'],
            ['蜡烛', currency.get('candles', '—')], ['爱心', currency.get('hearts', '—')],
            ['烛光', currency.get('wax', '—')], ['季节蜡烛', currency.get('season_candle', '—')],
            ['升华蜡烛', currency.get('prestige', '—')],
        ]}
        return module_page('玩家资料', '查看玩家账号、在线状态与基础资料。',
                           cards=[{'label': '玩家', 'value': user.get('username') or '未命名', 'hint': user_id},
                                  {'label': '在线', 'value': '在线' if status.get('is_online') else '离线', 'hint': '实时状态'}],
                           table=table, back=url_for('players_list'),
                           ops=['user', 'username', 'currency'], note=error)

    @app.get('/admin/players/height')
    @login_required
    def player_height():
        player = player_arg()
        presets = height_presets()
        current_height = None
        source = '—'
        error = None
        empty_reason = ''
        empty_hint = ''
        if player:
            data, error = official_safe('height-read', {'userId': player})
            if isinstance(data, dict) and data.get('height') is not None:
                try:
                    current_height = float(data['height'])
                    source = '官方外观数据' if data.get('path') == 'official' else '官方数据库外观表'
                except (TypeError, ValueError):
                    current_height = None
            elif error:
                if '不存在' in error:
                    empty_reason = '未找到该玩家'
                    empty_hint = '这个 ID 不在本服账号库中，请确认是否来自其他服务器、是否复制完整，或改用玩家搜索按用户名查找。'
                elif '外观记录' in error or 'outfit' in error.lower():
                    empty_reason = '该玩家还没有外观数据'
                    empty_hint = '账号已注册但尚未进入游戏生成外观记录，请让玩家先登录并进入一次游戏。'
                else:
                    empty_reason = '没有读取到该玩家的身高数据'
                    empty_hint = error
        current_value = height_preset_value(current_height) if current_height is not None else '0.00'
        current_label = next((item['label'] for item in presets if item['value'] == current_value), '—')
        return render_template('height.html', player=player, presets=presets, current_height=current_height,
                               current_value=current_value, current_label=current_label, source=source, error=error,
                               empty_reason=empty_reason, empty_hint=empty_hint)

    @app.post('/admin/players/height')
    @login_required
    def player_height_save():
        player = request.form.get('player', '').strip()[:128]
        raw = request.form.get('height', '')
        allowed = {item['value'] for item in height_presets()}
        if not player or raw not in allowed:
            flash('请选择有效的身高号数。', 'error')
            return redirect(url_for('player_height', player=player))
        try:
            official_call('height-set', {'userId': player, 'height': float(raw)})
        except RuntimeError as error:
            flash(f'身高保存失败：{error}', 'error')
            return redirect(url_for('player_height', player=player))
        app.logger.info('管理员通过官方插件修改玩家身高 user=%s height=%s', player, raw)
        flash(f'身高已保存为 {raw}。', 'success')
        return redirect(url_for('player_height', player=player))

    @app.get('/admin/players/online')
    @login_required
    def players_online():
        data, error = official_safe('online')
        rows = (data or {}).get('rows', [])
        table = {'headers': ['玩家', 'ID', '所在地图', '在线标记'], 'rows': [
            [row.get('username') or '未命名', row.get('user_id'), (row.get('status') or {}).get('level_id') or '—', '在线'] for row in rows]}
        return module_page('在线状态', '当前在线玩家列表。',
                           cards=[{'label': '在线连接', 'value': (data or {}).get('count', 0), 'hint': '实时连接'}],
                           table=table if rows else None, note=error or (data or {}).get('source'))

    @app.get('/admin/players/playtime')
    @login_required
    def playtime_stats():
        search = request.args.get('search', '').strip()[:120]
        try:
            page_no = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page_no = 1
        data, error = official_safe('playtime-stats', {'search': search, 'page': page_no, 'pageSize': PAGE_SIZE})
        data = data if isinstance(data, dict) else {}

        def duration_text(seconds):
            seconds = max(0, int(round(float(seconds or 0))))
            if seconds < 60:
                return f'{seconds} 秒'
            days, rem = divmod(seconds, 86400)
            hours, rem = divmod(rem, 3600)
            minutes = rem // 60
            if days:
                return f'{days} 天 {hours} 小时'
            if hours:
                return f'{hours} 小时 {minutes} 分'
            return f'{minutes} 分'

        def time_text(ms):
            if not ms:
                return '—'
            return datetime.fromtimestamp(int(ms) / 1000, BEIJING_TZ).strftime('%m-%d %H:%M')

        def hours_value(seconds):
            return round(max(0.0, float(seconds or 0)) / 3600.0, 1)

        def build_line_chart(labels, series, unit, show_every=1):
            values = [float(v or 0) for item in series for v in item.get('values', [])]
            raw_max = max(values, default=0.0)
            if raw_max <= 0:
                max_val = 1.0
            else:
                exp = math.floor(math.log10(raw_max))
                base = 10 ** exp
                frac = raw_max / base
                nice = 1 if frac <= 1 else 2 if frac <= 2 else 5 if frac <= 5 else 10
                max_val = float(nice * base)
            width, height = 640, 220
            left, right, top, bottom = 46, 14, 14, 30
            plot_w = width - left - right
            plot_h = height - top - bottom
            base_y = top + plot_h
            count = len(labels)
            xs = [left + (plot_w * index / (count - 1) if count > 1 else plot_w / 2) for index in range(count)]
            ticks = []
            for index in range(5):
                value = max_val * index / 4.0
                y = base_y - plot_h * index / 4.0
                label = f'{value:.0f}' if unit == '人' else f'{value:.1f}'.rstrip('0').rstrip('.')
                ticks.append({'y': round(y, 1), 'label': label})
            x_labels = [{'x': round(xs[index], 1), 'text': labels[index]}
                        for index in range(count) if index % show_every == 0 or index == count - 1]
            built = []
            for item in series:
                vals = [max(0.0, float(v or 0)) for v in item.get('values', [])]
                points = []
                for index, value in enumerate(vals):
                    x = xs[index] if index < len(xs) else xs[-1]
                    y = base_y - plot_h * (value / max_val)
                    points.append((round(x, 1), round(y, 1)))
                path = 'M ' + ' L '.join(f'{x},{y}' for x, y in points)
                dots = [{'x': points[index][0], 'y': points[index][1],
                         'title': f"{item.get('name', '')} · {labels[index]} · {vals[index]:g} {unit}"}
                        for index in range(min(len(labels), len(points)))]
                built.append({'name': item.get('name', ''), 'color': item.get('color', '#2f67e8'),
                              'path': path, 'dots': dots})
            return {'width': width, 'height': height, 'left': left, 'right': right, 'top': top, 'bottom': bottom,
                    'base_y': base_y, 'plot_w': plot_w, 'plot_h': plot_h, 'ticks': ticks,
                    'x_labels': x_labels, 'series': built, 'unit': unit}

        cards_data = data.get('cards') if isinstance(data.get('cards'), dict) else {}
        cards = []
        for key, label, tone in [('today', '今日在线时长', 'today'), ('7d', '近 7 天在线时长', 'week'),
                                 ('30d', '近 30 天在线时长', 'month'), ('all', '累计在线时长', 'all')]:
            item = cards_data.get(key) if isinstance(cards_data.get(key), dict) else {}
            users = int(item.get('users', 0) or 0)
            seconds = float(item.get('seconds', 0) or 0)
            cards.append({'key': key, 'label': label, 'tone': tone,
                          'value': duration_text(seconds),
                          'users': users, 'avg': duration_text(seconds / users if users else 0)})
        api_rows = data.get('rows') if isinstance(data.get('rows'), list) else []
        table = None
        if api_rows:
            table = {
                'headers': ['玩家', 'ID', '今日', '近 7 天', '近 30 天', '累计', '会话次数', '最近上线'],
                'rows': [[row.get('username') or '未命名', row.get('user_id'),
                          duration_text(row.get('today', row.get('seconds', 0))),
                          duration_text(row.get('seven', row.get('seconds', 0))),
                          duration_text(row.get('thirty', row.get('seconds', 0))),
                          duration_text(row.get('all', row.get('seconds', 0))),
                          str(row.get('sessions', 0)), time_text(row.get('last_start'))] for row in api_rows],
                'links': [url_for('player_profile', user_id=row.get('user_id')) for row in api_rows] if can('players') else [],
            }
        daily_raw = data.get('daily') if isinstance(data.get('daily'), list) else []
        daily = []
        for item in daily_raw:
            seconds = max(0.0, float(item.get('seconds') or 0))
            daily.append({'date': item.get('date') or '', 'label': item.get('label') or '',
                          'hours': hours_value(seconds), 'users': int(item.get('users', 0) or 0),
                          'peak': int(item.get('peak', 0) or 0)})
        hourly_raw = data.get('hourly') if isinstance(data.get('hourly'), list) else []
        hourly_by_hour = {int(item.get('hour', 0)): item for item in hourly_raw if isinstance(item, dict)}
        hourly = []
        for hour in range(24):
            item = hourly_by_hour.get(hour, {})
            seconds = max(0.0, float(item.get('seconds') or 0))
            hourly.append({'hour': hour, 'label': f'{hour:02d}', 'hours': hours_value(seconds)})
        peak = max(hourly, key=lambda item: item['hours'], default=None)
        daily_peak = max(daily, key=lambda item: item['hours'], default=None)
        online_peak = max(daily, key=lambda item: item['peak'], default=None)
        online_active = max(daily, key=lambda item: item['users'], default=None)
        chart_duration = build_line_chart([item['label'] for item in daily],
                                          [{'name': '在线时长', 'color': '#2f67e8', 'values': [item['hours'] for item in daily]}],
                                          '小时', show_every=1)
        chart_online = build_line_chart([item['label'] for item in daily],
                                        [{'name': '活跃玩家', 'color': '#0f9f84', 'values': [item['users'] for item in daily]},
                                         {'name': '峰值同时在线', 'color': '#d08a2e', 'values': [item['peak'] for item in daily]}],
                                        '人', show_every=2)
        chart_hourly = build_line_chart([item['label'] for item in hourly],
                                        [{'name': '在线时长', 'color': '#16a085', 'values': [item['hours'] for item in hourly]}],
                                        '小时', show_every=3)
        avg_all = cards[-1]['avg'] if cards else '0 秒'
        current_page = int(data.get('page') or page_no)
        pages = int(data.get('pages') or 1)
        next_page = {'page': current_page, 'pages': pages,
                     'prev': url_for('playtime_stats', search=search, page=current_page - 1) if current_page > 1 else None,
                     'next': url_for('playtime_stats', search=search, page=current_page + 1) if current_page < pages else None}
        coverage_ms = int(data.get('coverageStart') or 0)
        coverage_text = datetime.fromtimestamp(coverage_ms / 1000, BEIJING_TZ).strftime('%Y-%m-%d %H:%M') if coverage_ms else '本次上线后'
        note = error or ('数据来源：admin-bridge 通过官方插件事件 onPlayerConnect / onPlayerDisconnect 实时统计并持久化；统计自 ' + coverage_text + ' 起。')
        if data.get('backfillRunning'):
            note += ' 历史连接日志回填中，完成后刷新页面查看完整历史时长。'
        elif data.get('backfillError'):
            note += ' 历史日志回填异常：' + str(data.get('backfillError'))[:160]
        return render_template('playtime.html', cards=cards, table=table, search=search,
                               chart_duration=chart_duration, chart_online=chart_online, chart_hourly=chart_hourly,
                               daily_peak=daily_peak, online_peak=online_peak, online_active=online_active,
                               peak=peak, avg_all=avg_all,
                               next_page=next_page, note=note, total=int(data.get('total') or 0))

    @app.get('/admin/players/items')
    @login_required
    def player_items():
        player = player_arg()
        kind = request.args.get('catalog', 'items')
        if kind not in ('items', 'consumables', 'buffs'):
            kind = 'items'
        search = request.args.get('q', '').strip()[:80]
        try:
            page_no = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page_no = 1
        data = error = None
        if player:
            data, error = official_safe('inventory', {'userId': player, 'limit': 50})
        unlocks = (data or {}).get('unlocks', [])
        owned = (data or {}).get('consumables', [])
        source = choices[kind]
        if search:
            needle = search.lower()
            source = [(value, label) for value, label in source if needle in label.lower() or needle in value]
        per_page = 50
        pages = max(1, math.ceil(len(source) / per_page))
        page_no = min(page_no, pages)
        slice_rows = source[(page_no - 1) * per_page: page_no * per_page]
        table = {'headers': ['名称 / 定义', 'ID'], 'rows': [[label, value] for value, label in slice_rows]}
        tabs = [
            {'label': f'物品（{len(choices["items"])}）', 'url': url_for('player_items', catalog='items', player=player, q=search), 'active': kind == 'items'},
            {'label': f'消耗品（{len(choices["consumables"])}）', 'url': url_for('player_items', catalog='consumables', player=player, q=search), 'active': kind == 'consumables'},
            {'label': f'Buff（{len(choices["buffs"])}）', 'url': url_for('player_items', catalog='buffs', player=player, q=search), 'active': kind == 'buffs'},
        ]
        return module_page('物品 / 消耗品', '可搜索静态目录；发放物品与消耗品。',
                           cards=[{'label': '目录条目', 'value': len(choices[kind]), 'hint': '内置目录'},
                                  {'label': '筛选结果', 'value': len(source), 'hint': f'第 {page_no} / {pages} 页'},
                                  {'label': '玩家已载入解锁', 'value': len(unlocks), 'hint': '分页上限 50'},
                                  {'label': '玩家消耗品记录', 'value': len(owned), 'hint': '分页上限 50'}],
                           table=table, tabs=tabs,
                           query={'action': url_for('player_items'), 'fields': [
                               {'name': 'player', 'label': '玩家 ID', 'value': player},
                               {'name': 'catalog', 'label': '目录', 'value': kind, 'type': 'hidden'},
                               {'name': 'q', 'label': '搜索名称或 ID', 'value': search, 'type': 'search'}]},
                           next_page={'page': page_no, 'pages': pages,
                                      'prev': url_for('player_items', catalog=kind, player=player, q=search, page=page_no - 1) if page_no > 1 else None,
                                      'next': url_for('player_items', catalog=kind, player=player, q=search, page=page_no + 1) if page_no < pages else None},
                           ops=['inventory', 'unlock', 'consumable'], note=error)

    @app.get('/admin/players/buffs')
    @login_required
    def player_buffs():
        player = player_arg()
        search = request.args.get('q', '').strip()[:80]
        data = error = None
        if player:
            data, error = official_safe('player-data', {'userId': player})
        active = (data or {}).get('buffs', [])
        catalog = choices['buffs']
        if search:
            needle = search.lower()
            catalog = [(value, label) for value, label in catalog if needle in label.lower() or needle in value]
        table = {'headers': ['Buff 名称 / 定义', 'ID'], 'rows': [[label, value] for value, label in catalog[:60]]}
        active_table = {'headers': ['玩家生效 Buff', '生效至', '来源'], 'rows': [[row.get('buff_id'), row.get('active_until') or '—', row.get('giver_user_id') or '—'] for row in active]}
        return module_page('Buff / 存档', '查看玩家 Buff 与存档数据。',
                           cards=[{'label': '生效中 Buff', 'value': len(active), 'hint': '当前生效'},
                                  {'label': 'Buff 定义', 'value': len(choices['buffs']), 'hint': '可搜索'},
                                  {'label': '存档版本', 'value': ((data or {}).get('userdata') or {}).get('version', '—'), 'hint': '存档数据'}],
                           tables=[active_table if active else None, table],
                           query={'action': url_for('player_buffs'), 'fields': [
                               {'name': 'player', 'label': '玩家 ID', 'value': player},
                               {'name': 'q', 'label': '搜索 Buff 名称或 ID', 'value': search, 'type': 'search'}]},
                           ops=['player-data', 'buff', 'outfit-save', 'userdata-save'], note=error)

    @app.route('/admin/economy', methods=['GET', 'POST'])
    @login_required
    def economy():
        path = Path(app.config['WAX_YIELD_FILE'])
        multiplier = 5
        try:
            multiplier = int(json.loads(path.read_text(encoding='utf-8')).get('multiplier', 5))
        except (OSError, ValueError, TypeError):
            pass
        if request.method == 'POST':
            try:
                value = int(request.form.get('multiplier', ''))
                if not 1 <= value <= 100:
                    raise ValueError
            except ValueError:
                flash('倍率请输入 1 至 100 的整数。', 'error')
                return redirect(url_for('economy'))
            payload = json.dumps({'multiplier': value}, separators=(',', ':')).encode('utf-8')
            fd, temporary = tempfile.mkstemp(prefix='.wax-', dir=path.parent)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, 'wb') as output:
                    output.write(payload); output.flush(); os.fsync(output.fileno())
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            flash('烛火倍率已保存，即时生效。', 'success')
            return redirect(url_for('economy'))
        return module_page('货币与奖励', '查看与调整货币，配置烛火倍率。',
                           cards=[{'label': '烛火倍率', 'value': f'{multiplier}×', 'hint': '即时生效'},
                                  {'label': '货币写入', 'value': '支持', 'hint': '实时到账'}],
                           form={'action': url_for('economy'), 'label': '烛火倍率', 'name': 'multiplier', 'value': multiplier},
                           links=[{'label': '全服统一发放', 'url': url_for('economy_bulk')}],
                           ops=['currency', 'currency-read'])

    def spell_catalog():
        try:
            rows = json.loads(Path(app.config['CONSUMABLE_DEFS']).read_text(encoding='utf-8'))['get_consumable_defs']
        except (OSError, ValueError, TypeError, KeyError):
            return []
        return [{'id': row['id'], 'name': row.get('name') or str(row['id'])}
                for row in rows if row.get('category') == 'spell' and type(row.get('id')) is int]

    def currency_catalog():
        try:
            rows = json.loads(Path(app.config['CURRENCY_DEFS']).read_text(encoding='utf-8'))['currencies']
        except (OSError, ValueError, TypeError, KeyError):
            return []
        return [{'field': row['dbField'], 'name': row.get('name') or row['dbField']}
                for row in rows if row.get('dbField')]

    BULK_BATCH_USERS = 25
    STATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'state')
    BULK_JOB_FILE = os.path.join(STATE_DIR, 'bulk_job.json')
    BULK_LEDGER_FILE = os.path.join(STATE_DIR, 'bulk_granted.json')

    def read_json_file(path):
        try:
            with open(path, encoding='utf-8') as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def write_json_file(path, data):
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        tmp = f'{path}.tmp'
        with open(tmp, 'w', encoding='utf-8') as handle:
            json.dump(data, handle, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def bulk_ledger():
        ledger = read_json_file(BULK_LEDGER_FILE)
        if not isinstance(ledger.get('granted'), dict):
            ledger['granted'] = {}
        return ledger

    def bulk_users():
        data, error = official_safe('users-all')
        rows = (data or {}).get('rows') if isinstance(data, dict) else None
        return [row for row in (rows or []) if isinstance(row, dict) and row.get('user_id')], error

    def clear_bulk_job():
        try:
            os.remove(BULK_JOB_FILE)
        except FileNotFoundError:
            pass

    def load_bulk_job():
        job = read_json_file(BULK_JOB_FILE)
        required = ('mode', 'userIds', 'index', 'phase', 'fields', 'spells')
        return job if all(key in job for key in required) and job['userIds'] else None

    def run_bulk_step(job):
        chunk = job['userIds'][job['index']:job['index'] + BULK_BATCH_USERS]
        if not chunk:
            return True, None
        if job['phase'] == 'currency':
            data, error = official_safe('grant-currency-users', {
                'userIds': chunk, 'fields': job['fields'], 'amount': job['amount_currency']})
            if error:
                return False, error
            job['operations_currency'] += data.get('operations', 0)
            job['phase'] = 'spells'
            write_json_file(BULK_JOB_FILE, job)
            return False, None
        data, error = official_safe('grant-spells-users', {
            'userIds': chunk, 'spellIds': job['spells'], 'amount': job['amount_spell']})
        if error:
            return False, error
        job['operations_spells'] += data.get('operations', 0)
        job['index'] += len(chunk)
        job['phase'] = 'currency'
        ledger = bulk_ledger()
        now = int(time.time())
        for user_id in chunk:
            ledger['granted'][user_id] = now
        ledger['last_run_at'] = now
        ledger['last_mode'] = job['mode']
        write_json_file(BULK_LEDGER_FILE, ledger)
        write_json_file(BULK_JOB_FILE, job)
        return job['index'] >= len(job['userIds']), None

    def currency_ws_payload(row):
        try:
            rows = json.loads(Path(app.config['CURRENCY_DEFS']).read_text(encoding='utf-8'))['currencies']
        except (OSError, ValueError, TypeError, KeyError):
            rows = []
        payload = {}
        if not isinstance(row, dict):
            return payload
        for item in rows:
            if not isinstance(item, dict):
                continue
            field = item.get('dbField')
            if not field:
                continue
            try:
                value = int(row.get(field))
            except (TypeError, ValueError):
                continue
            if value >= 0:
                payload[str(item.get('apiField') or field)] = value
        return payload

    def dye_catalog():
        return [row for row in currency_catalog() if row['field'].startswith('color_')]

    @app.route('/admin/dyes', methods=['GET', 'POST'])
    @login_required
    def dyes():
        catalog = dye_catalog()
        allowed = {row['field'] for row in catalog}
        result = None
        pending = None
        if request.method == 'POST':
            selected = [field for field in request.form.getlist('fields') if field in allowed]
            try:
                amount = int(request.form.get('amount', '99'))
            except ValueError:
                amount = 0
            if not selected:
                flash('请至少选择一种染料。', 'error')
            elif not 1 <= amount <= 1000000:
                flash('数量需在 1 至 1000000 之间。', 'error')
            elif request.form.get('target') == 'all':
                if request.form.get('confirm', '').strip() != '全服发放染料':
                    flash('全服发放请在确认框输入“全服发放染料”。', 'error')
                else:
                    try:
                        offset = max(0, int(request.form.get('offset', '0')))
                    except ValueError:
                        offset = 0
                    data, error = official_safe('grant-currency-all', {
                        'fields': selected, 'amount': amount, 'offset': offset, 'limit': 50, 'notify': True})
                    if error:
                        flash(f'发放失败：{error}', 'error')
                    else:
                        result = {'mode': 'all', 'fieldsCount': len(selected), 'amount': amount, **data}
                        if not data.get('done'):
                            pending = {'offset': data.get('nextOffset', 0), 'amount': amount,
                                       'selected': selected}
            else:
                user_id = request.form.get('user_id', '').strip()
                if not user_id:
                    flash('请填写玩家 ID。', 'error')
                else:
                    operations = 0
                    failures = []
                    for field in selected:
                        data, error = official_safe('currency', {
                            'userId': user_id, 'field': field, 'operation': 'add', 'amount': amount})
                        if error:
                            failures.append(f'{field}: {error}')
                        else:
                            operations += 1
                    pushed = False
                    if operations:
                        row_data, _row_error = official_safe('currency-read', {'userId': user_id})
                        payload = currency_ws_payload(row_data) if isinstance(row_data, dict) else {}
                        if payload:
                            ws_data, _ws_error = official_safe('ws-send', {
                                'userId': user_id,
                                'message': {'type': 'inbox_attachment', 'update_currency': payload}})
                            pushed = bool(ws_data and ws_data.get('delivered'))
                        app.logger.info('dye grant user=%s fields=%s amount=%s operations=%s ws_pushed=%s',
                                        user_id, len(selected), amount, operations, pushed)
                    result = {'mode': 'single', 'userId': user_id, 'operations': operations,
                              'failures': failures, 'fieldsCount': len(selected), 'amount': amount,
                              'pushed': pushed}
        data, users_error = official_safe('users-all')
        users = (data or {}).get('rows') or []
        return render_template('dyes.html', dyes=catalog, users=users, users_error=users_error,
                               result=result, pending=pending)

    @app.route('/admin/economy/bulk', methods=['GET', 'POST'])
    @login_required
    def economy_bulk():
        currencies = currency_catalog()
        spells = spell_catalog()
        job = load_bulk_job()
        step_error = None
        if request.method == 'POST':
            if request.form.get('action') == 'cancel':
                clear_bulk_job()
                flash('已取消未完成的发放任务。', 'success')
                return redirect(url_for('economy_bulk'))
            if request.form.get('action') == 'continue':
                if not job:
                    flash('没有进行中的发放任务。', 'error')
                    return redirect(url_for('economy_bulk'))
            else:
                mode = request.form.get('mode', 'new')
                if mode not in ('new', 'all'):
                    flash('发放对象无效。', 'error')
                    return redirect(url_for('economy_bulk'))
                expected = '补发新玩家' if mode == 'new' else '全服发放'
                if request.form.get('confirm', '').strip() != expected:
                    flash(f'请在确认框输入“{expected}”后再执行。', 'error')
                    return redirect(url_for('economy_bulk'))
                try:
                    amount_currency = int(request.form.get('amount_currency', '9999'))
                    amount_spell = int(request.form.get('amount_spell', '99'))
                    if not 1 <= amount_currency <= 1000000 or not 1 <= amount_spell <= 1000:
                        raise ValueError
                except ValueError:
                    flash('数量超出允许范围。', 'error')
                    return redirect(url_for('economy_bulk'))
                selected_fields = [field for field in request.form.getlist('fields') if field]
                selected_spells = [int(value) for value in request.form.getlist('spells') if value.isdigit()]
                if not selected_fields or not selected_spells:
                    flash('货币和魔法至少要各选择一项。', 'error')
                    return redirect(url_for('economy_bulk'))
                users, user_error = bulk_users()
                if user_error:
                    flash(f'读取玩家列表失败：{user_error}', 'error')
                    return redirect(url_for('economy_bulk'))
                granted = set(bulk_ledger()['granted'])
                target = users if mode == 'all' else [user for user in users if user['user_id'] not in granted]
                if not target:
                    flash('没有需要发放的玩家：新注册为 0 人。', 'success')
                    return redirect(url_for('economy_bulk'))
                job = {'mode': mode, 'userIds': [user['user_id'] for user in target],
                       'index': 0, 'phase': 'currency',
                       'fields': selected_fields, 'spells': selected_spells,
                       'amount_currency': amount_currency, 'amount_spell': amount_spell,
                       'operations_currency': 0, 'operations_spells': 0,
                       'started_at': int(time.time())}
                write_json_file(BULK_JOB_FILE, job)
            done, step_error = run_bulk_step(job)
            if step_error:
                flash(f'本批执行失败，已暂停：{step_error}', 'error')
                return redirect(url_for('economy_bulk'))
            if done:
                clear_bulk_job()
                session['bulk_result'] = {'mode': job['mode'], 'users': len(job['userIds']),
                                          'currency_ops': job['operations_currency'],
                                          'spell_ops': job['operations_spells'],
                                          'currency_fields': len(job['fields']), 'spells': len(job['spells']),
                                          'amount_currency': job['amount_currency'],
                                          'amount_spell': job['amount_spell']}
                flash('发放全部批次已完成。', 'success')
            else:
                flash(f'本批完成，进度 {job["index"]}/{len(job["userIds"])}。', 'success')
            return redirect(url_for('economy_bulk'))
        users, user_error = bulk_users()
        ledger = bulk_ledger()
        granted = ledger['granted']
        new_count = len([user for user in users if user['user_id'] not in granted])
        last_run_text = time.strftime('%Y-%m-%d %H:%M', time.localtime(ledger['last_run_at'])) if ledger.get('last_run_at') else '—'
        return render_template('bulk_grant.html', currencies=currencies, spells=spells,
                               result=session.pop('bulk_result', None), job=job, step_error=step_error,
                               batch_users=BULK_BATCH_USERS, new_count=new_count, total_count=len(users),
                               ledger_count=len(granted), last_run_text=last_run_text,
                               users_error=user_error)

    DAILY_DIFFICULTIES = [('easy', '简单'), ('fair', '标准'), ('hard', '困难')]
    QUEST_STATUS_LABELS = {'active': '进行中', 'completed': '已完成', 'claimed': '已领取', 'failed': '已失败'}
    QUEST_TYPE_LABELS = {'daily': '每日', 'event': '活动', 'season': '季节', 'world': '世界', 'side': '支线'}

    @app.route('/admin/tasks/daily', methods=['GET', 'POST'])
    @login_required
    def tasks_daily():
        data, error = official_safe('daily')
        config = dict((data or {}).get('config') or {})
        schedule = (data or {}).get('schedule') or {}
        dates = (data or {}).get('dates') or {}
        schedule_data, schedule_error = official_safe('daily-schedule')
        lineup_rows = (schedule_data or {}).get('rows') or []
        stats_data, stats_error = official_safe('daily-stats')
        stats_rows = (stats_data or {}).get('rows') or []
        if isinstance(dates, dict):
            today = dates.get('todayStr', '—')
            tomorrow = dates.get('tomorrowStr', '—')
        elif isinstance(dates, list) and dates:
            today = dates[0]
            tomorrow = dates[1] if len(dates) > 1 else '—'
        else:
            today = tomorrow = '—'
        today_lineup = [row for row in lineup_rows if (schedule_data or {}).get('todayStr') and row.get('epoch')]
        if request.method == 'POST':
            if error:
                flash(f'读取每日任务配置失败：{error}', 'error')
                return redirect(url_for('tasks_daily'))
            difficulty_values = {value for value, _ in DAILY_DIFFICULTIES}
            today_difficulty = request.form.get('todayDifficulty', '').strip()
            tomorrow_difficulty = request.form.get('tomorrowDifficulty', '').strip()
            if today_difficulty not in difficulty_values or tomorrow_difficulty not in difficulty_values:
                flash('请选择有效的每日任务难度。', 'error')
                return redirect(url_for('tasks_daily'))
            known_quests = {value for value, _ in choices['quests']}
            today_quests = [value for value in request.form.getlist('todayCustomQuests') if value in known_quests]
            tomorrow_quests = [value for value in request.form.getlist('tomorrowCustomQuests') if value in known_quests]
            config['todayDifficulty'] = today_difficulty
            config['todayCustomQuests'] = today_quests
            config['tomorrowDifficulty'] = tomorrow_difficulty
            config['tomorrowCustomQuests'] = tomorrow_quests
            try:
                official_call('daily-config', {'config': config})
            except RuntimeError as save_error:
                flash(f'保存每日任务配置失败：{save_error}', 'error')
                return redirect(url_for('tasks_daily'))
            app.logger.info('管理员更新每日任务配置 today=%s tomorrow=%s', today_difficulty, tomorrow_difficulty)
            flash('每日任务配置已保存；如需立即生成今天的阵容，可执行“刷新每日任务阵容”。', 'success')
            return redirect(url_for('tasks_daily'))
        quest_ids = {value for value, _ in choices['quests']}
        today_quests = [value for value in (config.get('todayCustomQuests') or []) if value in quest_ids]
        tomorrow_quests = [value for value in (config.get('tomorrowCustomQuests') or []) if value in quest_ids]
        difficulty_options = list(DAILY_DIFFICULTIES)
        for value in (config.get('todayDifficulty'), config.get('tomorrowDifficulty')):
            if value and value not in {item[0] for item in difficulty_options}:
                difficulty_options.append((value, value))
        return render_template('tasks_daily.html', today=today, tomorrow=tomorrow,
                               config=config, quests=choices['quests'],
                               today_quests=today_quests, tomorrow_quests=tomorrow_quests,
                               difficulties=difficulty_options, schedule=schedule, error=error,
                               lineup_rows=lineup_rows, schedule_error=schedule_error,
                               stats_rows=stats_rows, stats_error=stats_error)

    @app.post('/admin/tasks/daily/refresh')
    @login_required
    def tasks_daily_refresh():
        try:
            official_call('daily-refresh', {}, timeout=30)
            flash('已重新生成今日每日任务阵容。', 'success')
        except RuntimeError as error:
            flash(f'刷新失败：{error}', 'error')
        return redirect(url_for('tasks_daily'))

    @app.get('/admin/tasks/progress')
    @login_required
    def tasks_progress():
        player = player_arg(); data = error = None
        if player:
            data, error = official_safe('quests', {'userId': player, 'limit': 100})
        rows = data if isinstance(data, list) else []
        def _time(value):
            if not value:
                return '—'
            try:
                return time.strftime('%Y-%m-%d %H:%M', time.localtime(int(value)))
            except (ValueError, TypeError, OSError):
                return str(value)
        table = None
        if rows:
            table = {'headers': ['任务名', '类型', '状态', '进度', '完成条件', '到期'], 'rows': [
                [row.get('quest_name') or '—',
                 QUEST_TYPE_LABELS.get(row.get('quest_type'), row.get('quest_type') or '—'),
                 QUEST_STATUS_LABELS.get(row.get('status'), row.get('status') or '—'),
                 row.get('progress') if row.get('progress') is not None else '—',
                 row.get('completion') or '—',
                 _time(row.get('expiry_time'))] for row in rows]}
        return module_page('任务进度', '查看玩家任务实例、进度与完成条件。',
                           cards=[{'label': '任务实例', 'value': len(rows), 'hint': '任务实例'}], table=table,
                           query={'action': url_for('tasks_progress'), 'fields': [{'name': 'player', 'label': '玩家', 'value': player, 'type': 'player'}]},
                           ops=['quests', 'quest-detail', 'quest-completions'],
                           note=error,
                           actions=[
                               {'label': '一键重置该玩家所有进行中任务', 'url': url_for('tasks_progress_reset'), 'params': {'player': player}, 'confirm': '确定要重置该玩家所有进行中任务吗？此操作不可撤销。'} if player else None,
                               {'label': '一键清理该玩家过期任务', 'url': url_for('tasks_progress_expire'), 'params': {'player': player}} if player else None,
                           ] if player else [])

    @app.post('/admin/tasks/progress/reset')
    @login_required
    def tasks_progress_reset():
        player = request.form.get('player', '').strip()
        if not player or len(player) > 128:
            abort(400)
        try:
            result = official_call('player-tasks-reset', {'userId': player})
            count = result.get('reset', 0) if isinstance(result, dict) else 0
            flash(f'已重置该玩家 {count} 个进行中任务。', 'success')
        except RuntimeError as error:
            flash(f'重置失败：{error}', 'error')
        return redirect(url_for('tasks_progress', player=player))

    @app.post('/admin/tasks/progress/expire')
    @login_required
    def tasks_progress_expire():
        player = request.form.get('player', '').strip()
        if not player or len(player) > 128:
            abort(400)
        try:
            result = official_call('player-tasks-expire', {'userId': player})
            count = result.get('expired', 0) if isinstance(result, dict) else 0
            flash(f'已清理该玩家 {count} 个过期任务。', 'success')
        except RuntimeError as error:
            flash(f'清理失败：{error}', 'error')
        return redirect(url_for('tasks_progress', player=player))

    @app.get('/admin/tasks/events')
    @login_required
    def tasks_events():
        raw_at = request.args.get('at', '').strip()
        if raw_at:
            try:
                at = parse_local_datetime(raw_at, with_milliseconds=True)
            except ValueError as error:
                at = int(time.time() * 1000)
                flash(str(error), 'error')
        else:
            at = int(time.time() * 1000)
        data, error = official_safe('event-preview-schedule', {'at': at})
        payload = data or {}
        raw_events = payload.get('events') or []
        active_events = [event for event in raw_events if event.get('status') == 'active']
        upcoming_events = [event for event in raw_events if event.get('status') == 'upcoming']
        ended_events = [event for event in raw_events if event.get('status') == 'ended']
        def event_time(value):
            if not value:
                return '—'
            try:
                return datetime.fromtimestamp(int(value) / 1000, BEIJING_TZ).strftime('%Y-%m-%d %H:%M')
            except (TypeError, ValueError, OSError):
                return '—'
        def event_duration(value):
            if value is None or value >= 99999999:
                return '长期'
            if value >= 1440 and value % 1440 == 0:
                return f'{value // 1440} 天'
            return f'{value} 分钟'
        def display_rows(events):
            return [[event.get('name') or '—', event_time((event.get('starts') or [None])[0]), event_duration(event.get('duration'))] for event in events]
        selected_at = datetime.fromtimestamp(at / 1000, BEIJING_TZ).strftime('%Y-%m-%dT%H:%M')
        selected_text = datetime.fromtimestamp(at / 1000, BEIJING_TZ).strftime('%Y-%m-%d %H:%M')
        return render_template('tasks_events.html', selected_at=selected_at, selected_text=selected_text,
                               active_rows=display_rows(active_events), upcoming_rows=display_rows(upcoming_events),
                               ended_rows=display_rows(ended_events[:100]), active_count=len(active_events),
                               upcoming_count=len(upcoming_events), ended_count=len(ended_events), error=error)

    @app.get('/admin/tasks/preview')
    @login_required
    def tasks_preview():
        raw_at = request.args.get('at', '').strip()
        if raw_at:
            try:
                at = parse_local_datetime(raw_at, with_milliseconds=True)
            except ValueError as error:
                at = int(time.time() * 1000)
                flash(str(error), 'error')
        else:
            at = int(time.time() * 1000)
        data, error = official_safe('event-preview-schedule', {'at': at})
        payload = data or {}
        raw_events = payload.get('events') or []
        active_events = [event for event in raw_events if event.get('status') == 'active']
        upcoming_events = [event for event in raw_events if event.get('status') == 'upcoming']
        def event_time(value):
            if not value:
                return '—'
            try:
                return datetime.fromtimestamp(int(value) / 1000, BEIJING_TZ).strftime('%Y-%m-%d %H:%M')
            except (TypeError, ValueError, OSError):
                return '—'
        def event_duration(value):
            if value is None or value >= 99999999:
                return '长期'
            if value >= 1440 and value % 1440 == 0:
                return f'{value // 1440} 天'
            return f'{value} 分钟'
        def display_rows(events):
            return [{
                'name': event.get('name') or '—',
                'start': event_time((event.get('starts') or [None])[0]),
                'duration': event_duration(event.get('duration')),
            } for event in events]
        selected_at = datetime.fromtimestamp(at / 1000, BEIJING_TZ).strftime('%Y-%m-%dT%H:%M')
        return render_template('tasks_preview.html', selected_at=selected_at,
                               selected_text=datetime.fromtimestamp(at / 1000, BEIJING_TZ).strftime('%Y-%m-%d %H:%M'),
                               active_rows=display_rows(active_events), upcoming_rows=display_rows(upcoming_events),
                               active_count=len(active_events), upcoming_count=len(upcoming_events), error=error)

    @app.get('/admin/tasks/static')
    @login_required
    def tasks_static():
        filename = request.args.get('filename', 'motd.json')
        if filename not in STATIC_FILE_CHOICES:
            filename = 'motd.json'
        data, error = official_safe('static-read', {'filename': filename})
        return module_page('静态数据', '白名单文件读写；写入需校验指纹。',
                           cards=[{'label': '当前文件', 'value': filename, 'hint': 'data/server 白名单'},
                                  {'label': '数据指纹', 'value': ((data or {}).get('revision') or '—')[:12], 'hint': '写入前校验'}],
                           query={'action': url_for('tasks_static'), 'fields': [{'name': 'filename', 'label': '文件', 'value': filename}]},
                           ops=['static-read', 'static-write'], note=error)

    @app.get('/admin/social/friends')
    @login_required
    def social_friends():
        player = player_arg(); data = error = None
        if player:
            data, error = official_safe('friends', {'userId': player})
        rows = data if isinstance(data, list) else []
        table = {'headers': ['好友', 'ID', '备注', '等级', '拉黑'], 'rows': [[row.get('username') or '—', row.get('friend_id') or row.get('user_id'), row.get('custom_name') or '—', row.get('relationship_level') if row.get('relationship_level') is not None else '—', '是' if row.get('is_blocked') else '否'] for row in rows]} if rows else None
        return module_page('好友关系', '查看玩家好友关系。',
                           cards=[{'label': '好友数', 'value': len(rows), 'hint': '好友数'}], table=table,
                           query={'action': url_for('social_friends'), 'fields': [{'name': 'player', 'label': '玩家 ID', 'value': player}]},
                           ops=['friends', 'friend-operation'], note=error, social_tab='social_friends')

    @app.get('/admin/social/feeds')
    @login_required
    def social_feeds_page():
        pool_type = request.args.get('pool_type', 'all'); pool_name = request.args.get('pool_name', 'default')
        data, error = official_safe('social-feeds', {'poolType': pool_type, 'poolName': pool_name, 'limit': 50})
        rows = data if isinstance(data, list) else []
        items = [{'title': row.get('message') or '(无正文)', 'meta': f"{row.get('social_feed_id')} · 作者 {row.get('user_id') or row.get('author_id') or '—'}", 'badge': row.get('state')} for row in rows]
        return module_page('社交动态', '玩家发布的社交动态。',
                           cards=[{'label': '当前动态', 'value': len(rows), 'hint': f'{pool_type}/{pool_name}'}], items=items,
                           query={'action': url_for('social_feeds_page'), 'fields': [{'name': 'pool_type', 'label': '池类型', 'value': pool_type}, {'name': 'pool_name', 'label': '池名称', 'value': pool_name}]},
                           ops=['social-feeds', 'social-comments', 'reports'], note=error)

    @app.get('/admin/social/chat')
    @login_required
    def social_chat():
        player = player_arg(); data = error = None
        if player:
            data, error = official_safe('chat-messages', {'userId': player, 'limit': 100})
        rows = (data or {}).get('rows', []) if isinstance(data, dict) else []
        table = {'headers': ['时间', '发送者', '接收者', '频道', '消息'], 'rows': [[row.get('created_at') or row.get('created_ms') or '—', row.get('from_user_id') or row.get('sender_id') or '—', row.get('to_user_id') or row.get('recipient_id') or '—', row.get('channel') or '—', (row.get('message') or '')[:80]] for row in rows]} if rows else None
        return module_page('聊天记录', '仅有效且可录制的聊天；需按玩家查询，单次最多 31 天。',
                           cards=[{'label': '记录数', 'value': (data or {}).get('total', 0) if isinstance(data, dict) else 0, 'hint': '可录制消息'}],
                           table=table, query={'action': url_for('social_chat'), 'fields': [{'name': 'player', 'label': '玩家 ID', 'value': player}]},
                           ops=['chat-messages', 'chat-violation'], note=error or (data or {}).get('source') if isinstance(data, dict) else error)

    @app.get('/admin/social/reports')
    @login_required
    def social_reports():
        data, error = official_safe('reports', {'limit': 50})
        player_reports = (data or {}).get('player', []) if isinstance(data, dict) else []
        social_reports_rows = (data or {}).get('social', []) if isinstance(data, dict) else []
        cards = [{'label': '玩家举报', 'value': len(player_reports), 'hint': '举报数量'},
                 {'label': '动态举报', 'value': len(social_reports_rows), 'hint': '举报数量'}]
        items = [{'title': row.get('message') or row.get('reason') or '(无说明)', 'meta': f"举报 #{row.get('id')} · 被举报 {row.get('offender_id') or '—'} · {row.get('state') or '—'}"} for row in player_reports[:20]]
        return module_page('举报', '查看玩家举报列表与统计。', cards=cards, items=items,
                           ops=['reports', 'infraction-create'], note=error)

    @app.get('/admin/social/infractions')
    @login_required
    def social_infractions():
        player = player_arg()
        status = request.args.get('status', 'all')
        if status not in ('all', 'active', 'expired', 'revoked'):
            abort(400)
        infraction_type = request.args.get('type', 'all')
        if infraction_type not in ('all', 'ban', 'warning'):
            abort(400)
        try:
            page = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page = 1
        payload = {'userId': player} if player else {}
        data, error = official_safe('infractions-summary', payload)
        if error:
            fallback, fallback_error = official_safe('infractions', {'limit': 200, **payload})
            if not fallback_error and isinstance(fallback, dict):
                data = {'rows': fallback.get('rows') or []}
                error = None
        if not isinstance(data, dict):
            data = {'rows': []}
        now = int(time.time())
        rows = []
        for raw in data.get('rows') or []:
            if not isinstance(raw, dict):
                continue
            row = dict(raw)
            row['state'] = infraction_state(row, now)
            row['state_label'] = INFRACTION_STATUS_LABELS.get(row['state'], row['state'])
            row['type_label'] = dict(INFRACTION_TYPES).get(row.get('infraction_type'), row.get('infraction_type') or '未分类')
            row['expiry_text'] = infraction_expiry_text(row, now)
            rows.append(row)
        filtered_rows = [row for row in rows
                         if (status == 'all' or row['state'] == status)
                         and (infraction_type == 'all' or row.get('infraction_type') == infraction_type)]
        active_bans = []
        for raw in data.get('active_bans') or []:
            if not isinstance(raw, dict):
                continue
            row = dict(raw)
            row['state'] = 'active'
            row['state_label'] = INFRACTION_STATUS_LABELS['active']
            row['type_label'] = dict(INFRACTION_TYPES).get(row.get('infraction_type'), row.get('infraction_type') or '未分类')
            row['expiry_text'] = infraction_expiry_text(row, now)
            active_bans.append(row)
        if not active_bans:
            active_bans = [row for row in rows if row['state'] == 'active' and row.get('infraction_type') == 'ban']
        stats = dict(data.get('stats') or {})
        if not stats:
            active = [row for row in rows if row['state'] == 'active']
            active_bans_calc = [row for row in active if row.get('infraction_type') == 'ban']
            by_type = {}
            for row in rows:
                key = row.get('infraction_type') or 'unknown'
                by_type[key] = by_type.get(key, 0) + 1
            stats = {'total': len(rows), 'active': len(active), 'activeBans': len(active_bans_calc),
                     'activeWarnings': len(active) - len(active_bans_calc),
                     'uniqueBanUsers': len({row.get('user_id') for row in active_bans_calc if row.get('user_id')}),
                     'expired': len([row for row in rows if row['state'] == 'expired']),
                     'revoked': len([row for row in rows if row['state'] == 'revoked']),
                     'recent30d': len([row for row in rows if int(row.get('created_at') or 0) >= now - 30 * 86400]),
                     'byType': by_type}
        user_ids = sorted({row.get('user_id') for row in rows + active_bans if row.get('user_id')})
        names = {}
        if user_ids:
            placeholders = ','.join('?' for _ in user_ids)
            names = {row['user_id']: row['username'] for row in db().execute(
                f'SELECT user_id,username FROM users WHERE user_id IN ({placeholders})', user_ids).fetchall()}
        for row in rows + active_bans:
            row['player_name'] = names.get(row.get('user_id')) or row.get('user_id') or '未知玩家'
        pages = max(1, math.ceil(len(filtered_rows) / 50))
        page = min(page, pages)
        visible_rows = filtered_rows[(page - 1) * 50:page * 50]
        return render_template('social_infractions.html', rows=visible_rows, active_bans=active_bans, stats=stats,
                               player=player, selected_status=status, selected_type=infraction_type,
                               page=page, pages=pages, filtered_total=len(filtered_rows), error=error,
                               type_options=INFRACTION_TYPES, type_labels=dict(INFRACTION_TYPES), reason_options=INFRACTION_REASONS,
                               duration_options=INFRACTION_DURATIONS, status_labels=INFRACTION_STATUS_LABELS)

    @app.post('/admin/social/infractions/create')
    @login_required
    def create_infraction():
        user_id = request.form.get('userId', '').strip()[:128]
        infraction_type = request.form.get('type', '')
        reason_code = request.form.get('reason', '')
        duration = request.form.get('duration', '168')
        if not user_id or infraction_type not in dict(INFRACTION_TYPES) or reason_code not in dict(INFRACTION_REASONS):
            abort(400)
        if duration not in dict(INFRACTION_DURATIONS):
            abort(400)
        now = int(time.time())
        if duration == 'permanent':
            expires_at = 253402300799
        else:
            expires_at = now + int(duration) * 3600
        reason = dict(INFRACTION_REASONS)[reason_code]
        if infraction_type == 'ban' and current_role() != 'admin':
            try:
                submit_ban_request(user_id, reason, None if duration == 'permanent' else int(duration),
                                   source='infraction')
            except RuntimeError as error:
                flash(f'提交封禁申请失败：{error}', 'error')
                return redirect(url_for('social_infractions', player=user_id))
            flash('已提交封禁申请，等待主管理员确认后才会生效。', 'info')
            return redirect(url_for('social_infractions', player=user_id))
        extra = {'access_type': 'login', 'client_reason': reason, 'total_points': 0} if infraction_type == 'ban' else {'total_points': 0}
        try:
            official_call('infraction-create', {'userId': user_id, 'infractionType': infraction_type,
                                                'reason': reason, 'expiresAt': expires_at, 'extra': extra})
        except RuntimeError as error:
            flash(f'创建处罚失败：{error}', 'error')
            return redirect(url_for('social_infractions', player=user_id))
        audit_moderation(user_id, 'infraction_create', '创建玩家处罚',
                         {'type': infraction_type, 'reason': reason, 'reason_code': reason_code, 'expires_at': expires_at})
        flash(f'已创建{ "登录封禁" if infraction_type == "ban" else "警告" }：{reason}。', 'success')
        return redirect(url_for('social_infractions', player=user_id))

    @app.post('/admin/social/infractions/<int:infraction_id>/revoke')
    @login_required
    def revoke_infraction(infraction_id):
        user_id = request.form.get('user_id', '').strip()[:128]
        try:
            official_call('infraction-revoke', {'id': infraction_id})
        except RuntimeError as error:
            flash(f'解除处罚失败：{error}', 'error')
            return redirect(url_for('social_infractions', player=user_id))
        audit_moderation(user_id or 'unknown', 'infraction_revoke', '解除玩家处罚', {'infraction_id': infraction_id})
        flash('处罚已解除。', 'success')
        return redirect(url_for('social_infractions', player=user_id))

    @app.get('/admin/messages/single')
    @login_required
    def messages_single():
        return module_page('单人消息', '插入、更新或删除玩家消息。', ops=['messages', 'message-send', 'message-update', 'message-delete'])

    @app.get('/admin/messages/broadcast')
    @login_required
    def messages_broadcast():
        return module_page('全服邮件', '向玩家逐人投递站内邮件；填写标题、正文和有效期后直接执行即可（系统自动生成批次号，每次执行都会投递一次）。', ops=['message-broadcast'])

    @app.get('/admin/messages/status')
    @login_required
    def messages_status():
        return module_page('消息状态', '查看消息已读与领取状态。', ops=['messages-status'])

    @app.get('/admin/notify/single')
    @login_required
    def notify_single():
        return module_page('单人通知', '以系统公告身份向单个在线玩家发送聊天通知。', ops=['system-send'])

    @app.get('/admin/notify/broadcast')
    @login_required
    def notify_broadcast():
        return module_page('全服广播', '以系统公告身份向所有在线玩家发送聊天公告。', ops=['system-broadcast'], links=[{'label': '改用指令式在线聊天公告', 'url': url_for('online_notice')}] if current_role() == 'admin' else [])

    @app.get('/admin/plugins')
    @login_required
    def plugins_page():
        definitions = {
            'admin-bridge': {
                'label': '官方运营桥接', 'version': '1.0.0',
                'description': 'Admin 通过官方 XYSky API 管理 Repository、静态数据、任务、活动和 WebSocket。',
                'capabilities': ['官方 Repository 操作', '官方静态数据与活动 API', '本机密钥保护'],
                'links': [],
            },
            'motd-manager': {
                'label': '登录前公告', 'version': '1.0.0',
                'description': '通过官方插件路由提供登录前公告，保持官方 MOTD 响应结构。',
                'capabilities': ['POST /account/get_motd', '读取官方静态数据缓存', '不经过代理改写'],
                'links': [('静态数据', 'tasks_static')],
            },
            'chat-filter': {
                'label': '聊天过滤', 'version': '1.0.0',
                'description': '官方聊天事件过滤器。',
                'capabilities': ['拦截 http/https 链接', '替换示例敏感词“笨蛋”'],
                'links': [('聊天记录', 'social_chat'), ('举报', 'social_reports')],
            },
            'spam-scorer': {
                'label': '垃圾评分', 'version': '1.0.0',
                'description': '官方聊天事件评分器，为后续拦截插件提供事件元数据。',
                'capabilities': ['重复字符 +3', '大量标点 +2', '超长消息 +2', '拉群关键词 +5'],
                'links': [('聊天记录', 'social_chat')],
            },
            'spam-blocker': {
                'label': '垃圾拦截', 'version': '1.0.0',
                'description': '官方聊天事件消费者，读取 spam-scorer 分数并执行拦截。',
                'capabilities': ['spamScore ≥ 5 时拦截', '通过事件元数据与评分器协作'],
                'links': [('举报', 'social_reports')],
            },
            'connection-logger': {
                'label': '连接日志', 'version': '1.0.0',
                'description': '官方 WebSocket 生命周期日志插件。',
                'capabilities': ['玩家上线/下线', '连接 ID、断开 code、在线状态'],
                'links': [('查看服务日志', 'logs')],
            },
            'wax-yield': {
                'label': '烛火倍率', 'version': '4.0.0',
                'description': '官方插件加载机制中的普通烛火奖励扩展。',
                'capabilities': ['仅影响普通烛火拾取', '倍率范围 1–100', '读取 data/server/wax_yield.json'],
                'links': [('管理倍率', 'economy')],
            },
        }
        plugins = []
        directory = Path(app.config['PLUGIN_DIR'])
        log_path = Path(app.config['LOG_FILES']['账号服务'])
        try:
            log_text = log_path.read_bytes()[-131072:].decode('utf-8', errors='replace')
        except OSError:
            log_text = ''
        for name, definition in definitions.items():
            enabled = directory.joinpath(name + '.js').is_file()
            disabled = directory.joinpath(name + '.js.0').is_file()
            plugin_lines = [line for line in log_text.splitlines() if f'[Plugin:{name}]' in line or ('[Plugins]' in line and name in line)]
            config = {}
            if name == 'wax-yield':
                try:
                    config = json.loads(Path(app.config['WAX_YIELD_FILE']).read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    config = {}
            plugins.append({**definition, 'name': name, 'enabled': enabled, 'disabled': disabled,
                            'loaded': enabled and bool(plugin_lines), 'log_lines': plugin_lines[-4:],
                            'multiplier': config.get('multiplier')})
        service_active = subprocess.run(['systemctl', 'is-active', '--quiet', 'sky-xysky'], timeout=5).returncode == 0
        return render_template('plugins.html', plugins=plugins, service_active=service_active)

    @app.post('/admin/plugins/reload')
    @login_required
    def plugins_reload():
        try:
            result = subprocess.run(['systemctl', 'restart', 'sky-xysky'], capture_output=True, text=True, timeout=30)
            time.sleep(3)
            if result.returncode == 0 and subprocess.run(['systemctl', 'is-active', '--quiet', 'sky-xysky'], timeout=5).returncode == 0:
                flash('官方插件已重新加载。', 'success')
            else:
                flash('官方插件重载失败，请查看账号服务日志。', 'error')
        except (OSError, subprocess.TimeoutExpired):
            flash('官方插件重载请求失败。', 'error')
        return redirect(url_for('plugins_page'))

    @app.post('/admin/plugins/<name>')
    @login_required
    def plugins_toggle(name):
        allowed = {'admin-bridge', 'motd-manager', 'chat-filter', 'spam-scorer', 'spam-blocker', 'connection-logger', 'wax-yield'}
        if name not in allowed:
            abort(404)
        directory = Path(app.config['PLUGIN_DIR'])
        source = directory / (name + '.js.0')
        target = directory / (name + '.js')
        try:
            if request.form.get('enabled') == '1':
                if not source.exists() and not target.exists():
                    flash('官方插件文件不存在。', 'error')
                    return redirect(url_for('plugins_page'))
                if not target.exists():
                    source.replace(target)
                action = '启用'
            else:
                if target.exists():
                    target.replace(source)
                action = '停用'
            result = subprocess.run(['systemctl', 'restart', 'sky-xysky'], capture_output=True, text=True, timeout=30)
            time.sleep(3)
            active = result.returncode == 0 and subprocess.run(['systemctl', 'is-active', '--quiet', 'sky-xysky'], timeout=5).returncode == 0
            if not active:
                if target.exists(): target.replace(source)
                subprocess.run(['systemctl', 'restart', 'sky-xysky'], timeout=30)
                flash('插件变更触发账号服务保护，已自动恢复原状态。', 'error')
            else:
                app.logger.info('管理员%s官方插件 name=%s', action, name)
                flash(f'{name} 已{action}，账号服务已重新加载插件。', 'success')
        except (OSError, subprocess.TimeoutExpired):
            flash('插件操作失败。', 'error')
        return redirect(url_for('plugins_page'))

    @app.route('/admin/motd', methods=['GET', 'POST'])
    @login_required
    def motd():
        if request.method == 'GET':
            try:
                data = official_call('static-read', {'filename': 'motd.json'})
                config = (data or {}).get('data') or {}
                text = config.get('motd', '')
                if not isinstance(text, str) or len(text) > 512:
                    raise ValueError('公告配置格式无效')
            except (RuntimeError, ValueError, TypeError):
                app.logger.exception('读取登录前公告失败')
                abort(503)
            return render_template('motd.html', motd=text)

        text = request.form.get('motd', '').replace('\r\n', '\n').replace('\r', '\n').strip()
        if len(text) > 512 or any(ord(char) < 32 and char not in '\n\t' for char in text):
            flash('公告最多 512 个字符，且仅允许换行与制表符作为控制字符。', 'error')
            return render_template('motd.html', motd=text), 400
        try:
            current = official_call('static-read', {'filename': 'motd.json'})
            motd_config = dict((current or {}).get('data') or {})
            revision = (current or {}).get('revision')
            if not isinstance(motd_config, dict) or not revision:
                raise RuntimeError('无法读取官方 MOTD 配置')
            now = int(time.time())
            motd_config['motd'] = text
            motd_config['motd_timestamp'] = now
            motd_config['motd_version'] = now
            official_call('static-write', {'filename': 'motd.json', 'data': motd_config, 'revision': revision})
        except (RuntimeError, TypeError) as error:
            app.logger.exception('保存登录前公告失败')
            flash(f'公告保存失败：{error}', 'error')
            return render_template('motd.html', motd=text), 503
        app.logger.info('管理员通过官方静态数据接口更新登录前公告 length=%d', len(text))
        flash('公告保存成功，即时生效。', 'success')
        return redirect(url_for('motd'))

    broadcast_signer = URLSafeTimedSerializer(app.secret_key, salt='xysky-broadcast-preview')

    def broadcast_recipients(connection):
        recipients = [row[0] for row in connection.execute('SELECT user_id FROM users ORDER BY user_id')]
        return recipients, hashlib.sha256(json.dumps(recipients).encode()).hexdigest()

    @app.route('/admin/mail/broadcast', methods=['GET', 'POST'])
    @login_required
    def broadcast_mail():
        if request.method == 'GET':
            count = db().execute('SELECT COUNT(*) FROM users').fetchone()[0]
            return render_template('broadcast.html', count=count, subject='', body='', days=30)

        action = request.form.get('action')
        if action not in ('preview', 'edit', 'send'):
            abort(400)
        subject = request.form.get('subject', '').strip()
        body = request.form.get('body', '').replace('\r\n', '\n').replace('\r', '\n').strip()
        try:
            days = int(request.form.get('days', ''))
        except ValueError:
            days = 0
        if not subject or len(subject) > 120 or not body or len(body) > 4000 or not 1 <= days <= 365:
            if action == 'send':
                abort(400)
            flash('请输入有效的标题、正文和 1 至 365 天的有效期。', 'error')
            count = db().execute('SELECT COUNT(*) FROM users').fetchone()[0]
            return render_template('broadcast.html', count=count, subject=subject, body=body, days=request.form.get('days', '')), 400

        if action == 'edit':
            count = db().execute('SELECT COUNT(*) FROM users').fetchone()[0]
            return render_template('broadcast.html', count=count, subject=subject, body=body, days=days)

        content = hashlib.sha256(json.dumps([session['csrf_token'], subject, body, days]).encode()).hexdigest()
        if action == 'preview':
            recipients, roster = broadcast_recipients(db())
            if not recipients:
                flash('当前没有收件人，无法预览发送。', 'error')
                return render_template('broadcast.html', count=0, subject=subject, body=body, days=days), 409
            preview = broadcast_signer.dumps([str(uuid.uuid4()), content, roster])
            return render_template('broadcast.html', count=len(recipients), subject=subject, body=body, days=days, preview=preview)

        try:
            batch_id, expected_content, expected_roster = broadcast_signer.loads(request.form.get('preview', ''), max_age=900)
        except BadSignature:
            flash('预览无效或已过期，请重新预览。', 'error')
            count = db().execute('SELECT COUNT(*) FROM users').fetchone()[0]
            return render_template('broadcast.html', count=count, subject=subject, body=body, days=days), 400
        if not hmac.compare_digest(content, expected_content):
            abort(400)
        batch = uuid.UUID(batch_id)
        recipients, roster = broadcast_recipients(db())
        if roster != expected_roster or not recipients:
            flash('收件名单已变化或没有收件人，请重新预览。', 'error')
            return render_template('broadcast.html', count=len(recipients), subject=subject, body=body, days=days), 409
        try:
            result = official_call('message-broadcast', {'requestId': str(batch), 'subject': subject, 'body': body,
                                                         'expiresAt': int(time.time()) + days * 86400})
            count = int(result.get('delivered', 0)) if isinstance(result, dict) else 0
            insert_admin_audit(None, recipients[0], current_admin(), 'mail', '发送全服邮件',
                               {'expires_at': int(time.time()) + days * 86400, 'count': count})
        except RuntimeError as error:
            app.logger.exception('管理员通过官方接口发送全服邮件失败 batch=%s', batch)
            flash(f'全服邮件发送失败：{error}', 'error')
            return redirect(url_for('mail'))
        if count:
            app.logger.info('管理员通过官方接口发送全服邮件 batch=%s count=%d', batch, count)
            flash(f'邮件已写入 {count} 个玩家收件箱；游戏内展示仍需客户端确认。', 'success')
        else:
            flash('该批邮件已经投递，未重复发送。', 'info')
        return redirect(url_for('mail'))

    @app.get('/admin/chat-messages')
    @login_required
    def chat_messages():
        ranges = {'24h': 86400, '7d': 7 * 86400, '30d': 30 * 86400, 'all': 30 * 86400}
        selected_range = request.args.get('range', '30d')
        if selected_range not in ranges:
            abort(400)
        player = request.args.get('player', '').strip()[:128]
        keyword = request.args.get('q', '').strip()[:120]
        try:
            page = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page = 1
        now = int(time.time())
        since = now - ranges[selected_range]
        archive = chat_archive_db()
        total = latest_sent_at = count_in_range = filtered_total = 0
        rows = []
        pages = 1
        if archive is not None:
            try:
                total = archive.execute('SELECT COUNT(*) FROM chat_archive WHERE sent_at>=? AND sent_at<=?',
                                        (now - 30 * 86400, now)).fetchone()[0]
                latest_sent_at = archive.execute(
                    'SELECT MAX(sent_at) FROM chat_archive WHERE sent_at>=? AND sent_at<=?',
                    (now - 30 * 86400, now),
                ).fetchone()[0]
                count_in_range = archive.execute('SELECT COUNT(*) FROM chat_archive WHERE sent_at>=? AND sent_at<=?',
                                                 (since, now)).fetchone()[0]
                where = 'WHERE sent_at>=? AND sent_at<=?'
                params = [since, now]
                if player:
                    where += ' AND (sender_id=? OR recipient_id=?)'
                    params.extend((player, player))
                if keyword:
                    escaped = keyword.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
                    where += " AND message LIKE ? ESCAPE '\\'"
                    params.append(f'%{escaped}%')
                filtered_total = archive.execute(f'SELECT COUNT(*) FROM chat_archive {where}', params).fetchone()[0]
                pages = max(1, math.ceil(filtered_total / 50))
                page = min(page, pages)
                raw_rows = archive.execute(
                    'SELECT message_id,sender_id,recipient_id,channel,level_id,message,sent_at '
                    f'FROM chat_archive {where} ORDER BY sent_at DESC,message_id DESC LIMIT 50 OFFSET ?',
                    (*params, (page - 1) * 50),
                ).fetchall()
                rows = [dict(row) for row in raw_rows]
                if rows:
                    user_ids = sorted({row['sender_id'] for row in rows} | {row['recipient_id'] for row in rows if row['recipient_id']})
                    placeholders = ','.join('?' for _ in user_ids)
                    names = {row['user_id']: row['username'] for row in db().execute(
                        f'SELECT user_id,username FROM users WHERE user_id IN ({placeholders})', user_ids).fetchall()}
                    for row in rows:
                        row['sender_name'] = names.get(row['sender_id']) or row['sender_id']
                        row['recipient_name'] = names.get(row['recipient_id']) or row['recipient_id']
            except sqlite3.OperationalError as error:
                if 'no such table' not in str(error).lower():
                    app.logger.warn('chat archive read failed: %s', error)
        return render_template('chat_messages.html', messages=rows, selected_range=selected_range,
                               player=player, keyword=keyword, page=page, pages=pages,
                               filtered_total=filtered_total, count_in_range=count_in_range,
                               total=total, latest_sent_at=latest_sent_at)

    @app.get('/admin/chat-moderation')
    @login_required
    def chat_moderation():
        state = request.args.get('state', 'pending')
        if state == 'all':
            state = ''
        if state not in ('', 'pending', 'claimed', 'resolved', 'dismissed'):
            abort(400)
        severity = request.args.get('severity', '')
        if severity not in ('', 'P0', 'P1', 'P2'):
            abort(400)
        category = request.args.get('category', '')
        if category and category not in MODERATION_CATEGORY_LABELS:
            abort(400)
        player = request.args.get('player', '').strip()[:128]
        if privacy_masking():
            player = ''
        keyword = request.args.get('q', '').strip()[:120]
        sort = request.args.get('sort', 'severity')
        if sort not in ('severity', 'latest'):
            abort(400)
        try:
            page = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page = 1
        now = int(time.time())
        cutoff = now - 30 * 86400
        page_size = 50
        connection = moderation_connection()
        cases = []
        filtered_total = 0
        pages = 1
        counts = {'pending': 0, 'claimed': 0, 'resolved': 0, 'p0_pending': 0, 'p1_pending': 0, 'p2_pending': 0}
        terms_total = 0
        if connection is not None:
            with closing(connection):
                base_sql = '''SELECT c.*,
                    CASE WHEN c.status='claimed' AND c.claim_expires_at IS NOT NULL AND c.claim_expires_at<? THEN 'pending' ELSE c.status END AS effective_status,
                    (SELECT COUNT(DISTINCT h.message_id) FROM moderation_hits h WHERE h.sender_id=c.player_id AND h.sent_at>=?) AS message_count,
                    (SELECT GROUP_CONCAT(DISTINCT h.category) FROM moderation_hits h WHERE h.sender_id=c.player_id AND h.sent_at>=?) AS categories,
                    (SELECT h.message FROM moderation_hits h WHERE h.sender_id=c.player_id AND h.sent_at>=? ORDER BY h.sent_at DESC,h.hit_id DESC LIMIT 1) AS latest_message,
                    (SELECT h.matched_term FROM moderation_hits h WHERE h.sender_id=c.player_id AND h.sent_at>=? ORDER BY h.sent_at DESC,h.hit_id DESC LIMIT 1) AS latest_term
                    FROM moderation_cases c WHERE c.last_hit_at>=?'''
                base_params = [now, cutoff, cutoff, cutoff, cutoff, cutoff]
                clauses = []
                params = []
                if state:
                    clauses.append('q.effective_status=?')
                    params.append(state)
                if severity:
                    clauses.append('q.max_severity=?')
                    params.append(severity)
                if category:
                    clauses.append('EXISTS (SELECT 1 FROM moderation_hits h WHERE h.sender_id=q.player_id AND h.category=? AND h.sent_at>=?)')
                    params.extend((category, cutoff))
                if player:
                    clauses.append('instr(q.player_id, ?)>0')
                    params.append(player)
                if keyword:
                    clauses.append('EXISTS (SELECT 1 FROM moderation_hits h WHERE h.sender_id=q.player_id AND h.sent_at>=? AND instr(h.message, ?)>0)')
                    params.extend((cutoff, keyword))
                where = ('WHERE ' + ' AND '.join(clauses)) if clauses else ''
                filtered_total = connection.execute(f'SELECT COUNT(*) FROM ({base_sql}) q {where}', (*base_params, *params)).fetchone()[0]
                pages = max(1, math.ceil(filtered_total / page_size))
                page = min(page, pages)
                status_order = "CASE q.effective_status WHEN 'pending' THEN 0 WHEN 'claimed' THEN 1 ELSE 2 END"
                severity_order = "CASE q.max_severity WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END"
                order = f'{status_order}, {severity_order}, q.last_hit_at DESC' if sort == 'severity' else f'{severity_order}, q.last_hit_at DESC'
                raw_cases = connection.execute(
                    f'SELECT * FROM ({base_sql}) q {where} ORDER BY {order} LIMIT ? OFFSET ?',
                    (*base_params, *params, page_size, (page - 1) * page_size),
                ).fetchall()
                cases = [dict(row) for row in raw_cases]
                for case in cases:
                    case['category_labels'] = [MODERATION_CATEGORY_LABELS.get(item, item) for item in (case.get('categories') or '').split(',') if item]
                count_row = connection.execute(
                    f'''SELECT COALESCE(SUM(CASE WHEN effective_status='pending' THEN 1 ELSE 0 END),0) AS pending,
                       COALESCE(SUM(CASE WHEN effective_status='claimed' THEN 1 ELSE 0 END),0) AS claimed,
                       COALESCE(SUM(CASE WHEN effective_status='resolved' THEN 1 ELSE 0 END),0) AS resolved,
                       COALESCE(SUM(CASE WHEN effective_status='pending' AND max_severity='P0' THEN 1 ELSE 0 END),0) AS p0_pending,
                       COALESCE(SUM(CASE WHEN effective_status='pending' AND max_severity='P1' THEN 1 ELSE 0 END),0) AS p1_pending,
                       COALESCE(SUM(CASE WHEN effective_status='pending' AND max_severity='P2' THEN 1 ELSE 0 END),0) AS p2_pending
                       FROM ({base_sql}) q''', base_params).fetchone()
                counts = dict(count_row)
                terms_total = connection.execute('SELECT COUNT(*) FROM moderation_terms WHERE enabled=1').fetchone()[0]
        player_ids = sorted({case['player_id'] for case in cases if case.get('player_id')})
        names = {}
        if player_ids:
            placeholders = ','.join('?' for _ in player_ids)
            names = {row['user_id']: row['username'] for row in db().execute(
                f'SELECT user_id,username FROM users WHERE user_id IN ({placeholders})', player_ids).fetchall()}
        for case in cases:
            case['player_name'] = names.get(case['player_id']) or case['player_id']
        if privacy_masking():
            for case in cases:
                case['player_name'] = PRIVACY_USER
                case['player_id'] = PRIVACY_USER
                case['latest_message'] = privacy_text(case.get('latest_message'))
                case['latest_term'] = privacy_text(case.get('latest_term'))
        return render_template('chat_moderation.html', cases=cases, counts=counts, terms_total=terms_total,
                               selected_state=state, selected_severity=severity, selected_category=category,
                               player=player, keyword=keyword, sort=sort, page=page, pages=pages,
                               filtered_total=filtered_total, page_size=page_size, admin_user=current_admin(),
                               category_labels=MODERATION_CATEGORY_LABELS, severity_labels=MODERATION_SEVERITY_LABELS,
                               status_labels=MODERATION_STATUS_LABELS)

    @app.get('/admin/chat-moderation/<int:case_id>')
    @login_required
    def chat_moderation_detail(case_id):
        now = int(time.time())
        cutoff = now - 30 * 86400
        connection = moderation_connection()
        if connection is None:
            abort(404)
        with closing(connection):
            case_row = connection.execute(
                "SELECT c.*, CASE WHEN c.status='claimed' AND c.claim_expires_at IS NOT NULL AND c.claim_expires_at<? THEN 'pending' ELSE c.status END AS effective_status FROM moderation_cases c WHERE c.case_id=?",
                (now, case_id),
            ).fetchone()
            if case_row is None:
                abort(404)
            case = dict(case_row)
            total_hits = connection.execute('SELECT COUNT(*) FROM moderation_hits WHERE sender_id=? AND sent_at>=?', (case['player_id'], cutoff)).fetchone()[0]
            total_messages = connection.execute('SELECT COUNT(DISTINCT message_id) FROM moderation_hits WHERE sender_id=? AND sent_at>=?', (case['player_id'], cutoff)).fetchone()[0]
            hit_rows = connection.execute(
                'SELECT hit_id,message_id,sender_id,recipient_id,channel,level_id,message,sent_at,matched_term,category,severity '
                'FROM moderation_hits WHERE sender_id=? AND sent_at>=? ORDER BY sent_at DESC,hit_id DESC LIMIT 1001',
                (case['player_id'], cutoff),
            ).fetchall()
            foreign_hits = connection.execute(
                'SELECT COUNT(*) FROM moderation_hits WHERE message_id IN '
                '(SELECT message_id FROM moderation_hits WHERE sender_id=? AND sent_at>=?) AND sender_id<>?',
                (case['player_id'], cutoff, case['player_id'])).fetchone()[0]
        truncated = len(hit_rows) > 1000
        messages = []
        by_message = {}
        for hit in hit_rows[:1000]:
            item = by_message.get(hit['message_id'])
            if item is None:
                item = {'message_id': hit['message_id'], 'message': hit['message'], 'sent_at': hit['sent_at'],
                        'sender_id': hit['sender_id'], 'recipient_id': hit['recipient_id'],
                        'channel': hit['channel'], 'level_id': hit['level_id'], 'terms': []}
                by_message[hit['message_id']] = item
                messages.append(item)
            item['terms'].append({'term': hit['matched_term'], 'category': hit['category'], 'severity': hit['severity']})
        player_name = case['player_id']
        user_row = db().execute('SELECT username FROM users WHERE user_id=?', (case['player_id'],)).fetchone()
        if user_row and user_row['username']:
            player_name = user_row['username']
        can_manage = (case['effective_status'] == 'claimed' and case['claimed_by'] == current_admin()
                      and (case['claim_expires_at'] or 0) >= now)
        claimed_by_other = case['effective_status'] == 'claimed' and not can_manage
        if privacy_masking():
            player_name = PRIVACY_USER
            case['player_id'] = PRIVACY_USER
            case['note'] = privacy_text(case.get('note'))
            for message in messages:
                message['sender_id'] = PRIVACY_USER
                if message.get('recipient_id'):
                    message['recipient_id'] = PRIVACY_USER
                message['message_id'] = privacy_hidden_id(message.get('message_id'))
                message['message'] = privacy_text(message.get('message'))
        return render_template('chat_moderation_detail.html', case=case, player_name=player_name, messages=messages,
                               foreign_hits=foreign_hits,
                               total_hits=total_hits, total_messages=total_messages, truncated=truncated,
                               can_manage=can_manage, claimed_by_other=claimed_by_other, admin_user=current_admin(),
                               category_labels=MODERATION_CATEGORY_LABELS, severity_labels=MODERATION_SEVERITY_LABELS,
                               status_labels=MODERATION_STATUS_LABELS)

    @app.post('/admin/chat-moderation/<int:case_id>/claim')
    @login_required
    def chat_moderation_claim(case_id):
        now = int(time.time())
        lease = app.config['MODERATION_CASE_LEASE']
        connection = moderation_connection(write=True)
        if connection is None:
            abort(404)
        with closing(connection) as writer, writer:
            writer.execute('BEGIN IMMEDIATE')
            writer.execute(
                "UPDATE moderation_cases SET status='pending',claimed_by=NULL,claimed_at=NULL,claim_expires_at=NULL WHERE status='claimed' AND claim_expires_at IS NOT NULL AND claim_expires_at<?",
                (now,),
            )
            cursor = writer.execute(
                "UPDATE moderation_cases SET status='claimed',claimed_by=?,claimed_at=?,claim_expires_at=?,resolved_by=NULL,resolved_at=NULL,resolution=NULL,note=NULL "
                "WHERE case_id=? AND (status='pending' OR (status='claimed' AND claim_expires_at IS NOT NULL AND claim_expires_at<?))",
                (current_admin(), now, now + lease, case_id, now),
            )
        if cursor.rowcount:
            flash('已领取该玩家的消息审核案件。', 'success')
        else:
            flash('案件已被其他管理员领取或状态已变化，请刷新。', 'error')
        return redirect(url_for('chat_moderation_detail', case_id=case_id))

    @app.post('/admin/chat-moderation/<int:case_id>/release')
    @login_required
    def chat_moderation_release(case_id):
        connection = moderation_connection(write=True)
        if connection is None:
            abort(404)
        with closing(connection) as writer, writer:
            cursor = writer.execute(
                "UPDATE moderation_cases SET status='pending',claimed_by=NULL,claimed_at=NULL,claim_expires_at=NULL "
                "WHERE case_id=? AND status='claimed' AND claimed_by=?",
                (case_id, current_admin()),
            )
        flash('已释放审核案件。' if cursor.rowcount else '无法释放：案件不属于你或已被处理。',
              'success' if cursor.rowcount else 'error')
        return redirect(url_for('chat_moderation_detail', case_id=case_id))

    @app.post('/admin/chat-moderation/<int:case_id>/resolve')
    @login_required
    def chat_moderation_resolve(case_id):
        action = request.form.get('action')
        if action not in ('resolved', 'dismissed'):
            abort(400)
        note = request.form.get('note', '').strip()[:500]
        now = int(time.time())
        connection = moderation_connection(write=True)
        if connection is None:
            abort(404)
        with closing(connection) as writer, writer:
            case_row = writer.execute('SELECT player_id FROM moderation_cases WHERE case_id=?', (case_id,)).fetchone()
            if case_row is None:
                abort(404)
            cursor = writer.execute(
                "UPDATE moderation_cases SET status=?,resolved_by=?,resolved_at=?,resolution=?,note=? "
                "WHERE case_id=? AND status='claimed' AND claimed_by=?",
                (action, current_admin(), now, action, note, case_id, current_admin()),
            )
        if cursor.rowcount:
            audit_moderation(case_row['player_id'], 'chat_moderation_' + action, '处理玩家消息审核案件',
                             {'case_id': case_id, 'action': action, 'note': note})
            flash('审核案件已处理。' if action == 'resolved' else '审核案件已驳回。', 'success')
        else:
            flash('无法处理：案件不属于你或已被处理。', 'error')
        return redirect(url_for('chat_moderation_detail', case_id=case_id))

    @app.post('/admin/chat-moderation/<int:case_id>/ban')
    @login_required
    def chat_moderation_ban(case_id):
        reason = request.form.get('reason', '').strip()
        raw_hours = request.form.get('hours', '168')
        permanent = raw_hours == 'permanent'
        try:
            hours = None if permanent else int(raw_hours)
        except ValueError:
            hours = 0
        if not reason or len(reason) > 200 or (hours is not None and not 1 <= hours <= 8760):
            abort(400)
        now = int(time.time())
        connection = moderation_connection()
        if connection is None:
            abort(404)
        with closing(connection):
            case_row = connection.execute(
                "SELECT c.*, CASE WHEN c.status='claimed' AND c.claim_expires_at IS NOT NULL AND c.claim_expires_at<? THEN 'pending' ELSE c.status END AS effective_status FROM moderation_cases c WHERE c.case_id=?",
                (now, case_id),
            ).fetchone()
        if case_row is None:
            abort(404)
        case = dict(case_row)
        if case['effective_status'] != 'claimed' or case['claimed_by'] != current_admin() or (case['claim_expires_at'] or 0) < now:
            abort(403)
        if current_role() != 'admin':
            try:
                request_id = submit_ban_request(case['player_id'], reason, None if permanent else hours,
                                                source='chat', source_ref=case_id)
            except RuntimeError as error:
                flash(f'提交封禁申请失败：{error}', 'error')
                return redirect(url_for('chat_moderation_detail', case_id=case_id))
            close_moderation_case(case_id, current_admin(), 'ban_requested',
                                  f'已提交封禁申请 #{request_id}，等待主管理员确认')
            flash('已提交封禁申请，案件已结案；主管理员批准后才会下发登录限制。', 'info')
            return redirect(url_for('chat_moderation_detail', case_id=case_id))
        expires_at = 253402300799 if permanent else now + hours * 3600
        try:
            official_call('infraction-create', {'userId': case['player_id'], 'infractionType': 'ban', 'reason': reason,
                                                'expiresAt': expires_at,
                                                'extra': {'access_type': 'login', 'client_reason': reason, 'total_points': 0}})
        except RuntimeError as error:
            app.logger.warning('消息审核封禁失败 player=%s error=%s', case['player_id'], error)
            flash(f'封禁失败：{error}', 'error')
            return redirect(url_for('chat_moderation_detail', case_id=case_id))
        close_moderation_case(case_id, current_admin(), 'ban', reason, expires_at)
        audit_moderation(case['player_id'], 'chat_moderation_ban', '消息审核封禁玩家',
                         {'case_id': case_id, 'hours': hours, 'permanent': permanent, 'expires_at': expires_at, 'reason': reason})
        duration_text = '永久' if permanent else f'{hours} 小时'
        flash(f'已封禁 {case["player_id"]}，时长 {duration_text}。', 'success')
        return redirect(url_for('chat_moderation_detail', case_id=case_id))

    @app.get('/admin/behavior')
    @login_required
    def behavior_review():
        state = request.args.get('state', 'pending')
        if state == 'all':
            state = ''
        if state not in ('', 'pending', 'claimed', 'resolved', 'dismissed'):
            abort(400)
        level = request.args.get('level', '')
        if level not in ('', 'P0', 'P1', 'P2'):
            abort(400)
        category = request.args.get('category', '')
        if category and category not in BEHAVIOR_CATEGORY_LABELS:
            abort(400)
        player = request.args.get('player', '').strip()[:128]
        if privacy_masking():
            player = ''
        try:
            page = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page = 1
        now = int(time.time())
        cutoff = now - BEHAVIOR_WINDOW_SECONDS
        page_size = PAGE_SIZE
        cases = []
        filtered_total = 0
        pages = 1
        counts = {'pending': 0, 'claimed': 0, 'resolved': 0, 'p0_pending': 0, 'p1_pending': 0, 'p2_pending': 0}
        connection = behavior_connection()
        if connection is not None:
            with closing(connection):
                base_sql = '''SELECT c.*,
                    CASE WHEN c.status='claimed' AND c.claim_expires_at IS NOT NULL AND c.claim_expires_at<? THEN 'pending' ELSE c.status END AS effective_status,
                    (SELECT COUNT(*) FROM behavior_events e WHERE e.player_id=c.player_id AND e.occurred_at>=?) AS event_count_7d,
                    (SELECT GROUP_CONCAT(DISTINCT e.category) FROM behavior_events e WHERE e.player_id=c.player_id AND e.occurred_at>=?) AS categories,
                    (SELECT e.detail FROM behavior_events e WHERE e.player_id=c.player_id AND e.occurred_at>=? ORDER BY e.occurred_at DESC, e.event_id DESC LIMIT 1) AS latest_detail
                    FROM behavior_cases c WHERE c.last_seen_at>=?'''
                base_params = [now, cutoff, cutoff, cutoff, cutoff]
                clauses = []
                params = []
                if state:
                    clauses.append('q.effective_status=?')
                    params.append(state)
                if level:
                    clauses.append('q.risk_level=?')
                    params.append(level)
                if category:
                    clauses.append('EXISTS (SELECT 1 FROM behavior_events e WHERE e.player_id=q.player_id AND e.category=? AND e.occurred_at>=?)')
                    params.extend((category, cutoff))
                if player:
                    clauses.append('instr(q.player_id, ?)>0')
                    params.append(player)
                where = ('WHERE ' + ' AND '.join(clauses)) if clauses else ''
                filtered_total = connection.execute(f'SELECT COUNT(*) FROM ({base_sql}) q {where}', (*base_params, *params)).fetchone()[0]
                pages = max(1, math.ceil(filtered_total / page_size))
                page = min(page, pages)
                order = ("CASE q.effective_status WHEN 'pending' THEN 0 WHEN 'claimed' THEN 1 ELSE 2 END, "
                         "CASE q.risk_level WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END, q.last_seen_at DESC")
                cases = [dict(row) for row in connection.execute(
                    f'SELECT * FROM ({base_sql}) q {where} ORDER BY {order} LIMIT ? OFFSET ?',
                    (*base_params, *params, page_size, (page - 1) * page_size),
                ).fetchall()]
                count_row = connection.execute(
                    f'''SELECT COALESCE(SUM(CASE WHEN effective_status='pending' THEN 1 ELSE 0 END),0) AS pending,
                       COALESCE(SUM(CASE WHEN effective_status='claimed' THEN 1 ELSE 0 END),0) AS claimed,
                       COALESCE(SUM(CASE WHEN effective_status='resolved' THEN 1 ELSE 0 END),0) AS resolved,
                       COALESCE(SUM(CASE WHEN effective_status='pending' AND risk_level='P0' THEN 1 ELSE 0 END),0) AS p0_pending,
                       COALESCE(SUM(CASE WHEN effective_status='pending' AND risk_level='P1' THEN 1 ELSE 0 END),0) AS p1_pending,
                       COALESCE(SUM(CASE WHEN effective_status='pending' AND risk_level='P2' THEN 1 ELSE 0 END),0) AS p2_pending
                       FROM ({base_sql}) q''', base_params).fetchone()
                counts = dict(count_row)
        player_ids = [case['player_id'] for case in cases]
        names = {}
        if player_ids:
            placeholders = ','.join('?' for _ in player_ids)
            names = {row['user_id']: row['username'] for row in db().execute(
                f'SELECT user_id,username FROM users WHERE user_id IN ({placeholders})', player_ids).fetchall()}
        summaries = behavior_summaries(player_ids)
        for case in cases:
            case['player_name'] = names.get(case['player_id']) or case['player_id']
            case['category_labels'] = [BEHAVIOR_CATEGORY_LABELS.get(item, item)
                                       for item in (case.get('categories') or '').split(',') if item]
            case['summary'] = summaries.get(case['player_id'], {})
        if privacy_masking():
            for case in cases:
                case['player_name'] = PRIVACY_USER
                case['player_id'] = PRIVACY_USER
                case['latest_detail'] = privacy_text(case.get('latest_detail'))
        return render_template('behavior_review.html', cases=cases, counts=counts,
                               selected_state=state, selected_level=level, selected_category=category,
                               player=player, page=page, pages=pages, filtered_total=filtered_total,
                               page_size=page_size, admin_user=current_admin(),
                               category_labels=BEHAVIOR_CATEGORY_LABELS, level_labels=MODERATION_SEVERITY_LABELS,
                               status_labels=MODERATION_STATUS_LABELS)

    @app.get('/admin/behavior/<int:case_id>')
    @login_required
    def behavior_review_detail(case_id):
        now = int(time.time())
        cutoff = now - BEHAVIOR_WINDOW_SECONDS
        connection = behavior_connection()
        if connection is None:
            abort(404)
        with closing(connection):
            case_row = connection.execute(
                "SELECT c.*, CASE WHEN c.status='claimed' AND c.claim_expires_at IS NOT NULL AND c.claim_expires_at<? THEN 'pending' ELSE c.status END AS effective_status "
                'FROM behavior_cases c WHERE c.case_id=?', (now, case_id)).fetchone()
            if case_row is None:
                abort(404)
            case = dict(case_row)
            events = [dict(row) for row in connection.execute(
                'SELECT event_id,category,severity,weight,detail,occurred_at FROM behavior_events '
                'WHERE player_id=? AND occurred_at>=? ORDER BY occurred_at DESC, event_id DESC LIMIT 500',
                (case['player_id'], cutoff)).fetchall()]
            category_rows = connection.execute(
                'SELECT category,COUNT(*) AS count,SUM(weight) AS weight,MAX(occurred_at) AS last_at '
                'FROM behavior_events WHERE player_id=? AND occurred_at>=? GROUP BY category ORDER BY weight DESC',
                (case['player_id'], cutoff)).fetchall()
        for event in events:
            event['category_label'] = BEHAVIOR_CATEGORY_LABELS.get(event['category'], event['category'])
        player_name = case['player_id']
        user_row = db().execute('SELECT username FROM users WHERE user_id=?', (case['player_id'],)).fetchone()
        if user_row and user_row['username']:
            player_name = user_row['username']
        recent_reports = [dict(row) for row in db().execute(
            'SELECT r.id, r.report_type, r.message, r.state, r.created_at '
            'FROM player_reports r WHERE r.offender_id=? AND r.created_at>=? ORDER BY r.created_at DESC LIMIT 20',
            (case['player_id'], cutoff)).fetchall()]
        summary = behavior_summaries([case['player_id']]).get(case['player_id'], {})
        can_manage = (case['effective_status'] == 'claimed' and case['claimed_by'] == current_admin()
                      and (case['claim_expires_at'] or 0) >= now)
        claimed_by_other = case['effective_status'] == 'claimed' and not can_manage
        if privacy_masking():
            player_name = PRIVACY_USER
            case['player_id'] = PRIVACY_USER
            case['note'] = privacy_text(case.get('note'))
            for event in events:
                event['detail'] = privacy_text(event.get('detail'))
            for report in recent_reports:
                report['message'] = privacy_text(report.get('message'))
        return render_template('behavior_detail.html', case=case, player_name=player_name, events=events,
                               categories=[dict(row) for row in category_rows], recent_reports=recent_reports,
                               summary=summary, can_manage=can_manage, claimed_by_other=claimed_by_other,
                               admin_user=current_admin(), category_labels=BEHAVIOR_CATEGORY_LABELS,
                               level_labels=MODERATION_SEVERITY_LABELS, status_labels=MODERATION_STATUS_LABELS)

    @app.post('/admin/behavior/<int:case_id>/claim')
    @login_required
    def behavior_review_claim(case_id):
        now = int(time.time())
        lease = app.config['BEHAVIOR_CASE_LEASE']
        connection = behavior_connection(write=True)
        if connection is None:
            abort(404)
        with closing(connection) as writer, writer:
            writer.execute(
                "UPDATE behavior_cases SET status='pending',claimed_by=NULL,claimed_at=NULL,claim_expires_at=NULL "
                "WHERE status='claimed' AND claim_expires_at IS NOT NULL AND claim_expires_at<?", (now,))
            cursor = writer.execute(
                "UPDATE behavior_cases SET status='claimed',claimed_by=?,claimed_at=?,claim_expires_at=? "
                "WHERE case_id=? AND (status='pending' OR (status='claimed' AND claim_expires_at IS NOT NULL AND claim_expires_at<?))",
                (current_admin(), now, now + lease, case_id, now))
        flash('已领取行为审核案件。' if cursor.rowcount else '案件已被其他管理员领取或状态已变化，请刷新。',
              'success' if cursor.rowcount else 'error')
        return redirect(url_for('behavior_review_detail', case_id=case_id))

    @app.post('/admin/behavior/<int:case_id>/release')
    @login_required
    def behavior_review_release(case_id):
        connection = behavior_connection(write=True)
        if connection is None:
            abort(404)
        with closing(connection) as writer, writer:
            cursor = writer.execute(
                "UPDATE behavior_cases SET status='pending',claimed_by=NULL,claimed_at=NULL,claim_expires_at=NULL "
                "WHERE case_id=? AND status='claimed' AND claimed_by=?", (case_id, current_admin()))
        flash('已释放行为审核案件。' if cursor.rowcount else '无法释放：案件不属于你或已被处理。',
              'success' if cursor.rowcount else 'error')
        return redirect(url_for('behavior_review_detail', case_id=case_id))

    @app.post('/admin/behavior/<int:case_id>/resolve')
    @login_required
    def behavior_review_resolve(case_id):
        action = request.form.get('action')
        if action not in ('resolved', 'dismissed'):
            abort(400)
        note = request.form.get('note', '').strip()[:500]
        now = int(time.time())
        connection = behavior_connection(write=True)
        if connection is None:
            abort(404)
        with closing(connection) as writer, writer:
            case_row = writer.execute('SELECT player_id FROM behavior_cases WHERE case_id=?', (case_id,)).fetchone()
            if case_row is None:
                abort(404)
            cursor = writer.execute(
                "UPDATE behavior_cases SET status=?,resolved_by=?,resolved_at=?,resolution=?,note=? "
                "WHERE case_id=? AND status='claimed' AND claimed_by=?",
                (action, current_admin(), now, action, note, case_id, current_admin()))
        if cursor.rowcount:
            audit_moderation(case_row['player_id'], 'behavior_' + action, '处理玩家行为审核案件',
                             {'case_id': case_id, 'action': action, 'note': note})
            flash('行为案件已处理。' if action == 'resolved' else '行为案件已驳回。', 'success')
        else:
            flash('无法处理：案件不属于你或已被处理。', 'error')
        return redirect(url_for('behavior_review_detail', case_id=case_id))

    @app.post('/admin/behavior/flag')
    @login_required
    def behavior_flag():
        player_id = request.form.get('player_id', '').strip()[:128]
        note = request.form.get('note', '').strip()[:300]
        if not player_id or not note:
            flash('请填写玩家 ID 与标记说明。', 'error')
            return redirect(url_for('behavior_review'))
        try:
            official_call('behavior-flag', {'userId': player_id, 'note': note})
            flash('已记录人工标记，行为案件进入待审核队列。', 'success')
            audit_moderation(player_id, 'behavior_flag', '人工标记疑似异常行为', {'note': note})
        except RuntimeError as error:
            flash(f'标记失败：{error}', 'error')
        return redirect(url_for('behavior_review', state='pending'))

    @app.post('/admin/chat-moderation/<int:case_id>/warn')
    @login_required
    def chat_moderation_warn(case_id):
        subject = request.form.get('subject', '').strip()[:120] or '内容审核提醒'
        body = request.form.get('body', '').strip()
        if not body or len(body) > 1200:
            flash('警告正文不能为空，且不超过 1200 字。', 'error')
            return redirect(url_for('chat_moderation_detail', case_id=case_id))
        try:
            days = int(request.form.get('days', '7'))
        except ValueError:
            days = 7
        if days not in (1, 3, 7, 30):
            days = 7
        now = int(time.time())
        connection = moderation_connection()
        if connection is None:
            abort(404)
        with closing(connection):
            case = connection.execute(
                'SELECT player_id, status, claimed_by, claim_expires_at FROM moderation_cases WHERE case_id=?',
                (case_id,)).fetchone()
        if case is None:
            abort(404)
        if case['status'] != 'claimed' or case['claimed_by'] != current_admin() or (case['claim_expires_at'] or 0) < now:
            flash('请先领取该案件，再向玩家发送警告。', 'error')
            return redirect(url_for('chat_moderation_detail', case_id=case_id))
        try:
            result = official_call('message-send', {
                'toUserId': case['player_id'],
                'requestId': str(uuid.uuid4()),
                'subject': subject,
                'body': body,
                'expiresAt': now + days * 86400,
            })
        except RuntimeError as error:
            app.logger.warning('消息审核警告发送失败 player=%s error=%s', case['player_id'], error)
            flash(f'警告发送失败：{error}', 'error')
            return redirect(url_for('chat_moderation_detail', case_id=case_id))
        delivered = bool((result or {}).get('delivered'))
        audit_moderation(case['player_id'], 'chat_moderation_warn', '发送消息审核警告',
                         {'case_id': case_id, 'subject': subject, 'days': days, 'delivered': delivered})
        flash('警告已发送到玩家游戏内收件箱。' if delivered else '同一请求已投递过，未重复发送。',
              'success' if delivered else 'info')
        return redirect(url_for('chat_moderation_detail', case_id=case_id))

    @app.get('/admin/reports')
    @login_required
    def reports():
        state = request.args.get('state', '')
        report_type = request.args.get('type', '').strip()[:32]
        offender = request.args.get('offender', '').strip()[:128]
        reporter = request.args.get('reporter', '').strip()[:128]
        feed = request.args.get('feed', '').strip()[:160]
        if privacy_masking():
            offender = ''
            reporter = ''
        query = request.args.get('search', '').strip()[:120]
        sort = request.args.get('sort', 'newest')
        if state not in ('', 'open', 'resolved', 'dismissed') or sort not in ('newest', 'oldest'):
            abort(400)
        try:
            page = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page = 1
        decisions = report_decisions()
        connection = db()
        rows = []
        for raw in connection.execute(
            'SELECT r.id, r.reporter_user_id, r.offender_id, r.report_type, r.message, r.social_feed_id, r.chat_msg, '
            'r.state, r.created_at, COALESCE(reporter.username, r.reporter_user_id) AS reporter_name, '
            'COALESCE(offender.username, r.offender_id) AS offender_name '
            'FROM player_reports r LEFT JOIN users reporter ON reporter.user_id=r.reporter_user_id '
            'LEFT JOIN users offender ON offender.user_id=r.offender_id ORDER BY r.created_at DESC'
        ).fetchall():
            row = dict(raw)
            row['state'] = decisions.get(row['id'], row['state'])
            rows.append(row)
        counts = {}
        types = set()
        for row in rows:
            counts[row['state']] = counts.get(row['state'], 0) + 1
            if row['report_type'] is not None:
                types.add(str(row['report_type']))
        types = sorted(types)
        open_reports = counts.get('open', 0)
        if report_type:
            rows = [row for row in rows if str(row['report_type']) == report_type]
        if offender:
            rows = [row for row in rows if row['offender_id'] == offender]
        if reporter:
            rows = [row for row in rows if row['reporter_user_id'] == reporter]
        if feed:
            rows = [row for row in rows if row['social_feed_id'] == feed]
        if query:
            folded = query.casefold()
            rows = [row for row in rows if folded in str(row['message'] or '').casefold()]
        if state:
            rows = [row for row in rows if row['state'] == state]
        rows.sort(key=lambda row: (0 if row['state'] == 'open' else 1,
                                   row['created_at'] if sort == 'oldest' else -row['created_at']))
        total = len(rows)
        pages = max(1, math.ceil(total / PAGE_SIZE))
        page = min(page, pages)
        page_rows = rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
        now = int(time.time())
        show_chat_context = can('chat_archive')
        report_messages = {}
        archive = chat_archive_db() if show_chat_context else None
        for report in page_rows:
            cutoff = max(now - 30 * 86400, report['created_at'] - 7 * 86400)
            recent = []
            if archive is not None:
                try:
                    recent = archive.execute(
                        'SELECT message_id,sender_id,recipient_id,channel,level_id,message,sent_at '
                        'FROM chat_archive WHERE (sender_id=? OR recipient_id=?) AND sent_at>=? AND sent_at<=? '
                        'ORDER BY (message_id=? OR message=?) DESC,sent_at DESC,message_id DESC LIMIT 20',
                        (report['offender_id'], report['offender_id'], cutoff, report['created_at'],
                         report['chat_msg'] or '', report['chat_msg'] or ''),
                    ).fetchall()
                except sqlite3.OperationalError as error:
                    if 'no such table' not in str(error).lower():
                        app.logger.warn('report chat archive read failed: %s', error)
            report_messages[report['id']] = recent
        report_behaviors = behavior_summaries([report['offender_id'] for report in page_rows])
        if privacy_masking():
            for report in page_rows:
                report['behavior'] = report_behaviors.get(report['offender_id'], {})
                report['offender_name'] = PRIVACY_USER
                report['offender_id'] = PRIVACY_USER
                report['reporter_name'] = PRIVACY_USER
                report['reporter_user_id'] = PRIVACY_USER
                report['message'] = privacy_text(report.get('message'))
                report['chat_msg'] = privacy_text(report.get('chat_msg'))
                report['social_feed_id'] = privacy_hidden_id(report.get('social_feed_id'))
            for key, recent in report_messages.items():
                report_messages[key] = [
                    dict(chat, message_id=privacy_hidden_id(chat['message_id']),
                         recipient_id=PRIVACY_USER,
                         message=privacy_text(chat['message']))
                    for chat in recent
                ]
        return render_template('reports.html', reports=page_rows, report_messages=report_messages,
                               report_behaviors=report_behaviors,
                               behavior_category_labels=BEHAVIOR_CATEGORY_LABELS,
                               behavior_level_labels=MODERATION_SEVERITY_LABELS,
                               states=('open', 'resolved', 'dismissed'), types=types,
                               selected_state=state, selected_type=report_type, offender=offender,
                               reporter=reporter, feed=feed, search=query, sort=sort,
                               page=page, pages=pages, total=total, counts=counts,
                               total_reports=sum(counts.values()), open_reports=open_reports,
                               show_chat_context=show_chat_context, page_size=PAGE_SIZE)

    REPORT_MAIL_TEMPLATES = {
        'resolved': ('举报处理结果', '您好，您的举报已由管理员核实处理，后续我们将持续关注对方的游戏行为，如有违规将严格处理。'),
        'dismissed': ('举报不成立', '您好，您提交的举报经管理员核查暂不构成违规，本次举报已驳回。感谢您的反馈，如发现新的情况欢迎再次举报。'),
        'punished': ('举报成功已执行处罚', '您好，您的举报已核实，管理员已对违规玩家执行处罚。感谢您帮助我们维护游戏环境。'),
    }

    def notify_report_reporter(report_id, reporter_user_id, kind):
        """通过官方站内信接口通知举报人；同一举报同一种结果只发一次。"""
        if not reporter_user_id:
            return '举报人账号为空，未发送邮件通知。'
        subject, body = REPORT_MAIL_TEMPLATES[kind]
        message_id = request_id_from_key(f'report:{report_id}:{kind}')
        try:
            result = official_call('message-send', {
                'requestId': message_id,
                'toUserId': reporter_user_id,
                'subject': subject,
                'body': body,
                'expiresAt': int(time.time()) + 30 * 86400,
            }, timeout=6)
        except RuntimeError as error:
            if 'UNIQUE constraint' in str(error):
                return f'举报人此前已收到「{subject}」通知，本次未重复发送。'
            app.logger.warning('举报结果邮件发送失败 report_id=%s kind=%s error=%s', report_id, kind, error)
            return f'邮件通知发送失败：{error}'
        delivered = bool(result.get('delivered')) if isinstance(result, dict) else True
        if not delivered:
            return f'举报人此前已收到「{subject}」通知，本次未重复发送。'
        app.logger.info('举报结果邮件已发送 report_id=%s kind=%s reporter=%s', report_id, kind, reporter_user_id)
        return f'已向举报人发送「{subject}」邮件。'

    @app.post('/admin/reports/<int:report_id>')
    @login_required
    def update_report(report_id):
        action = request.form.get('action')
        if action not in ('resolve', 'dismiss', 'ban'):
            abort(400)
        report = db().execute('SELECT reporter_user_id, offender_id, state FROM player_reports WHERE id=?', (report_id,)).fetchone()
        if report is None:
            abort(404)
        reason = ''
        if action == 'ban':
            reason = request.form.get('reason', '').strip()
            try:
                hours = int(request.form.get('hours', '0'))
            except ValueError:
                hours = 0
            if not reason or len(reason) > 200 or not 1 <= hours <= 8760:
                flash('下发登录限制需要填写 1-200 字的原因，并选择 1-8760 小时的时长。', 'error')
                return redirect(url_for('reports'))
            if current_role() != 'admin':
                try:
                    submit_ban_request(report['offender_id'], reason, hours, source='report', source_ref=report_id)
                except RuntimeError as error:
                    flash(f'提交封禁申请失败：{error}', 'error')
                    return redirect(url_for('reports'))
                flash('已提交封禁申请，等待主管理员确认；举报暂不改变状态。', 'info')
                return redirect(url_for('reports'))
            expires_at = int(time.time()) + hours * 3600
            try:
                official_call('infraction-create', {'userId': report['offender_id'], 'infractionType': 'ban',
                                                     'reason': reason, 'expiresAt': expires_at,
                                                     'extra': {'access_type': 'login', 'client_reason': reason, 'total_points': 0}})
            except RuntimeError as error:
                app.logger.warning('举报页通过官方接口封禁失败 offender=%s error=%s', report['offender_id'], error)
                flash(f'封禁失败：{error}', 'error')
                return redirect(url_for('reports'))
            decision = 'resolved'
            message = '已创建登录限制，并将举报标记为已处理。'
        elif action == 'resolve':
            decision = 'resolved'
            message = '举报已标记为已处理。'
        else:
            decision = 'dismissed'
            message = '举报已驳回。'
        try:
            save_report_decision(report_id, decision, current_admin(), reason)
        except sqlite3.Error as error:
            app.logger.warning('举报审核结果写入失败 report_id=%d error=%s', report_id, error)
            flash(f'审核结果保存失败：{error}', 'error')
            return redirect(url_for('reports'))
        insert_admin_audit(None, report['offender_id'], current_admin(), 'moderation', '处理玩家举报',
                           {'report_id': report_id, 'action': action, 'state': decision})
        app.logger.info('管理员处理玩家举报 report_id=%d action=%s decision=%s', report_id, action, decision)
        mail_kind = 'punished' if action == 'ban' else ('resolved' if decision == 'resolved' else 'dismissed')
        notice = notify_report_reporter(report_id, report['reporter_user_id'], mail_kind)
        flash(message, 'success')
        flash(notice, 'info')
        return redirect(url_for('reports'))


    # ---------- 影院管理（光遇影院 / 欧若拉场地 / 记忆放映机） ----------
    CINEMA_MEDIA_ROOT = Path(app.config['CINEMA_MEDIA_ROOT'])
    CINEMA_PUBLIC_BASE = str(app.config['CINEMA_MEDIA_BASE']).rstrip('/')
    CINEMA_JOBS_FILE = Path('/opt/xysky-admin/state/cinema_jobs.json')
    CINEMA_EVENTS_STATE = Path('/opt/xysky-admin/state/cinema_events.json')
    CINEMA_OFFICIAL_BACKUP = app.config['CINEMA_OFFICIAL_BACKUP']
    CINEMA_CHANNEL_LABELS = {
        'cinema': '主厅大屏',
        'aurora': '峡谷终点（欧若拉场地）',
        'creator': '创作者厅',
        'thankyou': '周年感谢放映',
        'twinribbon': '双子演唱会',
        'projector_ember_p1': '记忆放映机',
        'te_ep_1_loop': '光遇影院 · 第一章',
        'te_ep_2_loop': '光遇影院 · 第二章',
        'te_ep_3_loop': '光遇影院 · 第三章',
        'te_ep_4_loop': '光遇影院 · 第四章',
    }

    CINEMA_EVENT_LABELS = {
        'halloween_cinema': '万圣节放映',
        'skyfest2026_awardshowday': '创作者盛典 · 颁奖日',
        'skyfest2026_postshowday': '创作者盛典 · 后夜场',
        'skyfest2026_w1': '创作者周 · 第 1 周',
        'skyfest2026_w2': '创作者周 · 第 2 周',
        'skyfest2026_w3': '创作者周 · 第 3 周',
        'aurora_minigame_5': '欧若拉演唱会',
        'creativehall_loop1': '创作者厅循环',
        'anniversary_office_video_thankyou': '周年感谢放映',
        'twinribbon_concert': '双子演唱会',
        'projector_ember_p1': '记忆放映机',
        'te_ep_1': '《双星篇》第一章',
        'te_ep_2': '《双星篇》第二章',
        'te_ep_3': '《双星篇》第三章',
        'te_ep_4': '《双星篇》第四章',
    }
    CINEMA_VIDEO_CN = {
        "295filler": "295 秒填充影片",
        "6yrsofsky": "光遇六周年回顾",
        "7th_celebration": "七周年庆典影片",
        "Prop_AP27Projector_p1chapters_cc": "记忆放映机 · 章节合集（含字幕）",
        "activity_kinetic": "活动展示 · 动感（Kinetic）",
        "activity_remix": "活动展示 · 混音（Remix）",
        "activity_tranquil": "活动展示 · 静谧（Tranquil）",
        "art_of_sky_gallery": "光遇艺术画廊",
        "artb2_abyss_ashyui": "《光遇艺术设定集 2》· 深渊季（Ashyui）",
        "artb2_aurora_ashyui": "《光遇艺术设定集 2》· 极光季（Ashyui）",
        "artb2_enchantment_ashyui": "《光遇艺术设定集 2》· 魔法季（Ashyui）",
        "artb2_moments_ashyui": "《光遇艺术设定集 2》· 拾光季（Ashyui）",
        "artb2_prophecy_ashyui": "《光遇艺术设定集 2》· 预言季（Ashyui）",
        "artb2_revival_ashyui": "《光遇艺术设定集 2》· 复归季（Ashyui）",
        "artb2_sanctuary_ashyui": "《光遇艺术设定集 2》· 圣岛季（Ashyui）",
        "artb2_tlp_ashyui": "《光遇艺术设定集 2》· 小王子季（Ashyui）",
        "artbook_signing": "艺术设定集签售会",
        "aurora_concert_thank_you": "欧若拉演唱会 · 感谢影片",
        "awd26Locked*_activity_s31teaser": "创作者盛典 2026 · 第 31 赛季活动预告",
        "awd26Locked*_show_p1": "创作者盛典 2026 · 主秀上半场（首映）",
        "awd26Locked*_show_p1_replay": "创作者盛典 2026 · 主秀上半场回放",
        "awd26Locked*_show_p2": "创作者盛典 2026 · 主秀下半场（首映）",
        "awd26Locked*_show_p2_replay": "创作者盛典 2026 · 主秀下半场回放",
        "awd26Locked*_win_a": "创作者盛典 2026 · 获奖作品 A",
        "awd26Locked*_win_b": "创作者盛典 2026 · 获奖作品 B",
        "awd26Locked*_win_c": "创作者盛典 2026 · 获奖作品 C",
        "awd26Locked*_win_d": "创作者盛典 2026 · 获奖作品 D",
        "awd26Locked*_win_e": "创作者盛典 2026 · 获奖作品 E",
        "awd26_countdown": "创作者盛典 2026 · 倒计时",
        "awd26_sel_a": "创作者盛典 2026 · 精选影片 A",
        "awd26_sel_b": "创作者盛典 2026 · 精选影片 B",
        "awd26_sel_c": "创作者盛典 2026 · 精选影片 C",
        "awd26_show_hilite": "创作者盛典 2026 · 精彩集锦",
        "awd_corner_a": "创作者盛典 · 采访角 A",
        "awd_corner_b": "创作者盛典 · 采访角 B",
        "awd_countdown": "创作者盛典 · 倒计时",
        "awd_countdown_replay": "创作者盛典 · 倒计时回放",
        "awd_show_p1": "创作者盛典 · 主秀上半场",
        "awd_show_p1_replay": "创作者盛典 · 主秀上半场回放",
        "awd_show_p2": "创作者盛典 · 主秀下半场",
        "awd_show_p2_replay": "创作者盛典 · 主秀下半场回放",
        "awd_winners_a": "创作者盛典 · 获奖名单 A",
        "awd_winners_b": "创作者盛典 · 获奖名单 B",
        "cinema_trailer": "光遇影院 · 宣传片",
        "cmty_corner_a": "社区角 A",
        "cmty_corner_b": "社区角 B",
        "cmty_corner_c": "社区角 C",
        "cmty_corner_d": "社区角 D",
        "cocowoll_skyfest_animation": "创作者盛典 · 开场动画（Cocowoll）",
        "creator_const_a": "创作者群星 A",
        "creator_const_b": "创作者群星 B",
        "dev_corner_a": "开发者角 A",
        "dev_corner_b": "开发者角 B",
        "dev_corner_c": "开发者角 C",
        "dev_corner_d": "开发者角 D",
        "ember_ch_1": "余烬篇 · 第一章",
        "ember_ch_2": "余烬篇 · 第二章",
        "ember_ch_3": "余烬篇 · 第三章",
        "ember_ch_4": "余烬篇 · 第四章",
        "ember_ch_all": "余烬篇 · 全章合集",
        "fifth_anniversary_trailer": "光遇五周年 · 宣传片",
        "history_of_sky_gallery": "光遇历史画廊",
        "hoc_tcp_logo": "HOC × TGC 标志动画",
        "jenova_dev_talk": "开发者访谈 · Jenova",
        "jenova_keynote": "主题演讲 · Jenova",
        "medpad_ch_1": "光遇影院 · 第一章",
        "medpad_ch_2": "光遇影院 · 第二章",
        "medpad_ch_3": "光遇影院 · 第三章",
        "medpad_ch_4": "光遇影院 · 第四章",
        "mischief_mayhem": "恶作剧狂欢（万圣节）",
        "nic_dev_talk": "开发者访谈 · Nic",
        "recruitment_amelia": "招募短片 · Amelia",
        "recruitment_dylan": "招募短片 · Dylan",
        "recruitment_jeremy": "招募短片 · Jeremy",
        "recruitment_kyle": "招募短片 · Kyle",
        "recruitment_nick": "招募短片 · Nick",
        "recruitment_reika": "招募短片 · Reika",
        "recruitment_sam": "招募短片 · Sam",
        "recruitment_samantha": "招募短片 · Samantha",
        "sam_dev_talk": "开发者访谈 · Sam",
        "studio_stories_a": "工作室故事 A",
        "studio_stories_b": "工作室故事 B",
        "yui_dev_talk": "开发者访谈 · Yui"
    }

    CINEMA_CHANNEL_ORDER = ['cinema', 'aurora', 'thankyou', 'twinribbon', 'creator',
                            'projector_ember_p1', 'te_ep_1_loop', 'te_ep_2_loop', 'te_ep_3_loop', 'te_ep_4_loop']

    def cinema_channel_label(channel):
        return CINEMA_CHANNEL_LABELS.get(channel, channel)

    def cinema_event_label(event):
        return CINEMA_EVENT_LABELS.get(event, event)

    def cinema_video_label(name, custom=False):
        if custom:
            return name
        return CINEMA_VIDEO_CN.get(name, name)

    def cinema_read_json(path, default):
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
            return data if isinstance(data, type(default)) else default
        except Exception:
            return default

    def cinema_write_json(path, data):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + '.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, path)

    def cinema_video_defs():
        return official_call('static-read', {'filename': 'video_defs.json'})['data']

    def cinema_write_video_defs(data):
        current = cinema_video_defs()
        revision = hashlib.sha256(
            json.dumps(current, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()
        return official_call('static-write', {'filename': 'video_defs.json', 'revision': revision, 'data': data})

    def cinema_events_status():
        try:
            data = official_call('event-preview-schedule', {})
            return {e.get('name'): e.get('status') for e in (data.get('events') or [])}
        except Exception:
            return {}

    def cinema_event_defined(event_id):
        events_dir = Path('/opt/xysky/data/events')
        pattern = re.compile(r'^\s*-\s*id:\s*' + re.escape(event_id) + r'\s*$', re.M)
        for f in sorted(events_dir.glob('*.yml')):
            try:
                if pattern.search(f.read_text(encoding='utf-8')):
                    return f.name
            except OSError:
                continue
        return ''

    def cinema_activate_event(event_id):
        now_iso = datetime.now(BEIJING_TZ).strftime('%Y-%m-%dT%H:%M:%S')
        events_dir = Path('/opt/xysky/data/events')
        defined_in = cinema_event_defined(event_id)
        if defined_in == 'cinema_admin.yml':
            defined_in = ''
        if defined_in in ('ritual_cycle.yml', 'projectors.yml'):
            path = events_dir / defined_in
            text = path.read_text(encoding='utf-8')
            if not list(events_dir.glob(defined_in + '.bak-cinema-*')):
                path.with_name(defined_in + '.bak-cinema-' + time.strftime('%Y%m%d-%H%M%S')).write_text(text, encoding='utf-8')
            pattern = re.compile(
                r'(  - id: ' + re.escape(event_id) + r'\n)(?:    [^\n]*\n)*?    duration: \d+\n')
            replacement = f"  - id: {event_id}\n    at: '{now_iso}'\n    duration: 99999999\n"
            new_text, count = pattern.subn(replacement, text, count=1)
            if count:
                path.write_text(new_text, encoding='utf-8')
                return True, f'已在 {defined_in} 激活 {event_id}'
            return False, f'{defined_in} 中的 {event_id} 结构无法自动改写，请手工调整'
        if defined_in:
            return False, f'{event_id} 已在 {defined_in} 定义，未自动修改'
        state = cinema_read_json(CINEMA_EVENTS_STATE, {})
        state[event_id] = now_iso
        cinema_write_json(CINEMA_EVENTS_STATE, state)
        lines = [
            'version: 3', 'baseTime: 1587366000', 'timezone: Asia/Shanghai', 'validWindowSec: 1800',
            'defaults:', '  duration: 9999999', 'collections:',
            '- id: cinema_admin', '  title: Cinema Admin', '  enabled: true', '  select:',
            '    mode: all', '  events:',
        ]
        for eid, at in sorted(state.items()):
            lines += [f'  - id: {eid}', f"    at: '{at}'", '    duration: 99999999']
        (events_dir / 'cinema_admin.yml').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return True, f'已激活 {event_id}'

    def cinema_switch_event(channel, event):
        """激活某频道的事件，并停用同一频道其它由后台托管的事件，避免同频道多事件同时激活。"""
        state = cinema_read_json(CINEMA_EVENTS_STATE, {})
        vd = cinema_video_defs()
        others = [s.get('event') for s in (vd.get('video_schedule') or [])
                  if s.get('channel') == channel and s.get('event') and s.get('event') != event]
        changed = False
        for other in others:
            if other in state:
                state.pop(other, None)
                changed = True
        if changed:
            cinema_write_json(CINEMA_EVENTS_STATE, state)
            lines = [
                'version: 3', 'baseTime: 1587366000', 'timezone: Asia/Shanghai', 'validWindowSec: 1800',
                'defaults:', '  duration: 9999999', 'collections:',
                '- id: cinema_admin', '  title: Cinema Admin', '  enabled: true', '  select:',
                '    mode: all', '  events:',
            ]
            for eid, at in sorted(state.items()):
                lines += [f'  - id: {eid}', f"    at: '{at}'", '    duration: 99999999']
            Path('/opt/xysky/data/events/cinema_admin.yml').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        ok, message = cinema_activate_event(event)
        if changed or ok:
            official_call('event-reload', {}, timeout=15)
        return ok, message

    def cinema_restore_official():
        events_dir = Path('/opt/xysky/data/events')
        backup = Path(CINEMA_OFFICIAL_BACKUP)
        data = json.loads(backup.read_text(encoding='utf-8'))
        cinema_write_video_defs(data)
        candidates = sorted(events_dir.glob('events.yaml.bak-*'))
        if candidates:
            (events_dir / 'events.yaml').write_text(candidates[0].read_text(encoding='utf-8'), encoding='utf-8')
        rc_backups = sorted(events_dir.glob('ritual_cycle.yml.bak-*'))
        if rc_backups:
            (events_dir / 'ritual_cycle.yml').write_text(rc_backups[0].read_text(encoding='utf-8'), encoding='utf-8')
        for name in ('cinema_admin.yml',):
            try:
                (events_dir / name).unlink()
            except FileNotFoundError:
                pass
        try:
            CINEMA_EVENTS_STATE.unlink()
        except FileNotFoundError:
            pass
        official_call('event-reload', {}, timeout=15)

    def cinema_entries_and_videos():
        vd = cinema_video_defs()
        status = cinema_events_status()
        defs = vd.get('video_defs') or []
        videos = [{
            'name': v.get('name'),
            'duration': v.get('duration') or 0,
            'location': v.get('location') or '',
            'custom': 'thatgamecompany.com' not in str(v.get('location') or ''),
            'label': cinema_video_label(v.get('name'), 'thatgamecompany.com' not in str(v.get('location') or '')),
        } for v in defs]
        entries = []
        vmap = {v['name']: v for v in videos}
        for s in vd.get('video_schedule') or []:
            ch = s.get('channel') or ''
            ev = s.get('event') or ''
            if ch != 'cinema' or ev != 'skyfest2026_w1':
                continue
            playlist = list(s.get('playlist') or [])
            entries.append({
                'channel': ch, 'event': ev, 'label': cinema_channel_label(ch),
                'event_label': cinema_event_label(ev),
                'playlist': playlist,
                'playlist_labels': [(vmap.get(n) or {}).get('label') or n for n in playlist],
                'playlist_items': [{'name': n, 'label': (vmap.get(n) or {}).get('label') or n,
                                    'duration': (vmap.get(n) or {}).get('duration') or 0,
                                    'custom': bool((vmap.get(n) or {}).get('custom'))} for n in playlist],
                'loop': bool(s.get('loop')),
                'status': status.get(ev, 'unknown'), 'active': status.get(ev) == 'active',
            })
        order = {name: i for i, name in enumerate(CINEMA_CHANNEL_ORDER)}
        entries.sort(key=lambda item: (order.get(item['channel'], 99), item['channel'], item['event']))
        return entries, videos

    def cinema_record_job(slug, **fields):
        jobs = cinema_read_json(CINEMA_JOBS_FILE, {})
        entry = jobs.get(slug) if isinstance(jobs.get(slug), dict) else {}
        entry.update(fields)
        entry['updatedAt'] = int(time.time())
        jobs[slug] = entry
        cinema_write_json(CINEMA_JOBS_FILE, jobs)

    # ---------- 视频审核 / 玩家投稿 ----------
    CINEMA_SUBMISSIONS_FILE = Path('/opt/xysky-admin/state/cinema_submissions.json')
    CINEMA_SUBMISSIONS_DIR = Path('/var/www/skyline-home/assets/media/submissions')
    CINEMA_SUBMIT_MAX_BYTES = int(os.environ.get('CINEMA_SUBMIT_MAX_MB', '100')) * 1024 * 1024
    CINEMA_SUBMIT_TTL = 86400
    CINEMA_SUBMIT_TOTAL_MAX = 3 * 1024 * 1024 * 1024
    CINEMA_SUBMIT_EXTS = ('.mp4', '.mov', '.mkv', '.webm', '.m4v')
    CINEMA_STATE_LABELS = {'pending': '待审核', 'approved': '已通过', 'rejected': '已拒绝',
                           'scheduling': '转码中', 'scheduled': '已安排'}

    def cinema_submissions():
        return cinema_read_json(CINEMA_SUBMISSIONS_FILE, {})

    def cinema_save_submissions(data):
        cinema_write_json(CINEMA_SUBMISSIONS_FILE, data)

    def cinema_prune_submissions(now=None):
        import shutil
        now = now or int(time.time())
        subs = cinema_submissions()
        changed = False
        for sid, rec in list(subs.items()):
            created = int(rec.get('createdAt') or 0) if isinstance(rec, dict) else 0
            if not created or now - created >= CINEMA_SUBMIT_TTL:
                d = CINEMA_SUBMISSIONS_DIR / sid
                if d.exists():
                    shutil.rmtree(d, ignore_errors=True)
                subs.pop(sid, None)
                changed = True
        if changed:
            cinema_save_submissions(subs)
        return subs

    def cinema_submission_view(rec, jobs_map=None):
        jobs_map = jobs_map or {}
        item = dict(rec)
        item['sizeMB'] = round(int(rec.get('size') or 0) / 1048576, 1)
        created = int(rec.get('createdAt') or 0)
        item['createdLabel'] = datetime.fromtimestamp(created, BEIJING_TZ).strftime('%m-%d %H:%M') if created else '—'
        item['expiresLabel'] = datetime.fromtimestamp(created + CINEMA_SUBMIT_TTL, BEIJING_TZ).strftime('%m-%d %H:%M') if created else '—'
        item['job'] = jobs_map.get(rec.get('scheduledSlug') or '') or {}
        return item

    def cinema_status_payload():
        jobs = cinema_read_json(CINEMA_JOBS_FILE, {})
        return {'ok': True, 'jobs': jobs, 'now': int(time.time())}

    @app.get('/admin/cinema/status')
    @login_required
    def cinema_status():
        return jsonify(cinema_status_payload())

    def cinema_activate_main_screen():
        try:
            return cinema_switch_event('cinema', 'skyfest2026_w1')
        except RuntimeError as exc:
            return False, str(exc)

    @app.route('/admin/cinema', methods=['GET', 'POST'])
    @login_required
    def cinema_page():
        if request.method == 'POST':
            action = request.form.get('action')
            try:
                if action == 'assign':
                    key = request.form.get('schedule', '')
                    video = request.form.get('video', '')
                    loop = request.form.get('loop') == '1'
                    if '|' not in key or not video:
                        raise RuntimeError('请选择放映频道和影片')
                    channel, event = key.split('|', 1)
                    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', channel) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', event):
                        raise RuntimeError('放映位置参数不合法')
                    if channel != 'cinema' or event != 'skyfest2026_w1':
                        raise RuntimeError('仅支持光遇影院主厅大屏（cinema / skyfest2026_w1）')
                    vd = cinema_video_defs()
                    if not any(v.get('name') == video for v in (vd.get('video_defs') or [])):
                        raise RuntimeError('影片不存在')
                    hit = False
                    for item in vd.get('video_schedule') or []:
                        if item.get('channel') == channel and item.get('event') == event:
                            item['playlist'] = [video]
                            item['loop'] = loop
                            hit = True
                            break
                    if not hit:
                        vd.setdefault('video_schedule', []).append({
                            'channel': channel, 'event': event, 'preshow_seconds': 0,
                            'playlist': [video], 'loop': loop, 'gap_seconds': 0,
                            'postshow_seconds': 0, 'silence_please': False,
                        })
                    cinema_write_video_defs(vd)
                    activate_note = ''
                    try:
                        _ok, _msg = cinema_switch_event(channel, event)
                        if _ok:
                            activate_note = '，并已自动激活放映事件'
                        else:
                            activate_note = f'（放映事件未激活：{_msg}）'
                    except RuntimeError as exc:
                        activate_note = f'（放映事件未激活：{exc}）'
                    insert_admin_audit(None, '', current_admin(), 'cinema', '修改影院排期',
                                       {'channel': channel, 'event': event, 'video': video, 'loop': loop})
                    flash(f'已把「{cinema_channel_label(channel)} / {cinema_event_label(event)}」的片单改为 {video}{activate_note}。', 'success')
                elif action in ('playlist_add', 'playlist_remove', 'playlist_move', 'playlist_loop'):
                    vd = cinema_video_defs()
                    defs = vd.get('video_defs') or []
                    names = {v.get('name') for v in defs}
                    target = None
                    for item in vd.get('video_schedule') or []:
                        if item.get('channel') == 'cinema' and item.get('event') == 'skyfest2026_w1':
                            target = item
                            break
                    if target is None:
                        target = {'channel': 'cinema', 'event': 'skyfest2026_w1', 'preshow_seconds': 0,
                                  'playlist': [], 'loop': True, 'gap_seconds': 0,
                                  'postshow_seconds': 0, 'silence_please': False}
                        vd.setdefault('video_schedule', []).append(target)
                    playlist = list(target.get('playlist') or [])

                    def _apply_playlist(note):
                        target['playlist'] = playlist
                        cinema_write_video_defs(vd)
                        ok, msg = cinema_activate_main_screen()
                        tail = '' if ok else f'（放映事件未激活：{msg}）'
                        insert_admin_audit(None, '', current_admin(), 'cinema', '修改主厅大屏播放列表',
                                           {'action': action, 'playlist': playlist, 'loop': bool(target.get('loop'))})
                        flash(f'{note}{tail}', 'success')

                    if action == 'playlist_add':
                        video = request.form.get('video', '').strip()
                        if not video:
                            raise RuntimeError('请选择要添加的影片')
                        if video not in names:
                            raise RuntimeError('影片不存在')
                        if video in playlist:
                            raise RuntimeError('该影片已在播放列表中')
                        playlist.append(video)
                        _apply_playlist(f'已把 {video} 添加到主厅大屏播放列表（当前 {len(playlist)} 部）')
                    elif action == 'playlist_remove':
                        if not playlist:
                            raise RuntimeError('播放列表为空')
                        try:
                            idx = int(request.form.get('index', '-1'))
                        except ValueError:
                            idx = -1
                        if not 0 <= idx < len(playlist):
                            raise RuntimeError('播放列表位置无效')
                        if len(playlist) <= 1:
                            raise RuntimeError('播放列表至少保留一部影片，请先添加新影片后再移除')
                        removed = playlist.pop(idx)
                        _apply_playlist(f'已从主厅大屏播放列表移除 {removed}（剩余 {len(playlist)} 部）')
                    elif action == 'playlist_move':
                        try:
                            idx = int(request.form.get('index', '-1'))
                        except ValueError:
                            idx = -1
                        direction = request.form.get('dir', '')
                        if not 0 <= idx < len(playlist):
                            raise RuntimeError('播放列表位置无效')
                        swap = idx - 1 if direction == 'up' else (idx + 1 if direction == 'down' else None)
                        if swap is None:
                            raise RuntimeError('移动方向无效')
                        if not 0 <= swap < len(playlist):
                            raise RuntimeError('已到列表边界，无法继续移动')
                        playlist[idx], playlist[swap] = playlist[swap], playlist[idx]
                        _apply_playlist('已调整主厅大屏播放顺序')
                    else:
                        target['loop'] = request.form.get('loop') == '1'
                        _apply_playlist('已保存主厅大屏循环设置')
                elif action == 'activate':
                    event_id = request.form.get('event', '').strip()
                    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', event_id):
                        raise RuntimeError('事件标识不合法')
                    if event_id != 'skyfest2026_w1':
                        raise RuntimeError('仅支持光遇影院主厅大屏放映事件（skyfest2026_w1）')
                    _sched_entries, _ = cinema_entries_and_videos()
                    _match = next((e for e in _sched_entries if e['event'] == event_id), None)
                    if not _match:
                        raise RuntimeError('该事件不在放映排期中')
                    ok, message = cinema_switch_event(_match['channel'], event_id)
                    if ok:
                        insert_admin_audit(None, '', current_admin(), 'cinema', '激活放映事件', {'event': event_id})
                    flash(message, 'success' if ok else 'error')
                elif action == 'delete_video':
                    import shutil
                    name = request.form.get('name', '').strip()
                    vd = cinema_video_defs()
                    used = [s.get('channel') for s in (vd.get('video_schedule') or []) if name in (s.get('playlist') or [])]
                    if used:
                        raise RuntimeError(f'该影片仍在排期中使用（{", ".join(used)}），请先改排期再删除')
                    vd['video_defs'] = [v for v in (vd.get('video_defs') or []) if v.get('name') != name]
                    cinema_write_video_defs(vd)
                    media_dir = CINEMA_MEDIA_ROOT / name
                    if media_dir.exists():
                        shutil.rmtree(media_dir, ignore_errors=True)
                    jobs = cinema_read_json(CINEMA_JOBS_FILE, {})
                    if jobs.pop(name, None) is not None:
                        cinema_write_json(CINEMA_JOBS_FILE, jobs)
                    insert_admin_audit(None, '', current_admin(), 'cinema', '删除自建影片', {'name': name})
                    flash(f'已删除影片 {name} 及服务器上的视频文件。', 'success')
                elif action == 'restore':
                    cinema_restore_official()
                    insert_admin_audit(None, '', current_admin(), 'cinema', '恢复官方影院', {})
                    flash('已恢复官方影院视频与排期，并撤销测试活动。', 'success')
                else:
                    abort(400)
            except RuntimeError as exc:
                flash(f'操作失败：{exc}', 'error')
            return redirect(url_for('cinema_page'))

        error = None
        entries, videos, jobs = [], [], []
        try:
            entries, videos = cinema_entries_and_videos()
            jobs_map = cinema_read_json(CINEMA_JOBS_FILE, {})
            jobs = [{'slug': k, **v} for k, v in jobs_map.items()]
            jobs.sort(key=lambda j: -int(j.get('updatedAt') or 0))
        except RuntimeError as exc:
            error = str(exc)
        return render_template('cinema.html', error=error, entries=entries, videos=videos, jobs=jobs,
                               custom_videos=[v for v in videos if v['custom']],
                               can_schedule=can('cinema'))

    @app.post('/admin/cinema/upload')
    @login_required
    def cinema_upload():
        import subprocess
        import sys as _sys
        request.max_content_length = 1024 * 1024 * 1024
        expected = session.get('csrf_token', '')
        received = request.form.get('csrf_token', '')
        if not expected or not hmac.compare_digest(expected, received):
            abort(400)
        slug = request.form.get('slug', '').strip().lower()
        if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{1,40}', slug):
            flash('影片标识需为 2-41 位小写字母、数字、下划线或短横线。', 'error')
            return redirect(url_for('cinema_page'))
        target = 'cinema|skyfest2026_w1'
        loop = request.form.get('loop') == '1'
        upload = request.files.get('video')
        video_url = request.form.get('videoUrl', '').strip()
        has_file = bool(upload and upload.filename)
        if not has_file and not video_url:
            flash('请选择视频文件，或填写视频链接（直链 mp4 / m3u8）。', 'error')
            return redirect(url_for('cinema_page'))
        try:
            vd = cinema_video_defs()
        except RuntimeError as exc:
            flash(f'读取影片库失败：{exc}', 'error')
            return redirect(url_for('cinema_page'))
        if any(v.get('name') == slug for v in (vd.get('video_defs') or [])):
            flash('该影片标识已存在，请换一个标识（避免覆盖官方影片）。', 'error')
            return redirect(url_for('cinema_page'))
        if target:
            try:
                _all_entries, _ = cinema_entries_and_videos()
                if target not in {f"{e['channel']}|{e['event']}" for e in _all_entries}:
                    flash('所选放映位置无效，请刷新后重试。', 'error')
                    return redirect(url_for('cinema_page'))
            except RuntimeError:
                pass
        if target and '|' in target:
            _t_channel, _t_event = target.split('|', 1)
            try:
                cinema_switch_event(_t_channel, _t_event)
            except RuntimeError:
                pass
        if video_url:
            if not re.match(r'^https?://', video_url):
                flash('视频链接需以 http:// 或 https:// 开头。', 'error')
                return redirect(url_for('cinema_page'))
            if len(video_url) > 800:
                flash('视频链接过长。', 'error')
                return redirect(url_for('cinema_page'))
            if video_url.split('?')[0].lower().endswith('.m3u8'):
                try:
                    duration = int(request.form.get('duration') or 60)
                except ValueError:
                    duration = 60
                duration = max(1, min(duration, 86400))
                vd['video_defs'] = (vd.get('video_defs') or []) + [{
                    'name': slug, 'duration': duration, 'location': video_url,
                    'subtitle_base': '', 'has_translations': False}]
                assigned_note = '（仅加入影片库）'
                if target and '|' in target:
                    channel, event = target.split('|', 1)
                    hit = False
                    for item in vd.get('video_schedule') or []:
                        if item.get('channel') == channel and item.get('event') == event:
                            item['playlist'] = [slug]
                            item['loop'] = loop
                            hit = True
                            break
                    if not hit:
                        vd.setdefault('video_schedule', []).append({
                            'channel': channel, 'event': event, 'preshow_seconds': 0,
                            'playlist': [slug], 'loop': loop, 'gap_seconds': 0,
                            'postshow_seconds': 0, 'silence_please': False})
                    assigned_note = f'（已挂到「{cinema_channel_label(channel)} / {cinema_event_label(event)}」）'
                cinema_write_video_defs(vd)
                insert_admin_audit(None, '', current_admin(), 'cinema', '链接挂载影片', {'name': slug, 'url': video_url, 'target': target})
                flash(f'已登记链接影片 {slug}（HLS 直链，不转码）{assigned_note}。', 'success')
                return redirect(url_for('cinema_page'))
            src = video_url
        else:
            ext = Path(upload.filename).suffix.lower()
            if ext not in ('.mp4', '.mov', '.mkv', '.webm', '.m4v', '.avi', '.flv'):
                flash('仅支持常见视频格式（mp4/mov/mkv/webm/m4v 等）。', 'error')
                return redirect(url_for('cinema_page'))
            uploads_dir = Path('/opt/xysky-admin/state/cinema_uploads')
            uploads_dir.mkdir(parents=True, exist_ok=True)
            src_path = uploads_dir / f'{slug}-{int(time.time())}{ext}'
            upload.save(str(src_path))
            src = str(src_path)
        cinema_record_job(slug, state='queued', message='排队中…', error='', target=target, loop=loop, updatedAt=int(time.time()), progress=0)
        job_env = dict(os.environ)
        job_env['XYSKY_CINEMA_MEDIA_BASE'] = CINEMA_PUBLIC_BASE
        job_env['XYSKY_CINEMA_MEDIA_ROOT'] = str(CINEMA_MEDIA_ROOT)
        job_env.setdefault('XYSKY_ADMIN_CONFIG', '/opt/xysky-admin/settings.json')
        subprocess.Popen(
            [str(Path(_sys.executable)), '/opt/xysky-admin/cinema_job.py', slug, str(src), target, '1' if loop else '0'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=job_env)
        flash(f'已开始处理：{slug}（转码完成后自动加入片库并挂到所选频道）。', 'success')
        return redirect(url_for('cinema_page'))

    @app.route('/admin/walrus', methods=['GET', 'POST'])
    @login_required
    def walrus_alert():
        if current_role() != 'admin':
            abort(403)
        now = int(time.time())
        if request.method == 'POST':
            action = request.form.get('action', '')
            try:
                if action == 'save':
                    def int_field(name, label, low, high):
                        raw = request.form.get(name, '').strip()
                        try:
                            value = int(raw)
                        except (TypeError, ValueError):
                            raise RuntimeError(f'{label}需填写整数')
                        if not low <= value <= high:
                            raise RuntimeError(f'{label}需在 {low} 到 {high} 之间')
                        return value
                    enabled = 1 if request.form.get('enabled') == '1' else 0
                    window_hours = int_field('window_hours', '统计窗口（小时）', 1, 720)
                    threshold = int_field('threshold', '触发次数', 1, 100)
                    base_mute_hours = int_field('base_mute_hours', '首次禁言时长（小时）', 1, 8760)
                    step_mute_hours = int_field('step_mute_hours', '每次递增时长（小时）', 0, 8760)
                    repeat_window_days = int_field('repeat_window_days', '递增累计周期（天）', 1, 365)
                    split_enabled = 1 if request.form.get('split_enabled') == '1' else 0
                    split_gap_seconds = int_field('split_gap_seconds', '断句检测最大间隔（秒）', 3, 300)
                    subject = request.form.get('warning_subject', '').strip()[:120] or WALRUS_DEFAULT_SUBJECT
                    body = request.form.get('warning_body', '').strip()[:1200] or WALRUS_DEFAULT_BODY
                    reminder_subject = request.form.get('reminder_subject', '').strip()[:120] or WALRUS_DEFAULT_REMINDER_SUBJECT
                    reminder_body = request.form.get('reminder_body', '').strip()[:1200] or WALRUS_DEFAULT_REMINDER_BODY
                    with closing(sqlite3.connect(Path(app.config['ADMIN_STATE_DB']).resolve(), timeout=5)) as writer, writer:
                        writer.execute(
                            'UPDATE walrus_rule SET enabled=?,window_hours=?,threshold=?,base_mute_hours=?,step_mute_hours=?,'
                            'repeat_window_days=?,split_enabled=?,split_gap_seconds=?,warning_subject=?,warning_body=?,reminder_subject=?,reminder_body=?,updated_at=?,updated_by=? WHERE id=1',
                            (enabled, window_hours, threshold, base_mute_hours, step_mute_hours, repeat_window_days,
                             split_enabled, split_gap_seconds, subject, body, reminder_subject, reminder_body, now, current_admin()))
                    insert_admin_audit(None, '', current_admin(), 'walrus', '更新海象预警规则',
                                       {'enabled': bool(enabled), 'window_hours': window_hours, 'threshold': threshold,
                                        'base_mute_hours': base_mute_hours, 'step_mute_hours': step_mute_hours,
                                        'repeat_window_days': repeat_window_days, 'split_enabled': bool(split_enabled),
                                        'split_gap_seconds': split_gap_seconds})
                    flash('海象预警规则已保存' + ('，自动检测已启用。' if enabled else '，自动检测已停用。'), 'success')
                elif action == 'check':
                    result = walrus_evaluate()
                    triggered = result.get('triggered') or []
                    if not result.get('enabled'):
                        flash('海象预警当前未启用，请先启用规则后检测。', 'info')
                    else:
                        flash(f'检测完成：新增 {len(triggered)} 条预警触发。', 'success' if triggered else 'info')
                elif action == 'unmute':
                    user_id = request.form.get('user_id', '').strip()[:128]
                    trigger_id = request.form.get('trigger_id', '').strip()
                    if not user_id:
                        raise RuntimeError('缺少玩家 ID')
                    official_call('mute-clear', {'userId': user_id})
                    with closing(sqlite3.connect(Path(app.config['ADMIN_STATE_DB']).resolve(), timeout=5)) as writer, writer:
                        if trigger_id.isdigit():
                            writer.execute("UPDATE walrus_triggers SET status='unmuted',unmuted_at=?,unmuted_by=? WHERE trigger_id=? AND status='muted'",
                                           (now, current_admin(), int(trigger_id)))
                        writer.execute("UPDATE walrus_triggers SET status='unmuted',unmuted_at=?,unmuted_by=? WHERE user_id=? AND status='muted'",
                                       (now, current_admin(), user_id))
                    insert_admin_audit(None, user_id, current_admin(), 'walrus', '解除海象预警禁言',
                                       {'trigger_id': trigger_id, 'user_id': user_id})
                    flash('已解除该玩家的禁言。', 'success')
                else:
                    abort(400)
            except RuntimeError as error:
                flash(f'操作失败：{error}', 'error')
            return redirect(url_for('walrus_alert'))

        rule = walrus_rule()
        window_hours = rule['window_hours']
        threshold = rule['threshold']
        window_start = now - window_hours * 3600
        with closing(sqlite3.connect(Path(app.config['ADMIN_STATE_DB']).resolve(), timeout=5)) as state_db:
            state_db.row_factory = sqlite3.Row
            state_db.execute("UPDATE walrus_triggers SET status='expired' WHERE status='muted' AND mute_until>0 AND mute_until<=?", (now,))
            state_db.commit()
            trigger_rows = [dict(row) for row in state_db.execute(
                'SELECT * FROM walrus_triggers ORDER BY trigger_id DESC LIMIT 100').fetchall()]
        archive_path = Path(app.config['CHAT_ARCHIVE_DB']).resolve()
        abuse_total = abuse_users = 0
        top_abusers = []
        with closing(sqlite3.connect(Path(app.config['ADMIN_STATE_DB']).resolve(), timeout=5)) as state_db:
            state_db.row_factory = sqlite3.Row
            split_rows = state_db.execute(
                'SELECT user_id, COUNT(*) AS count, MAX(occurred_at) AS last_at FROM walrus_split_hits '
                'WHERE occurred_at>=? AND occurred_at<=? GROUP BY user_id', (window_start, now)).fetchall()
        split_counts = {str(r['user_id']): {'count': int(r['count'] or 0), 'last_at': int(r['last_at'] or 0)} for r in split_rows}
        abuse_counts = {}
        if archive_path.is_file():
            try:
                with closing(sqlite3.connect('file:' + quote(str(archive_path), safe='/') + '?mode=ro', uri=True, timeout=5)) as archive:
                    archive.row_factory = sqlite3.Row
                    abuse_counts = {str(r['sender_id']): {'count': int(r['cnt'] or 0), 'last_at': int(r['last_at'] or 0)}
                                    for r in archive.execute(
                                        "SELECT sender_id, COUNT(DISTINCT message_id) AS cnt, MAX(sent_at) AS last_at "
                                        "FROM moderation_hits WHERE category='abuse' AND sent_at>=? AND sent_at<=? GROUP BY sender_id",
                                        (window_start, now)).fetchall()}
            except sqlite3.Error:
                pass
        merged = {}
        for source in (abuse_counts, split_counts):
            for uid, item in source.items():
                if not uid:
                    continue
                entry = merged.setdefault(uid, {'count': 0, 'last_at': 0})
                entry['count'] += item['count']
                entry['last_at'] = max(entry['last_at'], item['last_at'])
        abuse_total = sum(item['count'] for item in merged.values())
        abuse_users = len(merged)
        top_abusers = [{'sender_id': uid, 'count': item['count'], 'last_at': item['last_at']}
                       for uid, item in sorted(merged.items(), key=lambda pair: (-pair[1]['count'], -pair[1]['last_at']))[:20]]
        for item in top_abusers:
            item['last_label'] = datetime.fromtimestamp(int(item['last_at']), BEIJING_TZ).strftime('%Y-%m-%d %H:%M') if item.get('last_at') else '—'
        mutes = []
        mute_error = None
        mutes_data, mutes_err = official_safe('mute-list')
        if mutes_err:
            mute_error = mutes_err
        else:
            for item in (mutes_data or {}).get('mutes') or []:
                if not isinstance(item, dict):
                    continue
                uid = str(item.get('userId') or '')
                until = int(item.get('until') or 0)
                if until and until <= now:
                    continue
                mutes.append({'userId': uid, 'until': until, 'reason': str(item.get('reason') or ''),
                              'by': str(item.get('by') or 'admin'),
                              'until_label': datetime.fromtimestamp(until, BEIJING_TZ).strftime('%Y-%m-%d %H:%M') if until else '永久'})
            mutes.sort(key=lambda item: (item['until'] == 0, item['until']))
        active_triggers = {}
        for item in trigger_rows:
            if item.get('status') == 'muted' and (not item.get('mute_until') or int(item['mute_until']) > now):
                active_triggers.setdefault(str(item['user_id']), item)
        for mute in mutes:
            trigger = active_triggers.get(mute['userId'])
            mute['source'] = f"海象预警 · 第{trigger['offense_level']}次" if trigger else '手动禁言'
            mute['trigger_id'] = trigger['trigger_id'] if trigger else ''
        user_ids = {m['userId'] for m in mutes} | {str(r['user_id']) for r in trigger_rows} | {str(r['sender_id']) for r in top_abusers}
        names = {}
        if user_ids:
            try:
                placeholders = ','.join('?' for _ in user_ids)
                for row in db().execute(f'SELECT user_id,username FROM users WHERE user_id IN ({placeholders})', sorted(user_ids)).fetchall():
                    names[row['user_id']] = row['username'] or ''
            except sqlite3.Error:
                pass
        for mute in mutes:
            mute['name'] = names.get(mute['userId']) or '未知玩家'
        for trigger in trigger_rows:
            trigger['name'] = names.get(str(trigger['user_id'])) or '未知玩家'
            trigger['triggered_label'] = datetime.fromtimestamp(int(trigger['triggered_at']), BEIJING_TZ).strftime('%Y-%m-%d %H:%M')
            trigger['until_label'] = datetime.fromtimestamp(int(trigger['mute_until']), BEIJING_TZ).strftime('%Y-%m-%d %H:%M') if trigger.get('mute_until') else '—'
            trigger['status_label'] = {'muted': '禁言中', 'unmuted': '已解除', 'expired': '已到期'}.get(trigger.get('status'), trigger.get('status') or '—')
        for row in top_abusers:
            uid = str(row.get('sender_id') or '')
            row['name'] = names.get(uid) or '未知玩家'
            row['last_label'] = datetime.fromtimestamp(int(row['last_at']), BEIJING_TZ).strftime('%Y-%m-%d %H:%M') if row.get('last_at') else '—'
            trigger = active_triggers.get(uid)
            row['muted'] = uid in {m['userId'] for m in mutes} or bool(trigger)
            row['state_label'] = f"海象预警 · 第{trigger['offense_level']}次" if trigger else ('已达阈值' if int(row['count'] or 0) >= threshold else '观察中')
        today_start = int(datetime.now(BEIJING_TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        with closing(sqlite3.connect(Path(app.config['ADMIN_STATE_DB']).resolve(), timeout=5)) as state_db:
            total_triggers = state_db.execute('SELECT COUNT(*) FROM walrus_triggers').fetchone()[0]
            today_triggers = state_db.execute('SELECT COUNT(*) FROM walrus_triggers WHERE triggered_at>=?', (today_start,)).fetchone()[0]
            warnings_sent = state_db.execute('SELECT COUNT(*) FROM walrus_triggers WHERE warning_sent=1').fetchone()[0]
        return render_template('walrus.html', rule=rule, triggers=trigger_rows, mutes=mutes, mute_error=mute_error,
                               abuse_total=abuse_total, abuse_users=abuse_users, top_abusers=top_abusers,
                               active_walrus_count=len(active_triggers), total_triggers=total_triggers,
                               today_triggers=today_triggers, warnings_sent=warnings_sent,
                               window_hours=window_hours, threshold=threshold, now=now)

    @app.route('/admin/mutes', methods=['GET', 'POST'])
    @login_required
    def social_mutes():
        if request.method == 'POST':
            action = request.form.get('action')
            user_id = request.form.get('userId', '').strip()
            manual_id = request.form.get('userIdManual', '').strip()
            if manual_id:
                import re as _re
                if not _re.fullmatch(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}', manual_id):
                    flash('完整 UUID 格式不正确，应形如 00000000-0000-0000-0000-000000000000。', 'error')
                    return redirect(url_for('social_mutes'))
                user_id = manual_id
            if action == 'set' and user_id:
                try:
                    hours = int(request.form.get('hours', '0'))
                except ValueError:
                    hours = 0
                reason = request.form.get('reason', '').strip()[:200]
                if not 1 <= hours <= 8760:
                    flash('禁言时长需为 1 到 8760 小时。', 'error')
                else:
                    try:
                        official_call('mute-set', {'userId': user_id, 'hours': hours, 'reason': reason,
                                                   'actor': current_admin()})
                        insert_admin_audit(None, user_id, current_admin(), 'moderation', '禁言玩家',
                                           {'hours': hours, 'reason': reason})
                        flash(f'已禁言该玩家 {hours} 小时。', 'success')
                    except RuntimeError as error:
                        flash(f'禁言失败：{error}', 'error')
            elif action == 'clear' and user_id:
                try:
                    official_call('mute-clear', {'userId': user_id})
                    insert_admin_audit(None, user_id, current_admin(), 'moderation', '解除禁言', {})
                    flash('已解除禁言。', 'success')
                except RuntimeError as error:
                    flash(f'解除禁言失败：{error}', 'error')
            elif action in ('global_on', 'global_off'):
                enabled = action == 'global_on'
                try:
                    official_call('mute-global-set', {'enabled': enabled, 'actor': current_admin()})
                    insert_admin_audit(None, '', current_admin(), 'moderation',
                                       '开启全服禁言' if enabled else '关闭全服禁言', {})
                    flash('已开启全服禁言：全服玩家发言都会被拦截并提示「发送失败，管理员已开启全服禁言」。' if enabled else '已关闭全服禁言。', 'success')
                except RuntimeError as error:
                    flash(f'全服禁言操作失败：{error}', 'error')
            else:
                abort(400)
            return redirect(url_for('social_mutes'))

        error = None
        mutes = []
        global_mute = None
        try:
            data = official_call('mute-list')
            raw = data.get('mutes') if isinstance(data, dict) else []
            g = data.get('global') if isinstance(data, dict) else None
            if isinstance(g, dict) and g.get('enabled'):
                g_at = int(g.get('at') or 0)
                global_mute = {
                    'by': str(g.get('by') or 'admin'),
                    'at_label': datetime.fromtimestamp(g_at, BEIJING_TZ).strftime('%Y-%m-%d %H:%M') if g_at else '—',
                }
            now = int(time.time())
            names = {}
            try:
                for row in db().execute('SELECT user_id, COALESCE(username, \'\') FROM users').fetchall():
                    names[row[0]] = row[1]
            except sqlite3.Error:
                pass
            for row in raw or []:
                until = int(row.get('until') or 0)
                if until and until <= now:
                    continue
                mutes.append({
                    'userId': str(row.get('userId') or ''),
                    'name': names.get(str(row.get('userId') or ''), '') or '未知玩家',
                    'until_label': datetime.fromtimestamp(until, BEIJING_TZ).strftime('%Y-%m-%d %H:%M') if until else '永久',
                    'reason': str(row.get('reason') or ''),
                    'by': str(row.get('by') or ''),
                })
            mutes.sort(key=lambda item: (item['until_label'] == '永久', item['until_label']))
        except RuntimeError as exc:
            error = str(exc)

        can_archive = can('chat_archive')
        chat_player = request.args.get('chat', '').strip()[:64] if can_archive else ''
        chat_now = ''
        chat_history, chat_other_recent, chat_error, chat_history_total = [], [], None, 0
        if chat_player and not re.fullmatch(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}', chat_player):
            chat_player = ''
        if chat_player:
            archive = chat_archive_db()
            if archive is None:
                chat_error = '聊天归档数据库不可用'
            else:
                try:
                    chat_history_total = archive.execute(
                        'SELECT COUNT(*) FROM chat_archive WHERE sender_id=? OR recipient_id=?',
                        (chat_player, chat_player)).fetchone()[0]
                    history_rows = archive.execute(
                        'SELECT sender_id, recipient_id, channel, level_id, message, sent_at FROM chat_archive '
                        'WHERE sender_id=? OR recipient_id=? ORDER BY sent_at DESC LIMIT 100',
                        (chat_player, chat_player)).fetchall()
                    chat_history = [{
                        'time': datetime.fromtimestamp(int(r[5] or 0), BEIJING_TZ).strftime('%m-%d %H:%M:%S'),
                        'sender': str(r[0] or '')[:8], 'recipient': str(r[1] or '')[:8],
                        'channel': str(r[2] or ''), 'level': str(r[3] or ''), 'message': str(r[4] or ''),
                        'self': str(r[0] or '') == chat_player,
                    } for r in history_rows]
                    now_ts = int(time.time())
                    recent_rows = archive.execute(
                        'SELECT sender_id, recipient_id, channel, level_id, message, sent_at FROM chat_archive '
                        'WHERE sent_at>=? AND sent_at<=? AND sender_id<>? ORDER BY sent_at DESC LIMIT 100',
                        (now_ts - 600, now_ts, chat_player)).fetchall()
                    chat_other_recent = [{
                        'time': datetime.fromtimestamp(int(r[5] or 0), BEIJING_TZ).strftime('%H:%M:%S'),
                        'sender': str(r[0] or '')[:8], 'recipient': str(r[1] or '')[:8],
                        'channel': str(r[2] or ''), 'level': str(r[3] or ''), 'message': str(r[4] or ''),
                    } for r in recent_rows]
                    chat_now = datetime.fromtimestamp(now_ts, BEIJING_TZ).strftime('%H:%M:%S')
                except sqlite3.Error as exc:
                    chat_error = str(exc)
        players = []
        try:
            for row in db().execute("SELECT user_id, COALESCE(username, '') FROM users ORDER BY COALESCE(last_login, 0) DESC LIMIT 300").fetchall():
                players.append((str(row[0]), (row[1] or '未命名') + ' · ' + str(row[0])[:8]))
        except sqlite3.Error:
            pass
        return render_template('mutes.html', mutes=mutes, error=error, players=players, global_mute=global_mute,
                               can_archive=can_archive,
                               chat_player=chat_player, chat_now=chat_now, chat_history=chat_history,
                               chat_history_total=chat_history_total, chat_other_recent=chat_other_recent,
                               chat_error=chat_error)

    @app.get('/admin/social')
    @login_required
    def social():
        state = request.args.get('state', '')
        author = request.args.get('author', '').strip()[:128]
        query = request.args.get('search', '').strip()[:120]
        pool_type = request.args.get('pool_type', '').strip()[:64]
        sort = request.args.get('sort', 'newest')
        if state not in ('', 'normal', 'hidden', 'reported') or sort not in ('newest', 'oldest', 'reports', 'hides'):
            abort(400)
        try:
            page = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page = 1
        clauses, params = [], []
        if state == 'normal':
            clauses.append("f.state='normal'")
        elif state == 'hidden':
            clauses.append("f.state='deleted'")
        elif state == 'reported':
            clauses.append('(f.total_report_count>0 OR EXISTS (SELECT 1 FROM social_feed_reports r WHERE r.social_feed_id=f.social_feed_id))')
        if author:
            clauses.append('f.author_id=?')
            params.append(author)
        if pool_type:
            clauses.append('f.pool_type=?')
            params.append(pool_type)
        if query:
            clauses.append("COALESCE(f.message, '') LIKE ? ESCAPE '\\'")
            escaped = query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            params.append(f'%{escaped}%')
        where = ('WHERE ' + ' AND '.join(clauses)) if clauses else ''
        orders = {
            'newest': 'f.created_at DESC',
            'oldest': 'f.created_at ASC',
            'reports': 'report_count DESC, f.created_at DESC',
            'hides': 'f.total_hide_count DESC, f.created_at DESC',
        }
        connection = db()
        total = connection.execute(f'SELECT COUNT(*) FROM social_feeds f {where}', params).fetchone()[0]
        pages = max(1, math.ceil(total / PAGE_SIZE))
        page = min(page, pages)
        feeds = connection.execute(
            'SELECT f.social_feed_id, f.author_id, COALESCE(u.username, f.author_id) AS author_name, f.pool_type, '
            'f.pool_name, f.level_id, f.message, f.state, f.create_at, f.created_at, f.expire_at, '
            'f.total_report_count, f.total_hide_count, f.total_like_count, '
            '(SELECT COUNT(*) FROM social_feed_reports r WHERE r.social_feed_id=f.social_feed_id) AS report_count '
            'FROM social_feeds f LEFT JOIN users u ON u.user_id=f.author_id '
            f'{where} ORDER BY {orders[sort]} LIMIT ? OFFSET ?',
            (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE),
        ).fetchall()
        summary = connection.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(f.state='deleted'),0) AS hidden, "
            'COALESCE(SUM(f.total_report_count>0 OR EXISTS (SELECT 1 FROM social_feed_reports r WHERE r.social_feed_id=f.social_feed_id)),0) AS reported, '
            "COALESCE(SUM(date(f.created_at,'unixepoch','localtime')=date('now','localtime')),0) AS today "
            'FROM social_feeds f'
        ).fetchone()
        report_rows = connection.execute('SELECT id, state FROM player_reports').fetchall()
        decisions = report_decisions()
        open_reports = sum(1 for row in report_rows if decisions.get(row['id'], row['state']) == 'open')
        return render_template('social.html', feeds=feeds, summary=summary, open_reports=open_reports,
                               selected_state=state, author=author, search=query, pool_type=pool_type,
                               sort=sort, page=page, pages=pages, total=total, page_size=PAGE_SIZE)

    @app.post('/admin/social/<feed_id>')
    @login_required
    def update_social(feed_id):
        action = request.form.get('action')
        if len(feed_id) > 160 or action not in ('hide', 'restore'):
            abort(400)
        target = 'deleted' if action == 'hide' else 'normal'
        try:
            official_call('social-state', {'socialFeedId': feed_id, 'state': target})
            author = db().execute('SELECT author_id FROM social_feeds WHERE social_feed_id=?', (feed_id,)).fetchone()
            if author and author['author_id']:
                insert_admin_audit(None, author['author_id'], current_admin(), 'moderation', '审核社交内容',
                                   {'action': action, 'feed_id': feed_id})
        except (RuntimeError, sqlite3.Error) as error:
            app.logger.warning('管理员通过官方接口更新社交内容失败 feed_id=%s error=%s', feed_id, error)
            flash(f'社交内容更新失败：{error}', 'error')
            return redirect(url_for('social'))
        app.logger.info('管理员通过官方接口更新社交内容审核状态 action=%s', action)
        flash('内容已隐藏。' if action == 'hide' else '内容已恢复。', 'success')
        return redirect(url_for('social'))

    @app.post('/admin/social/bulk')
    @login_required
    def update_social_bulk():
        action = request.form.get('action')
        if action not in ('hide', 'restore'):
            abort(400)
        feed_ids = []
        for feed_id in request.form.getlist('feed_id'):
            feed_id = feed_id.strip()
            if feed_id and len(feed_id) <= 160 and feed_id not in feed_ids:
                feed_ids.append(feed_id)
        if not feed_ids or len(feed_ids) > 100:
            abort(400)
        target = 'deleted' if action == 'hide' else 'normal'
        placeholders = ','.join('?' for _ in feed_ids)
        rows = db().execute(
            f'SELECT social_feed_id,author_id FROM social_feeds WHERE social_feed_id IN ({placeholders})',
            feed_ids,
        ).fetchall()
        if len(rows) != len(feed_ids):
            abort(404)
        try:
            for feed_id in feed_ids:
                official_call('social-state', {'socialFeedId': feed_id, 'state': target})
            for row in rows:
                if row['author_id']:
                    insert_admin_audit(None, row['author_id'], current_admin(), 'moderation', '批量审核社交内容',
                                       {'action': action, 'feed_id': row['social_feed_id'], 'bulk': True})
        except (RuntimeError, sqlite3.Error) as error:
            app.logger.warning('管理员通过官方接口批量更新社交内容失败 action=%s error=%s', action, error)
            flash(f'批量更新失败：{error}', 'error')
            return redirect(url_for('social'))
        app.logger.info('管理员通过官方接口批量更新社交内容审核状态 action=%s count=%d', action, len(feed_ids))
        label = '隐藏' if action == 'hide' else '恢复'
        flash(f'已批量{label} {len(feed_ids)} 条内容。', 'success')
        return redirect(url_for('social'))

    @app.get('/admin/logs')
    @login_required
    def logs():
        files = app.config['LOG_FILES']
        selected = request.args.get('source', next(iter(files)))
        if selected not in files:
            abort(404)
        try:
            lines = int(request.args.get('lines', '100'))
        except ValueError:
            lines = 100
        if lines not in (100, 500, 2000):
            abort(400)
        try:
            with open(files[selected], 'rb') as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 2 * 1024 * 1024))
                content = b''.join(f.readlines()[-lines:]).decode('utf-8', errors='replace')
        except OSError:
            content = '日志暂时不可用。'
        return render_template('logs.html', files=files, selected=selected, lines=lines, content=content)

    from initialize_console import install as install_initializer
    install_initializer(app, login_required, current_role, current_admin)
    from dye_console import install as install_forge
    install_forge(app, login_required, current_role, current_admin)
    from online_notice import install as install_online_notice
    install_online_notice(app, login_required, current_role, current_admin, insert_admin_audit)
    from incidents_console import install as install_incidents
    install_incidents(app, login_required)
    if app.config.get('WALRUS_AUTO_START', True):
        threading.Thread(target=walrus_scan_loop, name='walrus-warning', daemon=True).start()
        app.logger.info('海象预警后台扫描已启动 interval=%ss', app.config.get('WALRUS_SCAN_INTERVAL'))
    return app
