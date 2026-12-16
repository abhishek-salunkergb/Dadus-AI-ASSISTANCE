"""Comprehensive tests for Windows known folders, ranked document discovery, read/create verification, and multi-step orchestration."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
import zipfile

import docx
import pytest

from app.agent.agent import DadusAgent
from app.agent.planner import task_planner
from app.agent.router import intent_router
from app.config.settings import resolve_windows_known_folder, settings
from app.security.confirmations import confirmation_manager
from app.tools.base import ExecutionStatus
from app.tools.files import CreateDocumentTool, ReadDocumentTool, SearchFilesTool
from app.tools.registry import tool_registry


def test_windows_known_folder_dynamic_resolution(monkeypatch, tmp_path):
    onedrive_docs = tmp_path / "OneDrive" / "Documents"
    onedrive_docs.mkdir(parents=True)
    # Registry User Shell Folders fallback works even if Shell COM returns fallback
    resolved = resolve_windows_known_folder("documents")
    assert isinstance(resolved, Path)
    # Ensure configured search roots include resolved Windows Documents folder on Windows
    assert str(resolved).lower() in [r.lower() for r in settings.ALLOWED_SEARCH_ROOTS]


def test_ranked_search_excludes_media_and_flags_ambiguity(monkeypatch, tmp_path):
    docs = tmp_path / "Documents"
    dl = tmp_path / "Downloads"
    docs.mkdir()
    dl.mkdir()
    monkeypatch.setattr(settings, "ALLOWED_SEARCH_ROOTS", [str(docs), str(dl)])

    # Irrelevant newer video file & Office temp file must NEVER win a report search
    vid = dl / "latest_report_recording.mp4"
    vid.write_bytes(b"video-bytes")
    lock_doc = docs / "~$Project_Report.docx"
    lock_doc.write_bytes(b"temp-lock")
    jar_file = dl / "report-lib.jar"
    jar_file.write_bytes(b"jar-bytes")
    re_false = docs / "buckete-RE-Policy.txt"
    re_false.write_text("policy text", encoding="utf-8")

    # Two closely competing partial matches ("project" vs "report")
    p1 = docs / "project_synopsis.docx"
    d1 = docx.Document()
    d1.add_paragraph("Project synopsis overview")
    d1.save(str(p1))

    p2 = dl / "qa_report.txt"
    p2.write_text("QA report findings", encoding="utf-8")

    now = p2.stat().st_mtime
    os.utime(vid, (now + 100, now + 100))
    os.utime(re_false, (now + 50, now + 50))

    res = SearchFilesTool().execute(query="latest project report", clarify_on_ambiguity=True)
    assert res.needs_clarification is True
    assert res.clarification_type == "file_choice"
    returned_names = {Path(p).name for p in (res.data or {}).get("matches", [])}
    assert "latest_report_recording.mp4" not in returned_names
    assert "~$Project_Report.docx" not in returned_names
    assert "report-lib.jar" not in returned_names
    assert "buckete-RE-Policy.txt" not in returned_names
    assert {"project_synopsis.docx", "qa_report.txt"}.issubset(returned_names)

    # Clear unambiguous winner ("project report") beats partial matches
    exact = docs / "Q4_Project_Report.docx"
    d2 = docx.Document()
    d2.add_paragraph("Q4 milestones achieved.")
    d2.save(str(exact))

    res2 = SearchFilesTool().execute(query="latest project report", clarify_on_ambiguity=True)
    assert res2.success is True
    assert res2.needs_clarification is False
    assert Path(res2.data["latest"]).name == "Q4_Project_Report.docx"
    assert res2.data["ambiguous"] is False


def test_read_document_formats_and_honest_failure_cases(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "ALLOWED_SEARCH_ROOTS", [str(tmp_path)])
    tool = ReadDocumentTool()

    # 1. Valid DOCX (paragraphs + table)
    docx_p = tmp_path / "report.docx"
    d = docx.Document()
    d.add_paragraph("Project Alpha achieved 99.9% uptime.")
    tbl = d.add_table(rows=1, cols=2)
    tbl.rows[0].cells[0].text = "Metric"
    tbl.rows[0].cells[1].text = "Passed"
    d.save(str(docx_p))
    r_docx = tool.execute(path=str(docx_p))
    assert r_docx.success is True
    assert r_docx.execution_status == ExecutionStatus.VERIFIED
    assert "Project Alpha achieved 99.9% uptime." in r_docx.data["content"]
    assert "Metric | Passed" in r_docx.data["content"]

    # 2. Valid TXT/MD
    md_p = tmp_path / "notes.md"
    md_p.write_text("# Notes\nKey takeaway: API latency cut by 40%.", encoding="utf-8")
    r_md = tool.execute(path=str(md_p))
    assert r_md.success is True
    assert "API latency cut by 40%" in r_md.data["content"]

    # 3. Empty 0-byte file
    empty_p = tmp_path / "empty.txt"
    empty_p.write_bytes(b"")
    r_empty = tool.execute(path=str(empty_p))
    assert r_empty.success is False
    assert r_empty.error == "DOCUMENT_EMPTY"

    # 4. Corrupted DOCX
    bad_docx = tmp_path / "corrupt.docx"
    bad_docx.write_bytes(b"not-a-valid-zip-docx")
    r_bad = tool.execute(path=str(bad_docx))
    assert r_bad.success is False
    assert r_bad.error == "DOCUMENT_CORRUPTED"

    # 5. Encrypted PDF (real pypdf check via mock reader)
    pdf_p = tmp_path / "secret.pdf"
    pdf_p.write_bytes(b"%PDF-1.4\n%%EOF")
    import pypdf
    monkeypatch.setattr(pypdf, "PdfReader", lambda _p: SimpleNamespace(is_encrypted=True, pages=[]))
    r_enc = tool.execute(path=str(pdf_p))
    assert r_enc.success is False
    assert r_enc.error == "DOCUMENT_ENCRYPTED"

    # 6. Scanned image-only PDF (0 extractable text)
    monkeypatch.setattr(pypdf, "PdfReader", lambda _p: SimpleNamespace(is_encrypted=False, pages=[SimpleNamespace(extract_text=lambda: "")]))
    r_scan = tool.execute(path=str(pdf_p))
    assert r_scan.success is False
    assert r_scan.error == "DOCUMENT_SCANNED_OR_EMPTY"

    # 7. Outside search roots / OS path blocked
    r_sys = tool.execute(path=r"C:\Windows\System32\drivers\etc\hosts")
    assert r_sys.success is False
    assert r_sys.execution_status == ExecutionStatus.BLOCKED


def test_create_document_verification_overwrite_protection_and_security(monkeypatch, tmp_path):
    docs = tmp_path / "OneDrive" / "Documents"
    docs.mkdir(parents=True)
    monkeypatch.setattr(settings, "ALLOWED_SEARCH_ROOTS", [str(docs)])
    monkeypatch.setattr("app.tools.files.resolve_windows_known_folder", lambda k="documents": docs)

    # 1. Creates valid DOCX in dynamically resolved Documents and verifies readback
    res = tool_registry.execute_tool(
        "create_document",
        {
            "filename": "Report_Summary",
            "title": "Project Summary",
            "content": "**Key Finding:** Latency reduced by 35%.\n- Next: deploy v2",
            "directory": "documents",
            "format": "docx",
        },
        user_input="save summary in Documents",
    )
    assert res.success is True
    assert res.execution_status == ExecutionStatus.VERIFIED
    saved = Path(res.data["path"])
    assert saved.parent == docs
    assert saved.exists()
    assert res.data["verified"] is True
    # Raw markdown ** markers must be rendered cleanly as bold runs, not literal **
    disk_doc = docx.Document(str(saved))
    joined_disk = "\n".join(p.text for p in disk_doc.paragraphs)
    assert "Key Finding: Latency reduced by 35%." in joined_disk
    assert "**" not in joined_disk

    # 2. Duplicate/existing filename MUST NOT silently overwrite -> requires confirmation!
    res_dup = tool_registry.execute_tool(
        "create_document",
        {"filename": "Report_Summary.docx", "content": "Updated summary text here.", "directory": "documents"},
        user_input="save summary in Documents",
        session_id="doc_dup_sess",
    )
    assert res_dup.confirmation_required is True
    assert "already exists" in res_dup.message.lower()

    # Direct execute without overwrite=True also refuses overwrite
    res_direct_refuse = CreateDocumentTool().execute(filename="Report_Summary.docx", content="Overwrite bypass", directory="documents", overwrite=False)
    assert res_direct_refuse.success is False
    assert res_direct_refuse.error == "FILE_ALREADY_EXISTS"

    # Approving confirmation overwrites cleanly and verifies new contents
    act = confirmation_manager.resolve_action(res_dup.confirmation_id, True, session_id="doc_dup_sess")
    res_over = tool_registry.execute_tool(
        "create_document",
        act.arguments,
        user_input="yes",
        bypass_confirmation=True,
        session_id="doc_dup_sess",
        confirmation_id=act.id,
    )
    assert res_over.success is True
    assert res_over.execution_status == ExecutionStatus.VERIFIED
    assert "Updated summary text here." in ReadDocumentTool().execute(path=str(saved)).data["content"]

    # 3. Placeholder templates rejected honestly
    res_tpl = tool_registry.execute_tool(
        "create_document",
        {"filename": "Bad_Summary.md", "content": "**Project Title:** [Insert Title Here]", "directory": "documents"},
        user_input="create doc",
    )
    assert res_tpl.success is False
    assert res_tpl.error == "TEMPLATE_PLACEHOLDER_DETECTED"

    # 4. Financial content permanently blocked
    res_fin = tool_registry.execute_tool(
        "create_document",
        {"filename": "Payment_Note.txt", "content": "Send Rs 5000 via UPI PIN 4321", "directory": "documents"},
        user_input="save payment note",
    )
    assert res_fin.success is False
    assert res_fin.execution_status == ExecutionStatus.BLOCKED


def test_compound_routing_parallel_readonly_and_clarification_resume(monkeypatch, tmp_path):
    docs = tmp_path / "OneDrive" / "Documents"
    docs.mkdir(parents=True)
    monkeypatch.setattr(settings, "ALLOWED_SEARCH_ROOTS", [str(docs)])
    monkeypatch.setattr("app.tools.files.resolve_windows_known_folder", lambda k="documents": docs)

    q = "Find my latest project report, read it, summarize the important points, create a separate document containing the summary, save it in my Documents folder, and tell me where you saved it."
    # 1. Compound prompt MUST be recognized as multi-step & NEVER hijacked by single-action shortcut
    assert task_planner.is_multi_step_request(q) is True
    fast_call, fast_reply = intent_router.route_fast_path(q)
    assert fast_call is None and fast_reply is None

    # 2. Multi-turn end-to-end simulation with ambiguous reports -> user chooses 2 -> reads, summarizes, creates & verifies DOCX!
    r1_doc = docs / "Alpha_Report.docx"
    d1 = docx.Document()
    d1.add_paragraph("Alpha project deployed on Kubernetes.")
    d1.save(str(r1_doc))

    r2_doc = docs / "Beta_Project_Synopsis.docx"
    d2 = docx.Document()
    d2.add_paragraph("Beta project reduced onboarding latency from 12s to 1.4s and passed 100% security audits.")
    d2.save(str(r2_doc))

    # Fake LLM emitting parallel read_document on ambiguity check OR adaptive ReAct continuation after user choice
    llm_turns = {"n": 0}

    def _fake_chat(messages, tools=None, **kw):
        llm_turns["n"] += 1
        last_user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        has_beta_content = any("Beta project reduced onboarding latency" in str(m.get("content", "")) for m in messages)
        tool_msgs = [str(m.get("content", "")) for m in messages if m.get("role") == "tool"]

        if any("Created and verified document" in tm for tm in tool_msgs):
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="Done, boss. Summary verified and saved at C:\\...\\Beta_Report_Summary.docx.",
                            tool_calls=None,
                        )
                    )
                ]
            )

        if "Beta project reduced onboarding latency" in last_user or has_beta_content:
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="",
                            tool_calls=[
                                SimpleNamespace(
                                    id="call_create_1",
                                    function=SimpleNamespace(
                                        name="create_document",
                                        arguments=json.dumps({
                                            "filename": "Beta_Report_Summary.docx",
                                            "title": "Beta Project Summary",
                                            "directory": "documents",
                                            "source_file": str(r2_doc),
                                            "content": "- Onboarding latency reduced from 12s to 1.4s.\n- Passed 100% security audits.",
                                        }),
                                    ),
                                )
                            ],
                        )
                    )
                ]
            )

        # Turn 1 initial LLM decision: search with clarify_on_ambiguity=True
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="",
                        tool_calls=[
                            SimpleNamespace(
                                id="call_search_1",
                                function=SimpleNamespace(
                                    name="search_files",
                                    arguments=json.dumps({"query": "latest project report", "document_only": True, "clarify_on_ambiguity": True}),
                                ),
                            )
                        ],
                    )
                )
            ]
        )

    from app.agent.llm_provider import llm_manager
    monkeypatch.setattr(llm_manager, "resolve_active_backend", lambda complexity="standard": {"provider": "mock", "model": "mock-gpt", "tier": complexity})
    monkeypatch.setattr(llm_manager, "chat_completion", _fake_chat)

    agent = DadusAgent()
    resp1 = agent.process_input(q, session_id="doc_e2e_multi")
    assert resp1.needs_clarification is True
    assert resp1.status == "WAITING_CLARIFICATION"

    # Turn 2: User selects candidate #2 (or filename) -> resumes full workflow automatically -> creates & verifies summary!
    resp2 = agent.process_input("Beta_Project_Synopsis.docx", session_id="doc_e2e_multi")
    assert resp2.execution_status == "VERIFIED"
    saved_summary = docs / "Beta_Report_Summary.docx"
    assert saved_summary.exists()
    rb = ReadDocumentTool().execute(path=str(saved_summary))
    assert rb.success is True
    assert "Onboarding latency reduced from 12s to 1.4s" in rb.data["content"]


def test_react_parallel_readonly_batch_execution(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "ALLOWED_SEARCH_ROOTS", [str(tmp_path)])
    f1 = tmp_path / "doc1.txt"
    f2 = tmp_path / "doc2.txt"
    f1.write_text("First file fact: 100 units.", encoding="utf-8")
    f2.write_text("Second file fact: 200 units.", encoding="utf-8")

    def _chat(messages, tools=None, **kw):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if len(tool_msgs) >= 2:
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="Read both files cleanly: 100 units and 200 units.", tool_calls=None)
                    )
                ]
            )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="",
                        tool_calls=[
                            SimpleNamespace(id="c_r1", function=SimpleNamespace(name="read_document", arguments=json.dumps({"path": str(f1)}))),
                            SimpleNamespace(id="c_r2", function=SimpleNamespace(name="read_document", arguments=json.dumps({"path": str(f2)}))),
                        ],
                    )
                )
            ]
        )

    from app.agent.llm_provider import llm_manager
    monkeypatch.setattr(llm_manager, "resolve_active_backend", lambda complexity="standard": {"provider": "mock", "model": "mock-gpt", "tier": complexity})
    monkeypatch.setattr(llm_manager, "chat_completion", _chat)

    resp = DadusAgent().process_input("Compare doc1.txt and doc2.txt carefully", session_id="par_react")
    assert resp.execution_status == "VERIFIED"
    assert "100 units" in resp.text and "200 units" in resp.text
