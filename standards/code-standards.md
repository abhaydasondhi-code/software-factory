# Coding standards

Defaults until kickoff. Replace them with the standards announced at 10:00.

- Follow the existing code style, folder layout and libraries in the target repo. Don't add a framework when the repo already has one.
- Small functions with clear names. No dead code, no commented-out code, no TODOs left behind.
- Every new behaviour gets a test next to the existing tests, using the repo's test framework.
- Validate all external input. Return proper HTTP status codes and a consistent error shape.
- Read config and secrets from environment variables, and document each one in `.env.example`.
- Don't log tokens, secrets or personal data.

## Security (checked by the standards gate and the reviewer)

- Treat every input as hostile: request bodies, query strings, headers, file names, form fields.
- Put user text into pages safely: `textContent` or the framework's normal escaping, never `innerHTML` / `dangerouslySetInnerHTML` with data.
- Database access uses placeholders (`?`, `$1`, named parameters) or the ORM, never SQL built from strings.
- No `eval`, `exec`, `new Function`, or shell commands built from input.
- Check on the server who may do what; hiding a button is not access control.
- Errors returned to users say what went wrong, not stack traces, SQL or file paths.
- Keep public APIs backward compatible unless the requirement says otherwise.
