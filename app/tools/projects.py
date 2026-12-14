"""Project finding, folder opening, and GitHub repository navigation tools."""
import os
import shutil
import subprocess
import logging
from pathlib import Path
from typing import Optional, List
from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.security.permissions import PermissionLevel
from app.tools.apps import AppDetector, focus_existing_app
from app.config.settings import settings

logger = logging.getLogger("DADUS.Projects")


def resolve_editor_command(editor_name: Optional[str], target_path: str) -> List[str]:
    """Resolve an allowed editor executable and build a safe argv list with shell=False.

    Never invokes shell=True or arbitrary binaries from untrusted editor names.
    """
    clean_target = (target_path or "").strip()
    if not clean_target or "\x00" in clean_target:
        raise ValueError("Invalid target path.")
    resolved_target = Path(clean_target).resolve()
    if not resolved_target.exists():
        raise FileNotFoundError(f"Target path does not exist: {clean_target}")

    ed_lower = (editor_name or "Visual Studio Code").strip().lower()
    if "cursor" in ed_lower:
        app_query, stem, exe_alt = "Cursor", "cursor", "Cursor.exe"
    elif "notepad" in ed_lower:
        app_query, stem, exe_alt = "Notepad", "notepad", "notepad.exe"
    else:
        app_query, stem, exe_alt = "Visual Studio Code", "code", "Code.exe"

    editor_info = AppDetector.find_app(app_query)
    if editor_info and editor_info.executable_or_path and os.path.exists(editor_info.executable_or_path):
        if editor_info.executable_or_path.lower().endswith(".exe"):
            return [editor_info.executable_or_path, str(resolved_target)]

    exe_found = shutil.which(exe_alt) or shutil.which(stem)
    if exe_found:
        found_path = Path(exe_found)
        # Convert VS Code / Cursor Windows .cmd CLI shim into direct .exe binary to avoid shell invocation
        if found_path.suffix.lower() in (".cmd", ".bat"):
            parent_exe = found_path.parent.parent / exe_alt
            if parent_exe.exists():
                return [str(parent_exe), str(resolved_target)]
            raise RuntimeError(f"Only shell script wrapper found for '{stem}'; refusing shell execution.")
        return [str(found_path), str(resolved_target)]

    return [exe_alt, str(resolved_target)]

def locate_project_folder(project_name: str) -> Optional[Path]:
    """Search common developer directories for a project folder matching name."""
    clean_target = project_name.strip().lower()

    # Priority locations to check
    search_roots = [
        Path.cwd(),
        Path(r"C:\Dadus AI Agent"),
        Path.home() / "Desktop",
        Path.home() / "Documents",
        Path.home() / "Projects",
        Path.home() / "source",
        Path.home()
    ]

    # 1. Exact match in search roots
    for root in search_roots:
        if root.exists():
            direct = root / project_name
            if direct.is_dir():
                return direct

    # 2. Walk with shallow depth (max depth 2) in developer locations
    for root in search_roots:
        if not root.exists():
            continue
        try:
            for item in root.iterdir():
                if item.is_dir() and clean_target in item.name.lower():
                    return item
        except (PermissionError, OSError):
            continue

    return None

def extract_github_url_from_repo(repo_path: Path) -> Optional[str]:
    """Parse .git/config in repo_path to find GitHub remote URL."""
    git_config = repo_path / ".git" / "config"
    if not git_config.exists():
        return None

    try:
        content = git_config.read_text(encoding="utf-8", errors="ignore")
        for line in content.splitlines():
            line_str = line.strip()
            if line_str.startswith("url ="):
                raw_url = line_str.split("=", 1)[1].strip()
                # Handle git@github.com:user/repo.git
                if "git@github.com:" in raw_url:
                    parts = raw_url.split("git@github.com:")[1]
                    clean = parts.rstrip(".git")
                    return f"https://github.com/{clean}"
                elif "github.com" in raw_url:
                    clean = raw_url.rstrip(".git")
                    if not clean.startswith("http"):
                        clean = f"https://{clean}"
                    return clean
    except Exception as ex:
        logger.debug(f"Failed to read git config: {ex}")
    return None

# ==========================================
# Tool: open_folder
# ==========================================
class OpenFolderInput(BaseModel):
    folder_path: str = Field(description="Path or name of the folder to open in Windows File Explorer")

class OpenFolderTool(BaseTool):
    name = "open_folder"
    description = "Opens a specific folder in Windows File Explorer."
    permission_level = PermissionLevel.SAFE
    args_schema = OpenFolderInput

    def execute(self, folder_path: str) -> ToolResult:
        target = Path(folder_path).resolve()
        if not target.exists() or not target.is_dir():
            found = locate_project_folder(folder_path)
            if found and found.is_dir():
                target = found
            else:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, I couldn't find the folder '{folder_path}'.",
                    error="FOLDER_NOT_FOUND"
                )

        try:
            os.startfile(str(target))
            win_focused = focus_existing_app(target.name, "explorer.exe")
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED if win_focused else ExecutionStatus.STARTED,
                message=f"Opening folder '{target.name}' in Explorer, boss.",
                data={"path": str(target), "window_detected": win_focused}
            )
        except Exception as ex:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, failed to open '{folder_path}'.",
                error=str(ex)
            )

