CREATE TABLE experiment_lock (
    id INTEGER PRIMARY KEY,
    marker INTEGER NOT NULL DEFAULT 0
);

INSERT INTO experiment_lock (id, marker) VALUES (1, 0);
