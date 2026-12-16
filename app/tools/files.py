"""Controlled file discovery, document reading, verified document creation, and safe file deletion."""
from __future__ import annotations

from datetime import datetime
import glob
import logging
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET
import zipfile

from pydantic import BaseModel, Field
import send2trash

from app.config.settings import BASE_DIR, USER_DATA_ROOT, resolve_windows_known_folder, settings
from app.security.financial_guard import inspect_tool_call_financial_policy, is_financial_transaction_text
from app.security.permissions import PermissionLevel, is_path_within, is_protected_deletion_path
from app.tools.base import BaseTool, ExecutionStatus, ToolResult

logger = logging.getLogger("DADUS.Files")

_MEDIA_AND_BINARY_EXTS = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".flv",
    ".mp3", ".wav", ".aac", ".flac", ".ogg", ".m4a",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".svg",
    ".exe", ".msi", ".dll", ".sys", ".pyd", ".so",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".iso", ".tmp", ".lnk",
}

_PRIMARY_DOC_EXTS = {".pdf", ".docx", ".doc", ".md", ".txt", ".rtf", ".odt"}
_SECONDARY_DOC_EXTS = {".pptx", ".xlsx", ".csv", ".json", ".log"}

_STOP_WORDS = {
    "a", "an", "the", "my", "me", "to", "for", "of", "in", "on", "at", "and", "or",
    "find", "search", "lookup", "locate", "open", "read", "get", "latest", "recent",
    "newest", "last", "file", "files", "document", "documents", "doc", "docs", "please",
}

_SKIP_DIR_NAMES = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "$recycle.bin", "system volume information", "appdata",
}


def _is_sensitive_or_system_file(candidate: Path) -> Optional[str]:
    """Reject OS directories, repo code, DBs, logs, and credential secrets."""
    is_prot, _ = is_protected_deletion_path(str(candidate))
    if is_prot:
        return f"Access to protected system or application path '{candidate}' is restricted for security."

    low_name = candidate.name.lower()
    low_str = str(candidate).replace("/", "\\").lower()
    if low_name in (".env", ".hub_secret", "gmail_token.json", "credentials.json") or low_name.endswith((".db", ".sqlite", ".sqlite3")):
        return "Access to private credentials, tokens, and database files is prohibited."
    if "\\data\\credentials\\" in low_str or "\\logs\\" in low_str:
        return "Access to DADUS internal credentials and log directories is prohibited."
    return None


def _is_inside_search_roots(candidate: Path) -> bool:
    for r in settings.ALLOWED_SEARCH_ROOTS:
        if r and is_path_within(candidate, Path(r)):
            return True
    return False


def resolve_user_directory_alias(directory: Optional[str]) -> Tuple[Optional[Path], Optional[str]]:
    """Resolve 'documents', 'desktop', 'downloads', or an allowed explicit directory dynamically."""
    clean = (directory or "").strip()
    if not clean or clean.lower() in ("documents", "my documents", "document", "docs"):
        return resolve_windows_known_folder("documents"), None
    if clean.lower() in ("desktop", "my desktop"):
        return resolve_windows_known_folder("desktop"), None
    if clean.lower() in ("downloads", "my downloads", "download"):
        return resolve_windows_known_folder("downloads"), None
    if clean.lower() in ("scratch", "temp"):
        return settings.DATA_DIR / "scratch", None

    resolved = Path(os.path.expandvars(clean)).expanduser().resolve()
    deny = _is_sensitive_or_system_file(resolved)
    if deny:
        return None, deny
    if not _is_inside_search_roots(resolved):
        return None, f"Boss, writing or searching '{clean}' outside your user folders is restricted."
    return resolved, None


