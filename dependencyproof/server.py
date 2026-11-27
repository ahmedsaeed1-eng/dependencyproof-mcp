"""Official local stdio MCP server."""

from typing import Any, Literal
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from .core import review

mcp = FastMCP(
    "dependencyproof-mcp",
    instructions="Check only supplied dependency declarations, import text and caller evidence. Do not infer registry availability or validate APIs. No file, network or command operations.",
)
READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
)


@mcp.tool(annotations=READ_ONLY, structured_output=True)
def verify_dependencies(
    manifest: str,
    format: Literal["package.json", "requirements.txt", "pyproject.toml"],
    imports: str = "",
    metadata: list[dict[str, Any]] | None = None,
    claims: list[dict[str, Any]] | None = None,
    local_modules: list[str] | None = None,
) -> dict[str, Any]:
    """Compare explicit declarations and import statements against supplied metadata and claims; unresolved evidence remains unknown."""
    return review(manifest, format, imports, metadata, claims, local_modules)


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
