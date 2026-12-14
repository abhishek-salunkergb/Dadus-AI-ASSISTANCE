"""Standards-compliant Model Context Protocol (MCP) server for DADUS.
Exposes approved DADUS desktop tools via MCP JSON-RPC 2.0 over stdio and programmatic interfaces.
"""
import sys
from pathlib import Path

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import json
import logging
from typing import Dict, Any, Optional, List
from app.tools.registry import tool_registry

logger = logging.getLogger("DADUS.MCP")

MCP_SERVER_NAME = "dadus-mcp-server"
MCP_SERVER_VERSION = "1.0.0"
MCP_PROTOCOL_VERSION = "2024-11-05"

class MCPServer:
    """Model Context Protocol (MCP) server exposing DADUS tools."""

    def __init__(self):
        self.server_name = MCP_SERVER_NAME
        self.version = MCP_SERVER_VERSION
        self.protocol_version = MCP_PROTOCOL_VERSION

    def handle_request(
        self,
        request_data: Dict[str, Any],
        authenticated_device_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Process a JSON-RPC 2.0 MCP request and return response."""
        req_id = request_data.get("id")
        method = request_data.get("method", "")
        params = request_data.get("params", {})

        logger.debug(f"MCP Received method '{method}' (id: {req_id})")

        # 1. Initialize
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": self.protocol_version,
                    "capabilities": {
                        "tools": {"listChanged": False}
                    },
                    "serverInfo": {
                        "name": self.server_name,
                        "version": self.version
                    }
                }
            }

        # 2. Ping
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        # 3. List Tools (delegated to central ToolRegistry with device, runtime-state & optional domain/query filtering)
        if method == "tools/list":
            list_params = params if isinstance(params, dict) else {}
            query_hint = list_params.get("query") or list_params.get("intent")
            domain_hint = list_params.get("domain")
            max_tools_hint = list_params.get("max_tools")
            if isinstance(max_tools_hint, bool) or not isinstance(max_tools_hint, int):
                max_tools_hint = None
            effective_device_id = authenticated_device_id or "host_windows_pc"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": tool_registry.get_mcp_tools(
                        device_id=effective_device_id,
                        query=str(query_hint) if query_hint else None,
                        domain=str(domain_hint) if domain_hint else None,
                        max_tools=max_tools_hint,
                        respect_runtime_state=True,
                    )
                },
            }

        # 4. Call Tool
        if method == "tools/call":
            if not isinstance(params, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Invalid 'params' object for tools/call"}
                }
            tool_name = params.get("name")
            tool_args = params.get("arguments", {})

            if not tool_name or not isinstance(tool_name, str):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Missing 'name' in tool call parameters"}
                }
            if not isinstance(tool_args, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "'arguments' must be a JSON object"}
                }

            session_id = str(params.get("session_id") or "mcp_session")
            idem_key = params.get("idempotency_key") or params.get("idempotencyKey")
            # Derive device identity strictly from authenticated transport context, never untrusted params
            effective_device_id = authenticated_device_id or "host_windows_pc"

            # Enforces DADUS permission, validation, capability, and confirmation policy (never bypassed by callers)
            res = tool_registry.execute_tool(
                name=tool_name,
                arguments=tool_args,
                user_input=f"[MCP Call: {tool_name}]",
                bypass_confirmation=False,
                session_id=session_id,
                device_id=effective_device_id,
                idempotency_key=str(idem_key) if idem_key else None,
            )

            exec_status = res.execution_status.value if hasattr(res.execution_status, "value") else str(res.execution_status)
            content = [{
                "type": "text",
                "text": res.message or (res.error if res.error else "")
            }]
            if res.data:
                content.append({
                    "type": "text",
                    "text": json.dumps(res.data)
                })

            result_payload: Dict[str, Any] = {
                "content": content,
                "isError": (not res.success) and not bool(res.needs_clarification) or bool(res.confirmation_required),
                "executionStatus": exec_status,
            }
            if res.confirmation_required:
                result_payload["confirmationRequired"] = True
                result_payload["confirmationId"] = res.confirmation_id
            if res.needs_clarification:
                result_payload["needsClarification"] = True
                result_payload["clarificationType"] = res.clarification_type
                result_payload["options"] = res.options or []

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": result_payload,
            }

        # Unknown method
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: '{method}'"}
        }

    def run_stdio(self) -> None:
        """Run MCP JSON-RPC server listening on standard input/output."""
        logger.info("Starting DADUS MCP server on stdio...")
        for line in sys.stdin:
            line_str = line.strip()
            if not line_str:
                continue
            try:
                req = json.loads(line_str)
                resp = self.handle_request(req)
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
            except json.JSONDecodeError as ex:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {str(ex)}"}
                }
                sys.stdout.write(json.dumps(err_resp) + "\n")
                sys.stdout.flush()

mcp_server = MCPServer()

if __name__ == "__main__":
    mcp_server.run_stdio()