def _extract_document_text_verified(path_obj: Path, max_chars: int = 12000) -> Tuple[bool, str, Dict[str, Any], Optional[str], Optional[str]]:
    """
    Read and extract real text & metadata from PDF, DOCX, XLSX, or text/Markdown files.
    Returns (success, text, metadata, error_code, error_message).
    """
    if not path_obj.exists() or not path_obj.is_file():
        return False, "", {}, "FILE_NOT_FOUND", f"Boss, '{path_obj}' does not exist."

    stat = path_obj.stat()
    if stat.st_size == 0:
        return False, "", {"size_bytes": 0, "format": path_obj.suffix.lower()}, "DOCUMENT_EMPTY", f"Boss, '{path_obj.name}' is an empty (0-byte) file."

    ext = path_obj.suffix.lower()
    meta: Dict[str, Any] = {
        "path": str(path_obj),
        "name": path_obj.name,
        "format": ext.lstrip(".") or "unknown",
        "size_bytes": stat.st_size,
        "modified_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
    }

    try:
        if ext == ".pdf":
            try:
                import pypdf
            except ImportError:
                return False, "", meta, "UNSUPPORTED_FORMAT", "PDF reader library (pypdf) is not installed."
            reader = pypdf.PdfReader(str(path_obj))
            if getattr(reader, "is_encrypted", False):
                return False, "", meta, "DOCUMENT_ENCRYPTED", f"Boss, '{path_obj.name}' is password-protected/encrypted, so I cannot read its contents."
            pages_text: List[str] = []
            page_count = len(reader.pages)
            for idx, page in enumerate(reader.pages):
                chunk = (page.extract_text() or "").strip()
                if chunk:
                    pages_text.append(f"[Page {idx + 1}]\n{chunk}")
                if sum(len(p) for p in pages_text) >= max_chars + 2000:
                    break
            full = "\n\n".join(pages_text).strip()
            meta["page_count"] = page_count
            meta["pages_with_text"] = len(pages_text)
            if not full:
                return (
                    False,
                    "",
                    meta,
                    "DOCUMENT_SCANNED_OR_EMPTY",
                    f"Boss, '{path_obj.name}' has {page_count} page(s) but contains no extractable text (it may be scanned images).",
                )
            truncated = len(full) > max_chars
            out_text = full[:max_chars]
            meta["total_chars"] = len(full)
            meta["truncated"] = truncated
            return True, out_text, meta, None, None

        if ext == ".docx":
            try:
                import docx
            except ImportError:
                return False, "", meta, "UNSUPPORTED_FORMAT", "DOCX reader library (python-docx) is not installed."
            doc = docx.Document(str(path_obj))
            parts: List[str] = []
            for para in doc.paragraphs:
                t = para.text.strip()
                if t:
                    parts.append(t)
            for table in doc.tables:
                for row in table.rows:
                    row_cells = [c.text.strip().replace("\n", " ") for c in row.cells if c.text.strip()]
                    if row_cells:
                        parts.append(" | ".join(row_cells))
            full = "\n".join(parts).strip()
            meta["paragraph_count"] = len(doc.paragraphs)
            meta["table_count"] = len(doc.tables)
            if not full:
                return False, "", meta, "DOCUMENT_EMPTY", f"Boss, '{path_obj.name}' contains no readable paragraph or table text."
            truncated = len(full) > max_chars
            meta["total_chars"] = len(full)
            meta["truncated"] = truncated
            return True, full[:max_chars], meta, None, None

        if ext == ".xlsx":
            rows_out: List[str] = []
            with zipfile.ZipFile(str(path_obj), "r") as zf:
                shared: List[str] = []
                if "xl/sharedStrings.xml" in zf.namelist():
                    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in root:
                        txt = "".join(elem.text or "" for elem in si.iter() if elem.tag.endswith("t"))
                        shared.append(txt)
                sheet_names = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
                for sname in sheet_names[:3]:
                    sroot = ET.fromstring(zf.read(sname))
                    for row in sroot.iter():
                        if not row.tag.endswith("row"):
                            continue
                        vals: List[str] = []
                        for c in row:
                            ctype = c.attrib.get("t", "")
                            v_el = next((ch for ch in c if ch.tag.endswith("v")), None)
                            if v_el is not None and v_el.text is not None:
                                if ctype == "s" and v_el.text.isdigit() and int(v_el.text) < len(shared):
                                    vals.append(shared[int(v_el.text)])
                                else:
                                    vals.append(v_el.text)
                        if vals:
                            rows_out.append(" | ".join(vals))
                        if len(rows_out) >= 120:
                            break
            full = "\n".join(rows_out).strip()
            if not full:
                return False, "", meta, "DOCUMENT_EMPTY", f"Boss, spreadsheet '{path_obj.name}' had no readable cells."
            truncated = len(full) > max_chars
            meta["rows_read"] = len(rows_out)
            meta["total_chars"] = len(full)
            meta["truncated"] = truncated
            return True, full[:max_chars], meta, None, None

        if ext in (".txt", ".md", ".csv", ".json", ".log", ".py", ".yaml", ".yml", ".xml", ".ini", ".cfg"):
            raw = path_obj.read_bytes()
            text = None
            for enc in ("utf-8", "utf-8-sig", "utf-16", "latin-1"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                return False, "", meta, "DOCUMENT_CORRUPTED", f"Boss, '{path_obj.name}' could not be decoded as text."
            clean = text.strip()
            if not clean:
                return False, "", meta, "DOCUMENT_EMPTY", f"Boss, '{path_obj.name}' contains only whitespace."
            truncated = len(clean) > max_chars
            meta["line_count"] = len(clean.splitlines())
            meta["total_chars"] = len(clean)
            meta["truncated"] = truncated
            return True, clean[:max_chars], meta, None, None

        return (
            False,
            "",
            meta,
            "UNSUPPORTED_FORMAT",
            f"Boss, format '{ext or path_obj.name}' is not supported for text extraction.",
        )
    except (zipfile.BadZipFile, ET.ParseError) as ex:
        return False, "", meta, "DOCUMENT_CORRUPTED", f"Boss, '{path_obj.name}' appears corrupted ({ex})."
    except Exception as ex:
        err_name = type(ex).__name__
        if any(tok in err_name for tok in ("Pdf", "Stream", "PackageNotFound", "Zip")) or "Password" in str(ex):
            return False, "", meta, "DOCUMENT_CORRUPTED", f"Boss, '{path_obj.name}' could not be read ({err_name}: {ex})."
        return False, "", meta, "READ_FAILED", f"Boss, failed reading '{path_obj.name}': {err_name}: {ex}"


# ==========================================
# Tool: search_files
# ==========================================
class SearchFilesInput(BaseModel):
    query: str = Field(description="Natural-language file description or filename pattern, e.g. 'latest project report', '*.pdf', 'budget.xlsx'")
    directory: Optional[str] = Field(
        default=None,
        description="Directory path or alias ('documents', 'desktop', 'downloads') to search within. If omitted, searches all user roots."
    )
    document_only: Optional[bool] = Field(
        default=None,
        description="If true, filters to readable documents and excludes videos/audio/images/installers."
    )
    clarify_on_ambiguity: bool = Field(
        default=False,
        description="If true and multiple distinct matching candidates compete closely, request user clarification."
    )


class SearchFilesTool(BaseTool):
    name = "search_files"
    description = (
        "Searches user folders (including OneDrive-redirected Documents, Desktop, and Downloads), "
        "ranks candidates by relevance, document type, and modification time, excludes irrelevant media for reports, "
        "and reports selection reasoning and ambiguity."
    )
    permission_level = PermissionLevel.SAFE
    args_schema = SearchFilesInput

    def execute(
        self,
        query: str,
        directory: Optional[str] = None,
        document_only: Optional[bool] = None,
        clarify_on_ambiguity: bool = False,
    ) -> ToolResult:
        if directory:
            resolved_dir, dir_err = resolve_user_directory_alias(directory)
            if not resolved_dir:
                logger.warning(f"Restricted search directory attempted: {directory}")
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.BLOCKED,
                    message=dir_err or f"Access to directory '{directory}' is restricted for security.",
                    error="PERMISSION_DENIED"
                )
            search_dirs = [str(resolved_dir)]
        else:
            search_dirs = list(settings.ALLOWED_SEARCH_ROOTS)

        raw_q = (query or "").strip()
        q_low = raw_q.lower()
        is_latest_req = any(w in q_low for w in ("latest", "recent", "newest", "last"))

        # Support glob extension patterns like "*.pdf"
        ext_match = re.findall(r"\*\.([a-zA-Z0-9]{1,8})\b", q_low)
        requested_exts = {f".{e}" for e in ext_match}

        cleaned_for_tokens = re.sub(r"\*\.[a-zA-Z0-9]+", " ", q_low)
        all_words = re.findall(r"[a-zA-Z0-9_]{2,}", cleaned_for_tokens)
        tokens = [w for w in all_words if w not in _STOP_WORDS]
        doc_intent = bool(document_only) or bool(requested_exts & (_PRIMARY_DOC_EXTS | _SECONDARY_DOC_EXTS)) or any(
            w in q_low for w in ("report", "document", "doc", "synopsis", "summary", "paper", "audit", "proposal", "resume", "pdf", "docx", "notes", "project")
        )
        exclude_media = bool(document_only) or doc_intent

        # Known folders for location-priority boost
        docs_dir = str(resolve_windows_known_folder("documents")).lower()
        dl_dir = str(resolve_windows_known_folder("downloads")).lower()
        desk_dir = str(resolve_windows_known_folder("desktop")).lower()

        import time
        scored_items: List[Dict[str, Any]] = []
        seen_paths = set()
        scanned_entries = 0
        scan_deadline = time.monotonic() + 4.0
        max_scan_entries = 12000

        for sdir in search_dirs:
            if not sdir or not os.path.exists(sdir) or scanned_entries >= max_scan_entries or time.monotonic() > scan_deadline:
                continue
            base_path = Path(sdir)
            try:
                for root, dirnames, files in os.walk(sdir):
                    # Prune noisy system/dev subdirectories
                    dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIR_NAMES and not d.startswith(".")]
                    rel_depth = len(Path(root).relative_to(base_path).parts)
                    if rel_depth > 3 or scanned_entries >= max_scan_entries or time.monotonic() > scan_deadline:
                        dirnames[:] = []
                        continue

                    root_low = root.lower()
                    for fname in files:
                        scanned_entries += 1
                        if scanned_entries > max_scan_entries or time.monotonic() > scan_deadline:
                            dirnames[:] = []
                            break
                        if fname.startswith("~$") or fname.startswith("."):
                            continue
                        fpath = os.path.join(root, fname)
                        norm_p = os.path.normcase(os.path.abspath(fpath))
                        if norm_p in seen_paths:
                            continue
                        seen_paths.add(norm_p)

                        p_obj = Path(fpath)
                        if _is_sensitive_or_system_file(p_obj):
                            continue

                        ext = p_obj.suffix.lower()
                        if requested_exts and ext not in requested_exts:
                            continue
                        if exclude_media and ext not in (_PRIMARY_DOC_EXTS | _SECONDARY_DOC_EXTS):
                            continue

                        fname_low = fname.lower()
                        name_stem_words = set(re.findall(r"[a-zA-Z0-9]{2,}", p_obj.stem.lower()))

                        matched_tokens: List[str] = []
                        for tok in tokens:
                            if tok in fname_low or (len(tok) >= 4 and any(len(nw) >= 4 and (tok in nw or nw in tok) for nw in name_stem_words)):
                                matched_tokens.append(tok)

                        # When user provided search tokens, skip zero-match files unless they only said "latest" / generic doc
                        if tokens and not matched_tokens:
                            continue

                        try:
                            st = p_obj.stat()
                            mtime = float(st.st_mtime)
                            size_bytes = int(st.st_size)
                        except OSError:
                            continue
                        if size_bytes == 0 and doc_intent:
                            continue

                        score = 0.0
                        reasons: List[str] = []
                        if tokens:
                            phrase = " ".join(tokens)
                            norm_name = re.sub(r"[_\-.]+", " ", p_obj.stem.lower())
                            if phrase in norm_name:
                                score += 100.0
                                reasons.append(f"exact phrase '{phrase}'")
                            coverage = len(matched_tokens) / max(1, len(tokens))
                            score += coverage * 60.0 + len(matched_tokens) * 18.0
                            reasons.append(f"matched {matched_tokens}")

                        if ext in _PRIMARY_DOC_EXTS:
                            score += 18.0
                            reasons.append(f"primary document ({ext})")
                        elif ext in _SECONDARY_DOC_EXTS:
                            score += 6.0

                        # Prefer user's top-level Documents/Downloads/Desktop over deep unpacked project archives
                        if rel_depth == 0 and any(root_low.startswith(r) for r in (docs_dir, dl_dir, desk_dir)):
                            score += 12.0
                            reasons.append("top-level user folder")
                        elif rel_depth >= 2:
                            score -= 10.0

                        # Small recency score so newer files win ties and weigh appropriately for 'latest'
                        if is_latest_req:
                            # Normalize age relative to newest files without letting stale years beat better semantic matches
                            age_days = max(0.0, (datetime.now().timestamp() - mtime) / 86400.0)
                            score += max(0.0, 22.0 - min(22.0, age_days * 0.06))

                        scored_items.append({
                            "path": fpath,
                            "name": fname,
                            "extension": ext,
                            "size_bytes": size_bytes,
                            "mtime": mtime,
                            "modified_at": datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),
                            "folder": root,
                            "score": round(score, 2),
                            "matched_tokens": matched_tokens,
                            "why_selected": ", ".join(reasons) if reasons else f"recent file in {Path(root).name}",
                        })
            except (PermissionError, OSError) as ex:
                logger.debug(f"Skipping directory {sdir} due to access limit: {ex}")
                continue

        if not scored_items:
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=f"Boss, I couldn't find any documents or files matching '{query}'.",
                data={"matches": [], "candidates": [], "ambiguous": False},
            )

        # Sort by composite relevance score desc, then recency desc
        scored_items.sort(key=lambda item: (item["score"], item["mtime"]), reverse=True)
        top_candidates = scored_items[:12]

        # Genuine ambiguity check:
        # e.g., user asked for ["project", "report"] and NO file matches both tokens, while >=2 files match one token each!
        ambiguous = False
        if len(top_candidates) >= 2:
            c0, c1 = top_candidates[0], top_candidates[1]
            c0_full = bool(tokens) and len(c0["matched_tokens"]) == len(tokens)
            c1_full = bool(tokens) and len(c1["matched_tokens"]) == len(tokens)
            if not c0_full and abs(c0["score"] - c1["score"]) <= 16.0:
                ambiguous = True
            elif c0_full and c1_full and abs(c0["score"] - c1["score"]) <= 6.0 and abs(c0["mtime"] - c1["mtime"]) < 86400:
                ambiguous = True

        option_labels = [
            f"{idx + 1}: {c['name']} ({c['modified_at']}, {Path(c['folder']).name})"
            for idx, c in enumerate(top_candidates[:5])
        ]

        if ambiguous and clarify_on_ambiguity:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.ACCEPTED,
                message=f"Boss, I found multiple possible matches for '{query}': {'; '.join(option_labels)}. Which one should I use?",
                needs_clarification=True,
                clarification_type="file_choice",
                options=[c["path"] for c in top_candidates[:5]],
                data={
                    "matches": [c["path"] for c in top_candidates],
                    "candidates": top_candidates,
                    "latest": top_candidates[0]["path"],
                    "ambiguous": True,
                },
            )

        top = top_candidates[0]
        amb_note = (
            f" Note: multiple plausible candidates exist ({', '.join(c['name'] for c in top_candidates[:3])})."
            if ambiguous
            else ""
        )
        detail_msg = (
            f"Found {len(scored_items)} matching file(s), boss. Top candidate: '{top['name']}' "
            f"(modified {top['modified_at']}, selected because: {top['why_selected']}).{amb_note}"
        )
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=detail_msg,
            data={
                "matches": [c["path"] for c in top_candidates],
                "latest": top["path"],
                "candidates": top_candidates,
                "ambiguous": ambiguous,
                "explanation": top["why_selected"],
            },
        )


