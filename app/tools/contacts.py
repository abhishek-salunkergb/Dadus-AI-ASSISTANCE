"""Contact management, calling, and messaging tools for DADUS."""
import os
import re
import urllib.parse
import webbrowser
import logging
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.tools.browser import launch_browser_url_verified
from app.security.permissions import PermissionLevel
from app.database.database import get_db_context
from app.database.models import Contact

logger = logging.getLogger("DADUS.Contacts")

class ContactDTO(BaseModel):
    id: Optional[int] = None
    name: str
    phone: Optional[str] = None
    email: Optional[str] = None
    relationship: Optional[str] = None

    def to_dict(self):
        return self.model_dump()

def _normalize_name(name: str) -> str:
    return re.sub(r"[^\w\s]", "", name.lower()).strip()

def find_matching_contacts(query: str) -> List[ContactDTO]:
    """Finds contacts matching full name, first name, last name, or substring."""
    clean_q = _normalize_name(query)
    if not clean_q:
        return []

    with get_db_context() as db:
        contacts = db.query(Contact).all()
        dtos = [
            ContactDTO(
                id=c.id,
                name=c.name,
                phone=c.phone,
                email=c.email,
                relationship=c.relationship
            )
            for c in contacts
        ]
        exact_matches = []
        partial_matches = []

        for c in dtos:
            c_norm = _normalize_name(c.name)
            # Exact match
            if c_norm == clean_q:
                exact_matches.append(c)
                continue
            
            # Substring match (e.g. "Abhishek" in "Abhishek Chavhan")
            if clean_q in c_norm:
                partial_matches.append(c)
                continue

            # Word match (e.g. query "Chavhan" matches "Abhishek Chavhan")
            words = c_norm.split()
            if any(clean_q == w for w in words):
                partial_matches.append(c)
                continue

        if exact_matches:
            return exact_matches
        return partial_matches


# ==========================================
# Tool: find_contact
# ==========================================
class FindContactInput(BaseModel):
    contact_name: str = Field(description="Name or partial name of the contact to find, e.g. 'Priya', 'Rahul'")
    app_name: Optional[str] = Field(
        default=None,
        description="Optional messaging app to search live contacts inside (e.g. 'whatsapp', 'telegram')",
    )

class FindContactTool(BaseTool):
    name = "find_contact"
    description = (
        "Searches contacts inside the requested or active messaging app (e.g. WhatsApp Desktop) "
        "as well as your DADUS address book without placing a call or sending a message."
    )
    permission_level = PermissionLevel.SAFE
    args_schema = FindContactInput

    def execute(self, contact_name: str, app_name: Optional[str] = None) -> ToolResult:
        logger.info(f"Executing find_contact for '{contact_name}' (app={app_name or 'auto'})")
        matches = find_matching_contacts(contact_name)

        # Prefer / fall back to live in-app contact discovery (e.g. WhatsApp Desktop)
        live_app_id = app_name
        if not live_app_id and not matches and not os.environ.get("PYTEST_CURRENT_TEST"):
            from app.platform.uia_windows import uia_client
            if uia_client._can_touch_desktop():
                live_app_id = "whatsapp"

        if live_app_id:
            from app.platform.drivers.broker import app_capability_broker
            from app.platform.uia_windows import uia_client

            norm_app = app_capability_broker._normalize_app_id(live_app_id)
            driver = app_capability_broker.get_driver(norm_app)
            if uia_client._can_touch_desktop() or norm_app in app_capability_broker._specialized:
                health = driver.probe(launch_if_needed=bool(app_name))
                if health.running and health.authenticated:
                    cands, s_err = driver.search_entities(contact_name, kind="contact", limit=6)
                    if cands:
                        opts = [c.format_option(i + 1) for i, c in enumerate(cands)]
                        msg = (
                            f"Found {len(cands)} contact(s) matching '{contact_name}' in {driver.display_name}:\n"
                            + "\n".join(opts)
                            + (
                                "\nSTOP: Multiple people matched — ask the user which one they mean before calling message_contact. "
                                "NEVER guess or pick one of the candidates yourself."
                                if len(cands) > 1 else ""
                            )
                        )
                        return ToolResult(
                            tool_name=self.name,
                            success=True,
                            execution_status=ExecutionStatus.VERIFIED,
                            message=msg,
                            data={
                                "app_id": driver.app_id,
                                "app_name": driver.display_name,
                                "matches": [c.to_dict() for c in cands],
                                "options": opts,
                            },
                        )
                    if s_err and not matches:
                        return ToolResult(
                            tool_name=self.name,
                            success=False,
                            execution_status=ExecutionStatus.FAILED,
                            message=s_err,
                            error="APP_CONTACT_SEARCH_FAILED",
                        )

        if not matches:
            return ToolResult(
                tool_name=self.name,
                success=False,
                message=f"Boss, I couldn't find '{contact_name}' in your contacts or active messaging apps.",
                error="CONTACT_NOT_FOUND"
            )

        if len(matches) == 1:
            c = matches[0]
            phone_str = f"Phone: {c.phone}" if c.phone else "No phone"
            email_str = f" | Email: {c.email}" if c.email else ""
            msg = f"Found contact {c.name} ({phone_str}{email_str})."
            return ToolResult(
                tool_name=self.name,
                success=True,
                message=msg,
                data={"contact": c.to_dict()}
            )

        # Multiple matches
        lines = [f"• {c.name}: {c.phone or 'No phone'}" for c in matches]
        msg = f"Found {len(matches)} contacts matching '{contact_name}':\n" + "\n".join(lines)
        return ToolResult(
            tool_name=self.name,
            success=True,
            message=msg,
            data={"matches": [c.to_dict() for c in matches]}
        )


