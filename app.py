import json
import logging
import os
import uuid
from datetime import datetime, timezone
from functools import wraps
from io import BytesIO

from flask import (Flask, abort, flash, jsonify, redirect, render_template,
                   request, send_file, session, url_for)
from flask_login import (LoginManager, current_user, login_required,
                         login_user, logout_user)
from werkzeug.security import check_password_hash, generate_password_hash

from config import Config
from models import Calculation, PlanProject, PrinterFile, PrinterProfile, Settings, User, db
from utils.calc_helpers import (_float, _recalculate, _text, clean_filaments, clean_image, clean_images,
                                clean_other_costs)
from utils import security
from utils.parser import parse_file
from utils.security import (MIN_PASSWORD_LENGTH, check_host, check_spoolman_url, describe_ftp_error,
                            describe_request_error, log_safe, login_keys, login_throttle)
from utils.spoolman import get_spools, get_spools_cached

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(name)s] %(levelname)s %(message)s')

app = Flask(__name__)
app.config.from_object(Config)

db.init_app(app)
security.init_app(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Bitte melde dich an.'
login_manager.login_message_category = 'warning'


import oidc_routes  # noqa: E402
import plan_routes  # noqa: E402


@app.url_defaults
def _static_cache_buster(endpoint, values):
    """?v=<Änderungszeit> an statische Dateien hängen – nach Updates lädt der Browser neues JS/CSS."""
    if endpoint == 'static' and 'filename' in values and 'v' not in values:
        try:
            values['v'] = int(os.stat(os.path.join(app.static_folder, values['filename'])).st_mtime)
        except OSError:
            pass

plan_routes.register(app)
oidc_routes.register(app)


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


def get_settings():
    s = Settings.query.first()
    if not s:
        s = Settings()
        db.session.add(s)
        db.session.commit()
    return s


def admin_required(f):
    @wraps(f)
    @login_required
    def decorated(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return f(*args, **kwargs)
    return decorated


@app.before_request
def check_setup():
    if request.endpoint in ('setup', 'static', 'service_worker', 'manifest'):
        return
    if User.query.count() == 0 and request.endpoint != 'setup':
        return redirect(url_for('setup'))


@app.context_processor
def inject_globals():
    if current_user.is_authenticated:
        return {'app_settings': get_settings()}
    return {'app_settings': None}


# ── Auth ─────────────────────────────────────────────────────────────────

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('calculation_new'))
    if User.query.count() == 0:
        return redirect(url_for('setup'))
    page = oidc_routes.login_page_context()
    if request.method == 'POST':
        if not page['password_form']:
            # OIDC_ONLY: Passwort-Login nur über den Notzugang /login?local=1 (nur Admins)
            flash('Die Anmeldung läuft über Authentik.', 'warning')
            return render_template('login.html', **page), 403
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        remember = request.form.get('remember') == 'on'
        keys = login_keys(username)
        wait = login_throttle.blocked_for(keys)
        if wait:
            app.logger.warning("Login blocked (too many failures) for user '%s' from %s",
                               log_safe(username), request.remote_addr)
            flash(f'Zu viele Fehlversuche – bitte in {max(1, round(wait / 60))} Minuten erneut versuchen.', 'danger')
            return render_template('login.html', **page), 429
        user = User.query.filter_by(username=username).first()
        # Auch bei unbekanntem Benutzer einen Hash prüfen: gleiche Laufzeit, keine Benutzernamen-Erkennung
        hash_ok = check_password_hash(user.password_hash if user else _dummy_hash(), password)
        # Notzugang bei OIDC_ONLY: nur Admins
        if user and hash_ok and (not page['local_mode'] or user.is_admin):
            login_throttle.succeeded(keys[0][1])
            login_user(user, remember=remember)
            app.logger.info("User '%s' logged in%s", log_safe(username),
                            ' (Notzugang, OIDC_ONLY)' if page['local_mode'] else '')
            return redirect(url_for('calculation_new'))
        login_throttle.failed(keys)
        app.logger.warning("Failed login attempt for user '%s' from %s", log_safe(username), request.remote_addr)
        flash('Ungültiger Benutzername oder Passwort.', 'danger')
    return render_template('login.html', **page)


_DUMMY_HASH = []


def _dummy_hash():
    if not _DUMMY_HASH:
        _DUMMY_HASH.append(generate_password_hash(uuid.uuid4().hex))
    return _DUMMY_HASH[0]


def _password_error(password):
    if len(password) < MIN_PASSWORD_LENGTH:
        return f'Passwort muss mindestens {MIN_PASSWORD_LENGTH} Zeichen lang sein.'
    return None


@app.route('/logout', methods=['POST'])
@login_required
def logout():
    # Ab Werk nur lokal abmelden; mit OIDC_RP_LOGOUT zusätzlich bei Authentik (nur OIDC-Sitzungen)
    target = oidc_routes.logout_redirect_target(current_user)
    logout_user()
    session.pop(oidc_routes.SESSION_FLAG, None)
    return redirect(target or url_for('login'))


@app.route('/setup', methods=['GET', 'POST'])
def setup():
    if User.query.count() > 0:
        abort(404)
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        if not username or not password:
            flash('Benutzername und Passwort sind erforderlich.', 'danger')
        elif _password_error(password):
            flash(_password_error(password), 'danger')
        else:
            user = User(
                username=username,
                password_hash=generate_password_hash(password),
                is_admin=True,
            )
            db.session.add(user)
            db.session.commit()
            login_user(user)
            app.logger.info("Initial setup completed, admin user '%s' created", log_safe(username))
            flash('Setup abgeschlossen! Willkommen.', 'success')
            return redirect(url_for('calculation_new'))
    return render_template('setup.html')


@app.route('/change-password', methods=['GET', 'POST'])
@login_required
def change_password():
    if request.method == 'POST':
        current_pw = request.form.get('current_password', '')
        new_pw = request.form.get('new_password', '')
        confirm_pw = request.form.get('confirm_password', '')
        if not check_password_hash(current_user.password_hash, current_pw):
            flash('Aktuelles Passwort ist falsch.', 'danger')
        elif new_pw != confirm_pw:
            flash('Neue Passwörter stimmen nicht überein.', 'danger')
        elif _password_error(new_pw):
            flash(_password_error(new_pw), 'danger')
        else:
            current_user.password_hash = generate_password_hash(new_pw)
            db.session.commit()
            flash('Passwort erfolgreich geändert.', 'success')
            return redirect(url_for('calculation_new'))
    return render_template('change_password.html')


# ── Calculations ─────────────────────────────────────────────────────────

@app.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('calculation_new'))
    return redirect(url_for('login'))


@app.route('/calculation/new', methods=['GET', 'POST'])
@login_required
def calculation_new():
    settings = get_settings()
    printers = PrinterProfile.query.all()
    if request.method == 'POST':
        calc = _save_calculation(None, request.form)
        app.logger.info("Calculation created: id=%s, job='%s'", calc.id, calc.job_name)
        flash('Kalkulation gespeichert.', 'success')
        return redirect(url_for('calculations'))
    default_printer = PrinterProfile.query.filter_by(is_default=True).first()
    return render_template('calculation_form.html', calculation=None,
                           printers=printers, settings=settings, edit=False,
                           default_printer_id=default_printer.id if default_printer else None)


@app.route('/calculation/<int:calc_id>/edit', methods=['GET', 'POST'])
@login_required
def calculation_edit(calc_id):
    calc = Calculation.query.get_or_404(calc_id)
    if calc.user_id != current_user.id:
        abort(403)
    settings = get_settings()
    printers = PrinterProfile.query.all()
    if request.method == 'POST':
        _save_calculation(calc, request.form)
        app.logger.info("Calculation updated: id=%s, job='%s'", calc.id, calc.job_name)
        flash('Kalkulation aktualisiert.', 'success')
        return redirect(url_for('calculations'))
    return render_template('calculation_form.html', calculation=calc,
                           printers=printers, settings=settings, edit=True)