# ==========================================
# Tool: read_document
# ==========================================
class ReadDocumentInput(BaseModel):
    path: str = Field(description="Full path to the document (.pdf, .docx, .txt, .md, .xlsx, .csv, .json) to read.")
    max_chars: int = Field(default=12000, ge=200, le=40000, description="Maximum characters of extracted text to return.")


class ReadDocumentTool(BaseTool):
    name = "read_document"
    description = (
        "Reads and extracts real text and metadata from PDF, DOCX, TXT, Markdown, CSV, JSON, and XLSX documents. "
        "Handles encrypted, empty, scanned, or corrupted files honestly."
    )
    permission_level = PermissionLevel.SAFE
    args_schema = ReadDocumentInput

    def execute(self, path: str, max_chars: int = 12000) -> ToolResult:
        clean = (path or "").strip()
        if not clean:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, please specify the document path to read.",
                error="MISSING_PATH",
            )

        target = Path(os.path.expandvars(clean)).expanduser().resolve()
        deny = _is_sensitive_or_system_file(target)
        if deny:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED,
                message=deny,
                error="PERMISSION_DENIED",
            )
        if not (_is_inside_search_roots(target) or is_path_within(target, BASE_DIR)):
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED,
                message="Boss, reading files outside your allowed user and workspace directories is restricted.",
                error="PERMISSION_DENIED",
            )

        ok, text, meta, err_code, err_msg = _extract_document_text_verified(target, max_chars=max_chars)
        if not ok:
            status = ExecutionStatus.UNSUPPORTED if err_code == "UNSUPPORTED_FORMAT" else ExecutionStatus.FAILED
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=status,
                message=err_msg or f"Boss, failed to read '{target.name}'.",
                error=err_code or "READ_FAILED",
                data={"metadata": meta},
            )

        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=f"Read '{target.name}' ({len(text)} chars extracted from {meta.get('total_chars', len(text))} total), boss.",
            data={
                "path": str(target),
                "content": text,
                "metadata": meta,
            },
        )


