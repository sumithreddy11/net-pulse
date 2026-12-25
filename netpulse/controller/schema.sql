CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL,
    event_type TEXT,
    switch_id INTEGER,
    source_mac TEXT,
    destination_mac TEXT,
    input_port INTEGER,
    output_port INTEGER,
    priority INTEGER,
    sensor_ip TEXT,
    sensor_id TEXT,
    sensor_type TEXT,
    sensor_class TEXT,
    slice_name TEXT,
    normal_rate_kbps REAL,
    observed_rate_kbps REAL,
    anomaly INTEGER
);

CREATE TABLE IF NOT EXISTS flows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL,
    switch_id INTEGER,
    priority INTEGER,
    input_port INTEGER,
    source_mac TEXT,
    destination_mac TEXT,
    output_port INTEGER,
    packets INTEGER,
    bytes INTEGER,
    duration INTEGER,
    sensor_ip TEXT,
    sensor_id TEXT,
    sensor_type TEXT,
    sensor_class TEXT,
    slice_name TEXT,
    normal_rate_kbps REAL,
    observed_rate_kbps REAL,
    rate_sample_valid INTEGER,
    anomaly INTEGER
);
CREATE INDEX IF NOT EXISTS idx_flows_sensor ON flows(sensor_ip, switch_id, input_port, timestamp);

CREATE TABLE IF NOT EXISTS ports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL,
    switch_id INTEGER,
    port INTEGER,
    rx_packets INTEGER,
    tx_packets INTEGER,
    rx_bytes INTEGER,
    tx_bytes INTEGER,
    rx_drops INTEGER,
    tx_drops INTEGER
);

CREATE TABLE IF NOT EXISTS flow_lifecycle (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('FLOW_INSTALLED', 'FLOW_REMOVED')),
    switch_id INTEGER NOT NULL,
    sensor_ip TEXT,
    sensor_id TEXT,
    sensor_type TEXT,
    sensor_class TEXT,
    slice_name TEXT,
    source_mac TEXT,
    destination_mac TEXT,
    input_port INTEGER,
    output_port INTEGER,
    cookie INTEGER NOT NULL,
    priority INTEGER,
    idle_timeout INTEGER,
    hard_timeout INTEGER,
    removal_reason TEXT,
    duration_sec INTEGER,
    duration_nsec INTEGER,
    packet_count INTEGER,
    byte_count INTEGER,
    CHECK (event_type != 'FLOW_REMOVED' OR removal_reason IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_flow_lifecycle_cookie ON flow_lifecycle(cookie);
CREATE INDEX IF NOT EXISTS idx_flow_lifecycle_sensor_time ON flow_lifecycle(sensor_ip, timestamp);
CREATE INDEX IF NOT EXISTS idx_flow_lifecycle_switch_time ON flow_lifecycle(switch_id, timestamp);

CREATE TABLE IF NOT EXISTS sensor_mac_registry (
    sensor_id TEXT PRIMARY KEY,
    sensor_ip TEXT NOT NULL UNIQUE,
    mac_address TEXT NOT NULL UNIQUE,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    source TEXT
);