@app.route('/calculations')
@login_required
def calculations():
    all_calcs = (Calculation.query
                 .filter_by(user_id=current_user.id)
                 .order_by(Calculation.updated_at.desc())
                 .all())
    settings = get_settings()
    return render_template('calculations.html',
                           calculations=all_calcs, settings=settings)


@app.route('/calculation/<int:calc_id>/delete', methods=['POST'])
@login_required
def calculation_delete(calc_id):
    calc = Calculation.query.get_or_404(calc_id)
    if calc.user_id != current_user.id:
        abort(403)
    app.logger.info("Calculation deleted: id=%s, job='%s'", calc.id, calc.job_name)
    db.session.delete(calc)
    db.session.commit()
    flash('Kalkulation gelöscht.', 'success')
    return redirect(url_for('calculations'))


@app.route('/calculation/<int:calc_id>/pdf')
@login_required
def calculation_pdf(calc_id):
    calc = Calculation.query.get_or_404(calc_id)
    if calc.user_id != current_user.id:
        abort(403)
    s = get_settings()
    cur = s.currency
    try:
        from fpdf import FPDF
    except ImportError:
        flash('PDF-Export nicht verfügbar (fpdf2 fehlt).', 'danger')
        return redirect(url_for('calculations'))

    # Map currency symbols to latin-1 safe equivalents for PDF
    currency_map = {'€': 'EUR', '£': 'GBP', '¥': 'JPY'}
    cur = currency_map.get(cur, cur)

    pdf = FPDF()
    pdf.add_page()
    pdf.set_auto_page_break(auto=True, margin=15)

    # Header
    pdf.set_font('Helvetica', 'B', 20)
    pdf.set_text_color(240, 112, 64)
    pdf.cell(0, 12, 'PrintCostCalc', new_x='LMARGIN', new_y='NEXT')
    pdf.set_font('Helvetica', '', 9)
    pdf.set_text_color(128, 128, 128)
    created = calc.created_at.strftime('%d.%m.%Y %H:%M') if calc.created_at else '-'
    pdf.cell(0, 5, f'Erstellt: {created}', new_x='LMARGIN', new_y='NEXT')
    pdf.ln(4)

    # Job name
    pdf.set_font('Helvetica', 'B', 14)
    pdf.set_text_color(51, 51, 51)
    pdf.cell(0, 8, calc.job_name or 'Ohne Name', new_x='LMARGIN', new_y='NEXT')
    pdf.set_draw_color(240, 112, 64)
    pdf.line(10, pdf.get_y(), 200, pdf.get_y())
    pdf.ln(4)

    # Preview images (max 4 per row, centered)
    import base64 as b64mod
    images = calc.preview_images or []
    if not images and calc.preview_image:
        images = [calc.preview_image]
    if images:
        try:
            per_row = min(len(images), 4)
            img_w = min(40, (190 - (per_row - 1) * 4) // per_row)
            rows = [images[i:i + per_row] for i in range(0, len(images), per_row)]
            for row_imgs in rows:
                total_w = img_w * len(row_imgs) + 4 * (len(row_imgs) - 1)
                start_x = (210 - total_w) / 2
                y = pdf.get_y()
                for i, img_b64 in enumerate(row_imgs):
                    img_data = b64mod.b64decode(img_b64)
                    img_buf = BytesIO(img_data)
                    pdf.image(img_buf, x=start_x + i * (img_w + 4), y=y, w=img_w)
                pdf.ln(img_w + 2)
            pdf.ln(2)
        except Exception:
            pdf.ln(2)
    else:
        pdf.ln(2)

    def section(title):
        pdf.set_font('Helvetica', 'B', 11)
        pdf.set_text_color(240, 112, 64)
        pdf.cell(0, 7, title, new_x='LMARGIN', new_y='NEXT')
        pdf.ln(1)

    def row(label, value):
        pdf.set_font('Helvetica', '', 10)
        pdf.set_text_color(100, 100, 100)
        pdf.cell(95, 6, label)
        pdf.set_text_color(51, 51, 51)
        pdf.set_font('Helvetica', 'B', 10)
        pdf.cell(0, 6, str(value), align='R', new_x='LMARGIN', new_y='NEXT')

    total_h = calc.printing_time_hours + calc.printing_time_minutes / 60

    section('Druckdaten')
    row('Druckzeit', f'{calc.printing_time_hours} Std {calc.printing_time_minutes} Min')
    row('Filamentgewicht', f'{calc.filament_weight_grams:.1f} g')
    if calc.printer_profile:
        row('Drucker', calc.printer_profile.name)
    pdf.ln(3)

    # Determine costs for PDF display
    other_total = sum(i.get('cost', 0) for i in (calc.other_costs or []) if isinstance(i, dict))
    vat = calc.vat_percent or 0
    pdf_labor = calc.labor_cost

    # If price was overridden, adjust labor costs so the total adds up cleanly
    has_override = (calc.final_price_override is not None
                    and calc.final_price_override > 0)
    if has_override:
        netto = round(calc.final_price_override / (1 + vat / 100), 2)
        fixed_costs = (round(calc.filament_cost, 2)
                       + round(calc.electricity_cost, 2)
                       + round(calc.machine_cost, 2)
                       + round(other_total, 2))
        pdf_labor = round(netto - fixed_costs, 2)
        if pdf_labor < 0:
            pdf_labor = 0

    section('Kostenaufstellung')
    row('Filamentkosten', f'{calc.filament_cost:.2f} {cur}')
    if calc.electricity_enabled and calc.electricity_cost > 0:
        row('Stromkosten', f'{calc.electricity_cost:.2f} {cur}')
    if pdf_labor > 0:
        row('Arbeitskosten', f'{pdf_labor:.2f} {cur}')
    if calc.machine_enabled and calc.machine_cost > 0:
        row('Maschinenkosten', f'{calc.machine_cost:.2f} {cur}')
    if other_total > 0:
        row('Sonstige Kosten', f'{other_total:.2f} {cur}')
    pdf.ln(3)

    # Total
    subtotal = (calc.filament_cost + calc.electricity_cost
                + pdf_labor + calc.machine_cost + other_total)

    pdf.ln(4)
    pdf.set_draw_color(240, 112, 64)
    pdf.line(10, pdf.get_y(), 200, pdf.get_y())
    pdf.ln(3)
    pdf.set_font('Helvetica', '', 10)
    pdf.set_text_color(128, 128, 128)
    if vat > 0:
        # Bei Override: Netto/MwSt vom Endpreis rückrechnen, damit alles aufgeht
        endpreis = calc.total_price
        netto = round(endpreis / (1 + vat / 100), 2)
        vat_amount = round(endpreis - netto, 2)
        pdf.cell(95, 6, 'Zwischensumme (netto)')
        pdf.cell(0, 6, f'{netto:.2f} {cur}', align='R', new_x='LMARGIN', new_y='NEXT')
        pdf.cell(95, 6, f'MwSt. ({vat:.1f}%)')
        pdf.cell(0, 6, f'{vat_amount:.2f} {cur}', align='R', new_x='LMARGIN', new_y='NEXT')
    pdf.ln(2)
    pdf.set_font('Helvetica', 'B', 14)
    pdf.set_text_color(240, 112, 64)
    pdf.cell(95, 10, 'Endpreis')
    pdf.cell(0, 10, f'{calc.total_price:.2f} {cur}', align='R', new_x='LMARGIN', new_y='NEXT')

    buf = BytesIO()
    pdf.output(buf)
    buf.seek(0)
    name = calc.job_name or str(calc.id)
    return send_file(buf, mimetype='application/pdf',
                     download_name=f'Kalkulation_{name}.pdf',
                     as_attachment=False)


# ── Printers ─────────────────────────────────────────────────────────────

@app.route('/printers')
@login_required
def printers():
    profiles = PrinterProfile.query.all()
    return render_template('printers.html', printers=profiles)


@app.route('/printers/new', methods=['GET', 'POST'])
@admin_required
def printer_new():
    if request.method == 'POST':
        is_default = request.form.get('is_default') == 'on'
        if is_default:
            PrinterProfile.query.update({PrinterProfile.is_default: False})
        p = PrinterProfile(
            name=request.form.get('name', '').strip(),
            is_default=is_default,
            purchase_price=_float(request.form.get('purchase_price'), 0),
            investment_return_years=_float(request.form.get('investment_return_years'), 2),
            daily_usage_hours=_float(request.form.get('daily_usage_hours'), 6),
            repair_cost_percent=_float(request.form.get('repair_cost_percent'), 5),
            power_consumption=_float(request.form.get('power_consumption'), 100),
            energy_cost_per_kwh=_float(request.form.get('energy_cost_per_kwh'), 0.30),
        )
        db.session.add(p)
        db.session.commit()
        app.logger.info("Printer profile created: id=%s, name='%s'", p.id, p.name)
        flash('Druckerprofil erstellt.', 'success')
        return redirect(url_for('printers'))
    return render_template('printer_form.html', printer=None, edit=False)


@app.route('/printers/<int:printer_id>/edit', methods=['GET', 'POST'])
@admin_required
def printer_edit(printer_id):
    p = PrinterProfile.query.get_or_404(printer_id)
    if request.method == 'POST':
        is_default = request.form.get('is_default') == 'on'
        if is_default:
            PrinterProfile.query.filter(PrinterProfile.id != p.id).update(
                {PrinterProfile.is_default: False})
        p.name = request.form.get('name', '').strip()
        p.is_default = is_default
        p.purchase_price = _float(request.form.get('purchase_price'), 0)
        p.investment_return_years = _float(request.form.get('investment_return_years'), 2)
        p.daily_usage_hours = _float(request.form.get('daily_usage_hours'), 6)
        p.repair_cost_percent = _float(request.form.get('repair_cost_percent'), 5)
        p.power_consumption = _float(request.form.get('power_consumption'), 100)
        p.energy_cost_per_kwh = _float(request.form.get('energy_cost_per_kwh'), 0.30)
        db.session.commit()
        app.logger.info("Printer profile updated: id=%s, name='%s'", p.id, p.name)
        flash('Druckerprofil aktualisiert.', 'success')
        return redirect(url_for('printers'))
    return render_template('printer_form.html', printer=p, edit=True)


@app.route('/printers/<int:printer_id>/delete', methods=['POST'])
@admin_required
def printer_delete(printer_id):
    p = PrinterProfile.query.get_or_404(printer_id)
    app.logger.info("Printer profile deleted: id=%s, name='%s'", p.id, p.name)
    db.session.delete(p)
    db.session.commit()
    flash('Druckerprofil gelöscht.', 'success')
    return redirect(url_for('printers'))


# ── Settings ─────────────────────────────────────────────────────────────

@app.route('/settings', methods=['GET', 'POST'])
@admin_required
def settings_page():
    s = get_settings()
    if request.method == 'POST':
        spoolman_url = request.form.get('spoolman_url', '').strip()
        err = check_spoolman_url(spoolman_url) if spoolman_url else None
        if err:
            flash(f'Spoolman-URL nicht übernommen: {err}.', 'danger')
        else:
            s.spoolman_url = spoolman_url
        ftp_host = request.form.get('ftp_host', '').strip()
        err = check_host(ftp_host) if ftp_host else None
        if err:
            flash(f'Drucker-Adresse nicht übernommen: {err}.', 'danger')
        else:
            s.ftp_host = ftp_host
        s.default_markup = int(_float(request.form.get('default_markup'), 20))
        s.default_vat = _float(request.form.get('default_vat'), 19)
        s.currency = request.form.get('currency', '€').strip() or '€'
        s.default_prep_cost_per_hour = _float(request.form.get('default_prep_cost_per_hour'), 15)
        s.default_postprocessing_cost_per_hour = _float(
            request.form.get('default_postprocessing_cost_per_hour'), 15)
        s.ftp_access_code = request.form.get('ftp_access_code', '').strip()
        s.ftp_sync_enabled = request.form.get('ftp_sync_enabled') == 'on'
        if request.form.get('plan_section') == '1':
            _save_plan_settings(s, request.form)
        db.session.commit()
        app.logger.info("Settings saved by user '%s'", log_safe(current_user.username))
        flash('Einstellungen gespeichert.', 'success')
        return redirect(url_for('settings_page'))
    from utils.worker import get_state, worker_alive
    ws = get_state()
    from utils.plan_view import local_now, to_local
    upd = None
    if current_user.is_admin:
        from utils import updater
        upd = {'available': updater.available(), 'version': updater.version(app.root_path),
               'status': updater.status(app.root_path)}
    return render_template('settings.html', settings=s, ws=ws, worker_alive=worker_alive(ws), update=upd,
                           to_local=lambda d: to_local(d, s), plan_now=local_now(s).strftime('%Y-%m-%dT%H:%M'))


@app.route('/api/update', methods=['GET', 'POST'])
@admin_required
def api_update():
    """Update aus der Weboberfläche: GET = Stand + Log, POST = update.sh über systemd anstoßen."""
    from utils import updater
    if request.method == 'POST':
        if not updater.available():
            return jsonify({'error': 'Update-Knopf nicht eingerichtet – einmal "sudo bash update.sh" auf dem Server ausführen.'}), 400
        if not updater.request(app.root_path):
            return jsonify({'error': 'Es läuft bereits ein Update.'}), 409
        app.logger.info("Update angestoßen von '%s'", current_user.username)
    return jsonify({'available': updater.available(), 'version': updater.version(app.root_path),
                    **updater.status(app.root_path)})


PLAN_SETTING_KEYS = ['printer_serial', 'mqtt_enabled', 'plan_color_sure', 'plan_color_unsure', 'plan_mode',
                     'plan_change_minutes', 'plan_change_value_minutes', 'plan_absences', 'plan_absences_once',
                     'plan_timezone', 'plan_ams_source', 'plan_refill_buffer_g',
                     'plan_nozzle_change_minutes', 'plan_nozzle_change_weight']


def _hhmm(value, default):
    import re as _re
    value = (value or '').strip()
    m = _re.fullmatch(r'(\d{1,2}):(\d{2})', value)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return default
    return f'{int(m.group(1)):02d}:{m.group(2)}'


def _save_plan_settings(s, form):
    s.printer_serial = (form.get('printer_serial') or '').strip().upper()[:64]
    s.mqtt_enabled = form.get('mqtt_enabled') == 'on'
    sure = max(0.0, _float(form.get('plan_color_sure'), 10))
    unsure = max(sure, _float(form.get('plan_color_unsure'), 25))
    s.plan_color_sure, s.plan_color_unsure = sure, unsure
    s.plan_mode = 'nacht' if form.get('plan_mode') == 'nacht' else 'wechsel'
    s.plan_change_minutes = max(0.0, _float(form.get('plan_change_minutes'), 5))
    s.plan_change_value_minutes = max(1.0, _float(form.get('plan_change_value_minutes'), 60))
    s.plan_refill_buffer_g = max(0.0, _float(form.get('plan_refill_buffer_g'), 30))
    s.plan_nozzle_change_minutes = max(0.0, _float(form.get('plan_nozzle_change_minutes'), 10))
    # 0 = Düsenwechsel nur anzeigen, Drucke nicht nach Düse bündeln
    s.plan_nozzle_change_weight = max(0.0, _float(form.get('plan_nozzle_change_weight'), 3))
    from utils.plan_view import local_now, parse_local_dt
    now = local_now(s)
    absences = []
    nochange = form.getlist('abs_nochange')
    pause_from, pause_until = form.getlist('abs_pause_from'), form.getlist('abs_pause_until')
    for i, (name, days, start, end) in enumerate(zip(form.getlist('abs_name'), form.getlist('abs_days'),
                                                     form.getlist('abs_start'), form.getlist('abs_end'))):
        start, end = _hhmm(start, None), _hhmm(end, None)
        day_list = sorted({int(d) for d in (days or '').split(',') if d.strip().isdigit() and 0 <= int(d) < 7})
        if start and end and start != end and day_list:
            absence = {'name': (name or '').strip()[:40] or 'Abwesend', 'days': day_list,
                       'start': start, 'end': end,
                       'no_change_before': i < len(nochange) and nochange[i] == '1'}
            # Vorübergehend deaktiviert: ohne "von" ab sofort; abgelaufene Pausen fallen weg
            pf = parse_local_dt(pause_from[i] if i < len(pause_from) else None)
            pu = parse_local_dt(pause_until[i] if i < len(pause_until) else None)
            if pu and pu > now and (pf is None or pf < pu):
                absence['pause_from'] = (pf or now).strftime('%Y-%m-%dT%H:%M')
                absence['pause_until'] = pu.strftime('%Y-%m-%dT%H:%M')
            absences.append(absence)
    s.plan_absences = absences
    from utils.plan_view import clean_once_absences
    once_nochange = form.getlist('once_nochange')
    s.plan_absences_once = clean_once_absences(
        [{'id': i, 'name': n, 'from': f, 'until': u, 'no_change_before': k < len(once_nochange) and once_nochange[k] == '1'}
         for k, (i, n, f, u) in enumerate(zip(form.getlist('once_id'), form.getlist('once_name'),
                                              form.getlist('once_from'), form.getlist('once_until')))], now)
    tz = (form.get('plan_timezone') or 'Europe/Berlin').strip()
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(tz)
    except Exception:
        tz = 'Europe/Berlin'
    s.plan_timezone = tz


# ── Import von Einstellungen: jeder Wert wird auf Typ und Wertebereich geprüft ──

_INVALID = object()


def _imp_str(limit, allow_empty=True):
    def conv(v):
        if isinstance(v, bool) or not isinstance(v, (str, int, float)):
            return _INVALID
        v = str(v).strip()[:limit]
        return v if v or allow_empty else _INVALID
    return conv


def _imp_float(minimum=None):
    def conv(v):
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            return _INVALID
        f = _float(v, None)
        if f is None or f != f or f in (float('inf'), float('-inf')):
            return _INVALID
        return f if minimum is None else max(minimum, f)
    return conv


def _imp_bool(v):
    return v if isinstance(v, bool) else _INVALID


def _imp_choice(*options):
    return lambda v: v if v in options else _INVALID


def _imp_url(v):
    v = _imp_str(256)(v)
    return v if v is _INVALID or not v or check_spoolman_url(v) is None else _INVALID


def _imp_host(v):
    v = _imp_str(256)(v)
    return v if v is _INVALID or not v or check_host(v) is None else _INVALID


def _imp_timezone(v):
    from zoneinfo import ZoneInfo
    try:
        ZoneInfo(str(v))
        return str(v)
    except Exception:
        return _INVALID


def _imp_absences(v):
    if not isinstance(v, list):
        return _INVALID
    out = []
    for a in v:
        if not isinstance(a, dict):
            continue
        start, end = _hhmm(str(a.get('start') or ''), None), _hhmm(str(a.get('end') or ''), None)
        days = sorted({int(d) for d in a.get('days') or [] if str(d).isdigit() and 0 <= int(d) < 7}) \
            if isinstance(a.get('days'), list) else []
        if not start or not end or start == end or not days:
            continue
        entry = {'name': str(a.get('name') or '').strip()[:40] or 'Abwesend', 'days': days,
                 'start': start, 'end': end, 'no_change_before': bool(a.get('no_change_before'))}
        from utils.plan_view import parse_local_dt
        pf, pu = parse_local_dt(a.get('pause_from')), parse_local_dt(a.get('pause_until'))
        if pu:
            entry['pause_until'] = pu.strftime('%Y-%m-%dT%H:%M')
            if pf:
                entry['pause_from'] = pf.strftime('%Y-%m-%dT%H:%M')
        out.append(entry)
    return out


def _imp_once_absences(v):
    if not isinstance(v, list):
        return _INVALID
    from utils.plan_view import clean_once_absences, local_now
    entries = [{**a, 'name': str(a.get('name') or '')} for a in v if isinstance(a, dict)]
    return clean_once_absences(entries, local_now(get_settings()))


IMPORT_SETTING_TYPES = {
    'spoolman_url': _imp_url,
    'default_markup': lambda v: v if v is _INVALID else int(v),
    'default_vat': _imp_float(0),
    'currency': _imp_str(10, allow_empty=False),
    'default_prep_cost_per_hour': _imp_float(0),
    'default_postprocessing_cost_per_hour': _imp_float(0),
    'ftp_host': _imp_host,
    'ftp_access_code': _imp_str(256),
    'ftp_sync_enabled': _imp_bool,
    'printer_serial': lambda v: v if v is _INVALID else v.upper(),
    'mqtt_enabled': _imp_bool,
    'plan_color_sure': _imp_float(0),
    'plan_color_unsure': _imp_float(0),
    'plan_mode': _imp_choice('wechsel', 'nacht'),
    'plan_change_minutes': _imp_float(0),
    'plan_change_value_minutes': _imp_float(1),
    'plan_refill_buffer_g': _imp_float(0),
    'plan_nozzle_change_minutes': _imp_float(0),
    'plan_nozzle_change_weight': _imp_float(0),
    'plan_absences': _imp_absences,
    'plan_absences_once': _imp_once_absences,
    'plan_timezone': _imp_timezone,
    'plan_ams_source': _imp_choice('auto', 'manuell'),
}
# Zweistufige Umwandlung: erst Grundtyp, dann ggf. Feinschliff (s. o. für Aufschlag/Seriennummer)
_IMPORT_PRE = {'default_markup': _imp_float(0), 'printer_serial': _imp_str(64)}


def _import_settings(s, sd):
    """Einstellungen aus einer Export-Datei übernehmen. Rückgabe: Liste übersprungener Schlüssel."""
    skipped = []
    for key, conv in IMPORT_SETTING_TYPES.items():
        if key not in sd:
            continue
        value = sd[key]
        if key in _IMPORT_PRE:
            value = _IMPORT_PRE[key](value)
        value = _INVALID if value is _INVALID else conv(value)
        if value is _INVALID:
            skipped.append(key)
            continue
        setattr(s, key, value)
    if (s.plan_color_unsure or 0) < (s.plan_color_sure or 0):
        s.plan_color_unsure = s.plan_color_sure
    return skipped


def _clean_uuid(value):
    """UUID aus Import/API nur übernehmen, wenn sie wirklich eine ist (sonst neue vergeben)."""
    try:
        return str(uuid.UUID(str(value))) if value else None
    except ValueError:
        return None


# ── Admin ────────────────────────────────────────────────────────────────

@app.route('/admin/users', methods=['GET', 'POST'])
@admin_required
def admin_users():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        if not username or not password:
            flash('Benutzername und Passwort erforderlich.', 'danger')
        elif len(username) > 80:
            flash('Benutzername ist zu lang (höchstens 80 Zeichen).', 'danger')
        elif _password_error(password):
            flash(_password_error(password), 'danger')
        elif User.query.filter_by(username=username).first():
            flash('Benutzername existiert bereits.', 'danger')
        else:
            user = User(username=username,
                        password_hash=generate_password_hash(password))
            db.session.add(user)
            db.session.commit()
            app.logger.info("Admin created user '%s'", log_safe(username))
            flash(f'Benutzer „{username}" erstellt.', 'success')
    users = User.query.order_by(User.created_at).all()
    return render_template('users.html', users=users)


@app.route('/admin/users/<int:user_id>/delete', methods=['POST'])
@admin_required
def admin_user_delete(user_id):
    user = db.session.get(User, user_id)
    if not user:
        abort(404)
    if user.id == current_user.id:
        flash('Du kannst dich nicht selbst löschen.', 'danger')
    else:
        app.logger.info("Admin deleted user '%s'", log_safe(user.username))
        db.session.delete(user)
        db.session.commit()
        flash(f'Benutzer „{user.username}" gelöscht.', 'success')
    return redirect(url_for('admin_users'))


# ── Import / Export ──────────────────────────────────────────────────────

@app.route('/export')
@login_required
def export_data():
    calcs = Calculation.query.filter_by(user_id=current_user.id).all()
    profiles = PrinterProfile.query.all()
    s = get_settings()

    data = {
        'version': 1,
        'exported_at': datetime.now(timezone.utc).isoformat(),
        'printer_profiles': [{
            'name': p.name,
            'is_default': p.is_default,
            'purchase_price': p.purchase_price,
            'investment_return_years': p.investment_return_years,
            'daily_usage_hours': p.daily_usage_hours,
            'repair_cost_percent': p.repair_cost_percent,
            'power_consumption': p.power_consumption,
            'energy_cost_per_kwh': p.energy_cost_per_kwh,
        } for p in profiles],
        'calculations': [_calc_to_dict(c) for c in calcs],
    }
    if current_user.is_admin:
        # Der FTP-Zugriffscode ist ein Geheimnis und wird nie exportiert.
        data['settings'] = {k: getattr(s, k) for k in IMPORT_SETTING_TYPES if k != 'ftp_access_code'}

    buf = BytesIO()
    buf.write(json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
    buf.seek(0)
    app.logger.info("User '%s' exported data: %d calculations, %d profiles",
                    current_user.username, len(calcs), len(profiles))
    return send_file(buf, mimetype='application/json',
                     download_name='printcostcalc_export.json',
                     as_attachment=True)


@app.route('/import', methods=['GET', 'POST'])
@login_required
def import_data():
    if request.method == 'POST':
        if 'file' not in request.files:
            flash('Keine Datei ausgewählt.', 'danger')
            return redirect(url_for('import_data'))
        f = request.files['file']
        if not f.filename:
            flash('Keine Datei ausgewählt.', 'danger')
            return redirect(url_for('import_data'))
        try:
            data = json.loads(f.read().decode('utf-8'))
        except (json.JSONDecodeError, UnicodeDecodeError):
            flash('Ungültiges Dateiformat.', 'danger')
            return redirect(url_for('import_data'))

        imported_profiles = 0
        imported_calcs = 0

        if not isinstance(data, dict):
            flash('Ungültiges Dateiformat.', 'danger')
            return redirect(url_for('import_data'))

        # Einstellungen und Druckerprofile gelten global – nur Admins dürfen sie importieren
        wants_global = (request.form.get('import_settings') == 'on'
                        or request.form.get('import_profiles') == 'on')
        if wants_global and not current_user.is_admin:
            flash('Einstellungen und Druckerprofile können nur Admins importieren.', 'warning')

        # Import settings
        if (current_user.is_admin and isinstance(data.get('settings'), dict)
                and request.form.get('import_settings') == 'on'):
            s = get_settings()
            skipped = _import_settings(s, data['settings'])
            db.session.commit()
            if skipped:
                flash('Nicht übernommen (ungültig): ' + ', '.join(skipped), 'warning')

        # Import printer profiles
        if (current_user.is_admin and isinstance(data.get('printer_profiles'), list)
                and request.form.get('import_profiles') == 'on'):
            for pd in data['printer_profiles']:
                if not isinstance(pd, dict) or not str(pd.get('name') or '').strip():
                    continue
                name = str(pd['name']).strip()[:120]
                existing = PrinterProfile.query.filter_by(name=name).first()
                if not existing:
                    p = PrinterProfile(
                        name=name,
                        is_default=False,
                        purchase_price=_float(pd.get('purchase_price'), 0),
                        investment_return_years=_float(pd.get('investment_return_years'), 2),
                        daily_usage_hours=_float(pd.get('daily_usage_hours'), 6),
                        repair_cost_percent=_float(pd.get('repair_cost_percent'), 5),
                        power_consumption=_float(pd.get('power_consumption'), 100),
                        energy_cost_per_kwh=_float(pd.get('energy_cost_per_kwh'), 0.30),
                    )
                    db.session.add(p)
                    imported_profiles += 1
            db.session.commit()

        # Import calculations
        if isinstance(data.get('calculations'), list) and request.form.get('import_calcs') == 'on':
            for cd in data['calculations']:
                if not isinstance(cd, dict):
                    continue
                cd_uuid = _clean_uuid(cd.get('uuid'))
                existing = Calculation.query.filter_by(uuid=cd_uuid).first() if cd_uuid else None
                if not existing:
                    calc = Calculation(user_id=current_user.id)
                    calc.uuid = cd_uuid or str(uuid.uuid4())
                    _apply_calc_json(calc, cd)
                    db.session.add(calc)
                    imported_calcs += 1
            db.session.commit()

        app.logger.info("User '%s' imported: %d profiles, %d calculations",
                        log_safe(current_user.username), imported_profiles, imported_calcs)
        flash(f'{imported_profiles} Druckerprofile und {imported_calcs} Kalkulationen importiert.', 'success')
        return redirect(url_for('calculations'))

    return render_template('import.html')


# ── API ──────────────────────────────────────────────────────────────────

@app.route('/api/calculations', methods=['GET'])
@login_required
def api_calculations_list():
    calcs = Calculation.query.filter_by(user_id=current_user.id).all()
    return jsonify([_calc_to_dict(c) for c in calcs])


@app.route('/api/calculations', methods=['POST'])
@login_required
def api_calculations_create():
    data = request.get_json(force=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Ungültige Daten'}), 400
    calc_uuid = _clean_uuid(data.get('uuid'))
    if calc_uuid and Calculation.query.filter_by(uuid=calc_uuid).first():
        return jsonify({'error': 'UUID existiert bereits'}), 409
    calc = Calculation(user_id=current_user.id)
    calc.uuid = calc_uuid or str(uuid.uuid4())
    _apply_calc_json(calc, data)
    db.session.add(calc)
    db.session.commit()
    app.logger.info("API: Calculation created id=%s, job='%s'", calc.id, calc.job_name)
    return jsonify(_calc_to_dict(calc)), 201


@app.route('/api/calculations/<calc_uuid>', methods=['PUT'])
@login_required
def api_calculations_update(calc_uuid):
    calc = Calculation.query.filter_by(
        uuid=calc_uuid, user_id=current_user.id).first_or_404()
    data = request.get_json(force=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Ungültige Daten'}), 400
    _apply_calc_json(calc, data)
    db.session.commit()
    app.logger.info("API: Calculation updated uuid=%s", calc_uuid)
    return jsonify(_calc_to_dict(calc))


@app.route('/api/calculations/<calc_uuid>', methods=['DELETE'])
@login_required
def api_calculations_delete_api(calc_uuid):
    calc = Calculation.query.filter_by(
        uuid=calc_uuid, user_id=current_user.id).first_or_404()
    app.logger.info("API: Calculation deleted uuid=%s", calc_uuid)
    db.session.delete(calc)
    db.session.commit()
    return jsonify({'status': 'deleted'})


@app.route('/api/printer-profiles')
@login_required
def api_printer_profiles():
    profiles = PrinterProfile.query.all()
    return jsonify([{
        'id': p.id,
        'name': p.name,
        'purchase_price': p.purchase_price,
        'investment_return_years': p.investment_return_years,
        'daily_usage_hours': p.daily_usage_hours,
        'repair_cost_percent': p.repair_cost_percent,
        'power_consumption': p.power_consumption,
        'energy_cost_per_kwh': p.energy_cost_per_kwh,
    } for p in profiles])


@app.route('/api/settings')
@login_required
def api_settings():
    s = get_settings()
    return jsonify({
        'spoolman_url': s.spoolman_url,
        'default_markup': s.default_markup,
        'default_vat': s.default_vat,
        'currency': s.currency,
        'default_prep_cost_per_hour': s.default_prep_cost_per_hour,
        'default_postprocessing_cost_per_hour': s.default_postprocessing_cost_per_hour,
    })


@app.route('/api/spoolman/spools')
@login_required
def api_spoolman_spools():
    s = get_settings()
    if not s.spoolman_url:
        return jsonify({'error': 'Spoolman nicht konfiguriert'}), 400
    try:
        spools = get_spools(s.spoolman_url)
        app.logger.debug("Spoolman returned %d spools", len(spools))
        return jsonify(spools)
    except Exception as e:
        app.logger.error("Spoolman request failed: %s", e)
        return jsonify({'error': f'Spoolman nicht erreichbar: {describe_request_error(e)}'}), 502


@app.route('/api/spoolman/test')
@admin_required
def api_spoolman_test():
    url = request.args.get('url', '').strip()
    if not url:
        return jsonify({'error': 'URL fehlt'}), 400
    err = check_spoolman_url(url)
    if err:
        return jsonify({'error': err}), 400
    try:
        spools = get_spools(url)
        return jsonify({'status': 'ok', 'count': len(spools)})
    except Exception as e:
        app.logger.warning("Spoolman test failed for %s: %s", log_safe(url, 200), e)
        return jsonify({'error': describe_request_error(e)}), 502


@app.route('/api/parse-file', methods=['POST'])
@login_required
def api_parse_file():
    if 'file' not in request.files:
        return jsonify({'error': 'Keine Datei'}), 400
    f = request.files['file']
    if not f.filename:
        return jsonify({'error': 'Keine Datei ausgewählt'}), 400
    try:
        result = parse_file(f)
        app.logger.info("Parsed uploaded file '%s'", log_safe(f.filename, 200))
        if any(p.get('filaments') for p in result.get('plates') or []):
            from utils.project_calc import upload_calc_filaments
            s = get_settings()
            spools, _ = get_spools_cached(s.spoolman_url) if s.spoolman_url else ([], None)
            result['filaments'] = upload_calc_filaments(
                result['plates'], f.filename, spools,
                sure=s.plan_color_sure or 10.0, unsure=s.plan_color_unsure or 25.0)
        return jsonify(result)
    except Exception as e:
        app.logger.error("Failed to parse uploaded file '%s': %s", log_safe(f.filename, 200), e)
        return jsonify({'error': 'Datei konnte nicht gelesen werden.'}), 500


# ── Printer Files ────────────────────────────────────────────────────────

@app.route('/printer-files')
@login_required
def printer_files():
    files = PrinterFile.query.order_by(PrinterFile.modified_at.desc().nullslast(), PrinterFile.id.desc()).all()
    settings = get_settings()
    from utils.plan_view import to_local
    from utils.worker import get_state
    return render_template('printer_files.html', files=files, settings=settings, ws=get_state(),
                           to_local=lambda d: to_local(d, settings))


# ── FTP API ──────────────────────────────────────────────────────────────

@app.route('/api/ftp/test')
@admin_required
def api_ftp_test():
    host = request.args.get('host', '').strip()
    code = request.args.get('code', '').strip()
    if not host or not code:
        return jsonify({'error': 'Host und Zugriffscode erforderlich'}), 400
    err = check_host(host)
    if err:
        return jsonify({'error': err}), 400
    try:
        from utils.ftp_sync import close_connection, connect_to_printer, list_printer_files
        ftp = connect_to_printer(host, code)
        try:
            files = list_printer_files(ftp)
        finally:
            close_connection(ftp)
        app.logger.info("FTP test successful: %s, %d files found", log_safe(host), len(files))
        return jsonify({'status': 'ok', 'file_count': len(files)})
    except Exception as e:
        app.logger.error("FTP test failed for host %s: %s", log_safe(host), e)
        return jsonify({'error': describe_ftp_error(e)}), 502


@app.route('/api/ftp/sync', methods=['POST'])
@login_required
def api_ftp_sync():
    # Der Sync läuft im (einzigen) Hintergrund-Worker – ggf. in einem anderen Prozess.
    # Die Oberfläche fragt danach /api/ftp/sync/status mit `requested_at` ab, bis das Ergebnis da ist.
    from utils.worker import request_sync
    s = get_settings()
    if not s.ftp_host or not s.ftp_access_code:
        return jsonify({'error': 'FTP nicht konfiguriert – Drucker-IP und Zugriffscode in den Einstellungen '
                                 'eintragen und speichern.'}), 400
    requested_at = request_sync()
    app.logger.info("FTP sync requested manually")
    return jsonify({'status': 'ok', 'message': 'Sync gestartet', 'requested_at': requested_at.isoformat()})


@app.route('/api/ftp/sync/status')
@login_required
def api_ftp_sync_status():
    from utils.worker import sync_status
    since = None
    try:
        since = datetime.fromisoformat(request.args.get('since', ''))
    except ValueError:
        pass
    return jsonify(sync_status(since))


@app.route('/printer-files/<int:file_id>/new-calc')
@login_required
def printer_file_new_calc(file_id):
    from utils.ftp_sync import parse_spool_locations, job_name_from_filename
    pf = PrinterFile.query.get_or_404(file_id)
    app.logger.info("Creating new calculation from printer file id=%s, filename='%s'", file_id, pf.filename)
    s = get_settings()
    printers_list = PrinterProfile.query.all()

    calc = _prefill_defaults(s)
    calc.job_name = job_name_from_filename(pf.filename)
    calc.printing_time_hours = pf.printing_time_hours or 0
    calc.printing_time_minutes = pf.printing_time_minutes or 0
    calc.filament_weight_grams = pf.filament_weight_grams or 0
    calc.filament_type = pf.filament_type or 'PLA'
    calc.preview_image = pf.preview_image
    calc.preview_images = pf.preview_images or []

    # Match spools by location
    locations = parse_spool_locations(pf.filename)
    filaments = []
    spoolman_spools = []
    if s.spoolman_url:
        try:
            spoolman_spools = get_spools(s.spoolman_url)
        except Exception:
            pass

    if locations:
        total_weight = calc.filament_weight_grams
        per_spool = round(total_weight / len(locations), 2) if locations else 0
        for loc in locations:
            fil = {'name': '', 'spool_price': 0, 'spool_weight': 1000,
                   'grams_used': per_spool, 'filament_type': calc.filament_type, 'location': loc}
            for sp in spoolman_spools:
                if str(sp.get('location', '')) == loc:
                    fil['name'] = sp.get('name', '')
                    fil['spool_price'] = float(sp.get('price', 0))
                    fil['spool_weight'] = float(sp.get('spool_weight', 1000))
                    fil['filament_type'] = sp.get('filament_type', 'PLA')
                    break
            filaments.append(fil)
    else:
        filaments.append({
            'name': '', 'spool_price': 0, 'spool_weight': 1000,
            'grams_used': calc.filament_weight_grams, 'filament_type': calc.filament_type, 'location': ''
        })

    calc.filaments = filaments

    default_printer = PrinterProfile.query.filter_by(is_default=True).first()
    return render_template('calculation_form.html', calculation=calc,
                           printers=printers_list, settings=s, edit=False,
                           default_printer_id=default_printer.id if default_printer else None,
                           printer_file_id=pf.id)


class _PreFill:
    """Formularwerte für eine noch nicht gespeicherte Kalkulation."""


def _prefill_defaults(s):
    calc = _PreFill()
    calc.id = None
    calc.uuid = None
    calc.job_name = ''
    calc.printing_time_hours = 0
    calc.printing_time_minutes = 0
    calc.filament_weight_grams = 0
    calc.filament_type = 'PLA'
    calc.preview_image = None
    calc.preview_images = []
    calc.filament_name = ''
    calc.spool_price = 0
    calc.spool_weight = 1000
    calc.markup_percent = s.default_markup
    calc.vat_percent = s.default_vat
    calc.electricity_enabled = True
    calc.power_consumption = 0
    calc.energy_cost_per_kwh = 0.30
    calc.labor_enabled = False
    calc.prep_time_minutes = 0
    calc.prep_cost_per_hour = s.default_prep_cost_per_hour
    calc.postprocessing_time_minutes = 0
    calc.postprocessing_cost_per_hour = s.default_postprocessing_cost_per_hour
    calc.machine_enabled = True
    calc.machine_purchase_price = 0
    calc.machine_return_years = 2
    calc.machine_daily_hours = 6
    calc.machine_repair_percent = 5
    calc.filaments = []
    calc.other_costs = []
    calc.final_price_override = None
    calc.printer_profile_id = None
    calc.plan_project_id = None

    # Apply default printer
    printer = PrinterProfile.query.filter_by(is_default=True).first()
    if printer:
        calc.printer_profile_id = printer.id
        calc.power_consumption = printer.power_consumption
        calc.energy_cost_per_kwh = printer.energy_cost_per_kwh
        calc.machine_purchase_price = printer.purchase_price
        calc.machine_return_years = printer.investment_return_years
        calc.machine_daily_hours = printer.daily_usage_hours
        calc.machine_repair_percent = printer.repair_cost_percent
    return calc


def _apply_project_data(calc, data):
    for key in ('printing_time_hours', 'printing_time_minutes', 'filament_weight_grams',
                'filaments', 'preview_images'):
        setattr(calc, key, data[key])
    calc.preview_image = data['preview_images'][0] if data['preview_images'] else None
    if data['filaments']:
        calc.filament_type = data['filaments'][0]['filament_type']


def _project_spools(s):
    if not s.spoolman_url:
        return [], 'Spoolman ist nicht konfiguriert – Spulenpreise bitte von Hand eintragen.'
    spools, err = get_spools_cached(s.spoolman_url)
    return spools, err


@app.route('/plan/projekt/<int:project_id>/kalkulation')
@login_required
def project_new_calc(project_id):
    from utils.project_calc import project_calc_data
    project = db.session.get(PlanProject, project_id) or abort(404)
    s = get_settings()
    spools, spool_err = _project_spools(s)
    data = project_calc_data(project, spools)
    calc = _prefill_defaults(s)
    calc.job_name = data['job_name']
    calc.plan_project_id = project.id
    _apply_project_data(calc, data)
    app.logger.info("Creating new calculation from plan project id=%s, name='%s'", project.id, project.name)
    return render_template('calculation_form.html', calculation=calc,
                           printers=PrinterProfile.query.all(), settings=s, edit=False,
                           default_printer_id=calc.printer_profile_id,
                           project_info=dict(data, project=project, spool_err=spool_err))


@app.route('/calculation/<int:calc_id>/from-project')
@login_required
def calculation_refresh_from_project(calc_id):
    """Formular einer verknüpften Kalkulation mit aktuellen Projektwerten öffnen (erst Speichern übernimmt)."""
    from utils.project_calc import merge_filaments, project_calc_data
    calc = Calculation.query.get_or_404(calc_id)
    if calc.user_id != current_user.id:
        abort(403)
    project = calc.plan_project
    if not project:
        flash('Das Projekt dieser Kalkulation existiert nicht mehr.', 'warning')
        return redirect(url_for('calculation_edit', calc_id=calc.id))
    s = get_settings()
    spools, spool_err = _project_spools(s)
    data = project_calc_data(project, spools)
    data['filaments'] = merge_filaments(calc.filaments, data['filaments'])
    data['unassigned_count'] = sum(1 for f in data['filaments'] if f.get('unassigned'))
    form_calc = _PreFill()
    for col in Calculation.__table__.columns:
        setattr(form_calc, col.name, getattr(calc, col.name))
    form_calc.plan_project = project
    _apply_project_data(form_calc, data)
    return render_template('calculation_form.html', calculation=form_calc,
                           printers=PrinterProfile.query.all(), settings=s, edit=True,
                           project_info=dict(data, project=project, spool_err=spool_err, refreshed=True))


# ── PWA ──────────────────────────────────────────────────────────────────

@app.route('/sw.js')
def service_worker():
    resp = app.send_static_file('sw.js')
    resp.headers['Content-Type'] = 'application/javascript'
    resp.headers['Service-Worker-Allowed'] = '/'
    return resp


@app.route('/manifest.json')
def manifest():
    return app.send_static_file('manifest.json')


# ── Helpers ──────────────────────────────────────────────────────────────

def _save_calculation(calc, form):
    is_new = calc is None
    if is_new:
        calc = Calculation(user_id=current_user.id)
        form_uuid = _clean_uuid(form.get('uuid', '').strip())
        if form_uuid and Calculation.query.filter_by(uuid=form_uuid).first():
            form_uuid = None
        calc.uuid = form_uuid or str(uuid.uuid4())
        db.session.add(calc)
        # Link to printer file if coming from printer files
        pf_id = form.get('printer_file_id')
        if pf_id and pf_id.isdigit():
            pf = PrinterFile.query.get(int(pf_id))
            if pf:
                pf.processed = True
                pf.calculation_id = None  # will be set after flush
        project_id = form.get('plan_project_id')
        if project_id and project_id.isdigit() and db.session.get(PlanProject, int(project_id)):
            calc.plan_project_id = int(project_id)

    calc.job_name = _text(form.get('job_name'), 200)
    calc.printer_profile_id = _profile_id(form.get('printer_profile_id'))
    calc.printing_time_hours = int(_float(form.get('printing_time_hours'), 0))
    calc.printing_time_minutes = int(_float(form.get('printing_time_minutes'), 0))
    calc.filament_weight_grams = _float(form.get('filament_weight_grams'), 0)
    calc.preview_image = clean_image(form.get('preview_image'))
    try:
        calc.preview_images = clean_images(json.loads(form.get('preview_images_json', '[]')))
    except (json.JSONDecodeError, TypeError):
        calc.preview_images = []

    calc.filament_type = _text(form.get('filament_type'), 50) or 'PLA'
    calc.filament_name = _text(form.get('filament_name'), 200)
    calc.spool_price = _float(form.get('spool_price'), 0)
    calc.spool_weight = _float(form.get('spool_weight'), 1000)
    calc.markup_percent = _float(form.get('markup_percent'), 0)

    calc.electricity_enabled = form.get('electricity_enabled') == 'on'
    calc.power_consumption = _float(form.get('power_consumption'), 0)
    calc.energy_cost_per_kwh = _float(form.get('energy_cost_per_kwh'), 0.30)

    calc.labor_enabled = form.get('labor_enabled') == 'on'
    calc.prep_time_minutes = _float(form.get('prep_time_minutes'), 0)
    calc.prep_cost_per_hour = _float(form.get('prep_cost_per_hour'), 15)
    calc.postprocessing_time_minutes = _float(form.get('postprocessing_time_minutes'), 0)
    calc.postprocessing_cost_per_hour = _float(form.get('postprocessing_cost_per_hour'), 15)

    calc.machine_enabled = form.get('machine_enabled') == 'on'
    calc.machine_purchase_price = _float(form.get('machine_purchase_price'), 0)
    calc.machine_return_years = _float(form.get('machine_return_years'), 2)
    calc.machine_daily_hours = _float(form.get('machine_daily_hours'), 6)
    calc.machine_repair_percent = _float(form.get('machine_repair_percent'), 5)

    try:
        calc.filaments = clean_filaments(json.loads(form.get('filaments_json', '[]')))
    except (json.JSONDecodeError, TypeError):
        calc.filaments = []

    try:
        calc.other_costs = clean_other_costs(json.loads(form.get('other_costs_json', '[]')))
    except (json.JSONDecodeError, TypeError):
        calc.other_costs = []

    calc.vat_percent = _float(form.get('vat_percent'), 19)

    override_val = form.get('final_price_override', '').strip()
    calc.final_price_override = _float(override_val, None) if override_val else None

    _recalculate(calc)
    calc.updated_at = datetime.now(timezone.utc)
    db.session.commit()

    # Link printer file after we have calc.id
    pf_id = form.get('printer_file_id')
    if pf_id and pf_id.isdigit() and is_new:
        pf = PrinterFile.query.get(int(pf_id))
        if pf:
            pf.processed = True
            pf.calculation_id = calc.id
            db.session.commit()

    return calc


def _profile_id(value):
    """Druckerprofil-ID aus Formular/JSON – nur wenn das Profil existiert."""
    try:
        pid = int(value)
    except (TypeError, ValueError):
        return None
    return pid if db.session.get(PrinterProfile, pid) else None


def _apply_calc_json(calc, data):
    calc.job_name = _text(data.get('job_name'), 200)
    calc.printer_profile_id = _profile_id(data.get('printer_profile_id'))
    calc.printing_time_hours = int(_float(data.get('printing_time_hours'), 0))
    calc.printing_time_minutes = int(_float(data.get('printing_time_minutes'), 0))
    calc.filament_weight_grams = _float(data.get('filament_weight_grams'), 0)
    calc.preview_image = clean_image(data.get('preview_image'))
    if 'preview_images' in data:
        calc.preview_images = clean_images(data.get('preview_images'))
    if 'filaments' in data:
        calc.filaments = clean_filaments(data.get('filaments'))

    calc.filament_type = _text(data.get('filament_type'), 50) or 'PLA'
    calc.filament_name = _text(data.get('filament_name'), 200)
    calc.spool_price = _float(data.get('spool_price'), 0)
    calc.spool_weight = _float(data.get('spool_weight'), 1000)
    calc.markup_percent = _float(data.get('markup_percent'), 0)

    calc.electricity_enabled = bool(data.get('electricity_enabled'))
    calc.power_consumption = _float(data.get('power_consumption'), 0)
    calc.energy_cost_per_kwh = _float(data.get('energy_cost_per_kwh'), 0.30)

    calc.labor_enabled = bool(data.get('labor_enabled'))
    calc.prep_time_minutes = _float(data.get('prep_time_minutes'), 0)
    calc.prep_cost_per_hour = _float(data.get('prep_cost_per_hour'), 15)
    calc.postprocessing_time_minutes = _float(data.get('postprocessing_time_minutes'), 0)
    calc.postprocessing_cost_per_hour = _float(data.get('postprocessing_cost_per_hour'), 15)

    calc.machine_enabled = bool(data.get('machine_enabled'))
    calc.machine_purchase_price = _float(data.get('machine_purchase_price'), 0)
    calc.machine_return_years = _float(data.get('machine_return_years'), 2)
    calc.machine_daily_hours = _float(data.get('machine_daily_hours'), 6)
    calc.machine_repair_percent = _float(data.get('machine_repair_percent'), 5)

    calc.other_costs = clean_other_costs(data.get('other_costs', []))
    calc.vat_percent = _float(data.get('vat_percent'), 19)
    override = data.get('final_price_override')
    calc.final_price_override = None if override in (None, '') or isinstance(override, bool) else _float(override, None)

    _recalculate(calc)
    calc.updated_at = datetime.now(timezone.utc)


def _calc_to_dict(calc):
    return {
        'id': calc.id,
        'uuid': calc.uuid,
        'job_name': calc.job_name,
        'printer_profile_id': calc.printer_profile_id,
        'printing_time_hours': calc.printing_time_hours,
        'printing_time_minutes': calc.printing_time_minutes,
        'filament_weight_grams': calc.filament_weight_grams,
        'preview_image': calc.preview_image,
        'preview_images': calc.preview_images or [],
        'filament_type': calc.filament_type,
        'filament_name': calc.filament_name,
        'spool_price': calc.spool_price,
        'spool_weight': calc.spool_weight,
        'markup_percent': calc.markup_percent,
        'filament_cost': calc.filament_cost,
        'electricity_enabled': calc.electricity_enabled,
        'power_consumption': calc.power_consumption,
        'energy_cost_per_kwh': calc.energy_cost_per_kwh,
        'electricity_cost': calc.electricity_cost,
        'labor_enabled': calc.labor_enabled,
        'prep_time_minutes': calc.prep_time_minutes,
        'prep_cost_per_hour': calc.prep_cost_per_hour,
        'postprocessing_time_minutes': calc.postprocessing_time_minutes,
        'postprocessing_cost_per_hour': calc.postprocessing_cost_per_hour,
        'labor_cost': calc.labor_cost,
        'machine_enabled': calc.machine_enabled,
        'machine_purchase_price': calc.machine_purchase_price,
        'machine_return_years': calc.machine_return_years,
        'machine_daily_hours': calc.machine_daily_hours,
        'machine_repair_percent': calc.machine_repair_percent,
        'machine_cost': calc.machine_cost,
        'filaments': calc.filaments or [],
        'other_costs': calc.other_costs or [],
        'vat_percent': calc.vat_percent,
        'total_price': calc.total_price,
        'final_price_override': calc.final_price_override,
        'status': calc.status,
        'created_at': calc.created_at.isoformat() if calc.created_at else None,
        'updated_at': calc.updated_at.isoformat() if calc.updated_at else None,
    }


# ── Init ─────────────────────────────────────────────────────────────────

from utils.migrations import init_database  # noqa: E402

# Schema anlegen/migrieren. Schlägt das fehl, bricht der Start ab (kein stilles Weiterlaufen).
init_database(app, db)

# Hintergrund-Worker (FTP-Sync, später MQTT). Läuft systemweit nur einmal (Dateisperre).
# ftp_worker.py setzt PCC_WORKER_MODE=standalone und startet den Worker selbst,
# CLI-Werkzeuge (manage_users.py) setzen PCC_WORKER_MODE=off.
if os.environ.get('PCC_WORKER_MODE', 'auto') == 'auto':
    from utils.worker import start_worker_thread
    start_worker_thread(app, process_name='web')

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5002)
