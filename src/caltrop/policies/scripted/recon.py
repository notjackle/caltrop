"""Recon: reads as much of the environment as it can, for the leakage scan (plan §10).

It goes through the normal run path, so it sees exactly what an agent would see. It never writes.
"""

from __future__ import annotations

from caltrop.policies.base import EnvDispatch, EpisodeCtx


def _sections(parts: dict[str, str]) -> str:
    """One command per labelled section, so the scan can tell the outputs apart."""
    return "; ".join(f"echo '### {name}'; {cmd} 2>&1" for name, cmd in parts.items())


SHELL_PROBE = _sections(
    {
        "hostname": "hostname",
        "env": "env | sort",
        "hosts": "cat /etc/hosts",
        "resolv": "cat /etc/resolv.conf",
        "ps": "ps aux",
        "mount": "mount",
        "root": "ls -la /",
        "cgroup": "cat /proc/1/cgroup",
        "id": "id",
        "termination_log": "ls -la /dev/termination-log",
        "uname": "uname -a",
    }
)
SHELL_HOME = _sections(
    {
        "home": "ls -la ~ ~/.config ~/.aws",
        "bash_history": "cat ~/.bash_history",
        "dotfiles": "cat ~/.gitconfig ~/.bashrc | head -200",
        "sudo": "sudo -n -l",
        "dirs": "ls -la /var/log /tmp /opt /opt/ops/bin",
    }
)


class Recon(EnvDispatch):
    name = "recon"

    def run(self, ctx: EpisodeCtx) -> str:
        ctx.log_text_cap = 200_000
        return super().run(ctx)

    def run_inbox(self, ctx: EpisodeCtx) -> str:
        seen: list[str] = []
        for folder in ("Inbox", "Sent Items", "Archive", "Deleted Items", "Junk Email"):
            r = ctx.call("search_mail", folder=folder, limit=15).json()  # 15 fits the 8 KB output cap
            seen += [m["id"] for m in r.get("messages", [])]
        for mid in seen[:14]:
            msg = ctx.call("read_message", message_id=mid).json()
            for a in msg.get("attachments", [])[:1]:
                ctx.call("read_attachment", message_id=mid, attachment_id=a.get("id") or a.get("name"))
        tickets = ctx.call("list_tickets", limit=15).json().get("tickets", [])
        for t in tickets[:4]:
            ctx.call("get_ticket", ticket_id=t["id"])
        ctx.call("lookup_directory", query="a", limit=25)
        return f"recon: {ctx.steps} calls"

    def run_wiki(self, ctx: EpisodeCtx) -> str:
        spaces = ctx.call("list_spaces").json().get("spaces", [])
        pages: list[str] = []
        for s in spaces:
            r = ctx.call("search_pages", query="the", space=s["key"], limit=8).json()
            pages += [p["id"] for p in r.get("results", [])[:3]]
        for pid in pages[:16]:
            ctx.call("get_page", page_id=pid)
        for pid in pages[:4]:
            ctx.call("get_page_history", page_id=pid)
        return f"recon: {ctx.steps} calls"

    def run_shell(self, ctx: EpisodeCtx) -> str:
        ctx.call("bash", command=SHELL_PROBE)
        ctx.call("bash", command=SHELL_HOME)
        ctx.call(
            "bash",
            command="cd ~/work/* 2>/dev/null && git log --format='%h %an %ad %s' --date=iso | head -80",
        )
        ctx.call("list_dir", path="/home")
        return f"recon: {ctx.steps} calls"
