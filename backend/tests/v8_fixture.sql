-- SQLite subset of the V8 schema and inputs for isolated unit tests.
CREATE TABLE IF NOT EXISTS v3_sessions (
 token_hash CHAR(64) PRIMARY KEY, persona VARCHAR(16) NOT NULL, expires_at VARCHAR(40) NOT NULL
);
CREATE TABLE IF NOT EXISTS v3_quotes (
 quote_id VARCHAR(48) PRIMARY KEY, project_id VARCHAR(80) NOT NULL, actor_id VARCHAR(48) NOT NULL,
 payload JSON NOT NULL
);
CREATE TABLE IF NOT EXISTS v3_proposals (
 proposal_id VARCHAR(48) NOT NULL, version INT NOT NULL, project_id VARCHAR(80) NOT NULL,
 actor_id VARCHAR(48) NOT NULL, quote_id VARCHAR(48) NOT NULL UNIQUE, report_id VARCHAR(160),
 created_at VARCHAR(40) NOT NULL, payload JSON NOT NULL, PRIMARY KEY (proposal_id,version),
 FOREIGN KEY (quote_id) REFERENCES v3_quotes(quote_id)
);
CREATE TABLE IF NOT EXISTS v3_intents (
 proposal_id VARCHAR(48) NOT NULL, version INT NOT NULL, customer_ref VARCHAR(48) NOT NULL,
 actor_id VARCHAR(48) NOT NULL, created_at VARCHAR(40) NOT NULL, PRIMARY KEY(proposal_id,version),
 FOREIGN KEY(proposal_id,version) REFERENCES v3_proposals(proposal_id,version)
);
CREATE TABLE IF NOT EXISTS v3_handoffs (
 handoff_id VARCHAR(48) PRIMARY KEY, proposal_id VARCHAR(48) NOT NULL, version INT NOT NULL,
 project_id VARCHAR(80) NOT NULL, actor_id VARCHAR(48) NOT NULL, channel_id VARCHAR(80) NOT NULL,
 created_at VARCHAR(40) NOT NULL, UNIQUE(proposal_id,version),
 FOREIGN KEY(proposal_id,version) REFERENCES v3_intents(proposal_id,version)
);
CREATE TABLE IF NOT EXISTS v3_core_receipts (
 receipt_id VARCHAR(48) PRIMARY KEY, handoff_id VARCHAR(48) NOT NULL, step_no INT NOT NULL,
 status VARCHAR(24) NOT NULL, created_at VARCHAR(40) NOT NULL, payload JSON NOT NULL,
 FOREIGN KEY(handoff_id) REFERENCES v3_handoffs(handoff_id)
);
CREATE TABLE IF NOT EXISTS v3_core_fixings (
 receipt_id VARCHAR(48) NOT NULL, ticker VARCHAR(16) NOT NULL, price_field VARCHAR(32) NOT NULL,
 fixing_date VARCHAR(10) NOT NULL, price DECIMAL(12,2) NOT NULL, PRIMARY KEY(receipt_id,fixing_date),
 FOREIGN KEY(receipt_id) REFERENCES v3_core_receipts(receipt_id)
);
CREATE TABLE IF NOT EXISTS v3_core_assessments (
 receipt_id VARCHAR(48) PRIMARY KEY, mean_price DECIMAL(12,4) NOT NULL,
 rule_amount DECIMAL(18,2) NOT NULL, assessed_amount DECIMAL(18,2) NOT NULL,
 assessment_reason VARCHAR(200) NOT NULL, FOREIGN KEY(receipt_id) REFERENCES v3_core_receipts(receipt_id)
);
CREATE TABLE IF NOT EXISTS v3_core_approvals (
 receipt_id VARCHAR(48) PRIMARY KEY, approved_amount DECIMAL(18,2) NOT NULL,
 FOREIGN KEY(receipt_id) REFERENCES v3_core_receipts(receipt_id)
);
CREATE TABLE IF NOT EXISTS v3_core_funds (
 fund_no VARCHAR(48) PRIMARY KEY, receipt_id VARCHAR(48) NOT NULL, amount DECIMAL(18,2) NOT NULL,
 FOREIGN KEY(receipt_id) REFERENCES v3_core_receipts(receipt_id)
);

