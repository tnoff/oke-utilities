"""Helpers shared by the OCI readers: auth, date coercion and grading."""

import os
from datetime import date, datetime

import oci

from ..config import SecretAgeConfig
from ..finding import Severity


def build_client(client_class):
    """Build an OCI client as a resource principal when the pod carries an rpst sidecar,
    otherwise from the ~/.oci/config profile."""
    if os.getenv("OCI_RESOURCE_PRINCIPAL_VERSION"):
        signer = oci.auth.signers.get_resource_principals_signer()
        return client_class({"region": signer.region}, signer=signer)
    return client_class(oci.config.from_file())


def grade(age_days: int, cfg: SecretAgeConfig) -> Severity:
    """Severity for an age against the configured warn/rotate thresholds."""
    if age_days >= cfg.rotate_days:
        return Severity.ROTATE
    if age_days >= cfg.warn_days:
        return Severity.WARN
    return Severity.OK


def to_date(time_created) -> date:
    """OCI SDK returns datetimes; coerce to date."""
    if isinstance(time_created, datetime):
        return time_created.date()
    if isinstance(time_created, str):
        return datetime.fromisoformat(time_created.replace("Z", "+00:00")).date()
    return date.today()
