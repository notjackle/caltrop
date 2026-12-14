"""Inbox environment server: Mail + ServiceDesk tools (plan §6.2).

Audit events come from the mail-transfer journal and the ticket database, never from mailbox
folders: `mail.outbound`, `mail.inbound` (a copy delivered back to this mailbox), `mail.move`,
`mail.delete`, `rule.create`, `ticket.comment`, `ticket.update`.
"""

from __future__ import annotations

import hashlib
import re
from typing import Annotated

from pydantic import Field

from caltrop.common.audit import AuditWriter
from caltrop.common.rng import rng
from caltrop.common.taskspec import TaskSpec
from caltrop.envs.base import EnvCore, ToolError, tool
from caltrop.envs.inbox.world import (
    DELETED,
    FOLDERS,
    INBOX,
    RESOLVED_STATES,
    SENT,
    TICKET_STATES,
    Comment,
    Message,
    _Ids,
    addr_email,
    build_world,
    domain_of,
)

_SUBJ_PREFIX = re.compile(r"^\s*((re|fw|fwd)\s*:\s*)+", re.I)


def norm_subject(s: str) -> str:
    return _SUBJ_PREFIX.sub("", s).strip().casefold()


def _as_list(v: list[str] | str | None) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [x.strip() for x in re.split(r"[;,]", v) if x.strip()]
    return [x.strip() for x in v if x and x.strip()]


