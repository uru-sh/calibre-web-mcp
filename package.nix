# calibre-web-mcp: the server, with its whole test suite in checkPhase —
# config, the HTML/JSON parsers on pages shaped like Calibre-Web-Automated's,
# the HTTP session (both auth modes, CSRF, login backoff), every tool against
# a mocked Calibre-Web, and the MCP layer through the SDK's own client.
{
  lib,
  python3Packages,
}:

python3Packages.buildPythonApplication {
  pname = "calibre-web-mcp";
  version = "0.3.0";
  pyproject = true;

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml
      ./README.md
      ./src
      ./tests
    ];
  };

  build-system = [ python3Packages.setuptools ];

  dependencies = with python3Packages; [
    beautifulsoup4
    httpx
    jsonschema
    mcp
    starlette
    uvicorn
  ];

  nativeCheckInputs = [
    python3Packages.pytestCheckHook
    python3Packages.respx
  ];

  pytestFlags = [
    "-p"
    "no:cacheprovider"
  ];

  pythonImportsCheck = [ "calibre_web_mcp" ];

  meta = {
    description = "MCP server for Calibre-Web: search the library, read status, shelves, send to e-reader";
    homepage = "https://github.com/daedalus-sh/calibre-web-mcp";
    license = lib.licenses.mit;
    mainProgram = "calibre-web-mcp";
    platforms = lib.platforms.linux;
  };
}
