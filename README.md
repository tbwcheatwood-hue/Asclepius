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
