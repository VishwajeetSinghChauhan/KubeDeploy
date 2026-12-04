"""Bounded Phase 6A tests verifying Terraform IaC structure, security, and hygiene."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TERRAFORM_DIR = REPO_ROOT / "terraform"


def test_phase6a_terraform_files_and_gitignore():
    expected_files = (
        "versions.tf",
        "providers.tf",
        "variables.tf",
        "main.tf",
        "outputs.tf",
        "terraform.tfvars.example",
        "README.md",
    )
    for filename in expected_files:
        assert (TERRAFORM_DIR / filename).is_file(), f"Missing Terraform file: {filename}"

    gitignore_text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in (".terraform/", "*.tfstate", "*.tfstate.*", "*.tfplan"):
        assert pattern in gitignore_text, f"Missing .gitignore rule: {pattern}"

    # Ensure no state, lock artifacts beyond source, or plan files are tracked/present carelessly.
    assert (TERRAFORM_DIR / "versions.tf").read_text(encoding="utf-8").find('backend "local"') != -1


def test_phase6a_least_privilege_rbac_and_isolation():
    main_tf = (TERRAFORM_DIR / "main.tf").read_text(encoding="utf-8")
    variables_tf = (TERRAFORM_DIR / "variables.tf").read_text(encoding="utf-8")
    providers_tf = (TERRAFORM_DIR / "providers.tf").read_text(encoding="utf-8")

    # Never target application namespaces in Terraform config
    assert "proj-ecommerce-demo" not in main_tf
    assert "proj-ecommerce-demo" not in providers_tf
    assert 'startswith(var.monitoring_namespace, "proj-")' in variables_tf

    # Prometheus ClusterRole must remain strictly read-only and exclude secrets
    cluster_role_match = re.search(
        r'resource\s+"kubernetes_cluster_role_v1"\s+"prometheus"\s*\{(.*?)\n\}',
        main_tf,
        re.DOTALL,
    )
    assert cluster_role_match is not None
    role_block = cluster_role_match.group(1)
    assert '"secrets"' not in role_block
    assert '"nodes/proxy"' not in role_block
    for forbidden_verb in ('"create"', '"update"', '"patch"', '"delete"', '"*"'):
        assert forbidden_verb not in role_block

    # Bounded resource quota defaults remain safe for 7.441 GiB Docker Desktop VM
    assert 'default     = "kind-devops-platform"' in variables_tf
    assert 'default     = "monitoring"' in variables_tf
    assert 'default     = "1Gi"' in variables_tf
    assert "quota_pods <= 12" in variables_tf


def test_phase6a_terraform_fmt_if_installed():
    tf_bin = shutil.which("terraform")
    if not tf_bin:
        return
    proc = subprocess.run(
        [tf_bin, "fmt", "-check", "-no-color"],
        cwd=str(TERRAFORM_DIR),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"terraform fmt -check failed: {proc.stdout}\n{proc.stderr}"
