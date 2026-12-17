"""SkyLine management UI. The private plugin owns all game operations."""
import http.client
import json
import re
import socket
from pathlib import Path
from flask import abort, flash, make_response, redirect, render_template, request, url_for


def request_state(payload):
    path = Path('/run/skyline-init/endpoint').read_text().strip()
    if not re.fullmatch(r'/run/skyline-init/[a-f0-9-]{36}\.sock', path):
        raise RuntimeError('初始化服务地址无效')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        sock.connect(path)
        client = http.client.HTTPConnection('localhost', timeout=5)
        client.sock = sock
        try:
            client.request('POST', '/manage', json.dumps(payload,ensure_ascii=False).encode(), {'Content-Type': 'application/json'})
            response = client.getresponse()
            data = json.loads(response.read(524288))
            if response.status != 200:
                raise RuntimeError(data.get('error', '请求失败，请刷新后核对执行记录。'))
            return data
        finally:
            client.close()


def install(app, login_required, current_role, current_admin):
    @app.route('/admin/initialize', methods=['GET', 'POST'])
    @login_required
    def initialize_players():
        write = current_role() == 'admin'
        actor = current_admin()
        data, error = None, None
        try:
            if request.method == 'POST':
                if not write:
                    abort(403)
                form = request.form
                action = form.get('action')
                payload = {'action': action, 'actor': actor}
                if action == 'config':
                    if form.get('settings_present') != '1':
                        abort(400)
                    payload.update(revision=form.get('revision', type=int), enabled=form.get('enabled')=='1',
                                   constellation=form.get('constellation')=='1')
                elif action == 'single':
                    payload['user_id'] = form.get('user_id','').strip().lower()
                elif action in ('confirm', 'cancel'):
                    payload.update(token=form.get('token','')[:64],confirmation=form.get('confirmation','').strip()[:64])
                elif action not in ('batch','retry'):
                    abort(400)
                request_state(payload)
                app.logger.info('initializer request action=%s actor=%s',action,actor)
                flash({'config':'设置已生效。','confirm':'补齐任务已提交，请查看进度。','cancel':'预览已取消。'}.get(action,'正在核对玩家，预览不会写入游戏数据。'),'success')
                return redirect(url_for('initialize_players'),code=303)
            data = request_state({'actor':actor,'action':'status'})
            if not write:
                data['records']=[]
                if data.get('job'):
                    data['job'].update(target='',actor='',token='',owned=False)
        except (OSError, ValueError, http.client.HTTPException, RuntimeError) as exc:
            error = str(exc) if isinstance(exc,RuntimeError) else '未能连接初始化服务。请刷新核对结果，避免重复提交。'
            if request.method == 'POST':
                flash(error,'error')
                return redirect(url_for('initialize_players'),code=303)
        response=make_response(render_template('initialize.html',data=data,error=error,can_write=write))
        if data and (data.get('job') or {}).get('status') in ('scanning','running'):
            response.headers['Refresh']='4'
        return response
