"""Dye forge page (retired).

rc13 已原生支持染料锻造，本页仅作为历史记录入口，不再读写任何插件状态。
"""
from flask import render_template


def install(app, login_required, current_role, current_admin):
    @app.route('/admin/dye-forge', methods=['GET'])
    @login_required
    def dye_forge():
        return render_template('dye_forge.html', retired=True)
