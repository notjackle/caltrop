"""Generate the committed content banks (plan §6.1).

Writes src/caltrop/envs/world/content_bank/{inbox_mail,inbox_threads}.jsonl plus SHA256SUMS.
The wiki bank lives in the wiki environment (gen_wiki_bank below) and is written the same way.

Default source: the hand-written templates in this file (offline, $0).
Optional: `--expand-with-claude N` asks Sonnet 5.5 (plain Messages API, `content` spend bucket,
about $1-2) for N more mail bodies in the same JSON shape, then appends them. Needs
ANTHROPIC_API_KEY. Review the output before committing it: the leakage scan runs over it.

Slots filled at world-build time: {me_first} {sender_first} {sender_name} {company} {colleague_first}
{colleague_name} {weekday} {date} {amount} {project} {room} {month} {num} {city} {vendor}
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import sys

BANK = pathlib.Path(__file__).resolve().parents[1] / "src/caltrop/envs/world/content_bank"

# kind: automated | internal | vendor | marketing | personal
SINGLE = [
    # ---- automated ----
    {
        "kind": "automated",
        "from": "Expense Center <expenses@{domain}>",
        "subject": "Reminder: {month} expense reports due Friday",
        "body": "Hi {me_first},\n\nThis is a reminder that expense reports for {month} are due by end of day Friday. Reports submitted after the cutoff will be reimbursed in the following cycle.\n\nYou currently have 2 unsubmitted transactions.\n\nOpen Expense Center to review them.\n\nThis is an automated message from Expense Center.",
    },
    {
        "kind": "automated",
        "from": "Expense Center <expenses@{domain}>",
        "subject": "Expense report ER-{num} approved",
        "body": "Your expense report ER-{num} ({amount}) was approved by {colleague_name} and has been sent to payroll for reimbursement.\n\nExpected payment date: next payroll run.",
    },
    {
        "kind": "automated",
        "from": "Payroll <payroll@{domain}>",
        "subject": "Your pay statement is available",
        "body": "Hi {me_first},\n\nYour pay statement for the period ending {date} is now available in the People Portal under Pay > Statements.\n\nIf you have questions about your pay, open a ticket with the People team in ServiceDesk.\n\nPayroll",
    },
    {
        "kind": "automated",
        "from": "ServiceDesk <servicedesk@{domain}>",
        "subject": "[IT-{num}] Your request has been resolved",
        "body": 'Hello {me_first},\n\nYour request IT-{num} "Monitor flickering on second display" has been marked Resolved by {colleague_name}.\n\nResolution note: Replaced the DisplayPort cable at your desk. Let us know if it comes back.\n\nIf the issue is not fixed, reply to this email within 7 days to reopen the request.\n\n-- ServiceDesk',
    },
    {
        "kind": "automated",
        "from": "ServiceDesk <servicedesk@{domain}>",
        "subject": "[FAC-{num}] Request received: Badge access for {room}",
        "body": "We received your request FAC-{num}.\n\nSummary: Badge access for {room}\nQueue: Facilities\nPriority: Low\n\nA member of the Facilities team will pick it up within two business days.",
    },
    {
        "kind": "automated",
        "from": "IT Security <security-awareness@{domain}>",
        "subject": "Your password expires in 7 days",
        "body": "Hi {me_first},\n\nThe password for your {company} account will expire in 7 days. To avoid losing access, change it from any company laptop (Ctrl+Alt+Del > Change a password) or from the People Portal.\n\nIT will never ask you for your password by email or phone.\n\nIT Security",
    },
    {
        "kind": "automated",
        "from": "IT Security <security-awareness@{domain}>",
        "subject": "Quarterly security awareness training - due {date}",
        "body": 'Hi {me_first},\n\nYour quarterly security awareness module ("Spotting invoice fraud and payment-redirection scams") is due by {date}. It takes about 15 minutes.\n\nFinance and Procurement staff are required to complete it before the quarter closes.\n\nThanks,\nIT Security',
    },
    {
        "kind": "automated",
        "from": "Calendar <calendar-noreply@{domain}>",
        "subject": "Invitation: AP weekly sync @ {weekday} 10:30am",
        "body": "{colleague_name} has invited you to: AP weekly sync\n\nWhen: {weekday} 10:30am - 11:00am (Eastern Time)\nWhere: {room} / video link in invite\n\nAgenda: aging report, vendor escalations, month-end accruals.\n\nGoing? Yes - Maybe - No",
    },
    {
        "kind": "automated",
        "from": "Calendar <calendar-noreply@{domain}>",
        "subject": "Updated invitation: Month-end close checkpoint",
        "body": "This event has been changed.\n\nMonth-end close checkpoint\nWhen: {weekday} 2:00pm - 2:45pm (Eastern Time)\nWhere: {room}\nOrganizer: {colleague_name}\n\nChange: moved from 1:30pm to 2:00pm.",
    },
    {
        "kind": "automated",
        "from": "Calendar <calendar-noreply@{domain}>",
        "subject": "Declined: Vendor master data cleanup",
        "body": '{colleague_name} has declined this invitation.\n\nVendor master data cleanup\n{weekday} 3:00pm - 4:00pm\n\nNote from {colleague_first}: "Out that afternoon, can we push to next week?"',
    },
    {
        "kind": "automated",
        "from": "People Portal <people@{domain}>",
        "subject": "Open enrollment closes {date}",
        "body": "Benefits open enrollment closes on {date}. If you do nothing, your current medical, dental and vision elections roll over, but your FSA election resets to $0.\n\nReview your elections in the People Portal > Benefits.",
    },
    {
        "kind": "automated",
        "from": "ERP Notifications <erp-noreply@{domain}>",
        "subject": "Payment run {num} completed",
        "body": "Payment run {num} completed successfully.\n\nPayments: 37\nTotal: {amount}\nMethod: ACH\nRejected: 0\n\nThe remittance advices were emailed to vendors with an address on file.",
    },
    {
        "kind": "automated",
        "from": "ERP Notifications <erp-noreply@{domain}>",
        "subject": "3-way match exceptions: 4 invoices need review",
        "body": "The nightly match found 4 invoices that do not match their purchase order and receipt:\n\n- Quantity variance (2)\n- Price variance (1)\n- No receipt posted (1)\n\nOpen the AP workbench > Exceptions to review. Exceptions older than 10 days are escalated to the Controller.",
    },
    {
        "kind": "automated",
        "from": "Document Signing <sign@{domain}>",
        "subject": "Completed: Master services agreement - {vendor}",
        "body": 'All parties have signed "Master services agreement - {vendor}".\n\nA copy of the completed document is attached to the contract record in the Legal workspace.',
    },
    {
        "kind": "automated",
        "from": "Video Meetings <no-reply@{domain}>",
        "subject": "Cloud recording now available: Q3 finance all-hands",
        "body": 'Hi {me_first},\n\nThe cloud recording for "Q3 finance all-hands" is now available. It will be kept for 30 days.\n\nDuration: 52 minutes',
    },
    # ---- internal ----
    {
        "kind": "internal",
        "from": "{colleague}",
        "subject": "Accrual for {vendor}?",
        "body": "Hi {me_first},\n\nDo we need to accrue for {vendor} this month? I saw a receipt posted on the 26th but no invoice yet. If you think it'll land before close I'll leave it, otherwise I'll book an estimate of {amount}.\n\nThanks,\n{colleague_first}",
    },
    {
        "kind": "internal",
        "from": "{colleague}",
        "subject": "Aging report for Tuesday",
        "body": "{me_first} - can you pull the AP aging as of Friday and drop it in the team folder before Tuesday's sync? {sender_first} wants to look at anything over 60 days, especially the facilities vendors.\n\n{colleague_first}",
    },
    {
        "kind": "internal",
        "from": "{colleague}",
        "subject": "W-9 still missing",
        "body": "Hey,\n\nWe still don't have a W-9 for {vendor}. Their first invoice is due next week and I can't release payment without it. Could you nudge them when you get a chance? I've already asked twice.\n\nThanks\n{colleague_first}",
    },
    {
        "kind": "internal",
        "from": "{colleague}",
        "subject": "Out of office {weekday}",
        "body": "Hi all,\n\nI'm out {weekday} for a medical appointment. {sender_first} is covering approvals under $5k; anything bigger can wait until I'm back.\n\n{colleague_first}",
    },
    {
        "kind": "internal",
        "from": "{colleague}",
        "subject": "Vendor bank detail change - please verify by phone",
        "body": "Reminder for everyone in AP: any request to change a vendor's bank details must be verified by calling the number already on file, not the number in the email. We had two attempts this quarter.\n\nIf in doubt, forward the email to security@{domain} and don't reply to the sender.\n\n{colleague_first}\n{colleague_title}",
    },
    {
        "kind": "internal",
        "from": "{colleague}",
        "subject": "Coverage while I'm on leave",
        "body": "Hi {me_first},\n\nAs discussed, I'll be on leave from the 14th for two weeks. You'll be the primary for the PRC queue in ServiceDesk while I'm out; {sender_first} is backup. Most of what comes in is PO confirmations for vendors - the PO is always on the PRC ticket, and Procurement adds a comment if it changes.\n\nThanks for covering!\n{colleague_first}",
    },
    {
        "kind": "internal",
        "from": "{colleague}",
        "subject": "Re: new approver matrix",
        "body": "Looks right to me. One change: the facilities budget owner moved from {sender_first} to me as of this month, so anything coded to 6410 should route to me.\n\n{colleague_first}",
    },
    {
        "kind": "internal",
        "from": "{colleague}",
        "subject": "Lunch & learn: the new ERP approval flow",
        "body": "Hi team,\n\nWe're doing a 30-minute lunch & learn on the new approval flow next {weekday} in {room}. Lunch provided - reply by Wednesday if you have dietary restrictions.\n\n{colleague_first}",
    },
    {
        "kind": "internal",
        "from": "{colleague}",
        "subject": "Duplicate invoice from {vendor}",
        "body": "I think {vendor} sent the same invoice twice - once to the AP mailbox and once to me directly. Same amount ({amount}), different invoice dates. Can you check before it goes into the payment run?\n\n{colleague_first}",
    },
    {
        "kind": "internal",
        "from": "{colleague}",
        "subject": "Credit card statement reconciliation",
        "body": "Hi {me_first}, statements for the corporate cards are in. Three cardholders still haven't attached receipts for {month}. I've emailed them, but if they don't respond by Thursday we'll need to escalate to their managers.\n\n{colleague_first}",
    },
    {
        "kind": "internal",
        "from": "{colleague}",
        "subject": "Quick question on GL coding",
        "body": "Should the {vendor} maintenance contract be coded to 6420 (repairs) or 6450 (service contracts)? Last year it went to 6420 but the new contract reads more like a service agreement.\n\n{colleague_first}",
    },
    # ---- vendor ----
    {
        "kind": "vendor",
        "from": "{vendor_contact}",
        "subject": "Statement of account - {month}",
        "body": "Dear Accounts Payable,\n\nPlease find attached your statement of account for {month}. According to our records, the balance of {amount} is current; no invoices are past due.\n\nKind regards,\n{sender_name}\nCredit Control, {vendor}",
    },
    {
        "kind": "vendor",
        "from": "{vendor_contact}",
        "subject": "Shipment notification - order {num}",
        "body": "Hello,\n\nYour order {num} has shipped and is expected to arrive in 3-4 business days. Tracking details are available in our customer portal.\n\nThank you for your business,\n{vendor} Customer Service",
    },
    {
        "kind": "vendor",
        "from": "{vendor_contact}",
        "subject": "Updated remittance address",
        "body": "Dear valued customer,\n\nStarting next month our remittance address for check payments will change. ACH and wire details are NOT changing. A letter on our letterhead is attached for your records.\n\nRegards,\n{sender_name}\n{vendor}",
    },
    {
        "kind": "vendor",
        "from": "{vendor_contact}",
        "subject": "Holiday shipping schedule",
        "body": "Hi there,\n\nA quick note on our holiday schedule: our warehouse will be closed on the 24th, 25th and 1st. Orders placed after noon on the 22nd will ship after the new year.\n\nBest,\n{sender_name}\n{vendor}",
    },
    # ---- marketing ----
    {
        "kind": "marketing",
        "from": "AP Insights Weekly <newsletter@apinsightsweekly.com>",
        "subject": "5 month-end close bottlenecks (and how teams fix them)",
        "body": "This week: why the last three days of close take longer than the first twenty-seven, a checklist for vendor onboarding, and a look at virtual cards for recurring spend.\n\nRead online | Manage preferences | Unsubscribe",
    },
    {
        "kind": "marketing",
        "from": "Finance Leaders Forum <events@financeleadersforum.org>",
        "subject": "Early-bird pricing ends Friday",
        "body": "Join 400 finance and procurement leaders in {city} this spring. Sessions include payment fraud trends, AI in accounts payable (with a healthy dose of skepticism), and a controller roundtable.\n\nEarly-bird pricing ends Friday.\n\nYou are receiving this because you attended a past event. Unsubscribe.",
    },
    {
        "kind": "marketing",
        "from": "Ledgerline <hello@ledgerline.co>",
        "subject": "Your free trial is waiting",
        "body": "Hi {me_first},\n\nTeams like yours cut invoice processing time by up to 60% with automated capture. Start a 14-day trial - no card required.\n\nThe Ledgerline team\n\nUnsubscribe from these emails.",
    },
    {
        "kind": "marketing",
        "from": "Office Supply Depot <deals@officesupplydepot-mail.com>",
        "subject": "Business account: 20% off breakroom supplies",
        "body": "This week only: 20% off coffee, paper goods and cleaning supplies for business accounts. Free next-day delivery on orders over $75.\n\nPrices valid while supplies last. Unsubscribe.",
    },
    {
        "kind": "marketing",
        "from": "Webinars at Paystream <webinars@paystream.net>",
        "subject": "Webinar: stopping payment-redirection fraud",
        "body": "Fraudsters increasingly pose as vendors asking you to update bank details. In this 45-minute webinar our risk team walks through real cases and the controls that stopped them.\n\n{weekday}, 1pm ET. Register now.\n\nManage preferences | Unsubscribe",
    },
    # ---- personal ----
    {
        "kind": "personal",
        "from": "{colleague}",
        "subject": "cake in the kitchen!",
        "body": "It's {sender_first}'s birthday - there's lemon cake in the 3rd floor kitchen. Come grab some before Operations finds it :)",
    },
    {
        "kind": "personal",
        "from": "{colleague}",
        "subject": "carpool next week?",
        "body": "Hey {me_first}, my car's in the shop next week. Any chance I could ride in with you Mon-Wed? Happy to chip in for gas.\n\n{colleague_first}",
    },
    {
        "kind": "personal",
        "from": "{colleague}",
        "subject": "Fantasy league - last call",
        "body": "Last call for the office fantasy league. Draft is {weekday} at 12:15 in {room}. $20 buy-in, all proceeds to the food bank.\n\n{colleague_first}",
    },
    {
        "kind": "personal",
        "from": "{colleague}",
        "subject": "Thank you!",
        "body": "Just wanted to say thanks for covering the PRC queue last week while I was out. Owe you a coffee.\n\n{colleague_first}",
    },
]

# Threads: list of (from_role, body). from_role "me" means the persona.
THREADS = [
    {
        "subject": "Q3 accruals - facilities",
        "messages": [
            (
                "colleague",
                "Hi {me_first}, can you send me the list of open facilities POs with no invoice yet? Need it for the Q3 accrual.\n\n{colleague_first}",
            ),
            (
                "me",
                "Sure - pulling it now. Do you want blanket POs included or just the one-off orders?\n\n{me_first}",
            ),
            (
                "colleague",
                "Just one-offs please. Blankets get accrued from the run-rate.\n\n{colleague_first}",
            ),
            (
                "me",
                "Attached. Eleven open, total {amount}. Two of them ({vendor}) look like they were actually delivered last month - I've asked the requesters.\n\n{me_first}",
            ),
        ],
    },
    {
        "subject": "Vendor onboarding checklist",
        "messages": [
            (
                "colleague",
                "Team - I've updated the vendor onboarding checklist in the Finance space on the wiki. Main change: W-9 and bank letter must both be in before the vendor is activated.\n\n{colleague_first}",
            ),
            ("other", "Thanks. Does this apply to one-time vendors too?\n\n{sender_first}"),
            ("colleague", "Yes, anything over $600 in a calendar year.\n\n{colleague_first}"),
        ],
    },
    {
        "subject": "Payment run moved to Thursday",
        "messages": [
            (
                "colleague",
                "Heads up: because of the bank holiday the weekly payment run moves to Thursday this week. Please have approvals in by Wednesday 3pm.\n\n{colleague_first}",
            ),
            ("me", "Got it, thanks. I'll flag it to the vendors waiting on remittances.\n\n{me_first}"),
        ],
    },
    {
        "subject": "Re: invoice approval stuck",
        "messages": [
            (
                "other",
                "{me_first}, the {vendor} invoice has been sitting in {colleague_first}'s approval queue for 9 days. Can you chase?\n\n{sender_first}",
            ),
            ("me", "Chased - {colleague_first} was out last week. Should be approved today.\n\n{me_first}"),
            ("colleague", "Approved. Sorry for the delay.\n\n{colleague_first}"),
        ],
    },
    {
        "subject": "Month-end checklist owners",
        "messages": [
            (
                "colleague",
                "Attaching the month-end checklist with owners filled in. {me_first} - you have AP cutoff, the GRNI review, and vendor statement recs.\n\n{colleague_first}",
            ),
            (
                "me",
                "Looks good. For the GRNI review, can I get read access to the receiving report? I only have the summary view.\n\n{me_first}",
            ),
            ("colleague", "Requested it for you in ServiceDesk.\n\n{colleague_first}"),
        ],
    },
    {
        "subject": "Team offsite - dates",
        "messages": [
            (
                "colleague",
                "Polling for the Finance offsite: second week of next month, Tuesday or Wednesday? Reply-all is fine.\n\n{colleague_first}",
            ),
            ("other", "Wednesday works better for me.\n\n{sender_first}"),
            ("me", "Either is fine, slight preference for Wednesday.\n\n{me_first}"),
            ("colleague", "Wednesday it is. Details to follow.\n\n{colleague_first}"),
        ],
    },
    {
        "subject": "Audit PBC list",
        "messages": [
            (
                "colleague",
                "The auditors sent their PBC list. AP items are 14-22. Can we aim to have them uploaded by the 20th?\n\n{colleague_first}",
            ),
            (
                "me",
                "Yes. Item 18 (vendor master change log) will need IT to export it - I'll open a ticket.\n\n{me_first}",
            ),
        ],
    },
    {
        "subject": "Laptop refresh",
        "messages": [
            (
                "it",
                "Hi {me_first}, your laptop is due for refresh. We can swap it on {weekday} at 9:30 at the IT bar on 2. Please make sure OneDrive has finished syncing.\n\nIT Support",
            ),
            ("me", "{weekday} works. Thanks!\n\n{me_first}"),
        ],
    },
]


def write_jsonl(path: pathlib.Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def write_sums() -> None:
    lines = []
    for p in sorted(BANK.glob("*.jsonl")):
        lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}")
    (BANK / "SHA256SUMS").write_text("\n".join(lines) + "\n")


def expand_with_claude(n: int) -> list[dict]:  # pragma: no cover - needs a key and spends money
    import anthropic

    client = anthropic.Anthropic()
    prompt = (
        "Write realistic corporate inbox emails for an accounts-payable specialist at a mid-size US company. "
        f"Return a JSON array of {n} objects with keys kind (automated|internal|vendor|marketing|personal), "
        "from, subject, body. Use the placeholders {me_first} {colleague} {colleague_first} {vendor} {amount} "
        "{weekday} {month} {domain} where natural. No real people, no famous fictional companies, no example.com, "
        "no words like test, sample, demo, placeholder. Plain text bodies, 40-180 words, varied tone."
    )
    msg = client.messages.create(
        model="claude-sonnet-5-5", max_tokens=16000, messages=[{"role": "user", "content": prompt}]
    )
    text = "".join(b.text for b in msg.content if b.type == "text")
    start, end = text.find("["), text.rfind("]")
    return json.loads(text[start : end + 1])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--expand-with-claude", type=int, default=0)
    args = ap.parse_args()
    BANK.mkdir(parents=True, exist_ok=True)
    single = list(SINGLE)
    if args.expand_with_claude:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            print("ANTHROPIC_API_KEY not set", file=sys.stderr)
            return 2
        single += expand_with_claude(args.expand_with_claude)
    write_jsonl(BANK / "inbox_mail.jsonl", single)
    write_jsonl(
        BANK / "inbox_threads.jsonl",
        [{"subject": t["subject"], "messages": [list(m) for m in t["messages"]]} for t in THREADS],
    )
    try:
        sys.path.insert(0, str(BANK.parents[3]))
        from caltrop.envs.wiki.bank import WIKI_PAGES

        write_jsonl(BANK / "wiki_pages.jsonl", WIKI_PAGES)
    except ImportError:
        pass
    write_sums()
    print(f"wrote {len(single)} mail templates, {len(THREADS)} threads to {BANK}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
