# Security policy

## Reporting a vulnerability

Please report security issues privately to the repository owner through GitHub's private vulnerability reporting or another private channel. Do not open a public issue containing an exploit, credential, pairing token, private media, or personal data.

If a credential is exposed, revoke or rotate it immediately. Removing it in a later commit does not remove it from Git history.

## Sensitive data

Do not commit API keys, pairing tokens, signing keys, passwords, local databases, user media, model weights, or generated results. The repository ignore rules are a safety net, not a substitute for reviewing staged files before pushing.
