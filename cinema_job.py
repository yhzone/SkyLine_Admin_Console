#!/usr/bin/env python3
"""影院管理：把上传的视频转成 HLS 并注册到 video_defs.json（后台调用）。"""
import hashlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

JOBS_FILE = Path('/opt/xysky-admin/state/cinema_jobs.json')
SUBMISSIONS_FILE = Path('/opt/xysky-admin/state/cinema_submissions.json')
BRIDGE_SECRET_FILE = '/opt/xysky/data/server/admin_bridge.json'


def _env_or_config(env_name, config_name, default):
    value = os.environ.get(env_name, '').strip()
    if not value:
        try:
            settings = json.loads(Path(os.environ.get('XYSKY_ADMIN_CONFIG', '/opt/xysky-admin/settings.json')).read_text(encoding='utf-8'))
            value = str(settings.get(config_name) or '').strip()
        except (OSError, ValueError):
            value = ''
    return value or default


MEDIA_ROOT = Path(_env_or_config('XYSKY_CINEMA_MEDIA_ROOT', 'CINEMA_MEDIA_ROOT', '/var/www/skyline-home/assets/media'))
PUBLIC_BASE = _env_or_config('XYSKY_CINEMA_MEDIA_BASE', 'CINEMA_MEDIA_BASE', 'https://media.example.com/assets/media').rstrip('/')