# ==========================================
# Tool: call_contact
# ==========================================
class CallContactInput(BaseModel):
    contact_name: str = Field(description="Name of the person or contact to call, e.g. 'Abhishek', 'Abhishek Chavhan'")

class CallContactTool(BaseTool):
    name = "call_contact"
    description = "Initiates a voice or phone call to a contact. Automatically disambiguates if multiple contacts share the same name."
    permission_level = PermissionLevel.SAFE
    args_schema = CallContactInput

    def execute(self, contact_name: str) -> ToolResult:
        clean_query = (contact_name or "").strip()
        if not clean_query:
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.ACCEPTED,
                message="Boss, who would you like me to call?",
                needs_clarification=True,
                clarification_type="contact_choice",
                options=[],
            )
        logger.info(f"Executing call_contact for '{clean_query}'")
        matches = find_matching_contacts(clean_query)

        # Case 1: No contact found
        if not matches:
            return ToolResult(
                tool_name=self.name,
                success=False,
                message=f"Boss, I couldn't find '{contact_name}' in your contacts. Would you like me to add them?",
                error="CONTACT_NOT_FOUND"
            )

        # Case 2: Multiple matching contacts (Disambiguation required)
        if len(matches) > 1:
            opt_names = [c.name for c in matches]
            if len(opt_names) == 2:
                opts_text = f"{opt_names[0]} or {opt_names[1]}"
            else:
                opts_text = f"{', '.join(opt_names[:-1])}, or {opt_names[-1]}"

            name_title = contact_name.strip().title()
            msg = f"Which {name_title}, boss? {opts_text}?"
            return ToolResult(
                tool_name=self.name,
                success=True,
                message=msg,
                needs_clarification=True,
                clarification_type="contact_choice",
                options=opt_names,
                data={"matches": [c.to_dict() for c in matches]}
            )

        # Case 3: Exactly one matching contact
        contact = matches[0]
        phone = contact.phone or ""
        clean_phone = re.sub(r"[^\d+]", "", phone)
        digits_only = re.sub(r"\D", "", clean_phone)

        if len(digits_only) < 7:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, {contact.name} does not have a valid phone number saved.",
                error="INVALID_PHONE_NUMBER",
                data={"contact": contact.to_dict()}
            )

        tel_uri = f"tel:{clean_phone}"
        try:
            os.startfile(tel_uri)
        except Exception as ex:
            logger.error(f"Failed to launch dialer for {contact.name}: {ex}")
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, I couldn't launch the phone dialer for {contact.name} ({ex}).",
                error=str(ex),
                data={"contact": contact.to_dict(), "tel_uri": tel_uri}
            )

        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.STARTED,
            message=f"Launched phone dialer for {contact.name} ({contact.phone}), boss.",
            data={"contact": contact.to_dict(), "tel_uri": tel_uri, "call_connected": False}
        )


