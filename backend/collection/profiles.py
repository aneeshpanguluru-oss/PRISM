"""Named, non-executing collection profiles for controlled experiments."""


COLLECTION_PROFILES = {
    "baseline",
    "dns_failure",
    "network_failure",
    "http_failure",
    "high_latency",
    "db_lock_contention",
}

NETWORK_COLLECTORS = ("dns", "ping", "http")
DATABASE_COLLECTOR = "database"
