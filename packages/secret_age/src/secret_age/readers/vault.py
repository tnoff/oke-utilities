"""OCI Vault reader: age of the runtime secrets (tnoff/terraform#341).

Each secret is reported by the `time_created` of its CURRENT version, i.e. when its value
last changed. Rotating one is a new secret version, so this is the real rotation time,
with no annotation or ledger to keep in step.

Metadata only: this lists secrets and their versions (`read secret-family`) and never
fetches a secret's content (that is `secret-bundles`, which this principal does not hold).

The vault's OCID is not configured. The runtime secrets are the secrets in the tenancy
root compartment carrying the freeform tag below (terraform-admin sets it); any other
secret is ignored.
"""

from datetime import datetime, timezone
from logging import getLogger

import oci

from ..config import SecretAgeConfig
from ..finding import Finding, Layer
from ._common import build_client, grade, to_date

logger = getLogger(__name__)

# Freeform tag terraform-admin puts on every runtime secret.
TAG_KEY = "Purpose"
TAG_VALUE = "runtime-secrets"


def _current_version(versions):
    """The version holding the live value: the one staged CURRENT, else the highest number."""
    current = [v for v in versions if "CURRENT" in (getattr(v, "stages", None) or [])]
    pool = current or versions
    return max(pool, key=lambda v: v.version_number) if pool else None


def read_findings(cfg: SecretAgeConfig) -> list[Finding]:
    """One finding per runtime secret in the vault."""
    if not cfg.oci_tenancy_ocid:
        logger.warning("OCI_TENANCY_OCID not set — skipping Vault reader")
        return []

    today = datetime.now(timezone.utc).date()
    vaults = build_client(oci.vault.VaultsClient)
    secrets = oci.pagination.list_call_get_all_results(
        vaults.list_secrets, compartment_id=cfg.oci_tenancy_ocid, lifecycle_state="ACTIVE"
    ).data

    findings: list[Finding] = []
    for secret in secrets:
        if (secret.freeform_tags or {}).get(TAG_KEY) != TAG_VALUE:
            continue
        versions = oci.pagination.list_call_get_all_results(
            vaults.list_secret_versions, secret_id=secret.id
        ).data
        version = _current_version(versions)
        if version is None:
            logger.warning("Vault secret %s has no versions — skipping", secret.secret_name)
            continue
        last = to_date(version.time_created)
        age = (today - last).days
        findings.append(Finding(
            layer=Layer.VAULT,
            identifier=f"vault secret {secret.secret_name}",
            last_rotated=last,
            age_days=age,
            severity=grade(age, cfg),
            # Rotation is writing a new version in terraform-admin; no CLI command, which
            # would rotate it outside terraform and cause drift.
            rotation_command="",
            notes=f"OCID: {secret.id}; version {version.version_number}",
        ))

    logger.info("Vault reader: %d findings", len(findings))
    return findings
