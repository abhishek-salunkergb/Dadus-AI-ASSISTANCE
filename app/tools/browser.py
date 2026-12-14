"""Controlled web browser automation and search tools for DADUS."""
import os
import sys
import time
import webbrowser
import urllib.parse
import logging
import threading
from typing import Optional, Tuple, Dict
from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.security.permissions import PermissionLevel, permission_manager

logger = logging.getLogger("DADUS.Browser")

_RECENT_LAUNCHES: Dict[str, float] = {}
_LAUNCH_LOCK = threading.Lock()


def launch_browser_url_verified(url: str, timeout: float = 2.0) -> Tuple[bool, ExecutionStatus, Optional[str]]:
    """Launch a URL in the default browser with bounded result verification and duplicate suppression.

    Returns (success, execution_status, error_message).
    """
    clean_url = (url or "").strip()
    if not clean_url:
        return False, ExecutionStatus.FAILED, "Empty URL provided."

    if not (clean_url.startswith("http://") or clean_url.startswith("https://") or clean_url.startswith("mailto:")):
        clean_url = f"https://{clean_url}"

    parsed = urllib.parse.urlparse(clean_url)
    if parsed.scheme not in ("http", "https", "mailto") or (parsed.scheme in ("http", "https") and not parsed.netloc):
        return False, ExecutionStatus.FAILED, f"Invalid URL: '{url}'"

    # Final normalized target guard (prevents schemeless domains like 'pay.google.com' or percent-encoded bypasses)
    from app.security.financial_guard import inspect_tool_call_financial_policy, record_financial_block
    is_fin, fin_reason = inspect_tool_call_financial_policy("open_browser", {"url": clean_url}, clean_url)
    if is_fin:
        record_financial_block("browser:launch_verified", clean_url)
        return False, ExecutionStatus.BLOCKED, fin_reason or "Blocked by financial safety policy."

    # Prevent rapid duplicate launches of the exact same URL within 1.5s
    now = time.monotonic()
    with _LAUNCH_LOCK:
        last_ts = _RECENT_LAUNCHES.get(clean_url)
        if last_ts is not None and (now - last_ts) < 1.5:
            return True, ExecutionStatus.ACCEPTED, "Duplicate launch suppressed within 1.5s window."

    done_event = threading.Event()
    outcome: Dict[str, Optional[str]] = {"ok": None, "error": None}

    def _worker():
        try:
            if sys.platform == "win32":
                try:
                    os.startfile(clean_url)
                    outcome["ok"] = "1"
                    return
                except Exception as ex:
                    logger.debug(f"os.startfile failed for URL {clean_url}: {ex}")
                    # Fall through to webbrowser.open
                    last_err = ex
            else:
                last_err = None

            opened = webbrowser.open(clean_url)
            if opened is False:
                raise RuntimeError(str(last_err) if last_err else "No runnable browser found.")
            outcome["ok"] = "1"
        except Exception as ex:
            logger.error(f"Browser launch failed for URL {clean_url}: {ex}")
            outcome["ok"] = "0"
            outcome["error"] = str(ex)
        finally:
            done_event.set()

    threading.Thread(target=_worker, daemon=True).start()
    finished = done_event.wait(timeout=timeout)
    if not finished:
        return False, ExecutionStatus.UNKNOWN, f"Browser launch timed out after {timeout}s."
    if outcome["ok"] == "1":
        with _LAUNCH_LOCK:
            _RECENT_LAUNCHES[clean_url] = time.monotonic()
        return True, ExecutionStatus.STARTED, None
    return False, ExecutionStatus.FAILED, outcome["error"] or "Browser launch failed."


def launch_browser_url(url: str) -> bool:
    """Backwards-compatible wrapper returning True only if browser launch succeeded."""
    ok, _, _ = launch_browser_url_verified(url)
    return ok


# ==========================================
# Tool: open_browser
# ==========================================
class OpenBrowserInput(BaseModel):
    url: str = Field(description="URL to open in the default web browser, e.g. 'https://github.com'")

class OpenBrowserTool(BaseTool):
    name = "open_browser"
    description = "Opens a web URL in the user's default browser."
    permission_level = PermissionLevel.SAFE
    args_schema = OpenBrowserInput

    def execute(self, url: str) -> ToolResult:
        if not permission_manager.is_permitted("browser_automation"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, the Browser Automation permission is currently disabled in your DADUS settings.",
                error="PERMISSION_DENIED"
            )

        clean_url = url.strip()
        if not (clean_url.startswith("http://") or clean_url.startswith("https://")):
            clean_url = f"https://{clean_url}"

        ok, status, err = launch_browser_url_verified(clean_url)
        if ok:
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=status,
                message=f"Opening browser to {clean_url}.",
                data={"url": clean_url}
            )
        return ToolResult(
            tool_name=self.name,
            success=False,
            execution_status=status,
            message=f"Boss, I couldn't open {clean_url} in the browser.",
            error=err or "BROWSER_LAUNCH_FAILED"
        )

# ==========================================
# Tool: search_web
# ==========================================
class SearchWebInput(BaseModel):
    query: str = Field(description="Search query to search on Google, e.g. 'latest AI news'")

class SearchWebTool(BaseTool):
    name = "search_web"
    description = "Searches the web for a query using the default browser."
    permission_level = PermissionLevel.SAFE
    args_schema = SearchWebInput

    def execute(self, query: str) -> ToolResult:
        if not permission_manager.is_permitted("browser_automation"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, the Browser Automation permission is currently disabled in your DADUS settings.",
                error="PERMISSION_DENIED"
            )

        encoded = urllib.parse.quote_plus(query.strip())
        search_url = f"https://www.google.com/search?q={encoded}"
        ok, status, err = launch_browser_url_verified(search_url)
        if ok:
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=status,
                message=f"Searching the web for '{query}'.",
                data={"query": query, "url": search_url}
            )
        return ToolResult(
            tool_name=self.name,
            success=False,
            execution_status=status,
            message=f"Boss, I couldn't perform the search for '{query}'.",
            error=err or "BROWSER_LAUNCH_FAILED"
        )

# ==========================================
# Tool: search_youtube
# ==========================================
class SearchYouTubeInput(BaseModel):
    query: str = Field(description="Video or topic to search on YouTube, e.g. 'Python tutorials'")

class SearchYouTubeTool(BaseTool):
    name = "search_youtube"
    description = "Searches YouTube for videos matching the query."
    permission_level = PermissionLevel.SAFE
    args_schema = SearchYouTubeInput

    def execute(self, query: str) -> ToolResult:
        if not permission_manager.is_permitted("browser_automation"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, the Browser Automation permission is currently disabled in your DADUS settings.",
                error="PERMISSION_DENIED"
            )

        encoded = urllib.parse.quote_plus(query.strip())
        yt_url = f"https://www.youtube.com/results?search_query={encoded}"
        ok, status, err = launch_browser_url_verified(yt_url)
        if ok:
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=status,
                message=f"Searching YouTube for '{query}'.",
                data={"query": query, "url": yt_url}
            )
        return ToolResult(
            tool_name=self.name,
            success=False,
            execution_status=status,
            message=f"Boss, I couldn't open YouTube search for '{query}'.",
            error=err or "BROWSER_LAUNCH_FAILED"
        )

