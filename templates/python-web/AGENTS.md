# Project conventions (read before changing code)

- Python 3.9+ standard library ONLY. No pip packages. No new dependencies.
- The web server is `app/server.py`. Add pages and JSON endpoints in `route()`; keep `route()` a pure function so tests can call it.
- Put logic in its own module under `app/` (for example `app/weather.py`) with small pure functions.
- Calls to outside services use `urllib.request` with a 10 s timeout, and wrap failures in a clear error message. Free APIs that need no key are preferred (for weather: Open-Meteo, https://api.open-meteo.com/v1/forecast and https://geocoding-api.open-meteo.com/v1/search).
- Tests: `unittest` in `tests/test_*.py`. Tests must NEVER use the network: mock `urllib.request.urlopen` with `unittest.mock.patch` and a fake response.
- HTML is plain, accessible markup with a little inline CSS and vanilla JavaScript; the page calls the app's own `/api/...` endpoints with `fetch`.
- Run the app: `python3 -m app.server [port]` (keep `main()` reading the port from argv). . Run the tests: `python3 -m unittest discover -s tests -t .`
