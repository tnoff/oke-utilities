"""K8s Secret reader: list every Secret in the cluster, prefer the
`secret-age-tracker.tnoff/last-rotated` annotation over creationTimestamp.

Secrets reconciled by External Secrets Operator are skipped (the Vault reader ages them), as are
Secrets cert-manager or the Flux Operator owns and Secrets that opt out with the `secret-age-tracker.tnoff/skip` annotation.

Sentinel value `"unknown"` (set on every terraform-managed Secret as
the initial seed) means "no recorded rotation" — surfaced in the
report as a separate Severity.UNKNOWN bucket, never as age 0.

Requires `secrets [list]` cluster-wide; granted via a separate
ServiceAccount + ClusterRole in docker-apps so the existing scanner
SA doesn't inadvertently gain Secret read access.
"""

from datetime import date, datetime, timezone
from logging import getLogger

from kubernetes import client
from oke_scanner_core.k8s_auth import load_k8s_config

from ..config import SecretAgeConfig
from ..finding import Finding, Layer, Severity

logger = getLogger(__name__)

ANNOTATION_KEY = "secret-age-tracker.tnoff/last-rotated"
EXPIRES_ANNOTATION = "secret-age-tracker.tnoff/expires-at"
SENTINEL = "unknown"

# External Secrets Operator puts this label on every Secret it reconciles (including
# creationPolicy Merge, where it adopts an existing Secret). Such a Secret's value comes
# from the runtime vault, which the Vault reader ages by the secret's current version
# time, so its annotation (frozen at adoption) and creationTimestamp say nothing about
# rotation and reporting it here would duplicate the vault finding with a wrong age.
ESO_MANAGED_LABEL = "reconcile.external-secrets.io/managed"

# Secrets an operator owns and renews or manages itself, so creationTimestamp says nothing about
# rotation. cert-manager: leaf certificate Secrets carry the `fao` label, and its CA and ACME
# account keys carry `managed-by=cert-manager` (renewed on its schedule, or never rotated).
# Flux Operator: the entitlement Secret it creates for itself carries `managed-by=flux-operator`;
# there is nothing for us to rotate. (label, value) pairs, because `managed-by` appears twice.
OPERATOR_MANAGED_LABELS = (
    ("controller.cert-manager.io/fao", "true"),
    ("app.kubernetes.io/managed-by", "cert-manager"),
    ("app.kubernetes.io/managed-by", "flux-operator"),
)

# Opt-out for a Secret that holds no operator-rotated credential and that nothing renews
# (for example a long-lived self-signed webhook cert). Set it to "true" on the Secret.
SKIP_ANNOTATION = "secret-age-tracker.tnoff/skip"

# K8s system Secrets — service-account tokens, helm releases, sealed-secrets
# encryption keys — don't represent operator-rotated credentials and just
# add noise. Filter by type.
_SKIP_SECRET_TYPES = {
    "kubernetes.io/service-account-token",
    "helm.sh/release.v1",
    "bootstrap.kubernetes.io/token",
}


def _grade(age_days: int, cfg: SecretAgeConfig) -> Severity:
    if age_days >= cfg.rotate_days:
        return Severity.ROTATE
    if age_days >= cfg.warn_days:
        return Severity.WARN
    return Severity.OK


def _to_date(ts) -> date:
    if isinstance(ts, datetime):
        return ts.date()
    if isinstance(ts, str):
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).date()
    return date.today()


