import http.client
import json
import re
import socket
from pathlib import Path
from flask import abort, flash, redirect, render_template, request, url_for


def call_notice(body):
    endpoint = Path('/run/skyline-online-notice/endpoint').read_text().strip()
    if not re.fullmatch(r'/run/skyline-online-notice/[a-f0-9-]{36}\.sock', endpoint):
        raise ValueError('unexpected endpoint')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(8)
        sock.connect(endpoint)
        h = http.client.HTTPConnection('localhost', timeout=8)
        h.sock = sock
        try:
            h.request('POST', '/control', json.dumps(body, ensure_ascii=False).encode(), {'Content-Type': 'application/json'})
            r = h.getresponse()
            result = json.loads(r.read(65536))
            if r.status != 200:
                raise RuntimeError(result.get('error', '请求未通过校验'))
            return result
        finally:
            h.close()


def install(app, login_required, current_role, current_admin, audit):
    @app.route('/admin/notify/online-chat', methods=['GET', 'POST'])
    @login_required
    def online_notice():
        if current_role() != 'admin':
            abort(403)
        actor = current_admin()
        url = url_for('online_notice')
        error = None
        data = None
        try:
            if request.method == 'POST':
                f = request.form
                action = f.get('action')
                if action == 'preview':
                    payload = dict(scope=f.get('scope'), target=f.get('target', ''), text=f.get('text', ''))
                elif action in ('send', 'cancel'):
                    payload = dict(token=f.get('token', ''), confirm=f.get('confirm', '').strip())
                else:
                    abort(400)
                result = call_notice(dict(payload, actor=actor, action=action))
                if action == 'send':
                    r = result['receipt']
                    summary = '在线聊天公告' if r['scope']=='all' else '单人试发公告'
                    try:
                        audit(None, None, actor, 'online_chat_notice', summary, r)
                    except Exception:
                        app.logger.warning('online-notice audit failed id=%s', r['id'])
                    flash(f"{summary} #{r['id']}：共 {r['total']} 人，已投递 {r['sent']}，离线 {r['offline']}，失败 {r['failed']}。", 'success' if r['sent']==r['total'] else 'error')
                elif action == 'cancel':
                    flash('已取消，未发消息。','info')
                return redirect(url, code=303)
            data = call_notice({'actor': actor, 'action':'status'})
        except (RuntimeError, OSError, ValueError, http.client.HTTPException) as exc:
            error = str(exc) if isinstance(exc, RuntimeError) else '公告服务暂不可用或响应超时。如已提交，请先查看最近记录，不要重复发送。'
            if request.method=='POST':
                flash(error, 'error')
                return redirect(url, code=303)
        return render_template('online_notice.html', data=data, error=error)
