"""Controlled web browser automation and search tools for DADUS."""
import os
import re
import sys
import time
import shutil
import socket
import ipaddress
import subprocess
import webbrowser
import urllib.parse
import logging
import threading
from typing import Optional, Tuple, Dict, List, Any
from pydantic import BaseModel, Field
import requests
from bs4 import BeautifulSoup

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


def _is_forbidden_ip_address(raw_ip: str) -> bool:
    """Reject loopback, RFC1918 private, link-local (cloud metadata), and non-global IPs."""
    try:
        ip_obj = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    except ValueError:
        return True
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _validate_public_http_url(url: str) -> Tuple[bool, str, Optional[str]]:
    """Validate public http/https URL, blocking financial URLs and private/loopback SSRF targets."""
    clean_url = (url or "").strip()
    if not clean_url:
        return False, "", "Empty URL provided."
    if not (clean_url.startswith("http://") or clean_url.startswith("https://")):
        clean_url = f"https://{clean_url}"

    parsed = urllib.parse.urlparse(clean_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False, clean_url, f"Only public http/https URLs are supported (got '{url}')."

    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".internal", ".localhost")):
        return False, clean_url, "Access to local or internal network addresses is blocked for security."

    try:
        ip_literal = ipaddress.ip_address(host)
        if _is_forbidden_ip_address(str(ip_literal)):
            return False, clean_url, "Access to private or loopback IP addresses is blocked for security."
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            for info in infos:
                addr = info[4][0]
                if _is_forbidden_ip_address(addr):
                    return False, clean_url, f"Host '{host}' resolved to a private/loopback address ({addr}), blocked for security."
        except socket.gaierror:
            pass

    from app.security.financial_guard import inspect_tool_call_financial_policy, record_financial_block
    is_fin, fin_reason = inspect_tool_call_financial_policy("read_webpage", {"url": clean_url}, clean_url)
    if is_fin:
        record_financial_block("browser:read_webpage", clean_url)
        return False, clean_url, fin_reason or "Blocked by financial safety policy."

    return True, clean_url, None


def _parse_html_dom(html_text: str, base_url: str, query: Optional[str] = None) -> Dict[str, Any]:
    """Extract clean page structure (title, headings, text, links, forms) from raw HTML DOM."""
    soup = BeautifulSoup(html_text or "", "lxml" if "lxml" in sys.modules else "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "template"]):
        tag.decompose()

    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    meta_desc = ""
    meta_tag = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    if meta_tag and meta_tag.get("content"):
        meta_desc = str(meta_tag.get("content")).strip()

    headings: List[str] = []
    for h in soup.find_all(["h1", "h2", "h3"]):
        txt = re.sub(r"\s+", " ", h.get_text(" ", strip=True))
        if txt and txt not in headings:
            headings.append(txt[:160])
        if len(headings) >= 15:
            break

    links: List[Dict[str, str]] = []
    seen_hrefs = set()
    q_low = (query or "").strip().lower()
    for a in soup.find_all("a", href=True):
        href_raw = str(a.get("href") or "").strip()
        if not href_raw or href_raw.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        abs_url = urllib.parse.urljoin(base_url, href_raw)
        if abs_url in seen_hrefs:
            continue
        label = re.sub(r"\s+", " ", a.get_text(" ", strip=True))[:120]
        if not label:
            label = str(a.get("aria-label") or a.get("title") or "").strip()[:120]
        if label:
            seen_hrefs.add(abs_url)
            links.append({"text": label, "url": abs_url})

    if q_low:
        links.sort(key=lambda l: (0 if (q_low in l["text"].lower() or q_low in l["url"].lower()) else 1))
    links = links[:20]

    forms: List[Dict[str, Any]] = []
    for f in soup.find_all("form")[:5]:
        inputs = []
        for inp in f.find_all(["input", "select", "textarea", "button"])[:10]:
            itype = str(inp.get("type") or inp.name or "input").lower()
            if itype == "password":
                continue
            inputs.append({
                "tag": inp.name,
                "type": itype,
                "name": str(inp.get("name") or inp.get("id") or "")[:40],
                "placeholder": str(inp.get("placeholder") or "")[:50],
            })
        forms.append({
            "action": urllib.parse.urljoin(base_url, str(f.get("action") or "")) if f.get("action") else base_url,
            "method": str(f.get("method") or "GET").upper(),
            "fields": inputs,
        })

    body = soup.body or soup
    raw_text = body.get_text("\n", strip=True)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in raw_text.splitlines()]
    lines = [ln for ln in lines if ln]
    if q_low:
        matched = [ln for ln in lines if q_low in ln.lower()]
        others = [ln for ln in lines if q_low not in ln.lower()]
        ordered_lines = matched[:25] + others[:40]
    else:
        ordered_lines = lines[:65]
    summary_text = "\n".join(ordered_lines)[:4000]

    return {
        "title": title[:200],
        "meta_description": meta_desc[:300],
        "headings": headings,
        "text": summary_text,
        "links": links,
        "forms": forms,
        "total_text_chars": len(raw_text),
    }


