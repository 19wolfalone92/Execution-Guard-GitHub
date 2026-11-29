CREATE TABLE gw_snapshot (id INTEGER PRIMARY KEY CHECK(id=1), digest TEXT NOT NULL, revision INTEGER NOT NULL);
--> statement-breakpoint
CREATE TABLE gw_rate (bucket INTEGER PRIMARY KEY, n INTEGER NOT NULL);
--> statement-breakpoint
CREATE TABLE gw_object (digest TEXT PRIMARY KEY, bytes INTEGER NOT NULL);
--> statement-breakpoint
CREATE TABLE gw_lease (id TEXT PRIMARY KEY, owner TEXT NOT NULL, expires INTEGER NOT NULL);
--> statement-breakpoint
CREATE TABLE gw_audit (id TEXT PRIMARY KEY, created INTEGER NOT NULL, owner TEXT NOT NULL, tool TEXT NOT NULL, outcome TEXT NOT NULL);
--> statement-breakpoint
CREATE INDEX gw_audit_created ON gw_audit(created);