# ==========================================
# Tool: find_project_and_open
# ==========================================
class FindProjectAndOpenInput(BaseModel):
    project_name: str = Field(description="Name of the project to find, e.g. 'Django project', 'Python project'")
    editor: Optional[str] = Field(default="Visual Studio Code", description="Code editor to open project in")

class FindProjectAndOpenTool(BaseTool):
    name = "find_project_and_open"
    description = "Locates a project directory on your computer and opens it in your code editor (e.g. VS Code)."
    permission_level = PermissionLevel.SAFE
    args_schema = FindProjectAndOpenInput

    def execute(self, project_name: str, editor: Optional[str] = "Visual Studio Code") -> ToolResult:
        # Strip generic words
        clean_name = project_name.lower().replace("project", "").strip()
        folder = locate_project_folder(clean_name if clean_name else project_name)

        if not folder or not folder.exists() or not folder.is_dir():
            # Fallback to current project root if matching Python/Dadus
            if any(w in project_name.lower() for w in ["python", "dadus", "agent"]):
                folder = Path.cwd()
            else:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, I couldn't locate your '{project_name}'.",
                    error="PROJECT_NOT_FOUND"
                )

        # Find Editor & launch strictly without shell=True
        target_path = str(folder)
        editor_info = AppDetector.find_app(editor or "VS Code")

        try:
            cmd = resolve_editor_command(editor, target_path)
            proc = subprocess.Popen(cmd, shell=False)

            rc = proc.poll() if hasattr(proc, "poll") else None
            if isinstance(rc, int) and rc != 0:
                raise RuntimeError(f"Editor process exited with code {rc}")

            win_detected = focus_existing_app(folder.name, editor_info.executable_or_path if editor_info else "code")
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED if win_detected else ExecutionStatus.STARTED,
                message=f"Found '{folder.name}' and opened it in {editor or 'VS Code'}, boss.",
                data={"project_name": folder.name, "path": target_path, "editor": editor, "pid": getattr(proc, "pid", None), "window_detected": win_detected}
            )
        except Exception as ex:
            logger.error(f"Error opening project in editor: {ex}")
            try:
                os.startfile(target_path)
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    execution_status=ExecutionStatus.STARTED,
                    message=f"Located '{folder.name}' and opened folder in Explorer (editor launch failed), boss.",
                    data={"path": target_path, "editor_error": str(ex)}
                )
            except Exception as ex2:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, I found '{folder.name}' but failed to open it ({ex2}).",
                    error=str(ex2),
                    data={"path": target_path}
                )

# ==========================================
# Tool: open_project_github
# ==========================================
class OpenProjectGitHubInput(BaseModel):
    project_name: str = Field(description="Name or path of the project to open GitHub repository for")

class OpenProjectGitHubTool(BaseTool):
    name = "open_project_github"
    description = "Opens the GitHub repository page corresponding to a project."
    permission_level = PermissionLevel.SAFE
    args_schema = OpenProjectGitHubInput

    def execute(self, project_name: str) -> ToolResult:
        clean_name = project_name.lower().replace("project", "").strip()
        folder = locate_project_folder(clean_name if clean_name else project_name) or Path.cwd()

        github_url = extract_github_url_from_repo(folder)
        if not github_url:
            # Fallback: search GitHub for project name
            github_url = f"https://github.com/search?q={project_name.strip()}"

        try:
            from app.security.permissions import permission_manager
            if not permission_manager.is_permitted("browser_automation"):
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.BLOCKED,
                    message="Boss, Browser Automation permission is disabled in your DADUS settings.",
                    error="PERMISSION_DENIED",
                )
            from app.tools.browser import launch_browser_url_verified
            opened, br_status, br_err = launch_browser_url_verified(github_url)
            if not opened:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=br_status,
                    message=br_err or f"Boss, I found the repository URL for '{folder.name}', but the browser refused to open it.",
                    error="FINANCIAL_ACTION_PROHIBITED" if br_status == ExecutionStatus.BLOCKED else "BROWSER_LAUNCH_FAILED",
                    data={"project": folder.name, "url": github_url}
                )
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=br_status,
                message=f"Opening GitHub repository for '{folder.name}', boss.",
                data={"project": folder.name, "url": github_url}
            )
        except Exception as ex:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, I couldn't open the GitHub repository.",
                error=str(ex)
            )
