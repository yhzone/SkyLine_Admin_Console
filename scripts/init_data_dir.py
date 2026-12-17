#!/usr/bin/env python3
"""Create the XYSky runtime data directory from repository templates.

Only missing files are created; existing configuration is never overwritten.
"""

import argparse
import json
import os
import secrets
import shutil
from pathlib import Path

TEMPLATES = (
    'wax_yield.json',
    'behavior_rules.json',
    'chat_commands_event.json',
    'chat_commands_checkin.json',
    'motd.json',
    'build_version.json',
    'chat_mute.json',
)


def ensure_dir(path, mode, owner, group, apply):
    if path.is_dir():
        return
    print(f'create dir {path}')
    if not apply:
        return
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, mode)
    if owner and group:
        os.chown(path, owner, group)


def apply_owner(path, owner, group, apply):
    if not (owner and group and apply):
        return
    os.chown(path, owner, group)


def resolve_ids(owner, group):
    if not owner or not group:
        return None, None
    import pwd
    import grp
    return pwd.getpwnam(owner).pw_uid, grp.getgrnam(group).gr_gid


def main():
    parser = argparse.ArgumentParser(description='初始化 /opt/xysky/data 目录')
    parser.add_argument('--root', default='/opt/xysky/data', help='账号服务数据目录')
    parser.add_argument('--admin-state', default='/opt/xysky-admin/state', help='管理后台状态目录')
    parser.add_argument('--templates', default=str(Path(__file__).resolve().parent.parent / 'data' / 'server'), help='示例模板目录')
    parser.add_argument('--owner', default='root')
    parser.add_argument('--group', default='skyline')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()

    apply = not args.dry_run
    try:
        owner_id, group_id = resolve_ids(args.owner, args.group)
    except (KeyError, ImportError):
        owner_id, group_id = None, None
        print('warn: owner/group not found, skip chown')

    root = Path(args.root)
    server = root / 'server'
    state = Path(args.admin_state)
    templates = Path(args.templates)

    ensure_dir(root, 0o750, owner_id, group_id, apply)
    ensure_dir(server, 0o750, owner_id, group_id, apply)
    ensure_dir(state, 0o700, owner_id, group_id, apply)

    for name in TEMPLATES:
        target = server / name
        source = templates / f'{name}.example'
        if target.exists():
            print(f'skip existing {target}')
            continue
        if not source.is_file():
            print(f'warn: template missing {source}')
            continue
        print(f'create {target} from {source.name}')
        if not apply:
            continue
        shutil.copyfile(source, target)
        os.chmod(target, 0o640)
        apply_owner(target, owner_id, group_id, apply)

    secret_file = server / 'admin_bridge.json'
    if secret_file.exists():
        print(f'skip existing {secret_file}')
    else:
        print(f'create {secret_file} with a random secret')
        if apply:
            payload = {'secret': secrets.token_hex(32)}
            secret_file.write_text(json.dumps(payload) + '\n', encoding='utf-8')
            os.chmod(secret_file, 0o640)
            apply_owner(secret_file, owner_id, group_id, apply)

    print('done' + (' (dry run)' if not apply else ''))


if __name__ == '__main__':
    main()
