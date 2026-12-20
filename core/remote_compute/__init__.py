"""Remote SSH compute host contracts & pure spec/credential helpers."""

from core.remote_compute.spec import (
    compute_host_credentials_from_secret,
    compute_host_spec_from_binding,
    format_compute_host_summary,
    remote_job_handle_from_record,
    resolve_remote_ssh_job_target,
)

__all__ = [
    "compute_host_credentials_from_secret",
    "compute_host_spec_from_binding",
    "format_compute_host_summary",
    "remote_job_handle_from_record",
    "resolve_remote_ssh_job_target",
]