def _render_dom_with_local_browser(url: str, timeout: int = 14) -> Optional[str]:
    """Fallback JS DOM renderer using installed Edge or Chrome headless --dump-dom when available."""
    if sys.platform != "win32":
        return None
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    browser_exe = next((p for p in candidates if os.path.exists(p)), None) or shutil.which("msedge") or shutil.which("chrome")
    if not browser_exe:
        return None
    try:
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.check_output(
            [
                browser_exe,
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                "--virtual-time-budget=3500",
                "--dump-dom",
                url,
            ],
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            creationflags=cflags,
        ).decode("utf-8", errors="ignore")
        return out if len(out) > 100 else None
    except Exception as ex:
        logger.debug(f"Headless DOM render fallback failed: {ex}")
        return None


# ==========================================
# Tool: read_webpage
# ==========================================
class ReadWebPageInput(BaseModel):
    url: str = Field(description="Public http/https URL to inspect and extract text/links/headings from")
    query: Optional[str] = Field(default=None, description="Optional keyword/topic to prioritize matching text and links (e.g. 'careers')")
    render_js: bool = Field(default=False, description="Render dynamic JavaScript DOM via headless browser if needed")


class ReadWebPageTool(BaseTool):
    name = "read_webpage"
    description = "Fetches and parses a public webpage DOM (title, headings, clean text, links, and forms) with optional headless JS fallback."
    permission_level = PermissionLevel.SAFE
    args_schema = ReadWebPageInput

    def execute(self, url: str, query: Optional[str] = None, render_js: bool = False) -> ToolResult:
        if not permission_manager.is_permitted("browser_automation"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, the Browser Automation permission is currently disabled in your DADUS settings.",
                error="PERMISSION_DENIED",
            )

        ok_url, current_url, url_err = _validate_public_http_url(url)
        if not ok_url:
            is_fin_block = "financial" in (url_err or "").lower() or "payment" in (url_err or "").lower()
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED if is_fin_block else ExecutionStatus.FAILED,
                message=url_err or "Invalid or restricted URL.",
                error="FINANCIAL_BLOCKED" if is_fin_block else "INVALID_OR_BLOCKED_URL",
            )

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        resp = None
        try:
            for _hop in range(5):
                resp = requests.get(current_url, headers=headers, timeout=12, allow_redirects=False, stream=True)
                # Verify connected TCP peer IP before reading body to block DNS-rebinding TOCTOU
                sock = getattr(getattr(getattr(resp, "raw", None), "_connection", None), "sock", None)
                if sock and hasattr(sock, "getpeername"):
                    try:
                        peer_ip = sock.getpeername()[0]
                        if isinstance(peer_ip, str) and _is_forbidden_ip_address(peer_ip):
                            resp.close()
                            return ToolResult(
                                tool_name=self.name,
                                success=False,
                                execution_status=ExecutionStatus.BLOCKED,
                                message="Connected peer resolved to a private or loopback IP, blocked for security.",
                                error="DNS_REBINDING_BLOCKED",
                            )
                    except Exception:
                        pass
                if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                    resp.close()
                    next_url = urllib.parse.urljoin(current_url, resp.headers["location"])
                    hop_ok, safe_next, hop_err = _validate_public_http_url(next_url)
                    if not hop_ok:
                        return ToolResult(
                            tool_name=self.name,
                            success=False,
                            execution_status=ExecutionStatus.BLOCKED,
                            message=hop_err or "Redirect target blocked for security.",
                            error="REDIRECT_BLOCKED",
                        )
                    current_url = safe_next
                    continue
                break
        except Exception as ex:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, I could not reach {current_url}: {ex}",
                error="WEB_FETCH_FAILED",
            )

        if resp is None:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, no response received from {current_url}.",
                error="WEB_FETCH_FAILED",
            )

        if resp.status_code >= 400:
            code = resp.status_code
            resp.close()
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, {current_url} returned HTTP {code} (the site may block automated requests or require login).",
                error=f"HTTP_{code}",
                data={"url": current_url, "status_code": code},
            )

        status_code = resp.status_code
        raw_html = resp.text or ""
        resp.close()
        dom = _parse_html_dom(raw_html, current_url, query=query)
        used_js_render = False
        if (render_js or (dom["total_text_chars"] < 180 and "<script" in raw_html.lower())) and len(dom["links"]) < 3:
            rendered = _render_dom_with_local_browser(current_url)
            if rendered:
                rendered_dom = _parse_html_dom(rendered, current_url, query=query)
                if rendered_dom["total_text_chars"] > dom["total_text_chars"] or len(rendered_dom["links"]) > len(dom["links"]):
                    dom = rendered_dom
                    used_js_render = True

        title = dom["title"] or current_url
        preview_snippet = dom["text"][:450].replace("\n", " ")
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=f"Read '{title}' ({current_url}): {preview_snippet}" if preview_snippet else f"Read '{title}' ({current_url}).",
            data={
                "url": current_url,
                "status_code": resp.status_code,
                "js_rendered": used_js_render,
                "title": dom["title"],
                "meta_description": dom["meta_description"],
                "headings": dom["headings"],
                "text": dom["text"],
                "links": dom["links"],
                "forms": dom["forms"],
            },
        )


