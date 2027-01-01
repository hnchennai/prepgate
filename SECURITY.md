# Security

PrepGate handles lender data, so a flaw that lets a raw value escape matters more than most bugs.

## Reporting a vulnerability

Please do not open a public issue.

Use GitHub's private vulnerability reporting: the **Security** tab of this repository, then **Report a vulnerability**. Say what you found, how to reproduce it with synthetic data, and what it exposes.

You will get a reply within 7 days. A fix and a public advisory follow once it is confirmed.

Never send real customer data, even to show a bug. Use the generator in `synth/`.

## What counts

Anything that breaks a rule in `CONSTITUTION.md` section 2, for example:

- A raw cell value in a log line, an error message, a JSON output, the evidence pack or a temporary file.
- A PII value the masking step should have caught but exported as written, in a class the engine claims to detect.
- A way to make the engine open a network connection or read a file outside its input, config and output folders.
- A way for another website or another machine to reach the web app or the engine, which listen on `127.0.0.1` only.
- A lineage log or manifest that can be changed without `verify-lineage` noticing, beyond the limit stated in `engine/README.md`.
- A crafted CSV or XLSX that exhausts memory past the stated guards or runs code.

The known limits in `engine/README.md` ("Limits" sections) are not new vulnerabilities, but a cheap fix for one is welcome.

## Supported versions

Only the latest release on `main` gets fixes while the project is at v0.x.