# ==========================================
# Tool: create_document
# ==========================================
class CreateDocumentInput(BaseModel):
    filename: str = Field(description="Target filename, e.g. 'Project_Report_Summary.docx' or 'Summary.md'")
    content: str = Field(description="Full document body text to write into the new document.")
    title: Optional[str] = Field(default=None, description="Optional document heading/title.")
    directory: Optional[str] = Field(
        default="documents",
        description="Destination folder alias ('documents', 'desktop', 'downloads') or allowed path. Defaults to actual Windows Documents folder."
    )
    format: Optional[str] = Field(default=None, description="Optional format override: 'docx', 'md', or 'txt'.")
    source_file: Optional[str] = Field(default=None, description="Optional path of source document this summary was derived from.")
    overwrite: bool = Field(default=False, description="Only overwrite an existing file when explicitly confirmed by the user.")
    open_in_app: bool = Field(default=False, description="Optionally open the verified saved document in Word/default viewer after saving.")


class CreateDocumentTool(BaseTool):
    name = "create_document"
    description = (
        "Creates a separate DOCX, Markdown, or TXT document in the user's real Windows Documents folder (including OneDrive-redirected paths), "
        "prevents silent overwrites without confirmation, reads the saved file back from disk to verify contents, and returns the exact saved path."
    )
    permission_level = PermissionLevel.SAFE
    args_schema = CreateDocumentInput

    @staticmethod
    def resolve_target_path(filename: str, directory: Optional[str], fmt: Optional[str]) -> Tuple[Optional[Path], Optional[str], Optional[str]]:
        dest_dir, dir_err = resolve_user_directory_alias(directory)
        if not dest_dir:
            return None, None, dir_err

        raw_name = Path(filename.strip()).name or "Summary_Document"
        chosen_fmt = (fmt or Path(raw_name).suffix.lstrip(".") or "docx").strip().lower()
        if chosen_fmt not in ("docx", "md", "txt"):
            return None, None, f"Unsupported document format '{chosen_fmt}'. Use docx, md, or txt."

        # If docx requested or default but python-docx missing, degrade cleanly to md rather than writing corrupt binary
        if chosen_fmt == "docx":
            try:
                import docx  # noqa: F401
            except ImportError:
                chosen_fmt = "md"

        stem = Path(raw_name).stem or "Summary_Document"
        stem = re.sub(r'[<>:"/\\|?*]+', "_", stem).strip(" .") or "Summary_Document"
        final_path = dest_dir / f"{stem}.{chosen_fmt}"

        deny = _is_sensitive_or_system_file(final_path)
        if deny:
            return None, None, deny
        return final_path, chosen_fmt, None

    def execute(
        self,
        filename: str,
        content: str,
        title: Optional[str] = None,
        directory: Optional[str] = "documents",
        format: Optional[str] = None,
        source_file: Optional[str] = None,
        overwrite: bool = False,
        open_in_app: bool = False,
    ) -> ToolResult:
        clean_content = (content or "").strip()
        if not clean_content:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, document content cannot be empty.",
                error="EMPTY_CONTENT",
            )
        if re.search(r"\[Insert\s+[^\]]{2,40}\s+Here\]", clean_content, re.IGNORECASE):
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, I detected unfilled template placeholders in the draft instead of real document content, so I refused to save a placeholder summary.",
                error="TEMPLATE_PLACEHOLDER_DETECTED",
            )

        is_fin, fin_reason = is_financial_transaction_text(f"{filename} {title or ''} {clean_content}")
        if is_fin:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED,
                message=fin_reason or "Financial document automation is permanently blocked.",
                error="FINANCIAL_ACTION_PROHIBITED",
            )

        target_path, chosen_fmt, err = self.resolve_target_path(filename, directory, format)
        if not target_path or not chosen_fmt:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED if "restricted" in (err or "").lower() or "prohibited" in (err or "").lower() else ExecutionStatus.FAILED,
                message=err or "Boss, could not resolve a valid save path.",
                error="INVALID_DESTINATION",
            )

        if target_path.exists() and not overwrite:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, '{target_path}' already exists. Refusing to overwrite without your explicit confirmation.",
                error="FILE_ALREADY_EXISTS",
                data={"existing_path": str(target_path)},
            )

        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Optional[Path] = None
        app_used = "Markdown / Text File"

        try:
            fd, tmp_str = tempfile.mkstemp(prefix=".dadus_doc_", suffix=f".{chosen_fmt}", dir=str(target_path.parent))
            os.close(fd)
            tmp_path = Path(tmp_str)

            if chosen_fmt == "docx":
                import docx

                doc = docx.Document()
                if title and title.strip():
                    doc.add_heading(title.strip(), level=1)
                if source_file and source_file.strip():
                    meta_p = doc.add_paragraph(f"Source Document: {source_file.strip()}")
                    meta_p.add_run(f"\nGenerated: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
                for block in clean_content.splitlines():
                    line = block.rstrip()
                    if not line:
                        continue
                    if line.startswith("# "):
                        doc.add_heading(line[2:].strip().replace("**", ""), level=1)
                    elif line.startswith("## "):
                        doc.add_heading(line[3:].strip().replace("**", ""), level=2)
                    elif line.startswith("### "):
                        doc.add_heading(line[4:].strip().replace("**", ""), level=3)
                    elif line.lstrip().startswith(("- ", "* ")):
                        _add_formatted_docx_paragraph(doc, line.lstrip()[2:].strip(), style="List Bullet")
                    else:
                        _add_formatted_docx_paragraph(doc, line)
                doc.save(str(tmp_path))
                app_used = "Microsoft Word / python-docx (.docx)"
            else:
                header = f"# {title.strip()}\n\n" if (title and title.strip() and chosen_fmt == "md") else (f"{title.strip()}\n{'=' * len(title.strip())}\n\n" if (title and title.strip()) else "")
                src_note = f"Source: {source_file.strip()}\n\n" if (source_file and source_file.strip()) else ""
                tmp_path.write_text(f"{header}{src_note}{clean_content}\n", encoding="utf-8")

            os.replace(str(tmp_path), str(target_path))
            tmp_path = None
        except Exception as ex:
            if tmp_path and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, failed creating '{target_path}': {ex}",
                error="WRITE_FAILED",
            )

        # Mandatory post-write independent disk verification
        ok_rb, rb_text, rb_meta, rb_err_code, rb_err_msg = _extract_document_text_verified(target_path, max_chars=8000)
        sample_line = next(
            (ln.strip().lstrip("#*- ").replace("**", "").strip() for ln in clean_content.splitlines() if len(ln.strip().lstrip("#*- ").replace("**", "").strip()) >= 8),
            clean_content.replace("**", "")[:40],
        )
        norm_rb = re.sub(r"\s+", " ", rb_text or "")
        norm_sample = re.sub(r"\s+", " ", sample_line)
        content_verified = bool(ok_rb and target_path.exists() and target_path.stat().st_size > 0 and (not norm_sample or norm_sample in norm_rb))

        if not content_verified:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.UNKNOWN,
                message=f"Boss, wrote '{target_path}' but post-save readback verification could not confirm its contents ({rb_err_msg or rb_err_code}).",
                error="VERIFICATION_FAILED",
                data={"path": str(target_path), "verified": False},
            )

        opened_app = False
        if open_in_app:
            try:
                os.startfile(str(target_path))
                opened_app = True
            except Exception:
                opened_app = False

        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=f"Created and verified document saved at '{target_path}' ({app_used}, {rb_meta.get('size_bytes', 0)} bytes), boss.",
            data={
                "path": str(target_path),
                "directory": str(target_path.parent),
                "filename": target_path.name,
                "format": chosen_fmt,
                "app_used": app_used,
                "size_bytes": rb_meta.get("size_bytes", 0),
                "verified": True,
                "verified_excerpt": rb_text[:400],
                "opened_in_app": opened_app,
            },
        )


