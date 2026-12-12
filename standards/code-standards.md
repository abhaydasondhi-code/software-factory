# Coding standards

Defaults until kickoff. Replace them with the standards announced at 10:00.

- Follow the existing code style, folder layout and libraries in the target repo. Don't add a framework when the repo already has one.
- Small functions with clear names. No dead code, no commented-out code, no TODOs left behind.
- Every new behaviour gets a test next to the existing tests, using the repo's test framework.
- Validate all external input. Return proper HTTP status codes and a consistent error shape.
- Read config and secrets from environment variables, and document each one in `.env.example`.
- Don't log tokens, secrets or personal data.
- Keep public APIs backward compatible unless the requirement says otherwise.
