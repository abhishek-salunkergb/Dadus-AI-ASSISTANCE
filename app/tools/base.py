"""Base tool classes and result structures for DADUS."""
from abc import ABC, abstractmethod
from enum import Enum
from typing import Type, Any, Optional, Dict, List
from pydantic import BaseModel, Field, model_validator
from app.security.permissions import PermissionLevel


class ExecutionStatus(str, Enum):
    """Standardized truthful execution lifecycle states for DADUS tools."""
    REQUESTED = "REQUESTED"
    ACCEPTED = "ACCEPTED"
    STARTED = "STARTED"
    EXECUTED = "EXECUTED"
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"
    REQUIRES_CONFIRMATION = "REQUIRES_CONFIRMATION"
    UNSUPPORTED = "UNSUPPORTED"
    BLOCKED = "BLOCKED"


class ToolResult(BaseModel):
    """Standardized result returned by every DADUS tool."""
    tool_name: str
    success: bool
    message: str
    execution_status: Optional[ExecutionStatus] = None
    data: Optional[Any] = None
    error: Optional[str] = None
    needs_clarification: bool = False
    clarification_type: Optional[str] = None
    follow_up_tool: Optional[str] = None
    options: Optional[List[str]] = None
    confirmation_required: bool = False
    confirmation_id: Optional[str] = None

    @model_validator(mode="after")
    def _populate_default_execution_status(self) -> "ToolResult":
        if self.execution_status is None:
            if self.confirmation_required:
                self.execution_status = ExecutionStatus.REQUIRES_CONFIRMATION
            elif not self.success:
                if self.error and "UNSUPPORTED" in self.error.upper():
                    self.execution_status = ExecutionStatus.UNSUPPORTED
                else:
                    self.execution_status = ExecutionStatus.FAILED
            else:
                self.execution_status = ExecutionStatus.EXECUTED
        return self

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump(mode="json")

class BaseTool(ABC):
    """Abstract base class for all agent tools."""
    name: str
    description: str
    permission_level: PermissionLevel = PermissionLevel.SAFE
    args_schema: Type[BaseModel]

    @abstractmethod
    def execute(self, **kwargs) -> ToolResult:
        """Execute the tool with validated arguments."""
        pass

    def to_openai_tool(self) -> Dict[str, Any]:
        """Convert tool definition to OpenAI tool calling format."""
        schema = self.args_schema.model_json_schema()
        # Clean up schema for OpenAI
        parameters = {
            "type": "object",
            "properties": schema.get("properties", {}),
            "required": schema.get("required", [])
        }
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters
            }
        }

    def to_mcp_tool(self) -> Dict[str, Any]:
        """Convert tool to Model Context Protocol (MCP) tool format."""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.args_schema.model_json_schema()
        }