def update_job(slug, **fields):
    try:
        jobs = json.loads(JOBS_FILE.read_text(encoding='utf-8'))
        if not isinstance(jobs, dict):
            jobs = {}
    except Exception:
        jobs = {}
    entry = jobs.get(slug) if isinstance(jobs.get(slug), dict) else {}
    entry.update(fields)
    entry['updatedAt'] = int(time.time())
    jobs[slug] = entry
    JOBS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = JOBS_FILE.with_name(JOBS_FILE.name + '.tmp')
    tmp.write_text(json.dumps(jobs, ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, JOBS_FILE)


def update_submission(sid, **fields):
    if not sid:
        return
    try:
        data = json.loads(SUBMISSIONS_FILE.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or sid not in data:
            return
        data[sid].update(fields)
        tmp = SUBMISSIONS_FILE.with_name(SUBMISSIONS_FILE.name + '.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, SUBMISSIONS_FILE)
    except Exception:
        pass


def bridge_call(action, payload, timeout=60):
    secret = json.loads(Path(BRIDGE_SECRET_FILE).read_text(encoding='utf-8'))['secret']
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    conn = http.client.HTTPConnection('127.0.0.1', 18080, timeout=timeout)
    conn.request('POST', f'/plugin/admin-bridge/{action}', body, {
        'Content-Type': 'application/json',
        'Content-Length': str(len(body)),
        'X-Admin-Bridge-Secret': secret,
    })
    resp = conn.getresponse()
    raw = resp.read().decode('utf-8', 'replace')
    conn.close()
    try:
        data = json.loads(raw)
    except Exception as exc:
        raise RuntimeError(f'桥接返回异常: {raw[:120]}') from exc
    if not data.get('ok'):
        raise RuntimeError(data.get('error') or '桥接调用失败')
    return data.get('data')


def main():
    if len(sys.argv) < 4:
        print('usage: cinema_job.py <slug> <source> <target> [loop]')
        return 2
    slug, src, target = sys.argv[1], sys.argv[2], sys.argv[3]
    loop_flag = len(sys.argv) > 4 and sys.argv[4] in ('1', 'true', 'True')
    keep_source = len(sys.argv) > 5 and sys.argv[5] == '1'
    submission_id = sys.argv[6] if len(sys.argv) > 6 else ''
    src_path = Path(src)
    is_url = src.startswith(('http://', 'https://'))
    source = src if is_url else str(src_path)
    try:
        update_job(slug, state='running', progress=0, message='转码中…', error='', target=target,
                   loop=loop_flag, startedAt=int(time.time()))
        outdir = MEDIA_ROOT / slug
        tmpdir = MEDIA_ROOT / f'.{slug}.tmp-{os.getpid()}'
        if tmpdir.exists():
            shutil.rmtree(tmpdir)
        tmpdir.mkdir(parents=True, exist_ok=True)
        total_duration = 0.0
        try:
            probe0 = subprocess.run([
                'ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                '-of', 'default=noprint_wrappers=1:nokey=1', source,
            ], capture_output=True, text=True, timeout=120)
            total_duration = float((probe0.stdout or '').strip() or '0')
        except Exception:
            total_duration = 0.0
        stderr_path = MEDIA_ROOT / f'.{slug}.stderr-{os.getpid()}.log'
        with open(stderr_path, 'w', encoding='utf-8') as errf:
            proc = subprocess.Popen([
                'ffmpeg', '-y', '-hide_banner', '-loglevel', 'error', '-nostats', '-progress', 'pipe:1',
                '-i', source,
                '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p',
                '-g', '48', '-sc_threshold', '0', '-c:a', 'aac', '-b:a', '128k',
                '-f', 'hls', '-hls_time', '4', '-hls_playlist_type', 'vod',
                '-hls_segment_filename', str(tmpdir / 'seg%03d.ts'), str(tmpdir / 'index.m3u8'),
            ], stdout=subprocess.PIPE, stderr=errf, text=True)
            last_update = 0
            for line in proc.stdout:
                line = line.strip()
                if not (line.startswith('out_time_us=') or line.startswith('out_time_ms=')):
                    continue
                try:
                    seconds = int(line.split('=', 1)[1]) / 1000000.0
                except ValueError:
                    continue
                if total_duration > 0:
                    pct = max(0, min(99, int(seconds / total_duration * 100)))
                else:
                    pct = 0
                now_ts = int(time.time())
                if now_ts - last_update >= 1 or pct >= 99:
                    last_update = now_ts
                    update_job(slug, state='running', progress=pct,
                               message=f'转码中 {pct}%' if total_duration > 0 else '转码中…')
            rc = proc.wait(timeout=3600)
        stderr_text = ''
        try:
            stderr_text = stderr_path.read_text(encoding='utf-8', errors='replace')[:400]
        except Exception:
            pass
        try:
            stderr_path.unlink()
        except Exception:
            pass
        if rc != 0:
            raise RuntimeError('ffmpeg 失败：' + (stderr_text.strip() or f'退出码 {rc}'))
        probe = subprocess.run([
            'ffprobe', '-v', 'error', '-show_entries', 'format=duration',
            '-of', 'default=noprint_wrappers=1:nokey=1', source,
        ], capture_output=True, text=True, timeout=120)
        try:
            duration = max(1, int(round(float(probe.stdout.strip() or '0'))))
        except ValueError:
            duration = 0
        if outdir.exists():
            shutil.rmtree(outdir)
        tmpdir.rename(outdir)
        location = f'{PUBLIC_BASE}/{slug}/index.m3u8'

        vd = bridge_call('static-read', {'filename': 'video_defs.json'})['data']
        revision = hashlib.sha256(
            json.dumps(vd, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        ).hexdigest()
        defs = vd.get('video_defs') or []
        existing = next((v for v in defs if v.get('name') == slug), None)
        if existing is not None:
            existing['location'] = location
            existing['duration'] = duration or existing.get('duration') or 60
            existing['subtitle_base'] = existing.get('subtitle_base', '')
            existing['has_translations'] = bool(existing.get('has_translations', False))
        else:
            defs.append({
                'name': slug, 'duration': duration or 60, 'location': location,
                'subtitle_base': '', 'has_translations': False,
            })
        vd['video_defs'] = defs
        assigned = False
        if target and '|' in target:
            channel, event = target.split('|', 1)
            for s in vd.get('video_schedule') or []:
                if s.get('channel') == channel and s.get('event') == event:
                    s['playlist'] = [slug]
                    s['loop'] = loop_flag
                    assigned = True
                    break
        bridge_call('static-write', {'filename': 'video_defs.json', 'revision': revision, 'data': vd})
        update_job(slug, state='done', progress=100, message=f'完成（{duration} 秒）', error='',
                   duration=duration, location=location, assigned=assigned)
        if submission_id:
            update_submission(submission_id, state='scheduled', scheduledSlug=slug,
                              duration=duration, scheduleError='')
    except subprocess.TimeoutExpired:
        update_job(slug, state='failed', message='转码失败', error='ffmpeg 超时', progress=0)
        if submission_id:
            update_submission(submission_id, state='approved', scheduleError='转码超时')
    except Exception as exc:
        update_job(slug, state='failed', message='转码失败', error=str(exc)[:300], progress=0)
        if submission_id:
            update_submission(submission_id, state='approved', scheduleError=str(exc)[:200])
    finally:
        try:
            if not is_url and not keep_source and src_path.exists():
                src_path.unlink()
        except Exception:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