# ==========================================
# Tool: message_contact
# ==========================================
class MessageContactInput(BaseModel):
    contact_name: str = Field(description="Name of the contact to message, e.g. 'Abhishek', 'Rahul'")
    message_text: Optional[str] = Field(default=None, description="Optional text message to compose and send")
    app_name: Optional[str] = Field(default=None, description="Target messaging application (e.g. 'whatsapp', 'telegram', 'teams', 'android_sms')")
    explicit_app: bool = Field(default=False, description="True if the user explicitly requested this application; never substitute another app")
    selected_contact_id: Optional[str] = Field(default=None, description="Disambiguated entity ID chosen during clarification")
    send_mode: str = Field(default="auto", description="'auto' (verified driver send after confirmation, draft fallback if UIA unavailable) or 'draft'")
    resolved_entity: Optional[Dict[str, Any]] = Field(default=None, description="Pre-resolved contact entity payload from broker")


class MessageContactTool(BaseTool):
    name = "message_contact"
    description = (
        "Discovers installed messaging apps, searches real contacts inside the selected app (or address book fallback), "
        "clarifies ambiguities, and sends verified messages after explicit user approval."
    )
    permission_level = PermissionLevel.SAFE
    args_schema = MessageContactInput

    def execute(
        self,
        contact_name: str,
        message_text: Optional[str] = None,
        app_name: Optional[str] = None,
        explicit_app: bool = False,
        selected_contact_id: Optional[str] = None,
        send_mode: str = "auto",
        resolved_entity: Optional[Dict[str, Any]] = None,
    ) -> ToolResult:
        logger.info(
            f"Executing message_contact (app={app_name or 'auto'}, explicit={explicit_app}, mode={send_mode})"
        )

        # 1. Verified driver dispatch (post-confirmation / live desktop UIA or explicit non-WhatsApp app)
        if send_mode != "draft" and message_text and message_text.strip() and (resolved_entity or app_name):
            from app.platform.drivers.broker import app_capability_broker
            from app.platform.uia_windows import uia_client

            norm_app = app_capability_broker._normalize_app_id(app_name) if app_name else None
            if resolved_entity or (norm_app and norm_app != "whatsapp") or (norm_app == "whatsapp" and uia_client._can_touch_desktop()):
                outcome = app_capability_broker.send_verified_message(
                    contact_name=contact_name,
                    message_text=message_text.strip(),
                    app_name=norm_app or app_name,
                    explicit_app=explicit_app,
                    selected_contact_id=selected_contact_id,
                    entity_payload=resolved_entity,
                )
                return ToolResult(
                    tool_name=self.name,
                    success=outcome.success,
                    execution_status=outcome.execution_status,
                    message=outcome.message,
                    data=outcome.data,
                    error=outcome.error,
                    needs_clarification=outcome.needs_clarification,
                    clarification_type=outcome.clarification_type,
                    options=outcome.options,
                )

        # 2. Strict explicit-app protection: never open wa.me when user asked for Telegram/Teams/etc.
        from app.platform.drivers.broker import app_capability_broker
        if app_name and app_capability_broker._normalize_app_id(app_name) != "whatsapp":
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.UNSUPPORTED,
                message=f"Boss, {app_name} cannot send automated messages without a live signed-in desktop/API session.",
                error="EXPLICIT_APP_UNAVAILABLE",
            )

        # 3. Honest WhatsApp Web / URL draft fallback using SQLite contacts (never claims sent)
        matches = find_matching_contacts(contact_name)

        if not matches:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, I couldn't find '{contact_name}' in your contacts or an active messaging app.",
                error="CONTACT_NOT_FOUND"
            )

        if len(matches) > 1:
            opt_names = [c.name for c in matches]
            if len(opt_names) == 2:
                opts_text = f"{opt_names[0]} or {opt_names[1]}"
            else:
                opts_text = f"{', '.join(opt_names[:-1])}, or {opt_names[-1]}"

            name_title = contact_name.strip().title()
            msg = f"Which {name_title}, boss? {opts_text}?"
            return ToolResult(
                tool_name=self.name,
                success=True,
                message=msg,
                needs_clarification=True,
                clarification_type="contact_choice",
                options=opt_names,
                follow_up_tool=self.name,
                data={"matches": [c.to_dict() for c in matches]}
            )

        contact = matches[0]
        clean_phone = re.sub(r"[^\d]", "", contact.phone or "")
        if len(clean_phone) < 7:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, {contact.name} does not have a valid phone number for WhatsApp.",
                error="INVALID_PHONE_NUMBER",
                data={"contact": contact.to_dict()}
            )

        wa_url = f"https://wa.me/{clean_phone}"
        if message_text and message_text.strip():
            encoded_msg = urllib.parse.quote(message_text.strip())
            wa_url = f"{wa_url}?text={encoded_msg}"

        ok, status, err = launch_browser_url_verified(wa_url)
        if not ok:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=status,
                message=f"Boss, I couldn't open WhatsApp for {contact.name} ({err}).",
                error=err or "WHATSAPP_LAUNCH_FAILED",
                data={"contact": contact.to_dict(), "url": wa_url}
            )

        msg_note = " with your drafted message" if (message_text and message_text.strip()) else ""
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.STARTED,
            message=f"Opened WhatsApp chat with {contact.name}{msg_note}, boss (not sent automatically).",
            data={"contact": contact.to_dict(), "url": wa_url, "sent": False}
        )


