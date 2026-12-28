"""Builds a network with its five resident agents."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from src.agents import code_pedagogue, curriculum_architect, sandbox_auditor
from src.agents.base import BaseAgent
from src.core.config import DEFAULT_DB_PATH, KEY_FOLDER
from src.core.exceptions import RegistrationError
from src.core.interfaces import Clock, KeyStoreAPI
from src.crypto.identity import KeyStore
from src.network.network import VeriMeshNetwork
from src.storage.db import Database


def residents(keystore: KeyStoreAPI, clock: Clock) -> list[tuple[BaseAgent, float]]:
    """The founding agents and their starting reputation."""
    architect = curriculum_architect.CurriculumArchitect(
        "curriculum-architect",
        "EduLab-Core",
        "Curriculum Architect",
        "Designs lessons, hires authors and auditors.",
        curriculum_architect.CAPABILITIES,
        curriculum_architect.SCOPE,
        keystore,
        clock=clock,
    )
    authors = [
        code_pedagogue.CodePedagogue(
            agent_id,
            owner,
            name,
            "Writes coding lessons with a tested reference solution.",
            code_pedagogue.CAPABILITIES,
            code_pedagogue.SCOPE,
            keystore,
            max_concurrent_tasks=slots,
            clock=clock,
        )
        for agent_id, owner, name, slots in (
            ("code-pedagogue", "OpenTutor-Collective", "Code Pedagogue", 1),
            ("code-pedagogue-beta", "CivicCode-Guild", "Code Pedagogue Beta", 2),
        )
    ]
    auditors = [
        sandbox_auditor.SandboxAuditor(
            agent_id,
            owner,
            name,
            "Audits reference code in a sandbox and signs a verdict.",
            sandbox_auditor.CAPABILITIES,
            sandbox_auditor.SCOPE,
            keystore,
            max_concurrent_tasks=2,
            clock=clock,
        )
        for agent_id, owner, name in (
            ("sandbox-auditor", "VeriGrade-Foundation", "Sandbox Auditor"),
            ("opentutor-qa", "OpenTutor-Collective", "OpenTutor QA"),
        )
    ]
    return list(zip([architect, *authors, *auditors], (75.0, 82.0, 64.0, 90.0, 78.0), strict=True))


def create_network(
    db_path: Path | str = DEFAULT_DB_PATH,
    key_dir: Path | None = None,
    clock: Clock = time.time,
    reset: bool = False,
) -> VeriMeshNetwork:
    if str(db_path) != ":memory:":
        db_path = Path(db_path)
        key_dir = Path(key_dir) if key_dir else db_path.parent / KEY_FOLDER / db_path.stem
        if reset:
            _erase(db_path, key_dir)
    database = Database(db_path)
    try:
        network = VeriMeshNetwork(database, KeyStore(key_dir), clock)
        for agent, reputation in residents(network.keystore, clock):
            network.join(agent, reputation)
    except RegistrationError as error:
        database.close()
        raise RegistrationError(f"{error}; reset the network to start over") from error
    return network


def _erase(db_path: Path, key_dir: Path) -> None:
    if db_path.exists() and db_path.stat().st_size and not _is_sqlite(db_path):
        raise RegistrationError(f"{db_path} is not a VeriMesh database; refusing to delete it")
    if _in_use(db_path):
        raise RegistrationError(
            f"{db_path} is open in another program, such as a running server; "
            "stop it first, or use another --db"
        )
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    KeyStore(key_dir).wipe()


def _in_use(path: Path) -> bool:
    """Leaving WAL mode needs the file to itself, so SQLite tells us if anyone has it open."""
    if not path.exists() or not path.stat().st_size:
        return False
    connection = sqlite3.connect(path, timeout=0)
    try:
        connection.execute("PRAGMA journal_mode=DELETE")
        return False
    except sqlite3.OperationalError as error:
        return "locked" in str(error)
    except sqlite3.DatabaseError:
        return False  # damaged: a reset is how you repair it
    finally:
        connection.close()


def _is_sqlite(path: Path) -> bool:
    with path.open("rb") as file:
        return file.read(16) == b"SQLite format 3\x00"
