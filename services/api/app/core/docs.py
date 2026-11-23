"""Interactive API reference at ``/docs``.

Rendered by Scalar in place of FastAPI's bundled Swagger UI: a searchable sidebar, a
request client and generated code samples, all driven by the same ``/openapi.json``.

The script is pinned to one release and checked against its hash, because this page runs on
the API's origin and handles bearer tokens. To upgrade, change the version and recompute the
hash::

    curl -sL <SCALAR_SCRIPT_URL> | openssl dgst -sha384 -binary | openssl base64 -A
"""

import html
import json

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

SCALAR_VERSION = "1.78.1"
SCALAR_SCRIPT_URL = (
    f"https://cdn.jsdelivr.net/npm/@scalar/api-reference@{SCALAR_VERSION}"
    "/dist/browser/standalone.js"
)
SCALAR_SCRIPT_INTEGRITY = "sha384-HVpqul+lojb2wwVK554SYr5rD2XqgJZqkYKGl4MyZarBSg+rHR9F0x1LVgzgj7JZ"

_PAGE = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>{title}</title>
  </head>
  <body>
    <div id="app"></div>
    <script src="{script_url}" integrity="{integrity}" crossorigin="anonymous"></script>
    <script>
      Scalar.createApiReference("#app", {config});
    </script>
  </body>
</html>
"""


def register_docs(app: FastAPI, path: str = "/docs") -> None:
    config = {
        "url": app.openapi_url,
        "layout": "modern",
        "theme": "default",
        "defaultHttpClient": {"targetKey": "shell", "clientKey": "curl"},
        "authentication": {"preferredSecurityScheme": "HTTPBearer"},
        # Nothing on this page should leave the machine: no usage reporting, no hosted
        # assistant, and no toolbar offering to share or deploy the document.
        "telemetry": False,
        "agent": {"disabled": True},
        "showDeveloperTools": "never",
    }
    page = _PAGE.format(
        title=html.escape(f"{app.title} reference"),
        script_url=SCALAR_SCRIPT_URL,
        integrity=SCALAR_SCRIPT_INTEGRITY,
        # "</" would end the script element early if it ever appeared in a value.
        config=json.dumps(config).replace("</", "<\\/"),
    )

    @app.get(path, include_in_schema=False)
    async def docs() -> HTMLResponse:
        return HTMLResponse(page)
