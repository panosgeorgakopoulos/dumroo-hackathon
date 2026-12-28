"""Simulated attacks on our own in-process network. Each goes through the front door."""

from collections.abc import Callable

from src.attacks import bad_work, fake_reviews, impersonation, residual_risk
from src.core.models import AttackReport
from src.network.network import VeriMeshNetwork

ATTACKS: dict[str, Callable[[VeriMeshNetwork], AttackReport]] = {
    "impersonation": impersonation.run,
    "fake-reviews": fake_reviews.run,
    "bad-work": bad_work.run,
    "residual-risk": residual_risk.run,
}
