"""Tool permission matrix untuk mcp-hub (Phase 4).

Sanbox tool diizinkan per role; live MCP tetap di-gate oleh RBAC `can_use_live_mcp`
di gateway. Penegakan di sisi mcp-hub memakai role dari header X-Role.
"""

from __future__ import annotations

ALL_TOOLS = frozenset({
    "audit_github_repo", "list_repo_files", "search_repo_code", "read_repo_file",
    "audit_web_target", "probe_web_endpoint", "run_nuclei_scan", "validate_sql_schema",
    "inspect_catalog_metadata", "db_health_overview", "list_workspace_files",
    "list_containers", "get_container_logs", "run_security_audit", "search_knowledge_base",
})

TOOL_PERMISSIONS: dict[str, frozenset] = {
    "_all": ALL_TOOLS,
    "admin": ALL_TOOLS,
    "secops": frozenset({
        "audit_github_repo", "list_repo_files", "search_repo_code", "read_repo_file",
        "audit_web_target", "probe_web_endpoint", "run_nuclei_scan",
        "inspect_catalog_metadata", "list_workspace_files", "search_knowledge_base",
    }),
    "qa": frozenset({
        "audit_github_repo", "list_repo_files", "search_repo_code", "read_repo_file",
        "audit_web_target", "probe_web_endpoint", "run_nuclei_scan", "validate_sql_schema",
        "search_knowledge_base",
    }),
    "dba_ro": frozenset({
        "validate_sql_schema", "inspect_catalog_metadata", "db_health_overview",
    }),
    "viewer": frozenset({
        "inspect_catalog_metadata", "db_health_overview", "list_workspace_files",
    }),
}


def tool_allowed(role: str, tool_name: str) -> bool:
    if role == "admin":
        return True
    return (tool_name or "").strip() in TOOL_PERMISSIONS.get(role, frozenset())


def deny_message(tool_name: str, role: str) -> str:
    return (
        f"Tool `{tool_name}` tidak diizinkan untuk role `{role}` "
        f"(tool permission enforcement Phase 4)."
    )