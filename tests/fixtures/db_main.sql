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
INSERT INTO "calculation" VALUES(1,'50efd27b-e049-45f0-857f-4f6f6e1950fc',1,'2026-12-01 22:55:44.765585','2026-12-01 22:55:44.765589','Benchy',1,1,20,14.5,NULL,'[]','PLA','',0.0,1000.0,20.0,0.0,0,0.0,0.3,0.0,0,0.0,15.0,0.0,15.0,0.0,0,0.0,2.0,6.0,5.0,0.0,'[{"name": "PLA Rot", "spool_price": 20, "spool_weight": 1000, "grams_used": 14.5, "filament_type": "PLA", "location": "11"}]','[]',19.0,3.5,NULL,'confirmed');
INSERT INTO "calculation" VALUES(2,'9b1c08c5-9962-4875-a840-b48cfa008c58',1,'2026-12-01 22:55:44.767159','2026-12-01 22:55:44.767161','Multicolor Fuchs',NULL,5,0,120.0,NULL,'[]','PLA','',0.0,1000.0,20.0,0.0,0,0.0,0.3,0.0,0,0.0,15.0,0.0,15.0,0.0,0,0.0,2.0,6.0,5.0,0.0,'[{"name": "PLA Orange", "spool_price": 22, "spool_weight": 1000, "grams_used": 80, "filament_type": "PLA", "location": "11"}, {"name": "PLA Wei\u00df", "spool_price": 22, "spool_weight": 1000, "grams_used": 30, "filament_type": "PLA", "location": "1"}, {"name": "PLA Schwarz", "spool_price": 22, "spool_weight": 1000, "grams_used": 10, "filament_type": "PLA", "location": "49"}]','[{"name": "Magnete", "cost": 1.2}]',19.0,12.9,NULL,'confirmed');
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
INSERT INTO "printer_file" VALUES(1,'/11+1+49_fuchs.gcode.3mf','2026-12-01 22:55:45.327441',1,2,NULL,NULL,NULL,'[]',5,0,120.0,'PLA');
INSERT INTO "printer_file" VALUES(2,'/benchy.gcode.3mf','2026-12-01 22:55:45.328379',0,NULL,NULL,NULL,NULL,'[]',1,20,14.5,'PLA');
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
INSERT INTO "user" VALUES(1,'admin','scrypt:32768:8:1$Jpi5pIrfRZA3QQOk$09bc4534522c7e5f1dc56b94439f02dd94f315dda214854d8c1a275ee1e759791d5826cf2e8cf281d7e429bfb1d5feb74a75ce6755ef1f7ed1b83d4229865888',1,'2026-12-01 22:55:44.112035');
COMMIT;
