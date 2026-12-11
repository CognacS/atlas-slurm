# Monitoring sessions

`sinfo`, unit-wide `squeue` observations and job statistics use authenticated
monitoring data. Core SDK tokens are not Grafana credentials. Reuse the normal
[login workflow](../guides/authentication.md); do not export cookies manually.

## Identity and renewal

Atlas compares the authenticated Core username with Grafana's authenticated
login and pins the Grafana user ID. It does not infer identity from an unverified
JWT or similar-looking names. Different service identifiers need an authorized
identity mapping; there is no bypass flag.

Saved sessions are scoped to account, Core endpoint, SDK profile and monitoring
origin. The client handles supported cookie rotation under a session lock and
performs bounded renewal. Server maximum/inactivity lifetimes are not assumed.
A persistent 401/403 is reported as session/access rejection; a 403 can reflect
revoked permissions rather than expiry. Network errors remain errors.

## Browser and transport

A new interactive login uses an isolated, temporary Chromium context. Passwords
and MFA are entered by the user. Browser/identity-provider state is discarded;
only the necessary Grafana session is retained in the chosen credential store.
Noninteractive commands never initiate a browser login.

The deployed Grafana cookie can lack the Secure flag. Atlas restricts requests to
the expected HTTPS origin and protects its HTTP-client copy. That mitigates the
CLI transport path; it does not change server cookie configuration. Other cookie
scope, identity and expiry checks still apply.

Local and host sessions remain independent. A host session is stored in its
private in-memory agent, outside the shared workspace and backups. Losing the
host can require another local login to establish its monitoring session.

## Reusing monitoring in development

Use the packaged `monitoring_session(core, interactive=...)` manager for new
monitoring commands. Keep credential reads and rotation there, and interactive
prompts at the CLI boundary. Core, builds, storage and ordinary submission use
the SDK independently of monitoring.

See [sinfo](commands/sinfo.md), [statistics](commands/sstat.md) and
[security](security.md). Upstream references: [Grafana sessions](https://grafana.com/docs/grafana/latest/setup-grafana/configure-access/configure-authentication/)
and [keyring/headless setup](https://keyring.readthedocs.io/en/stable/).
