"""Incident history page. Read-only view over systemd journal and the fatal log."""
from flask import render_template
import incidents_source


def install(app, login_required):
    @app.route('/admin/incidents')
    @login_required
    def incidents_page():
        data = incidents_source.collect()
        return render_template('incidents.html', data=data)
