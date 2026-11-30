# Contributing

Keep changes focused and preserve existing app and companion behavior.

Before opening a change:

1. Describe the user-visible behavior or defect and the smallest intended fix.
2. Add or update a regression test for the changed behavior.
3. Run the relevant Android unit tests or companion tests. For UI or workflow changes, also verify the affected flow on an emulator when available.
4. Summarize the checks that ran and call out anything not verified.

Never commit user media, model weights, generated results, pairing tokens, API keys, signing credentials, local databases, machine-specific configuration, or APKs. Do not paste credentials into issues or pull requests. Keep private clips and screenshots out of bug reports unless they have been reviewed and explicitly cleared for sharing.
