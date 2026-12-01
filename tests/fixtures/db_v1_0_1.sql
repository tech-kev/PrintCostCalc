BEGIN TRANSACTION;
CREATE TABLE calculation (
	id INTEGER NOT NULL, 
	uuid VARCHAR(36), 
	user_id INTEGER NOT NULL, 
	created_at DATETIME, 
	updated_at DATETIME, 
	job_name VARCHAR(200), 
	printer_profile_id INTEGER, 
	printing_time_hours INTEGER, 
	printing_time_minutes INTEGER, 
	filament_weight_grams FLOAT, 
	preview_image TEXT, 
	preview_images JSON, 
	filament_type VARCHAR(50), 
	filament_name VARCHAR(200), 
	spool_price FLOAT, 
	spool_weight FLOAT, 
	markup_percent FLOAT, 
	filament_cost FLOAT, 
	electricity_enabled BOOLEAN, 
	power_consumption FLOAT, 
	energy_cost_per_kwh FLOAT, 
	electricity_cost FLOAT, 
	labor_enabled BOOLEAN, 
	prep_time_minutes FLOAT, 
	prep_cost_per_hour FLOAT, 
	postprocessing_time_minutes FLOAT, 
	postprocessing_cost_per_hour FLOAT, 
	labor_cost FLOAT, 
	machine_enabled BOOLEAN, 
	machine_purchase_price FLOAT, 
	machine_return_years FLOAT, 
	machine_daily_hours FLOAT, 
	machine_repair_percent FLOAT, 
	machine_cost FLOAT, 
	filaments JSON, 
	other_costs JSON, 
	vat_percent FLOAT, 
	total_price FLOAT, 
	final_price_override FLOAT, 
	status VARCHAR(20) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (uuid), 
	FOREIGN KEY(user_id) REFERENCES user (id), 
	FOREIGN KEY(printer_profile_id) REFERENCES printer_profile (id)
);
INSERT INTO "calculation" VALUES(1,'e0cd5e0f-a646-4733-94e3-04a9bfbbf2e8',1,'2026-12-01 22:55:19.462821','2026-12-01 22:55:19.462827','Benchy',1,1,20,14.5,NULL,'[]','PLA','',0.0,1000.0,20.0,0.0,0,0.0,0.3,0.0,0,0.0,15.0,0.0,15.0,0.0,0,0.0,2.0,6.0,5.0,0.0,'[{"name": "PLA Rot", "spool_price": 20, "spool_weight": 1000, "grams_used": 14.5, "filament_type": "PLA", "location": "11"}]','[]',19.0,3.5,NULL,'confirmed');
INSERT INTO "calculation" VALUES(2,'2925d514-5bbe-4c73-a7b5-7fe67f901a8c',1,'2026-12-01 22:55:19.464423','2026-12-01 22:55:19.464426','Multicolor Fuchs',NULL,5,0,120.0,NULL,'[]','PLA','',0.0,1000.0,20.0,0.0,0,0.0,0.3,0.0,0,0.0,15.0,0.0,15.0,0.0,0,0.0,2.0,6.0,5.0,0.0,'[{"name": "PLA Orange", "spool_price": 22, "spool_weight": 1000, "grams_used": 80, "filament_type": "PLA", "location": "11"}, {"name": "PLA Wei\u00df", "spool_price": 22, "spool_weight": 1000, "grams_used": 30, "filament_type": "PLA", "location": "1"}, {"name": "PLA Schwarz", "spool_price": 22, "spool_weight": 1000, "grams_used": 10, "filament_type": "PLA", "location": "49"}]','[{"name": "Magnete", "cost": 1.2}]',19.0,12.9,NULL,'confirmed');
CREATE TABLE printer_file (
	id INTEGER NOT NULL, 
	filename VARCHAR(500) NOT NULL, 
	first_seen_at DATETIME, 
	processed BOOLEAN, 
	calculation_id INTEGER, 
	file_size INTEGER, 
	modified_at DATETIME, 
	preview_image TEXT, 
	preview_images JSON, 
	printing_time_hours INTEGER, 
	printing_time_minutes INTEGER, 
	filament_weight_grams FLOAT, 
	filament_type VARCHAR(50), 
	PRIMARY KEY (id), 
	UNIQUE (filename), 
	FOREIGN KEY(calculation_id) REFERENCES calculation (id)
);
INSERT INTO "printer_file" VALUES(1,'/11+1+49_fuchs.gcode.3mf','2026-12-01 22:55:20.038321',1,2,NULL,NULL,NULL,'[]',5,0,120.0,'PLA');
INSERT INTO "printer_file" VALUES(2,'/benchy.gcode.3mf','2026-12-01 22:55:20.039442',0,NULL,NULL,NULL,NULL,'[]',1,20,14.5,'PLA');
CREATE TABLE printer_profile (
	id INTEGER NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	is_default BOOLEAN, 
	purchase_price FLOAT, 
	investment_return_years FLOAT, 
	daily_usage_hours FLOAT, 
	repair_cost_percent FLOAT, 
	power_consumption FLOAT, 
	energy_cost_per_kwh FLOAT, 
	PRIMARY KEY (id)
);
INSERT INTO "printer_profile" VALUES(1,'Testdrucker P1S',1,799.0,2.0,6.0,5.0,120.0,0.3);
CREATE TABLE settings (
	id INTEGER NOT NULL, 
	spoolman_url VARCHAR(256), 
	default_markup INTEGER, 
	default_vat FLOAT, 
	currency VARCHAR(10), 
	default_prep_cost_per_hour FLOAT, 
	default_postprocessing_cost_per_hour FLOAT, 
	api_key VARCHAR(64), 
	slicer_default_user_id INTEGER, 
	ftp_host VARCHAR(256), 
	ftp_access_code VARCHAR(256), 
	ftp_sync_enabled BOOLEAN, 
	PRIMARY KEY (id), 
	FOREIGN KEY(slicer_default_user_id) REFERENCES user (id)
);
INSERT INTO "settings" VALUES(1,'http://spoolman.invalid:7912',20,19.0,'€',15.0,15.0,'',NULL,'192.0.2.10','DUMMYCODE',0);
CREATE TABLE user (
	id INTEGER NOT NULL, 
	username VARCHAR(80) NOT NULL, 
	password_hash VARCHAR(256) NOT NULL, 
	is_admin BOOLEAN, 
	created_at DATETIME, 
	PRIMARY KEY (id), 
	UNIQUE (username)
);
INSERT INTO "user" VALUES(1,'admin','scrypt:32768:8:1$V6zWz85scRSz9icy$257166b7139180b7e1007dbd06a0626f2b66193977a3e297bc354dc75e90f11aca5e1d8662a15d57ffca2474423780a5c5333b7e03e07b2d6b3e9fa52ef633a8',1,'2026-12-01 22:55:18.477804');
COMMIT;
