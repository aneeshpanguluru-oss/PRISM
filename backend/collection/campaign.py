"""Explicit, sequential controlled-collection campaign coordination."""
import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from backend.collection.profiles import COLLECTION_PROFILES
from backend.telemetry.labels import canonicalize_label
from backend.telemetry.persistence import SQLiteObservationStore

MAX_ROUNDS = 10
MINIMUM_INTERVAL_SECONDS = 30
MAX_DIAGNOSTIC_LINES = 100

_SENSITIVE_PATTERNS = (
    re.compile(r"(?i)(postgres(?:ql)?://)([^\s@:/]+):([^\s@]+)@"),
    re.compile(r"(?i)(password|token|secret|api[_-]?key)\s*[=:]\s*([^\s]+)"),
)

def _sanitize_diagnostics(value):
    """Keep bounded runner diagnostics without persisting secrets or DSNs."""
    if not value: return []
    lines = str(value).splitlines()[-MAX_DIAGNOSTIC_LINES:]
    sanitized = []
    for line in lines:
        line = _SENSITIVE_PATTERNS[0].sub(r"\1***:***@", line)
        line = _SENSITIVE_PATTERNS[1].sub(r"\1=***", line)
        sanitized.append(line[:2000])
    return sanitized

@dataclass
class Campaign:
    campaign_id: str
    scenario: str
    session_ids: list[str]
    rounds_per_session: int
    rounds: dict[str, dict] = field(default_factory=dict)

    def path_key(self, session_id, round_index): return f"{session_id}:{round_index}"

class CampaignStore:
    def __init__(self, directory): self.directory = Path(directory)
    def save(self, campaign):
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{campaign.campaign_id}.json"
        path.write_text(json.dumps(campaign.__dict__, indent=2, sort_keys=True), encoding="utf-8")
        return path
    def load(self, campaign_id):
        raw = json.loads((self.directory / f"{campaign_id}.json").read_text(encoding="utf-8"))
        return Campaign(**raw)

