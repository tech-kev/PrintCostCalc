-- Sehr alte Datenbank (vor den ALTER-TABLE-Ergänzungen): prüft Migration 1.
-- Nur Dummy-Daten.
BEGIN TRANSACTION;
CREATE TABLE user (id INTEGER NOT NULL, username VARCHAR(80) NOT NULL, password_hash VARCHAR(256) NOT NULL, is_admin BOOLEAN, created_at DATETIME, PRIMARY KEY (id), UNIQUE (username));
INSERT INTO "user" VALUES(1,'admin','scrypt:dummy-hash',1,'2025-01-01 10:00:00');
CREATE TABLE settings (id INTEGER NOT NULL, spoolman_url VARCHAR(256), default_markup INTEGER, default_vat FLOAT, currency VARCHAR(10), default_prep_cost_per_hour FLOAT, default_postprocessing_cost_per_hour FLOAT, PRIMARY KEY (id));
INSERT INTO "settings" VALUES(1,'',25,19.0,'€',15.0,15.0);
CREATE TABLE printer_profile (id INTEGER NOT NULL, name VARCHAR(120) NOT NULL, is_default BOOLEAN, purchase_price FLOAT, investment_return_years FLOAT, daily_usage_hours FLOAT, repair_cost_percent FLOAT, power_consumption FLOAT, energy_cost_per_kwh FLOAT, PRIMARY KEY (id));
INSERT INTO "printer_profile" VALUES(1,'Alt-Drucker',1,500.0,2.0,6.0,5.0,100.0,0.3);
CREATE TABLE calculation (id INTEGER NOT NULL, uuid VARCHAR(36), user_id INTEGER NOT NULL, created_at DATETIME, updated_at DATETIME, job_name VARCHAR(200), printer_profile_id INTEGER, printing_time_hours INTEGER, printing_time_minutes INTEGER, filament_weight_grams FLOAT, preview_image TEXT, filament_type VARCHAR(50), filament_name VARCHAR(200), spool_price FLOAT, spool_weight FLOAT, markup_percent FLOAT, filament_cost FLOAT, electricity_enabled BOOLEAN, power_consumption FLOAT, energy_cost_per_kwh FLOAT, electricity_cost FLOAT, labor_enabled BOOLEAN, prep_time_minutes FLOAT, prep_cost_per_hour FLOAT, postprocessing_time_minutes FLOAT, postprocessing_cost_per_hour FLOAT, labor_cost FLOAT, machine_enabled BOOLEAN, machine_purchase_price FLOAT, machine_return_years FLOAT, machine_daily_hours FLOAT, machine_repair_percent FLOAT, machine_cost FLOAT, other_costs JSON, vat_percent FLOAT, total_price FLOAT, final_price_override FLOAT, PRIMARY KEY (id), UNIQUE (uuid), FOREIGN KEY(user_id) REFERENCES user (id), FOREIGN KEY(printer_profile_id) REFERENCES printer_profile (id));
INSERT INTO "calculation" VALUES(1,'11111111-2222-3333-4444-555555555555',1,'2025-01-02 10:00:00','2025-01-02 10:00:00','Alte Kalkulation',1,2,30,50.0,NULL,'PLA','',20.0,1000.0,20.0,1.2,0,0.0,0.3,0.0,0,0.0,15.0,0.0,15.0,0.0,0,0.0,2.0,6.0,5.0,0.0,'[]',19.0,1.43,NULL);
CREATE TABLE printer_file (id INTEGER NOT NULL, filename VARCHAR(500) NOT NULL, first_seen_at DATETIME, processed BOOLEAN, calculation_id INTEGER, file_size INTEGER, PRIMARY KEY (id), UNIQUE (filename), FOREIGN KEY(calculation_id) REFERENCES calculation (id));
INSERT INTO "printer_file" VALUES(1,'/1+2_alt.gcode.3mf','2025-01-03 10:00:00',0,NULL,12345);
COMMIT;
