# Security Policy

## Reporting vulnerabilities and privacy incidents

Do not open a public issue containing a suspected vulnerability, exposed credential, private infrastructure detail or personal information. Use GitHub private vulnerability reporting when enabled. Otherwise, arrange a private contact channel with the repository owner before disclosing details. Include only the minimum necessary reproduction information.

## Credentials and personal information

- Inject real credentials at deployment time using environment variables or an appropriate secret manager. Do not commit .env files, private keys, production configuration, database dumps, raw logs or customer data.
- Use GitHub noreply commit email when protecting personal identity; check repository-level Git configuration before committing.
- Use synthetic test data, anonymized screenshots and examples. Remove personal metadata (such as Word authors and image EXIF/GPS), personal identifiers and private endpoints before publishing attachments.
- Review GitHub Actions logs, screenshots, test reports and release artifacts before making them public. Never print raw credentials or private customer data.
- Review secret-scan findings privately. Only allowlist individually verified false positives using precise fingerprints; do not suppress whole rules or directories to hide actual secrets.
- If an actual credential is exposed, revoke or rotate it immediately. Removing the current file is insufficient because history, forks, caches and previously published artifacts may retain data.
- Do not rewrite shared Git history without an explicit migration plan and authorization.

## Scope

A passing automated scan is not proof of the absence of secrets or personal data. Manual review of binary attachments, runtime configuration and published artifacts remains necessary.