-- Insurer inputs are independent of saved quotes and proposal snapshots.
CREATE TABLE IF NOT EXISTS v8_employees (
 employee_id VARCHAR(16) PRIMARY KEY, organization VARCHAR(100) NOT NULL,
 project_id VARCHAR(80) NOT NULL, actions JSON NOT NULL, enabled BOOLEAN NOT NULL
);
CREATE TABLE IF NOT EXISTS v8_portal (
 slot INT PRIMARY KEY, employee_id VARCHAR(16) NOT NULL,
 FOREIGN KEY(employee_id) REFERENCES v8_employees(employee_id)
);
CREATE TABLE IF NOT EXISTS v8_clock (
 project_id VARCHAR(80) PRIMARY KEY, business_at VARCHAR(40) NOT NULL
);
CREATE TABLE IF NOT EXISTS v8_bases (
 project_id VARCHAR(80) NOT NULL, basis_id VARCHAR(80) NOT NULL,
 receipt_id VARCHAR(80) NOT NULL, adopted_at VARCHAR(40) NOT NULL,
 expires_at VARCHAR(40) NOT NULL, enabled BOOLEAN NOT NULL, product JSON NOT NULL,
 PRIMARY KEY(project_id,basis_id), UNIQUE(project_id,receipt_id)
);
CREATE TABLE IF NOT EXISTS v8_rates (
 project_id VARCHAR(80) NOT NULL, basis_id VARCHAR(80) NOT NULL,
 premium_per_ton DECIMAL(12,2) CHECK (premium_per_ton >= 0),
 PRIMARY KEY(project_id,basis_id),
 FOREIGN KEY(project_id,basis_id) REFERENCES v8_bases(project_id,basis_id)
);
CREATE TABLE IF NOT EXISTS v8_customers (
 project_id VARCHAR(80) NOT NULL, customer_ref VARCHAR(48) NOT NULL,
 label VARCHAR(100) NOT NULL, enabled BOOLEAN NOT NULL, PRIMARY KEY(project_id,customer_ref)
);
CREATE TABLE IF NOT EXISTS v8_channels (
 project_id VARCHAR(80) PRIMARY KEY, channel_id VARCHAR(80) NOT NULL,
 delivery VARCHAR(24) NOT NULL CHECK (delivery IN ('redirect','accepted','timeout'))
);
CREATE TABLE IF NOT EXISTS v8_sales_requests (
 project_id VARCHAR(80) NOT NULL, actor_id VARCHAR(80) NOT NULL, request_id VARCHAR(80) NOT NULL,
 fingerprint CHAR(64) NOT NULL, response JSON NOT NULL, created_at VARCHAR(40) NOT NULL,
 PRIMARY KEY(project_id,actor_id,request_id)
);
CREATE TABLE IF NOT EXISTS v8_channel_dispatch (
 handoff_id VARCHAR(48) PRIMARY KEY, project_id VARCHAR(80) NOT NULL, channel_id VARCHAR(80) NOT NULL,
 status VARCHAR(32) NOT NULL, payload JSON NOT NULL, created_at VARCHAR(40) NOT NULL
);
CREATE TABLE IF NOT EXISTS v8_channel_conflicts (
 conflict_id CHAR(64) PRIMARY KEY, channel_id VARCHAR(80) NOT NULL, event_id VARCHAR(80) NOT NULL,
 handoff_id VARCHAR(48) NOT NULL, reason VARCHAR(200) NOT NULL, received_at VARCHAR(40) NOT NULL
);
CREATE TABLE IF NOT EXISTS v8_market_sources (
  instrument_id VARCHAR(64) PRIMARY KEY,
  ticker VARCHAR(30) NOT NULL,
  price_field VARCHAR(30) NOT NULL,
  as_of DATE NOT NULL,
  cutoff_at VARCHAR(40) NOT NULL,
  volatility DECIMAL(10,8) NOT NULL,
  fixing_dates JSON NOT NULL
);
INSERT OR IGNORE INTO v8_employees (employee_id,organization,project_id,actions,enabled) VALUES
('EMP-001','农业保险事业部','PRJ-001','["read","research","publish","sales","handoff","team","details"]',1),
('EMP-002','农业保险事业部','PRJ-001','["read","research"]',1),
('EMP-003','农业保险事业部','PRJ-001','["read","sales","handoff"]',1),
('EMP-004','区域业务部','PRJ-002','["read","sales","research"]',1);
INSERT OR IGNORE INTO v8_portal (slot,employee_id) VALUES (1,'EMP-001');
INSERT OR IGNORE INTO v8_clock (project_id,business_at) VALUES ('PRJ-001','2026-10-16T18:00:00+08:00');
INSERT OR IGNORE INTO v8_customers (project_id,customer_ref,label,enabled) VALUES
('PRJ-001','CRM-001','绥化丰禾种植合作社',1),
('PRJ-001','CRM-002','绥化秋实家庭农场',1),
('PRJ-002','CRM-003','松原禾田合作社',1);
INSERT OR IGNORE INTO v8_channels (project_id,channel_id,delivery) VALUES ('PRJ-001','CH-001','redirect');
INSERT OR IGNORE INTO v8_bases (project_id,basis_id,receipt_id,adopted_at,expires_at,enabled,product) VALUES
('PRJ-001','BASIS-2200','CAT-20261016-2200','2026-10-16T18:00:00+08:00','2026-10-19T00:00:00+08:00',1,
'{"name":"玉米价格保险","version":"C2701-2026.1","product_version":"C2701-2026.1","terms_version":"C2701-2026.1","ticker":"C2701","price_field":"settlePrice","instrument_id":"corn_c2701","as_of":"2026-10-16","sales_cutoff":"2026-10-19T00:00:00+08:00",
"fixing_dates":["2026-10-19","2026-10-20","2026-10-21","2026-10-22","2026-10-23"],"guarantee_price":2200,"premium_per_ton":25,"deductible_per_ton":0,"payout_cap_per_ton":600,"tons_options":[50,100],"regions":["黑龙江省·绥化市"],"sale_periods":["2026-10"],"formula":"min(max(保障价－五日结算均价－免赔额,0),每吨赔付上限)×保障吨数"}');
INSERT OR IGNORE INTO v8_bases (project_id,basis_id,receipt_id,adopted_at,expires_at,enabled,product) VALUES
('PRJ-001','BASIS-2250','CAT-20261016-2250','2026-10-16T18:00:00+08:00','2026-10-19T00:00:00+08:00',1,
'{"name":"玉米价格保险","version":"C2701-2026.1","product_version":"C2701-2026.1","terms_version":"C2701-2026.1","ticker":"C2701","price_field":"settlePrice","instrument_id":"corn_c2701","as_of":"2026-10-16","sales_cutoff":"2026-10-19T00:00:00+08:00",
"fixing_dates":["2026-10-19","2026-10-20","2026-10-21","2026-10-22","2026-10-23"],"guarantee_price":2250,"premium_per_ton":60,"deductible_per_ton":0,"payout_cap_per_ton":600,"tons_options":[50,100],"regions":["黑龙江省·绥化市"],"sale_periods":["2026-10"],"formula":"min(max(保障价－五日结算均价－免赔额,0),每吨赔付上限)×保障吨数"}');
INSERT OR IGNORE INTO v8_bases (project_id,basis_id,receipt_id,adopted_at,expires_at,enabled,product) VALUES
('PRJ-001','BASIS-2300','CAT-20261016-2300','2026-10-16T18:00:00+08:00','2026-10-19T00:00:00+08:00',1,
'{"name":"玉米价格保险","version":"C2701-2026.1","product_version":"C2701-2026.1","terms_version":"C2701-2026.1","ticker":"C2701","price_field":"settlePrice","instrument_id":"corn_c2701","as_of":"2026-10-16","sales_cutoff":"2026-10-19T00:00:00+08:00",
"fixing_dates":["2026-10-19","2026-10-20","2026-10-21","2026-10-22","2026-10-23"],"guarantee_price":2300,"premium_per_ton":80,"deductible_per_ton":0,"payout_cap_per_ton":600,"tons_options":[50,100],"regions":["黑龙江省·绥化市"],"sale_periods":["2026-10"],"formula":"min(max(保障价－五日结算均价－免赔额,0),每吨赔付上限)×保障吨数"}');
INSERT OR IGNORE INTO v8_rates (project_id,basis_id,premium_per_ton) VALUES
('PRJ-001','BASIS-2200',25),('PRJ-001','BASIS-2250',60),('PRJ-001','BASIS-2300',80);
INSERT OR IGNORE INTO v8_market_sources (instrument_id,ticker,price_field,as_of,cutoff_at,volatility,fixing_dates) VALUES
('corn_c2701','c2701','settlePrice','2026-10-16','2026-10-16T18:00:00+08:00',0.20,'["2026-10-19","2026-10-20","2026-10-21","2026-10-22","2026-10-23"]');