def _expiry_finding(s, annotations: dict, today: date, cfg: SecretAgeConfig) -> "Finding | None":
    """Build a days-to-expiry Finding for a Secret carrying the
    `secret-age-tracker.tnoff/expires-at` annotation.

    This is the *expiry* side of a credential, distinct from rotation age:
    some terraform-managed Secrets wrap a value with a hard,
    provider-enforced expiry (e.g. the Flux deploy token, which GitLab
    fails closed on — Flux stops reconciling once it lapses). terraform
    stamps the expiry as an annotation; we surface it here.

    Returns None when the annotation is absent, the sentinel, malformed,
    or the expiry is still further out than the warn window. age_days is
    days-until-expiry (negative once expired).
    """
    raw = annotations.get(EXPIRES_ANNOTATION)
    if not raw or raw == SENTINEL:
        return None
    try:
        expires = _to_date(raw)
    except ValueError:
        logger.warning(
            "K8s Secret %s/%s has malformed %s annotation %r — skipping expiry",
            s.metadata.namespace, s.metadata.name, EXPIRES_ANNOTATION, raw,
        )
        return None

    days_left = (expires - today).days
    if days_left > cfg.warn_days:
        return None  # not yet worth surfacing

    return Finding(
        layer=Layer.K8S_SECRET,
        identifier=f"{s.metadata.name} ({s.metadata.namespace}/) [expiry]",
        last_rotated=expires,
        age_days=days_left,
        severity=Severity.ROTATE if days_left <= 0 else Severity.WARN,
        rotation_command="See runbooks/secret-rotation.md (Cluster bootstrap: Flux)",
        notes=f"Provider-enforced expiry {expires.isoformat()} ({days_left} days from now)",
    )


def read_findings(cfg: SecretAgeConfig) -> list[Finding]:
    """Enumerate K8s Secrets and emit a Finding per non-system secret."""
    load_k8s_config()

    v1 = client.CoreV1Api()
    secrets = v1.list_secret_for_all_namespaces(watch=False).items
    logger.info("K8s reader: scanned %d secrets cluster-wide", len(secrets))

    today = datetime.now(timezone.utc).date()
    findings: list[Finding] = []

    for s in secrets:
        if s.type in _SKIP_SECRET_TYPES:
            continue

        annotations = s.metadata.annotations or {}
        annotated = annotations.get(ANNOTATION_KEY)

        # Expiry side is independent of rotation age and emitted in addition
        # to the rotation finding below — a Secret can be freshly rotated yet
        # still be approaching a hard provider-enforced expiry.
        expiry = _expiry_finding(s, annotations, today, cfg)
        if expiry is not None:
            findings.append(expiry)

        labels = s.metadata.labels or {}
        if labels.get(ESO_MANAGED_LABEL) == "true":
            continue  # aged by the Vault reader (see ESO_MANAGED_LABEL)
        if any(labels.get(k) == v for k, v in OPERATOR_MANAGED_LABELS):
            continue  # owned by an operator (see OPERATOR_MANAGED_LABELS)
        if annotations.get(SKIP_ANNOTATION) == "true":
            continue  # explicit opt-out (see SKIP_ANNOTATION)

        if annotated == SENTINEL:
            # Initial-seed sentinel — surface for the operator to fill in.
            findings.append(Finding(
                layer=Layer.K8S_SECRET,
                identifier=f"{s.metadata.name} ({s.metadata.namespace}/)",
                last_rotated=None,
                age_days=None,
                severity=Severity.UNKNOWN,
                rotation_command=(
                    "After next rotation, set annotation "
                    f"{ANNOTATION_KEY}=YYYY-MM-DD in terraform/apps/main.tf "
                    "and re-apply"
                ),
                notes="Annotation = 'unknown' (initial seed). Track rotation history forward from next rotation.",
            ))
            continue

        if annotated:
            try:
                last = _to_date(annotated)
            except ValueError:
                logger.warning(
                    "K8s Secret %s/%s has malformed annotation %r — skipping",
                    s.metadata.namespace, s.metadata.name, annotated,
                )
                continue
        else:
            # No annotation at all — fall back to creationTimestamp.
            # Note: this lies for terraform-managed Secrets where data
            # was updated in place without -replace. Annotated Secrets
            # are the trustworthy path.
            last = _to_date(s.metadata.creation_timestamp)

        age = (today - last).days
        findings.append(Finding(
            layer=Layer.K8S_SECRET,
            identifier=f"{s.metadata.name} ({s.metadata.namespace}/)",
            last_rotated=last,
            age_days=age,
            severity=_grade(age, cfg),
            rotation_command=(
                "terraform apply -replace=kubernetes_secret_v1.<resource>  # in terraform/apps/"
                if annotated else
                f"kubectl -n {s.metadata.namespace} annotate secret "
                f"{s.metadata.name} {ANNOTATION_KEY}=<YYYY-MM-DD>  # at least record next rotation"
            ),
            notes=f"Source: {'annotation' if annotated else 'creationTimestamp (unreliable)'}",
        ))

    return findings
