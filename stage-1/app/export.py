import hashlib
import json
from app.domain import DomainError


EXPORT_VERSION = "exposure-stage-1-1"


def export_state(domain):
    return domain.export_state()


def import_state(domain, data):
    if not isinstance(data, dict):
        raise DomainError(422, "validation_failed", "invalid import format")
    if data.get("_version") != EXPORT_VERSION:
        raise DomainError(422, "validation_failed", "unknown or incompatible format")
    domain.import_state(data)
