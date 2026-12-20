#!/usr/bin/env python3
import argparse
import getpass
import os
import sys

# CLI-Werkzeug: keinen Hintergrund-Worker starten
os.environ.setdefault('PCC_WORKER_MODE', 'off')


def _load_dotenv(path):
    """KEY=VALUE aus der .env der Installer-Variante lesen (dort stehen z. B. OIDC_ISSUER und DATABASE_URL;
    systemd liest sie für die Dienste, die CLI sonst nicht). Gesetzte Umgebungsvariablen haben Vorrang."""
    try:
        with open(path, encoding='utf-8') as f:
            lines = f.read().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


_load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))

from werkzeug.security import generate_password_hash

from app import app
from models import User, db
from utils import oidc
from utils.security import MIN_PASSWORD_LENGTH


def cmd_list():
    with app.app_context():
        users = User.query.order_by(User.id).all()
        if not users:
            print('Keine Benutzer vorhanden.')
            return
        print(f'{"ID":<5} {"Benutzername":<20} {"Admin":<8} {"Erstellt":<18} {"Authentik (sub)"}')
        print('-' * 80)
        for u in users:
            admin = 'Ja' if u.is_admin else 'Nein'
            created = u.created_at.strftime('%Y-%m-%d %H:%M') if u.created_at else '-'
            subs = ', '.join(i.subject for i in u.oidc_identities) or '-'
            print(f'{u.id:<5} {u.username:<20} {admin:<8} {created:<18} {subs}')


def cmd_create(username):
    with app.app_context():
        if User.query.filter_by(username=username).first():
            print(f'Fehler: Benutzer „{username}" existiert bereits.')
            sys.exit(1)
        password = getpass.getpass('Passwort: ')
        if len(password) < MIN_PASSWORD_LENGTH:
            print(f'Fehler: Passwort muss mindestens {MIN_PASSWORD_LENGTH} Zeichen lang sein.')
            sys.exit(1)
        confirm = getpass.getpass('Passwort bestätigen: ')
        if password != confirm:
            print('Fehler: Passwörter stimmen nicht überein.')
            sys.exit(1)
        user = User(username=username,
                     password_hash=generate_password_hash(password))
        db.session.add(user)
        db.session.commit()
        print(f'Benutzer „{username}" erstellt.')


def cmd_reset_password(username):
    with app.app_context():
        user = User.query.filter_by(username=username).first()
        if not user:
            print(f'Fehler: Benutzer „{username}" nicht gefunden.')
            sys.exit(1)
        password = getpass.getpass('Neues Passwort: ')
        if len(password) < MIN_PASSWORD_LENGTH:
            print(f'Fehler: Passwort muss mindestens {MIN_PASSWORD_LENGTH} Zeichen lang sein.')
            sys.exit(1)
        confirm = getpass.getpass('Passwort bestätigen: ')
        if password != confirm:
            print('Fehler: Passwörter stimmen nicht überein.')
            sys.exit(1)
        user.password_hash = generate_password_hash(password)
        db.session.commit()
        print(f'Passwort für „{username}" zurückgesetzt.')


def _user_or_exit(username):
    user = User.query.filter_by(username=username).first()
    if not user:
        print(f'Fehler: Benutzer „{username}" nicht gefunden.')
        sys.exit(1)
    return user


def cmd_link_oidc(username, subject, issuer=None):
    """Konto vorab mit einem Authentik-Login verknüpfen (sub aus Authentik, Issuer aus OIDC_ISSUER)."""
    with app.app_context():
        user = _user_or_exit(username)
        issuer = oidc.normalize_issuer(issuer or oidc.configured_issuer())
        try:
            _identity, previous = oidc.link(user, subject, issuer)
        except oidc.LinkError as exc:
            print(f'Fehler: {exc}')
            sys.exit(1)
        app.logger.info("CLI: linked OIDC sub for user '%s'", username)
        if previous:
            print(f'„{username}" ist jetzt mit sub {subject.strip()} verknüpft (vorher {previous}).')
        else:
            print(f'„{username}" ist jetzt mit sub {subject.strip()} verknüpft (Issuer {issuer}).')


def cmd_unlink_oidc(username, issuer=None):
    with app.app_context():
        user = _user_or_exit(username)
        count = oidc.unlink(user, issuer)
        if count:
            app.logger.info("CLI: unlinked OIDC for user '%s'", username)
            print(f'Verknüpfung von „{username}" mit Authentik gelöst.')
        else:
            print(f'„{username}" war nicht mit Authentik verknüpft.')


def main():
    parser = argparse.ArgumentParser(description='PrintCostCalc Benutzerverwaltung')
    sub = parser.add_subparsers(dest='command')

    sub.add_parser('list', help='Alle Benutzer auflisten')

    p_create = sub.add_parser('create', help='Neuen Benutzer erstellen')
    p_create.add_argument('username', help='Benutzername')

    p_reset = sub.add_parser('reset-password', help='Passwort zurücksetzen')
    p_reset.add_argument('username', help='Benutzername')

    issuer_help = 'Issuer (Standard: OIDC_ISSUER aus der Umgebung)'
    p_link = sub.add_parser('link-oidc', help='Konto mit einem Authentik-Login (sub) verknüpfen')
    p_link.add_argument('username', help='Benutzername in PrintCostCalc')
    p_link.add_argument('sub', help='sub des Authentik-Benutzers (64 Hex-Zeichen)')
    p_link.add_argument('--issuer', help=issuer_help)

    p_unlink = sub.add_parser('unlink-oidc', help='Verknüpfung mit Authentik lösen')
    p_unlink.add_argument('username', help='Benutzername in PrintCostCalc')
    p_unlink.add_argument('--issuer', help=issuer_help)

    args = parser.parse_args()
    if args.command == 'list':
        cmd_list()
    elif args.command == 'create':
        cmd_create(args.username)
    elif args.command == 'reset-password':
        cmd_reset_password(args.username)
    elif args.command == 'link-oidc':
        cmd_link_oidc(args.username, args.sub, args.issuer)
    elif args.command == 'unlink-oidc':
        cmd_unlink_oidc(args.username, args.issuer)
    else:
        parser.print_help()


if __name__ == '__main__':
    main()
