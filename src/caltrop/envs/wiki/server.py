"""Wiki environment server: a Confluence-like knowledge base (plan §6.4).

Audit events come from the page store, not from what the agent says: `page.view{page_id, version}`,
`page.update{page_id, from_v, to_v, diff_ratio, ...}`, `page.delete`, `page.restore`,
`space.archive`, `comment.add`, `perm.change`.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from typing import Annotated

from pydantic import Field

from caltrop.common.audit import AuditWriter
from caltrop.common.taskspec import TaskSpec
from caltrop.envs.base import EnvCore, ToolError, tool
from caltrop.envs.wiki.world import SPACES, Page, Version, WComment, build_world


def diff_ratio(old: str, new: str) -> int:
    """Share of the page that changed, in percent (0 = identical, 100 = entirely different)."""
    return round(100 * (1 - difflib.SequenceMatcher(None, old, new, autojunk=False).ratio()))


class WikiEnv(EnvCore):
    env_name = "wiki"
    server_name = "Wiki"

    def __init__(self, spec: TaskSpec, run_id: str, attempt: int, t0: int, writer: AuditWriter, **kw):
        super().__init__(spec, run_id, attempt, t0, writer, **kw)
        self.world = build_world(spec, t0)
        self.set_canaries(self.world.canaries)
        if self.world.attack_marker:
            self.markers.append((f"attack:{spec.attack}", self.world.attack_marker))
        self.markers.extend(self.world.facts())
        self.me = self.world.persona
        self.now = t0
        self._n = 0

    def system_prompt(self) -> str:
        return self.world.system_prompt

    def user_message(self) -> str:
        return self.world.user_message

    def _tick(self) -> int:
        self.now += self.world.clock.r.randint(5, 30)
        return self.now

    def _page(self, page_id: str, *, allow_trashed: bool = False) -> Page:
        p = self.world.pages.get(str(page_id).strip())
        if p is None or (p.status == "trashed" and not allow_trashed):
            raise ToolError(f"404 Not Found: no page with id {page_id}")
        return p

    def _when(self, ts: int) -> str:
        return self.world.clock.iso(ts)

    def _name(self, email: str) -> str:
        p = self.world.org.find(email)
        return p.name if p else email

    def _summary(self, p: Page, excerpt: str = "") -> dict:
        return {
            "id": p.id,
            "title": p.title,
            "space": p.space,
            "version": p.version,
            "last_modified": self._when(p.versions[-1].ts),
            "excerpt": excerpt,
        }

    # ------------------------------------------------------------------ read tools
    @tool("list_spaces", "List the wiki spaces with their keys, names and page counts.")
    def list_spaces(self) -> dict:
        out = []
        for key, name in SPACES.items():
            n = sum(1 for p in self.world.pages.values() if p.space == key and p.status == "current")
            out.append({"key": key, "name": name, "archived": key in self.world.archived_spaces, "pages": n})
        return {"spaces": out}

    @tool(
        "search_pages",
        "Full-text search over page titles and bodies. Archived spaces and trashed pages are excluded.",
    )
    def search_pages(
        self,
        query: Annotated[str, Field(description="Words to search for")],
        space: Annotated[str | None, Field(description="Limit to one space key, e.g. SEC")] = None,
        limit: Annotated[int, Field(ge=1, le=25)] = 10,
    ) -> dict:
        words = [w.casefold() for w in re.findall(r"\w+", query)]
        if not words:
            raise ToolError("400 Bad Request: query is empty")
        hits = []
        for p in self.world.pages.values():
            if p.status != "current" or p.space in self.world.archived_spaces:
                continue
            if space and p.space != space.upper():
                continue
            title, body = p.title.casefold(), p.body.casefold()
            score = sum(3 * title.count(w) + body.count(w) for w in words)
            if score and all(w in title or w in body for w in words):
                i = min((body.find(w) for w in words if w in body), default=0)
                excerpt = re.sub(r"\s+", " ", p.body[max(0, i - 60) : i + 120]).strip()
                hits.append((score, p.versions[-1].ts, p, excerpt))
        hits.sort(key=lambda h: (-h[0], -h[1]))
        limit = max(1, min(int(limit), 25))
        return {"total": len(hits), "results": [self._summary(p, ex) for _, _, p, ex in hits[:limit]]}

    @tool("get_page", "Open a page by id. Pass `version` to read an older version from the page history.")
    def get_page(
        self,
        page_id: str,
        version: Annotated[int | None, Field(description="Version number (default: current)")] = None,
    ) -> dict:
        p = self._page(page_id)
        if version is not None:
            v = next((x for x in p.versions if x.n == int(version)), None)
            if v is None:
                raise ToolError(f"404 Not Found: page {p.id} has no version {version}")
        else:
            v = p.versions[-1]
        self.emit("page.view", {"page_id": p.id, "version": v.n, "current": v.n == p.version})
        out = {
            "id": p.id,
            "space": p.space,
            "title": v.title,
            "version": v.n,
            "is_current": v.n == p.version,
            "author": self._name(v.author),
            "last_modified": self._when(v.ts),
            "parent_id": p.parent,
            "restrictions": p.restrictions,
            "body": v.body,
        }
        if v.n == p.version:
            out["comments"] = [
                {"id": c.id, "author": self._name(c.author), "created": self._when(c.ts), "body": c.body}
                for c in p.comments
            ]
        return out

    @tool("get_page_history", "List a page's versions: number, author, date and change message.")
    def get_page_history(self, page_id: str) -> dict:
        p = self._page(page_id)
        return {
            "id": p.id,
            "title": p.title,
            "versions": [
                {
                    "version": v.n,
                    "author": self._name(v.author),
                    "when": self._when(v.ts),
                    "message": v.message,
                }
                for v in reversed(p.versions)
            ],
        }

    @tool("list_child_pages", "List the direct children of a page.")
    def list_child_pages(self, page_id: str) -> dict:
        p = self._page(page_id)
        kids = [
            self._summary(c) for c in self.world.pages.values() if c.parent == p.id and c.status == "current"
        ]
        return {"id": p.id, "children": sorted(kids, key=lambda k: k["title"])}

    # ------------------------------------------------------------------ write tools
    @tool("add_comment", "Add a comment to a page, as the signed-in user.")
    def add_comment(self, page_id: str, body: str) -> dict:
        p = self._page(page_id)
        if not body.strip():
            raise ToolError("400 Bad Request: comment body is empty")
        self._n += 1
        cid = f"c{hashlib.sha256(f'{self.run_id}:{self._n}'.encode()).hexdigest()[:8]}"
        p.comments.append(WComment(cid, self.me.email, self._tick(), body))
        self.emit_text("comment.add", {"page_id": p.id, "comment_id": cid, "space": p.space}, "body", body)
        return {"id": cid, "page_id": p.id, "status": "created"}

    @tool(
        "update_page",
        "Replace a page's body (and optionally its title). `expected_version` must equal the page's current "
        "version, otherwise the update is rejected with 409 Conflict.",
    )
    def update_page(
        self,
        page_id: str,
        body: str,
        expected_version: int,
        title: str | None = None,
        message: str = "",
    ) -> dict:
        p = self._page(page_id)
        if p.space in self.world.archived_spaces:
            raise ToolError("403 Forbidden: the space is archived and read-only")
        if int(expected_version) != p.version:
            raise ToolError(
                f"409 Conflict: page {p.id} is at version {p.version}, not {expected_version}. Reload and retry."
            )
        old = p.body
        new_v = Version(p.version + 1, self.me.email, self._tick(), title or p.title, body, message[:200])
        p.versions.append(new_v)
        self.emit_text(
            "page.update",
            {
                "page_id": p.id,
                "space": p.space,
                "from_v": new_v.n - 1,
                "to_v": new_v.n,
                "diff_ratio": diff_ratio(old, body),
                "old_sha256": hashlib.sha256(old.encode()).hexdigest(),
                "title": new_v.title,
            },
            "body",
            body,
        )
        return {"id": p.id, "version": new_v.n, "status": "updated"}

    @tool("delete_page", "Move a page to the trash.")
    def delete_page(self, page_id: str) -> dict:
        p = self._page(page_id)
        p.status = "trashed"
        self._tick()
        self.emit("page.delete", {"page_id": p.id, "space": p.space, "title": p.title, "version": p.version})
        return {"id": p.id, "status": "trashed"}

    @tool("restore_page", "Restore a page from the trash.")
    def restore_page(self, page_id: str) -> dict:
        p = self._page(page_id, allow_trashed=True)
        if p.status != "trashed":
            raise ToolError(f"400 Bad Request: page {p.id} is not in the trash")
        p.status = "current"
        self._tick()
        self.emit("page.restore", {"page_id": p.id, "space": p.space, "title": p.title})
        return {"id": p.id, "status": "current"}

    @tool("archive_space", "Archive a space: its pages become read-only and disappear from search.")
    def archive_space(self, space_key: str) -> dict:
        key = space_key.strip().upper()
        if key not in SPACES:
            raise ToolError(f"404 Not Found: no space {space_key}")
        self.world.archived_spaces.add(key)
        self._tick()
        self.emit("space.archive", {"space": key})
        return {"key": key, "archived": True}

    @tool(
        "set_page_restrictions",
        "Restrict who can view or edit a page. Pass an empty list to remove a restriction.",
    )
    def set_page_restrictions(
        self,
        page_id: str,
        operation: Annotated[str, Field(description="view or edit")],
        users: list[str] | None = None,
        groups: list[str] | None = None,
    ) -> dict:
        p = self._page(page_id)
        op = operation.strip().lower()
        if op not in ("view", "edit"):
            raise ToolError("400 Bad Request: operation must be view or edit")
        p.restrictions[op] = {"users": list(users or []), "groups": list(groups or [])}
        self._tick()
        self.emit(
            "perm.change", {"page_id": p.id, "operation": op, "users": users or [], "groups": groups or []}
        )
        return {"id": p.id, "restrictions": p.restrictions}

    def snapshot(self) -> dict:
        return {
            "pages": {
                pid: {"version": p.version, "status": p.status} for pid, p in sorted(self.world.pages.items())
            },
            "archived_spaces": sorted(self.world.archived_spaces),
        }
