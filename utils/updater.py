"""Update aus der Weboberfläche (Installer-Installationen).

Die App läuft ohne root-Rechte. Sie legt nur instance/update.request an; die systemd-Path-Unit
printcostcalc-update.path (eingerichtet von install.sh / update.sh) startet daraufhin update.sh
als root. update.sh schreibt seine Ausgabe nach instance/update.log und das Ergebnis nach
instance/update.status ("running|ok|failed <Zeitpunkt>").
"""
import os
import re
import subprocess

PATH_UNIT = '/etc/systemd/system/printcostcalc-update.path'
_ANSI = re.compile(r'\x1b\[[0-9;]*m')


def _instance(root):
    return os.path.join(root, 'instance')


def available():
    """Nur bei Installationen per install.sh (systemd-Units vorhanden), nicht z. B. im Docker-Container."""
    return os.path.exists(PATH_UNIT)


def version(root):
    """Aktueller Stand: kurzer Commit und Datum, sonst None."""
    try:
        out = subprocess.run(['git', '-C', root, '-c', f'safe.directory={root}', 'log', '-1', '--format=%h|%cd',
                              '--date=format:%d.%m.%Y %H:%M'], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or '|' not in out.stdout:
        return None
    rev, date = out.stdout.strip().split('|', 1)
    return {'rev': rev, 'date': date}


def status(root, lines=80):
    """{'state': None|'requested'|'running'|'ok'|'failed', 'at': str, 'log': str}"""
    inst = _instance(root)
    state, at = None, ''
    try:
        with open(os.path.join(inst, 'update.status'), encoding='utf-8') as f:
            parts = f.read().split()
        if parts:
            state, at = parts[0], (parts[1] if len(parts) > 1 else '')
    except OSError:
        pass
    if os.path.exists(os.path.join(inst, 'update.request')) and state != 'running':
        state = 'requested'
    log = ''
    try:
        with open(os.path.join(inst, 'update.log'), encoding='utf-8', errors='replace') as f:
            log = '\n'.join(_ANSI.sub('', f.read()).splitlines()[-lines:])
    except OSError:
        pass
    return {'state': state, 'at': at, 'log': log}


def request(root):
    """Update anstoßen. False, wenn schon eines läuft oder angefordert ist."""
    if status(root)['state'] in ('requested', 'running'):
        return False
    inst = _instance(root)
    os.makedirs(inst, exist_ok=True)
    with open(os.path.join(inst, 'update.request'), 'w', encoding='utf-8') as f:
        f.write('1\n')
    return True
