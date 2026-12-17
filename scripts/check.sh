#!/usr/bin/env sh
set -eu

python3 -m py_compile app.py official_client.py season_editor.py cinema_job.py incidents_source.py dye_console.py incidents_console.py initialize_console.py online_notice.py
python3 -m py_compile scripts/bootstrap_settings.py scripts/init_bridge_secret.py scripts/db_maintenance.py
for file in plugins/*.js static/*.js; do node --check "$file"; done
echo "Static checks passed."
