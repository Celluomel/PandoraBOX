# Repository agent guidance

For work on the Lumina cognitive harness audit, follow [`docs/COGNITIVE_HARNESS_AUDIT_METHOD.md`](docs/COGNITIVE_HARNESS_AUDIT_METHOD.md) as the standing procedure. The method applies across turns and restarts: retain the audit objective, maintain its evidence and status, and do not treat a small code change or a restart as completion.

Before changing files, inspect the current Git state and the latest audit report entry. Preserve unrelated and untracked user data. Keep audit fixes scoped, trace each defect to its cause, and record what is locally verified versus what is verified in a live Lumina process.

## Runtime access on this Windows host

Never start Lumina from a restricted/sandboxed shell, and never infer that Lumina is down because a sandboxed request to `127.0.0.1` timed out or could not enumerate a listener. For every live check, process inspection, stop, or start, invoke the repository control script directly through the host-authorized command context (`exec_command` with `sandbox_permissions: require_escalated`). Use `scripts/restart_lumina_audit.ps1 -CheckOnly` first for read-only identity/status checks, and use `scripts/restart_lumina_audit.ps1` for a controlled audit-mode restart. Do not probe localhost from the ordinary restricted command context first. If host authorization is unavailable or rejected, leave Lumina untouched, continue static/local work, and report the host check as blocked rather than claiming the service is down. After any restart, verify the returned PID, audit flag, loaded revision, `/status`, and `/next/` through the same host-authorized script.