class CampaignRunner:
    """Sequential campaign runner with an opt-in session-scoped Docker harness.

    The legacy per-round script remains the default fallback.  The optimized
    harness owns one disposable Compose environment per collection session.
    """
    def __init__(self, store, script_path, execute=subprocess.run, sleeper=time.sleep, clock=time.monotonic, session_script=None):
        self.store, self.script_path, self.execute, self.sleeper, self.clock = store, Path(script_path), execute, sleeper, clock
        self.session_script = Path(session_script) if session_script else None
    def create(self, scenario, sessions, rounds_per_session):
        if scenario not in COLLECTION_PROFILES: raise ValueError("Unknown controlled scenario")
        if not 1 <= rounds_per_session <= MAX_ROUNDS: raise ValueError("rounds_per_session must be 1 through 10")
        if sessions < 1: raise ValueError("sessions must be positive")
        campaign = Campaign(str(uuid4()), scenario, [str(uuid4()) for _ in range(sessions)], rounds_per_session)
        self.store.save(campaign); return campaign
    def resume(self, campaign, *, stop_on_failure=False):
        if self.session_script:
            return self._resume_session_scoped(campaign, stop_on_failure=stop_on_failure)
        for session_id in campaign.session_ids:
            last_started = None
            for index in range(1, campaign.rounds_per_session + 1):
                key = campaign.path_key(session_id, index)
                if campaign.rounds.get(key, {}).get("status") == "completed": continue
                if last_started is not None:
                    elapsed = self.clock() - last_started
                    if elapsed < MINIMUM_INTERVAL_SECONDS: self.sleeper(MINIMUM_INTERVAL_SECONDS - elapsed)
                campaign.rounds[key] = {"status": "running", "started_at": datetime.now(timezone.utc).isoformat()}; self.store.save(campaign)
                result = self.execute(["powershell", "-ExecutionPolicy", "Bypass", "-File", str(self.script_path), "-Scenario", campaign.scenario, "-SessionId", session_id, "-RoundIndex", str(index)], capture_output=True, text=True)
                last_started = self.clock()
                state = {"status": "completed" if result.returncode == 0 else "failed", "return_code": result.returncode, "finished_at": datetime.now(timezone.utc).isoformat()}
                if result.returncode != 0:
                    stdout, stderr = _sanitize_diagnostics(getattr(result, "stdout", "")), _sanitize_diagnostics(getattr(result, "stderr", ""))
                    state.update({"stdout_tail": stdout, "stderr_tail": stderr, "failure_stage": self._failure_stage(stdout, stderr)})
                campaign.rounds[key] = state
                self.store.save(campaign)
                if stop_on_failure and result.returncode != 0:
                    return campaign
        return campaign

    def prepare_images(self):
        """Build images once before a unified workflow; no containers are started."""
        if not self.session_script:
            return None
        result = self._session_command("BuildImages")
        if result.returncode:
            raise RuntimeError("Controlled experiment image preparation failed")
        return result

    def _session_command(self, action, *, scenario=None, session_id=None, round_index=None):
        command = ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(self.session_script), "-Action", action]
        if scenario is not None: command.extend(["-Scenario", scenario])
        if session_id is not None: command.extend(["-SessionId", session_id])
        if round_index is not None: command.extend(["-RoundIndex", str(round_index)])
        return self.execute(command, capture_output=True, text=True)

    def _resume_session_scoped(self, campaign, *, stop_on_failure):
        for session_id in campaign.session_ids:
            remaining = [index for index in range(1, campaign.rounds_per_session + 1)
                         if campaign.rounds.get(campaign.path_key(session_id, index), {}).get("status") != "completed"]
            if not remaining:
                continue
            try:
                started = self._session_command("StartSession", scenario=campaign.scenario, session_id=session_id)
                if started.returncode:
                    self._record_failure(campaign, session_id, remaining[0], started)
                    return campaign
                last_finished = None
                for index in remaining:
                    if last_finished is not None:
                        elapsed = self.clock() - last_finished
                        if elapsed < MINIMUM_INTERVAL_SECONDS:
                            self.sleeper(MINIMUM_INTERVAL_SECONDS - elapsed)
                    key = campaign.path_key(session_id, index)
                    campaign.rounds[key] = {"status": "running", "started_at": datetime.now(timezone.utc).isoformat()}
                    self.store.save(campaign)
                    result = self._session_command("RunRound", scenario=campaign.scenario, session_id=session_id, round_index=index)
                    last_finished = self.clock()
                    if result.returncode:
                        self._record_failure(campaign, session_id, index, result)
                        if stop_on_failure:
                            return campaign
                    else:
                        campaign.rounds[key] = {"status": "completed", "return_code": 0, "finished_at": datetime.now(timezone.utc).isoformat()}
                        self.store.save(campaign)
            finally:
                # Always discard the session's network, workers, and database volume.
                self._session_command("StopSession", scenario=campaign.scenario, session_id=session_id)
        return campaign

    def _record_failure(self, campaign, session_id, index, result):
        key = campaign.path_key(session_id, index)
        stdout = _sanitize_diagnostics(getattr(result, "stdout", ""))
        stderr = _sanitize_diagnostics(getattr(result, "stderr", ""))
        campaign.rounds[key] = {"status": "failed", "return_code": result.returncode,
                                "finished_at": datetime.now(timezone.utc).isoformat(),
                                "stdout_tail": stdout, "stderr_tail": stderr,
                                "failure_stage": self._failure_stage(stdout, stderr)}
        self.store.save(campaign)

    @staticmethod
    def _failure_stage(stdout, stderr):
        combined = "\n".join([*stdout, *stderr]).lower()
        if "build" in combined and ("failed" in combined or "error" in combined): return "image_build"
        if "unhealthy" in combined or "dependency failed" in combined: return "service_readiness"
        if "validation failed" in combined: return "independent_validation"
        if "telemetry" in combined or "sqlite" in combined: return "telemetry_persistence"
        if "down" in combined and "error" in combined: return "cleanup"
        return "unknown"

def progress_report(database_path, campaign=None, export_manifest=None):
    observations = SQLiteObservationStore(database_path).list_observations()
    verified = [o for o in observations if o["investigation_source"] == "controlled_experiment" and o.get("verified_incident_label") and o.get("label_source") != "unverified"]
    labels, sessions = {}, {}
    for observation in verified:
        label = canonicalize_label(observation["verified_incident_label"], collector_profile=observation.get("collector_profile"))
        if not label: continue
        labels[label.value] = labels.get(label.value, 0) + 1
        sessions.setdefault(label.value, set()).add(observation.get("collection_session_id"))
    report = {"verified_observations": sum(labels.values()), "per_class": labels, "independent_sessions_per_class": {key: len(value) for key, value in sessions.items()}, "remaining_to_target": {key: max(0, 200 - labels.get(key, 0)) for key in ("healthy","dns_failure","network_failure","http_failure","application_latency","db_lock_contention")}}
    if campaign: report["campaign_rounds"] = campaign.rounds
    if export_manifest and Path(export_manifest).exists(): report["dataset_export"] = json.loads(Path(export_manifest).read_text(encoding="utf-8"))
    return report
