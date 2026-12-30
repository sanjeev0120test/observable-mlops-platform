# Security Policy

## Supported versions

Only the `main` branch receives security fixes.

## Reporting a vulnerability

Do **not** open a public issue for security problems. Use GitHub's
[private vulnerability reporting](https://github.com/sanjeev0120test/observable-mlops-platform/security/advisories/new)
instead. Include:

- affected component (service, workflow, policy, manifest) and commit SHA
- reproduction steps or proof of concept
- impact assessment (confidentiality / integrity / availability)

You will get an acknowledgement within 3 business days and a remediation plan within 10.
Please give us a reasonable window to ship a fix before any public disclosure.

## Scope

This policy covers the platform source in this repository: FastAPI services under
`services/`, Airflow DAGs, policy bundles, Kubernetes / Compose / Terraform
manifests, and GitHub Actions workflows. Third-party cloud accounts, DagsHub,
and Hugging Face tokens are in scope only when a flaw in this repository exposes
or mishandles them.

Out of scope: social engineering, denial of service against public GitHub
infrastructure, and findings that require a compromised maintainer workstation
with no additional platform bug.

## Built-in controls

| Control | Where |
| --- | --- |
| Least-privilege `GITHUB_TOKEN` (`contents: read` by default) | every workflow in `.github/workflows/` |
| Fail-closed policy gates (OPA / Rego v1) | `aiops/policies/opa/`, workflows `00`, `08`, `27` |
| Admission control (Kyverno: no privileged pods, required labels) | `aiops/policies/kyverno/` |
| Runtime threat detection (Falco custom rules) | `aiops/falco/custom_rules.yml` |
| SBOM (Syft), vulnerability scan (Grype, Trivy) | workflows `security.yml`, `13-security-policy.yml` |
| Secret scanning before commit (gitleaks, detect-private-key) | `.pre-commit-config.yaml` |
| Non-root containers with healthchecks | `services/*/Dockerfile` |
| Automated dependency updates + vulnerability alerts | `.github/dependabot.yml` |
| Path allowlisting for drift current datasets | `services/drift-monitor/src/main.py` |
| Airflow trigger skipped unless a password is configured | `services/drift-monitor/src/main.py` |

## Service hardening

- Drift monitor `POST /api/v1/check-drift` resolves `current_dataset` under the
  repository `data/` directory or the parent of `REFERENCE_DATA_PATH`. Paths that
  escape that root are rejected. Report filenames accept `model_name` values
  matching `[A-Za-z0-9._-]+` only, then the resolved report path must stay
  under the report output directory.
- Drift monitor does not ship a silent Airflow `admin` password. Set
  `AIRFLOW_PASSWORD` in the environment. The lab default is used only when
  `AIRFLOW_PASSWORD` is unset **and** `DRIFT_MONITOR_ALLOW_INSECURE_DEFAULTS=1`.
  Local Compose sets `AIRFLOW_USER` / `AIRFLOW_PASSWORD` on the drift-monitor
  service so demos keep working.
- Self-healing remediation is fail-closed when OPA is unreachable.
- Containers run as UID 10001. CI starts changed services with a read-only root
  filesystem.
- The EKS API endpoint in `infra/terraform/aws-eks` is private by default.
  Public access needs an explicit CIDR list, and `/0` ranges are rejected.
- Trivy scans downloaded Terraform modules. `.trivyignore.yaml` holds one
  exception: the upstream EKS module's node egress rule (AWS-0104).

## CI/CD

- The `main` ruleset requires a pull request and `ci-ok`. Direct pushes to
  `main` are blocked.
- `ci.yml` is the required pull-request gate (`ci-ok`). Jobs install pinned
  dependency groups from `uv.lock` with `uv sync --frozen`.
- Third-party Actions are pinned to full commit SHAs
  (`tests/unit/test_repo_contracts.py`).
- Workflows default to `contents: read`. Auto-merge never checks out pull-request
  code and ignores fork and draft PRs.
- Do not add `pull_request_target` workflows that execute untrusted PR code.

## Secrets

Never commit credentials. `.env` is git-ignored; copy `.env.example` and replace every
`CHANGE_ME` value. CI secrets (`DAGSHUB_TOKEN`, `HF_TOKEN`) live in GitHub Actions secrets.
Rotate any credential that may have been exposed, including values that appeared in
logs, reports, or chat.

Lab Compose stacks still use well-known local passwords (`admin`, `platform`) so
the demo can start without a vault. Those values are for isolated local networks
only and must be replaced before any shared or production deployment.

## Dependencies

Python dependencies are declared in `pyproject.toml` groups and locked in
`uv.lock`. After a lockfile change, CI must install with `--frozen`. Dependabot
opens weekly grouped updates; majors stay open for review.

Known note (2026-12-29): `uv.lock` still resolves transitive `pillow==13.0.0`
(via matplotlib, pulled by mlflow and prophet).
[GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)
/ CVE-2026-137940 lists Pillow through 13.0.0 as affected (ImageMath integer
divide/modulo can raise a hardware exception on crafted mode-`I` images). PyPI
and GitHub releases currently publish no newer patched Pillow, so the lockfile
was left unchanged rather than downgrading or pinning an unpublished version.
First-party code does not import Pillow, ImageMath, or matplotlib. Dependabot
alert #32 stays open because GitHub's advisory still lists no patched version,
so security updates cannot open the bump yet. `.github/workflows/pillow-patch.yml`
checks PyPI daily and opens a lockfile pull request as soon as Pillow 13.1.0 or
newer is published. That job then starts `ci.yml` and waits for it, because a
pull request opened with `GITHUB_TOKEN` does not start later workflows on its
own. Checks from a dispatched run do not satisfy the ruleset, so the job copies
the result to a `ci-ok` commit status on the tested commit. Auto-merge lands the
bump after `ci-ok`.

## Disclosure

We prefer coordinated disclosure through GitHub private advisories. Credit is
given in the advisory unless the reporter asks to remain anonymous.