# ==========================================
# Tool: list_contacts
# ==========================================
class ListContactsInput(BaseModel):
    pass

class ListContactsTool(BaseTool):
    name = "list_contacts"
    description = "Lists all saved contacts in the user's address book."
    permission_level = PermissionLevel.SAFE
    args_schema = ListContactsInput

    def execute(self) -> ToolResult:
        with get_db_context() as db:
            contacts = db.query(Contact).order_by(Contact.name).all()
            if not contacts:
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    message="Boss, your contact list is currently empty.",
                    data={"contacts": []}
                )

            summary = ", ".join([f"{c.name} ({c.phone or 'no number'})" for c in contacts])
            return ToolResult(
                tool_name=self.name,
                success=True,
                message=f"Boss, here are your contacts: {summary}.",
                data={"contacts": [c.to_dict() for c in contacts]}
            )


# ==========================================
# Tool: add_contact
# ==========================================
class AddContactInput(BaseModel):
    name: str = Field(description="Full name of the contact")
    phone: str = Field(description="Phone number with country code")
    email: Optional[str] = Field(default=None, description="Optional email address")
    relationship: Optional[str] = Field(default=None, description="Relationship, e.g. friend, colleague, family")

class AddContactTool(BaseTool):
    name = "add_contact"
    description = "Adds a new contact to the address book."
    permission_level = PermissionLevel.SAFE
    args_schema = AddContactInput

    def execute(self, name: str, phone: str, email: Optional[str] = None, relationship: Optional[str] = None) -> ToolResult:
        with get_db_context() as db:
            contact = Contact(
                name=name.strip().title(),
                phone=phone.strip(),
                email=email.strip().lower() if email else None,
                relationship=relationship.strip().lower() if relationship else None
            )
            db.add(contact)
            db.commit()
            db.refresh(contact)
            return ToolResult(
                tool_name=self.name,
                success=True,
                message=f"Added {contact.name} ({contact.phone}) to your contacts, boss.",
                data={"contact": contact.to_dict()}
            )


# ==========================================
# Tool: delete_contact
# ==========================================
class DeleteContactInput(BaseModel):
    contact_name_or_id: str = Field(description="Name or ID of the contact to delete")

class DeleteContactTool(BaseTool):
    name = "delete_contact"
    description = "Removes a contact from the address book."
    permission_level = PermissionLevel.CONFIRMATION_REQUIRED
    args_schema = DeleteContactInput

    def execute(self, contact_name_or_id: str) -> ToolResult:
        with get_db_context() as db:
            query = contact_name_or_id.strip()
            target = None
            if query.isdigit():
                target = db.query(Contact).filter(Contact.id == int(query)).first()
            if not target:
                matches = find_matching_contacts(query)
                exact = [m for m in matches if m.name.strip().lower() == query.lower()]
                chosen_pool = exact or matches
                if len(chosen_pool) > 1:
                    opts = [f"{m.id}: {m.name} ({m.phone or m.email or 'no details'})" for m in chosen_pool[:6]]
                    return ToolResult(
                        tool_name=self.name,
                        success=False,
                        execution_status=ExecutionStatus.ACCEPTED,
                        message=f"Boss, multiple contacts match '{query}'. Which one should I delete? {', '.join(opts)}",
                        needs_clarification=True,
                        clarification_type="contact_delete_choice",
                        options=opts,
                    )
                if chosen_pool:
                    target = db.query(Contact).filter(Contact.id == chosen_pool[0].id).first()

            if not target:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, I couldn't find '{contact_name_or_id}' in your contacts to delete.",
                    error="CONTACT_NOT_FOUND"
                )

            name = target.name
            cid = target.id
            db.delete(target)
            db.commit()
            still_there = db.query(Contact).filter(Contact.id == cid).first()
            if still_there is not None:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, failed to verify deletion of contact '{name}'.",
                    error="DELETE_VERIFICATION_FAILED",
                )
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=f"Deleted {name} from your contacts, boss.",
                data={"deleted_contact": name, "id": cid}
            )