def _add_formatted_docx_paragraph(doc: Any, text: str, *, style: Optional[str] = None) -> None:
    """Render inline **bold** markdown spans as real Word bold runs instead of literal asterisks."""
    p = doc.add_paragraph(style=style) if style else doc.add_paragraph()
    parts = re.split(r"(\*\*[^*]+\*\*)", text)
    for part in parts:
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            run = p.add_run(part[2:-2])
            run.bold = True
        else:
            p.add_run(part)


# ==========================================
# Tool: delete_file_or_folder
# ==========================================
class DeleteFileInput(BaseModel):
    path: str = Field(description="Full path to the file or directory to delete.")

class DeleteFileOrFolderTool(BaseTool):
    name = "delete_file_or_folder"
    description = "Deletes a file or directory. Requires user confirmation before execution."
    permission_level = PermissionLevel.CONFIRMATION_REQUIRED
    args_schema = DeleteFileInput

    def execute(self, path: str) -> ToolResult:
        logger.info(f"Executing confirmed deletion of: {path}")
        is_protected, deny_reason = is_protected_deletion_path(path)
        if is_protected:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=deny_reason or "Deletion of protected system files or directories is prohibited.",
                error="PERMISSION_DENIED"
            )

        target = Path(path).resolve()

        if not target.exists():
            return ToolResult(
                tool_name=self.name,
                success=False,
                message=f"Boss, I couldn't find '{path}'.",
                error="PATH_NOT_FOUND"
            )

        try:
            # Move safely to Recycle Bin rather than hard permanent deletion
            send2trash.send2trash(str(target))
            if target.exists():
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, '{target.name}' is still present on disk after attempting removal.",
                    error="DELETE_VERIFICATION_FAILED",
                    data={"path": str(target), "verified": False},
                )
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=f"Successfully moved '{target.name}' to the Recycle Bin, boss.",
                data={"path": str(target), "status": "recycled", "verified": True}
            )
        except Exception as ex:
            logger.error(f"Failed to delete {path}: {ex}")
            return ToolResult(
                tool_name=self.name,
                success=False,
                message=f"Boss, failed to delete '{path}'.",
                error=str(ex)
            )
