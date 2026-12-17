# Security policy

Report security issues privately. Never open a public issue or post a proof of concept in Discussions. We support the current main branch. Use only a trusted single-user machine. There is no supported public network deployment in this release.

On GitHub, open **Security → Report a vulnerability**. If the option is unavailable, ask the maintainers for a private reporting channel without disclosing the vulnerability. Do not attach real credentials, unredacted logs, project files or personal data. Include the commit, platform, affected component and a minimal reproduction using synthetic data.

Keep `.data/`, `.data-dev/` and backups private. The local service allows access from the same machine. Do not expose the port through a proxy or tunnel. Connecting a provider or granting an agent a token is a separate decision with data and cost implications. If a secret leaks, revoke it at the issuer immediately before cleaning history.
