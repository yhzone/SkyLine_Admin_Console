"""Read-only incident history for the game account service.

Sources: systemd journal (exit timestamps), the service fatal log (reason) and
the application log (real readiness). Nothing is written and no game data is touched.
"""
import re
import subprocess
import datetime
from pathlib import Path

FATAL_LOG = Path('/opt/xysky/xysky-fatal.log')
APP_LOGS = (Path('/opt/xysky/xysky.log'), Path('/opt/xysky/xysky.log.1'))
CODE_REASONS = {
    87: '启动授权失败',
    88: '授权心跳失败',
    90: '签名校验失败',
    96: '可执行文件哈希不符',
    97: '预加载注入',
    99: '外部模块加载',
}
ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')
EXIT_RE = re.compile(
    r'^(\S+)\s+\S+\s+systemd\[\d+\]: sky-xysky\.service: Main process exited, code=exited, status=(\d+)/'
)
START_RE = re.compile(
    r'^(\S+)\s+\S+\s+systemd\[\d+\]: Started sky-xysky\.service'
)
# A graceful `systemctl restart/stop` never logs "Main process exited"; it logs
# "Deactivated successfully"/"Stopped". Without this the newest restart event is
# invisible and the page's "最近一次" stays on the last crash.
STOP_RE = re.compile(
    r'^(\S+)\s+\S+\s+systemd\[\d+\]: '
    r'(?:sky-xysky\.service: Deactivated successfully\.|Stopped sky-xysky\.service)'
)
READY_RE = re.compile(r'\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?)\] \[SUCCESS\] XYSky Server ok!')
FATAL_RE = re.compile(
    r'^(\S+)\s+pid=(\d+)\s+code=(\d+)\s+reason="([a-z_]+)"(?:\s+detail="(.*)")?'
)
_CACHE = {'key': None, 'at': None, 'value': None}
CACHE_SECONDS = 3
# An application "ready" line is only credited to an outage when it lands this
# soon after the process restarted. Otherwise a rotated/missing app log used to
# pair an old exit with a ready line days later and inflate the downtime totals.
RECOVERY_BASIS_GRACE = 300


def _parse_ts(value):
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def _human(seconds):
    if seconds is None:
        return '未记录'
    if seconds < 60:
        return f'{seconds:.0f} 秒'
    return f'{seconds // 60:.0f} 分 {seconds % 60:.0f} 秒'


def _ready_times(tz):
    times = []
    for path in APP_LOGS:
        try:
            with path.open('r', encoding='utf-8', errors='replace') as handle:
                for line in handle:
                    if 'XYSky Server ok!' not in line:
                        continue
                    match = READY_RE.search(ANSI_RE.sub('', line))
                    if not match:
                        continue
                    try:
                        times.append(datetime.datetime.fromisoformat(match.group(1)).replace(tzinfo=tz))
                    except ValueError:
                        continue
        except OSError:
            continue
    times.sort()
    return times


def _next_after(values, at):
    return next((value for value in values if value > at), None)


def _recovery(at, starts, ready_times):
    """Return (recovered_at, basis, service_up) for one outage start."""
    service_up = _next_after(starts, at)
    app_ready = _next_after(ready_times, at)
    if app_ready is not None:
        anchor = service_up or at
        if (app_ready - anchor).total_seconds() <= RECOVERY_BASIS_GRACE:
            return app_ready, '应用就绪', service_up
    if service_up is not None:
        return service_up, '服务进程', service_up
    return None, '未记录', None