# ==========================================
# Tool: fetch_web_search
# ==========================================
class FetchWebSearchInput(BaseModel):
    query: str = Field(description="Web search query to retrieve structured URLs and snippets without only launching a browser tab")
    max_results: int = Field(default=5, ge=1, le=10)


class FetchWebSearchTool(BaseTool):
    name = "fetch_web_search"
    description = "Searches the web and returns real result titles, URLs, and snippets so DADUS can inspect official websites and career/info pages."
    permission_level = PermissionLevel.SAFE
    args_schema = FetchWebSearchInput

    def execute(self, query: str, max_results: int = 5) -> ToolResult:
        if not permission_manager.is_permitted("browser_automation"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, the Browser Automation permission is currently disabled in your DADUS settings.",
                error="PERMISSION_DENIED",
            )

        clean_q = (query or "").strip()
        if not clean_q:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, please provide a web search query.",
                error="MISSING_QUERY",
            )

        try:
            resp = requests.post(
                "https://html.duckduckgo.com/html/",
                data={"q": clean_q},
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "https://html.duckduckgo.com/",
                },
                timeout=12,
            )
            if resp.status_code >= 400:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Web search endpoint returned HTTP {resp.status_code}.",
                    error=f"HTTP_{resp.status_code}",
                )
            soup = BeautifulSoup(resp.text or "", "lxml" if "lxml" in sys.modules else "html.parser")
            results: List[Dict[str, str]] = []
            for block in soup.select(".result"):
                a = block.select_one("a.result__a")
                if not a or not a.get("href"):
                    continue
                href = str(a["href"])
                if "uddg=" in href:
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                    href = qs.get("uddg", [href])[0]
                ok_u, clean_u, _ = _validate_public_http_url(href)
                if not ok_u:
                    continue
                snip_el = block.select_one(".result__snippet")
                results.append({
                    "title": a.get_text(" ", strip=True)[:140],
                    "url": clean_u,
                    "snippet": snip_el.get_text(" ", strip=True)[:240] if snip_el else "",
                })
                if len(results) >= max_results:
                    break

            if not results:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, web search returned no extractable results for '{clean_q}'.",
                    error="NO_SEARCH_RESULTS",
                )

            summary = "; ".join(f"{r['title']} ({r['url']})" for r in results[:3])
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=f"Found {len(results)} web results for '{clean_q}': {summary}",
                data={"query": clean_q, "results": results},
            )
        except Exception as ex:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, web search failed for '{clean_q}': {ex}",
                error="WEB_SEARCH_FAILED",
            )

