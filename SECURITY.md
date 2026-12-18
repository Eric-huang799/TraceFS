# Security Policy

## Supported versions

The current authoritative build is v1.1.5beta. The previous v1.1.4 release is kept for rollback; security fixes target the current build.

## Reporting a vulnerability

Please do not open a public issue for a vulnerability. Use the repository's private
[GitHub Security Advisory](https://github.com/Eric-huang799/TraceFS/security/advisories/new)
form and include a minimal reproduction, affected version, and expected impact.

This is a local desktop and command-line tool. It does not run a network service,
but MCP servers and the visual worker can read directories explicitly authorized by
the user. Reports about path escaping, unauthorized snapshot writes, model/runtime
download integrity, and unsafe archive recovery are especially welcome.

## Scope

- Archive and restore correctness, including object integrity and snapshot metadata.
- Directory authorization boundaries for MCP, Skill, and the Agent executable.
- The right-click snapshot helper and its hidden worker.
- Visual environment and model verification.
- Build and release artifacts in the portable and source ZIPs.

Third-party models and Python/Rust dependencies should also be reported to their
upstream projects when the issue originates there.
