# Security Policy

## Supported versions

Only the latest release on [PyPI](https://pypi.org/project/opencode-unlimited/) receives security fixes.

| Version | Supported |
|---|---|
| 0.1.x | Yes |

## Reporting a vulnerability

Please **do not** open a public issue for security problems.

Report privately through GitHub: [Report a vulnerability](https://github.com/mithun50/opencode-unlimited/security/advisories/new). If you can't use GitHub, email **mithungowda.b7411@gmail.com** with the subject `opencode-unlimited security`.

Include:

- the affected version (`ocu version`) and OS
- what an attacker can do, and the steps or a proof of concept to reproduce it
- any suggested fix

You can expect an acknowledgement within 7 days and an assessment within 14 days. Once a fix is released, we will credit you in the advisory unless you prefer otherwise.

## Scope

In scope:

- the local proxy (`ZenProxy`): request parsing, CONNECT tunnelling, header handling
- the Tor installer: download verification, archive extraction, Windows PATH editing
- the dashboard API, config and account files written by `ocu`

Out of scope: vulnerabilities in Tor, Cloudflare WARP, OpenCode, or other third-party software. Report those upstream.

## Security notes for users

- The proxy and dashboard bind to `127.0.0.1` only. Don't expose them on a network interface: the proxy has no authentication.
- `ocu` does not decrypt HTTPS. TLS runs end-to-end between your client and the server.
- The Tor installer checks the bundle's SHA-256 against `sha256sums-signed-build.txt` from `dist.torproject.org` over HTTPS. That detects corrupted downloads but is not GPG signature verification. If you need protection against a compromised mirror, verify the `.asc` signature yourself or install Tor from your OS package manager.
- `ocu accounts add` stores tokens in plain text in `accounts.json` in the config directory. Protect that directory like any credentials file.