def parse(lines, fatal_text='', now=None, limit=30, ready_times=None):
    """Pure parser so it can be tested without systemd."""
    now = now or datetime.datetime.now().astimezone()
    ready_times = ready_times or []
    exits, starts, stop_marks = [], [], []
    for line in lines:
        match = EXIT_RE.match(line)
        if match:
            at = _parse_ts(match.group(1))
            if at:
                exits.append((at, int(match.group(2))))
            continue
        match = START_RE.match(line)
        if match:
            at = _parse_ts(match.group(1))
            if at:
                starts.append(at)
            continue
        match = STOP_RE.match(line)
        if match:
            at = _parse_ts(match.group(1))
            if at:
                stop_marks.append(at)
    details = {}
    for line in (fatal_text or '').splitlines():
        match = FATAL_RE.match(line)
        if match:
            at = _parse_ts(match.group(1))
            if at:
                details.setdefault(at.replace(microsecond=0), []).append(
                    (match.group(3), match.group(4), match.group(5) or ''))
    records, seen = [], set()
    for at, code in exits:
        key = at.replace(microsecond=0)
        if key in seen:
            continue
        seen.add(key)
        recovered, basis, service_up = _recovery(at, starts, ready_times)
        detail = next((row for key_ts, rows in details.items()
                       if abs((key_ts - key).total_seconds()) <= 90 for row in rows), None)
        records.append({
            'at': at,
            'at_ts': int(at.timestamp()),
            'code': code,
            'kind': 'manual' if code == 0 else 'error',
            'reason': CODE_REASONS.get(code, f'退出码 {code}'),
            'detail': (detail[2] if detail else ''),
            'recovered': recovered,
            'recovered_ts': int(recovered.timestamp()) if recovered else None,
            'seconds': (recovered - at).total_seconds() if recovered else None,
            'basis': basis,
            'service_seconds': (service_up - at).total_seconds() if service_up else None,
        })
    # Graceful stops ("Deactivated successfully" + "Stopped" pairs) become one
    # manual restart record each; ignore stops that coincide with a crash record.
    stops = []
    for at in sorted(stop_marks):
        if stops and (at - stops[-1]).total_seconds() <= 3:
            continue
        if any(abs((at - exit_at).total_seconds()) <= 5 for exit_at, _ in exits):
            continue
        stops.append(at)
    for at in stops:
        recovered, basis, service_up = _recovery(at, starts, ready_times)
        records.append({
            'at': at,
            'at_ts': int(at.timestamp()),
            'code': 0,
            'kind': 'manual',
            'reason': '人工重启' if recovered else '人工停止',
            'detail': '',
            'recovered': recovered,
            'recovered_ts': int(recovered.timestamp()) if recovered else None,
            'seconds': (recovered - at).total_seconds() if recovered else None,
            'basis': basis,
            'service_seconds': (service_up - at).total_seconds() if service_up else None,
        })
    records.sort(key=lambda row: row['at'], reverse=True)
    errors = [row for row in records if row['kind'] == 'error']
    today = now.date()
    todays = [row for row in errors if row['at'].astimezone().date() == today]
    measured = [row['seconds'] for row in todays if row['seconds'] is not None]
    daily = []
    for offset in range(6, -1, -1):
        day = today - datetime.timedelta(days=offset)
        rows = [row for row in errors if row['at'].astimezone().date() == day]
        daily.append({
            'label': day.strftime('%m-%d'),
            'count': len(rows),
            'downtime': sum(row['seconds'] or 0 for row in rows),
        })
    peak = max([row['count'] for row in daily] + [1])
    for row in daily:
        row['width'] = round(row['count'] * 100 / peak)
    reasons = {}
    for row in errors:
        reasons[row['reason']] = reasons.get(row['reason'], 0) + 1
    recent = records[0] if records else None
    return {
        'now': now,
        'records': records[:limit],
        'total': len(records),
        'error_count': len(errors),
        'today_count': len(todays),
        'today_downtime': _human(sum(measured)),
        'average_recovery': _human(sum(measured) / len(measured)) if measured else '未记录',
        'last_incident': recent,
        'last_recovery': _human(recent['seconds']) if recent else '未记录',
        'last_error': errors[0] if errors else None,
        'daily': daily,
        'reasons': sorted(reasons.items(), key=lambda item: item[1], reverse=True),
        'available': bool(lines),
    }


def collect(days=7):
    now = datetime.datetime.now().astimezone()
    if (_CACHE['at'] and _CACHE['key'] == days
            and (now - _CACHE['at']).total_seconds() < CACHE_SECONDS):
        return _CACHE['value']
    since = (now - datetime.timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')
    lines, available = [], True
    try:
        result = subprocess.run(
            ['journalctl', '-u', 'sky-xysky.service', '--since', since,
             '-o', 'short-iso-precise', '--no-pager'],
            capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            available = False
        lines = result.stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        available = False
    try:
        fatal = FATAL_LOG.read_text(encoding='utf-8', errors='replace')
    except OSError:
        fatal = ''
    value = parse(lines, fatal, now, ready_times=_ready_times(now.tzinfo))
    value['available'] = available and value['available']
    _CACHE.update(key=days, at=now, value=value)
    return value