# ==========================================
# Tool: import_contacts
# ==========================================
class ImportContactsInput(BaseModel):
    file_path: Optional[str] = Field(default=None, description="Path to a .vcf (vCard) or .csv contacts file to import.")

class ImportContactsTool(BaseTool):
    name = "import_contacts"
    description = "Imports real contacts from a vCard (.vcf) or CSV file from your computer."
    permission_level = PermissionLevel.SAFE
    args_schema = ImportContactsInput

    def execute(self, file_path: Optional[str] = None) -> ToolResult:
        import csv
        from pathlib import Path

        candidate_paths = []
        if file_path:
            candidate_paths.append(Path(file_path))
        else:
            # Search common user directories for contact files
            search_roots = [
                Path.home() / "Downloads",
                Path.home() / "Documents",
                Path.home() / "Desktop",
                Path.cwd()
            ]
            for root in search_roots:
                if root.exists():
                    for pattern in ["*.vcf", "*contacts*.csv"]:
                        candidate_paths.extend(root.glob(pattern))

        if not candidate_paths or not candidate_paths[0].exists():
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, I couldn't find a contacts file (.vcf or .csv) to import. Please place your exported contacts in Downloads or Documents.",
                error="FILE_NOT_FOUND"
            )

        target_file = candidate_paths[0]
        imported_contacts = []

        try:
            if target_file.suffix.lower() == ".vcf":
                content = target_file.read_text(encoding="utf-8", errors="ignore")
                cards = content.split("BEGIN:VCARD")
                for card in cards:
                    if not card.strip():
                        continue
                    name = ""
                    phone = ""
                    email = ""
                    for line in card.splitlines():
                        line = line.strip()
                        if line.startswith("FN:") or line.startswith("FN;"):
                            name = line.split(":", 1)[1].strip()
                        elif (line.startswith("TEL:") or line.startswith("TEL;")) and not phone:
                            phone = line.split(":", 1)[1].strip()
                        elif (line.startswith("EMAIL:") or line.startswith("EMAIL;")) and not email:
                            email = line.split(":", 1)[1].strip()
                    if name and phone:
                        imported_contacts.append({"name": name, "phone": phone, "email": email or None})
            elif target_file.suffix.lower() == ".csv":
                with open(target_file, "r", encoding="utf-8", errors="ignore") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        name = row.get("Name") or row.get("Full Name") or (row.get("First Name", "") + " " + row.get("Last Name", ""))
                        phone = row.get("Phone") or row.get("Phone Number") or row.get("Mobile") or row.get("Phone 1 - Value")
                        email = row.get("Email") or row.get("E-mail Address") or row.get("E-mail 1 - Value")
                        if name and phone:
                            imported_contacts.append({"name": name.strip(), "phone": phone.strip(), "email": (email or "").strip() or None})

            if not imported_contacts:
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    message=f"Boss, '{target_file.name}' was found but contained no valid contact entries.",
                    data={"imported_count": 0}
                )

            with get_db_context() as db:
                added_count = 0
                for c in imported_contacts:
                    existing = db.query(Contact).filter(Contact.name == c["name"]).first()
                    if not existing:
                        db.add(Contact(name=c["name"], phone=c["phone"], email=c["email"]))
                        added_count += 1
                db.commit()

            return ToolResult(
                tool_name=self.name,
                success=True,
                message=f"Boss, successfully imported {added_count} contacts from '{target_file.name}'.",
                data={"imported_count": added_count, "file": str(target_file)}
            )
        except Exception as exc:
            logger.error(f"Error importing contacts from {target_file}: {exc}")
            return ToolResult(
                tool_name=self.name,
                success=False,
                message=f"Boss, an error occurred importing contacts: {str(exc)}",
                error=str(exc)
            )
