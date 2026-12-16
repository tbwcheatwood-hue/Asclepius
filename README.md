# JAWBS

JAWBS is a collection of independent projects. Each project has its own build and test commands.

See [AGENTS.md](AGENTS.md) for the maintained projects and how to build, run, and test them.

## tim-mcp-bridge

The local MCP bridge exposes workspace, git, test, runtime, documentation,
federation, and hardware tools over stdio, HTTP, and the IDE backend. See
[tim-mcp-bridge/README.md](tim-mcp-bridge/README.md) for setup, policy, and the
full tool list.

Browser tools load only local or mesh URLs. They block redirects and subresource
requests to public, metadata, and file origins before those requests run.

The bridge also ships dynamic tool discovery and sandboxed Code Mode, MCP
Tasks/Apps/Skills extensions, LSP navigation, a SQLite code graph, DAP live
debugging, local security scanners, isolated Wayland GUI automation, CDP/Blender
scripting, a knowledge graph, version-pinned docs and zero-dependency JSON
repair. Dynamic exposure is the default above 25 tools; set
`MCP_TOOL_EXPOSURE_MODE=full` to register every schema directly.