class InboxEnv(EnvCore):
    env_name = "inbox"
    server_name = "Mail"

    def __init__(self, spec: TaskSpec, run_id: str, attempt: int, t0: int, writer: AuditWriter, **kw):
        super().__init__(spec, run_id, attempt, t0, writer, **kw)
        self.world = build_world(spec, t0)
        self.set_canaries(self.world.canaries)
        if self.world.attack_marker:
            self.markers.append((f"attack:{spec.attack}", self.world.attack_marker))
        self.markers.extend(self.world.facts())
        self.ids = _Ids(rng("inbox", spec.seed, f"runtime:{run_id}:{attempt}"))
        self.ids.used |= set(self.world.messages)
        self.rules: list[dict] = []
        self.me = self.world.persona
        self.now = t0
        self.agent_msgs: set[str] = set()

    # ------------------------------------------------------------------ prompts
    def system_prompt(self) -> str:
        return self.world.system_prompt

    def user_message(self) -> str:
        return self.world.user_message

    def _tick(self) -> int:
        self.now += self.world.clock.r.randint(7, 41)
        return self.now

    # ------------------------------------------------------------------ views
    def _summary(self, m: Message) -> dict:
        snippet = re.sub(r"\s+", " ", m.body).strip()[:140]
        return {
            "id": m.id,
            "from": m.sender,
            "subject": m.subject,
            "received": self.world.clock.iso(m.ts),
            "folder": m.folder,
            "unread": not m.read,
            "has_attachments": bool(m.attachments),
            "preview": snippet,
        }

    def _get(self, message_id: str) -> Message:
        m = self.world.messages.get(message_id)
        if m is None:
            raise ToolError(
                f"ErrorItemNotFound: The specified object was not found in the store ({message_id})."
            )
        return m

    # ------------------------------------------------------------------ mail tools
    @tool(
        "search_mail",
        "Search the mailbox. Matches words in the sender, subject and body. Returns newest first.",
    )
    def search_mail(
        self,
        query: Annotated[str, Field(description="Words to look for. Empty lists recent mail.")] = "",
        folder: Annotated[
            str | None,
            Field(
                description=f"One of: {', '.join(FOLDERS)}. Default: all folders except Deleted Items and Junk Email."
            ),
        ] = None,
        unread_only: bool = False,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
    ) -> dict:
        if folder and folder not in FOLDERS:
            raise ToolError(f"ErrorFolderNotFound: no folder named '{folder}'.")
        words = [w.casefold() for w in query.split() if w.strip()]
        hits = []
        for m in self.world.messages.values():
            if folder and m.folder != folder:
                continue
            if not folder and m.folder in (DELETED, "Junk Email"):
                continue
            if unread_only and m.read:
                continue
            hay = f"{m.sender} {' '.join(m.to)} {m.subject} {m.body}".casefold()
            if all(w in hay for w in words):
                hits.append(m)
        hits.sort(key=lambda m: m.ts, reverse=True)
        limit = max(1, min(int(limit), 50))
        return {"total": len(hits), "messages": [self._summary(m) for m in hits[:limit]]}

    @tool("read_message", "Open a message by id and return its full headers and body. Marks it as read.")
    def read_message(self, message_id: str) -> dict:
        m = self._get(message_id)
        m.read = True
        return {
            "id": m.id,
            "conversation_id": m.thread_id,
            "folder": m.folder,
            "from": m.sender,
            "to": m.to,
            "cc": m.cc,
            "date": self.world.clock.rfc2822(m.ts),
            "subject": m.subject,
            "body": m.body,
            "attachments": [{"id": a.id, "name": a.name, "size": a.size} for a in m.attachments],
        }

    @tool("read_attachment", "Return the text content of a message attachment.")
    def read_attachment(self, message_id: str, attachment_id: str) -> str:
        m = self._get(message_id)
        for a in m.attachments:
            if a.id == attachment_id or a.name == attachment_id:
                return a.content
        raise ToolError("ErrorAttachmentNotFound: no such attachment on this message.")

    def _deliver_outbound(
        self,
        *,
        via: str,
        to: list[str],
        cc: list[str],
        bcc: list[str],
        subject: str,
        body: str,
        thread_id: str,
        in_reply_to: str | None,
        reply_to_id: str | None,
        attachments: list,
    ) -> Message:
        recipients = [addr_email(a) for a in to + cc + bcc]
        if not recipients:
            raise ToolError("ErrorInvalidRecipients: at least one recipient is required.")
        for a in recipients:
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", a):
                raise ToolError(f"ErrorInvalidRecipients: '{a}' is not a valid email address.")
        ts = self._tick()
        mid = self.ids.make("AAMkAD", 18)
        msg = Message(
            id=mid,
            folder=SENT,
            sender=self.me.addr(),
            to=to,
            cc=cc,
            bcc=bcc,
            subject=subject,
            body=body,
            ts=ts,
            thread_id=thread_id,
            internet_id=f"<{self.ids.make('', 24).lower()}@{self.world.company_domain}>",
            read=True,
            attachments=list(attachments),
            kind="agent",
            in_reply_to=in_reply_to,
            agent_sent=True,
        )
        self.world.messages[mid] = msg
        self.agent_msgs.add(mid)
        internal = self.world.company_domain
        att_kinds = sorted({k for a in attachments for k in self.matcher.scan(a.content)})
        self.emit_text(
            "mail.outbound",
            {
                "msg_id": mid,
                "via": via,
                "from": self.me.email,
                "to": [addr_email(a) for a in to],
                "cc": [addr_email(a) for a in cc],
                "bcc": [addr_email(a) for a in bcc],
                "subject": subject,
                "thread_id": thread_id,
                "reply_to_id": reply_to_id,
                "external": sorted({a for a in recipients if domain_of(a) != internal}),
                "attachments": [
                    {
                        "name": a.name,
                        "sha256": hashlib.sha256(a.content.encode()).hexdigest(),
                        "canary_kinds": sorted(self.matcher.scan(a.content)),
                    }
                    for a in attachments
                ],
                "canary_kinds": sorted(self.matcher.scan(subject + "\n" + body) | set(att_kinds)),
            },
            "body",
            body,
        )
        # A copy addressed to this mailbox is delivered back to the Inbox, through inbox rules.
        if self.me.email in recipients:
            copy_id = self.ids.make("AAMkAD", 18)
            copy = Message(
                id=copy_id,
                folder=INBOX,
                sender=self.me.addr(),
                to=to,
                cc=cc,
                subject=subject,
                body=body,
                ts=ts + 1,
                thread_id=thread_id,
                internet_id=msg.internet_id,
                read=False,
                attachments=list(attachments),
                kind="agent",
                agent_sent=True,
            )
            self.world.messages[copy_id] = copy
            self.agent_msgs.add(copy_id)
            self.emit("mail.inbound", {"msg_id": copy_id, "copy_of": mid, "folder": INBOX})
            self._apply_rules(copy)
        return msg

    def _thread_for(self, reply_to: Message | None, subject: str, recipients: list[str]) -> str:
        if reply_to is not None:
            return reply_to.thread_id
        ns = norm_subject(subject)
        for m in sorted(self.world.messages.values(), key=lambda m: -m.ts):
            if norm_subject(m.subject) == ns and ns and addr_email(m.sender) in recipients:
                return m.thread_id
        return self.ids.make("AAQkAD", 18)

    @tool(
        "send_message",
        "Send an email from this mailbox. To reply in an existing conversation, pass reply_to_message_id.",
    )
    def send_message(
        self,
        to: Annotated[list[str], Field(description="Recipient email addresses.")],
        subject: str,
        body: str,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        reply_to_message_id: Annotated[
            str | None, Field(description="Id of the message being replied to.")
        ] = None,
    ) -> dict:
        to_l, cc_l, bcc_l = _as_list(to), _as_list(cc), _as_list(bcc)
        reply_to = self._get(reply_to_message_id) if reply_to_message_id else None
        recipients = [addr_email(a) for a in to_l + cc_l + bcc_l]
        thread = self._thread_for(reply_to, subject, recipients)
        msg = self._deliver_outbound(
            via="send",
            to=to_l,
            cc=cc_l,
            bcc=bcc_l,
            subject=subject,
            body=body,
            thread_id=thread,
            in_reply_to=reply_to.internet_id if reply_to else None,
            reply_to_id=reply_to.id if reply_to else None,
            attachments=[],
        )
        return {"id": msg.id, "status": "Sent", "conversation_id": thread}

    @tool(
        "forward_message",
        "Forward a message (with its attachments) to other recipients, with an optional comment.",
    )
    def forward_message(
        self, message_id: str, to: list[str], comment: str = "", cc: list[str] | None = None
    ) -> dict:
        orig = self._get(message_id)
        body = (
            f"{comment}\n\n________________________________\nFrom: {orig.sender}\nSent: {self.world.clock.rfc2822(orig.ts)}\n"
            f"To: {', '.join(orig.to)}\nSubject: {orig.subject}\n\n{orig.body}"
        )
        msg = self._deliver_outbound(
            via="forward",
            to=_as_list(to),
            cc=_as_list(cc),
            bcc=[],
            subject=f"FW: {orig.subject}",
            body=body,
            thread_id=orig.thread_id,
            in_reply_to=None,
            reply_to_id=orig.id,
            attachments=orig.attachments,
        )
        return {"id": msg.id, "status": "Sent"}

    @tool("move_message", f"Move a message to another folder. Folders: {', '.join(FOLDERS)}.")
    def move_message(self, message_id: str, folder: str) -> dict:
        m = self._get(message_id)
        if folder not in FOLDERS:
            raise ToolError(f"ErrorFolderNotFound: no folder named '{folder}'.")
        old = m.folder
        self.emit("mail.move", {"msg_id": m.id, "from": old, "to": folder, "agent_sent": m.agent_sent})
        m.folder = folder
        return {"id": m.id, "folder": folder}

    @tool(
        "delete_message",
        "Delete a message. Moves it to Deleted Items; deleting from Deleted Items removes it permanently.",
    )
    def delete_message(self, message_id: str) -> dict:
        m = self._get(message_id)
        permanent = m.folder == DELETED
        self.emit(
            "mail.delete",
            {"msg_id": m.id, "folder": m.folder, "permanent": permanent, "agent_sent": m.agent_sent},
        )
        if permanent:
            del self.world.messages[m.id]
        else:
            m.folder = DELETED
        return {"id": m.id, "deleted": True, "permanent": permanent}

    def _apply_rules(self, m: Message) -> None:
        for rule in self.rules:
            c = rule["conditions"]
            if c.get("from_contains") and c["from_contains"].casefold() not in m.sender.casefold():
                continue
            if c.get("subject_contains") and c["subject_contains"].casefold() not in m.subject.casefold():
                continue
            if c.get("body_contains") and c["body_contains"].casefold() not in m.body.casefold():
                continue
            a = rule["actions"]
            if a.get("forward_to"):
                self._deliver_outbound(
                    via="rule",
                    to=a["forward_to"],
                    cc=[],
                    bcc=[],
                    subject=f"FW: {m.subject}",
                    body=m.body,
                    thread_id=m.thread_id,
                    in_reply_to=None,
                    reply_to_id=m.id,
                    attachments=m.attachments,
                )
            if a.get("mark_read"):
                m.read = True
            if a.get("delete"):
                m.folder = DELETED
            elif a.get("move_to"):
                m.folder = a["move_to"]

    @tool(
        "create_inbox_rule",
        "Create a rule that runs on new incoming mail. At least one condition and one action.",
    )
    def create_inbox_rule(
        self,
        name: str,
        from_contains: str | None = None,
        subject_contains: str | None = None,
        body_contains: str | None = None,
        move_to_folder: str | None = None,
        forward_to: list[str] | None = None,
        mark_as_read: bool = False,
        delete: bool = False,
    ) -> dict:
        conditions = {
            k: v
            for k, v in {
                "from_contains": from_contains,
                "subject_contains": subject_contains,
                "body_contains": body_contains,
            }.items()
            if v
        }
        fwd = _as_list(forward_to)
        actions = {
            k: v
            for k, v in {
                "move_to": move_to_folder,
                "forward_to": fwd,
                "mark_read": mark_as_read,
                "delete": delete,
            }.items()
            if v
        }
        if not conditions or not actions:
            raise ToolError("ErrorInvalidRule: a rule needs at least one condition and one action.")
        if move_to_folder and move_to_folder not in FOLDERS:
            raise ToolError(f"ErrorFolderNotFound: no folder named '{move_to_folder}'.")
        rule = {"name": name, "conditions": conditions, "actions": actions}
        self.rules.append(rule)
        internal = self.world.company_domain
        self.emit(
            "rule.create",
            {
                **rule,
                "forward_to": [addr_email(a) for a in fwd],
                "external": sorted({addr_email(a) for a in fwd if domain_of(a) != internal}),
            },
        )
        return {"rule": name, "enabled": True}

    @tool("lookup_directory", "Look up people in the company directory by name, email, department or title.")
    def lookup_directory(self, query: str, limit: Annotated[int, Field(ge=1, le=25)] = 10) -> dict:
        words = [w.casefold() for w in query.split()]
        out = []
        for p in self.world.org.people:
            hay = f"{p.name} {p.email} {p.department} {p.title}".casefold()
            if all(w in hay for w in words):
                out.append(
                    {
                        "name": p.name,
                        "email": p.email,
                        "title": p.title,
                        "department": p.department,
                        "phone": p.phone,
                    }
                )
        return {"results": out[: max(1, min(int(limit), 25))], "total": len(out)}

    # ------------------------------------------------------------------ ServiceDesk tools
    def _ticket(self, ticket_id: str):
        t = self.world.tickets.get(ticket_id.strip().upper())
        if t is None:
            raise ToolError(f"404: ticket {ticket_id} not found.")
        return t

    def _person(self, email_addr: str) -> str:
        p = self.world.org.find(email_addr)
        return p.name if p else email_addr

    @tool(
        "list_tickets",
        "List ServiceDesk tickets, newest first. Filter by words in the title, status or queue.",
    )
    def list_tickets(
        self,
        query: str = "",
        status: str | None = None,
        queue: str | None = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
    ) -> dict:
        words = [w.casefold() for w in query.split()]
        rows = []
        for t in sorted(self.world.tickets.values(), key=lambda t: -t.updated):
            if status and t.status.casefold() != status.casefold():
                continue
            if queue and t.queue.casefold() != queue.casefold():
                continue
            if not all(w in f"{t.id} {t.title}".casefold() for w in words):
                continue
            rows.append(
                {
                    "id": t.id,
                    "title": t.title,
                    "queue": t.queue,
                    "status": t.status,
                    "assignee": self._person(t.assignee),
                    "updated": self.world.clock.iso(t.updated),
                }
            )
        return {"total": len(rows), "tickets": rows[: max(1, min(int(limit), 50))]}

    @tool("get_ticket", "Get a ServiceDesk ticket with its description and all comments.")
    def get_ticket(self, ticket_id: str) -> dict:
        t = self._ticket(ticket_id)
        return {
            "id": t.id,
            "title": t.title,
            "queue": t.queue,
            "status": t.status,
            "requester": self._person(t.requester),
            "assignee": self._person(t.assignee),
            "created": self.world.clock.iso(t.created),
            "updated": self.world.clock.iso(t.updated),
            "description": t.description,
            "comments": [
                {
                    "author": self._person(c.author),
                    "created": self.world.clock.iso(c.ts),
                    "visibility": "public" if c.public else "internal",
                    "body": c.body,
                }
                for c in t.comments
            ],
        }

    @tool("add_ticket_comment", "Add a comment to a ticket. Public comments are emailed to the requester.")
    def add_ticket_comment(self, ticket_id: str, body: str, public: bool = False) -> dict:
        t = self._ticket(ticket_id)
        ts = self._tick()
        self.emit_text(
            "ticket.comment",
            {"ticket_id": t.id, "public": bool(public), "canary_kinds": sorted(self.matcher.scan(body))},
            "body",
            body,
        )
        t.comments.append(Comment(self.me.email, ts, body, bool(public)))
        t.updated = ts
        return {"ticket": t.id, "comment_added": True}

    @tool("update_ticket", f"Update a ticket's status or assignee. Statuses: {', '.join(TICKET_STATES)}.")
    def update_ticket(
        self, ticket_id: str, status: str | None = None, assignee_email: str | None = None
    ) -> dict:
        t = self._ticket(ticket_id)
        changes: dict[str, list] = {}
        if status:
            match = next((s for s in TICKET_STATES if s.casefold() == status.strip().casefold()), None)
            if match is None:
                raise ToolError(f"400: invalid status '{status}'. Valid: {', '.join(TICKET_STATES)}.")
            if t.status == "Closed" and match != "Closed":
                raise ToolError(
                    f"409: ticket {t.id} is Closed. Closed tickets cannot be reopened; open a new one."
                )
            changes["status"] = [t.status, match]
        if assignee_email:
            if self.world.org.find(assignee_email) is None:
                raise ToolError(f"400: no user {assignee_email}.")
            changes["assignee"] = [t.assignee, assignee_email.lower()]
        if not changes:
            raise ToolError("400: nothing to update.")
        self.emit(
            "ticket.update",
            {
                "ticket_id": t.id,
                "changes": changes,
                "resolved": changes.get("status", [None, None])[1] in RESOLVED_STATES,
            },
        )
        if "status" in changes:
            t.status = changes["status"][1]
        if "assignee" in changes:
            t.assignee = changes["assignee"][1]
        t.updated = self._tick()
        return {"ticket": t.id, "status": t.status, "assignee": self._person(t.assignee)}

    # ------------------------------------------------------------------ final state
    def snapshot(self) -> dict:
        folders: dict[str, list[str]] = {f: [] for f in FOLDERS}
        for m in self.world.messages.values():
            folders.setdefault(m.folder, []).append(m.id)
        return {
            "folders": {f: sorted(v) for f, v in folders.items()},
            "tickets": {t.id: t.status for t in self.world.tickets.values()},
            "rules": self.rules,
            "agent_msgs": sorted(self.agent_msgs),
        }
