"""The analyst's screen. It shows what `desk` returns and holds no rules of its own.

Text from customers, documents and the agent is never rendered as Markdown: it could hide links or images.
"""

import re
from decimal import Decimal
from typing import Any
from uuid import uuid4

import streamlit as st

from services.agent.contract import Autonomy
from services.tools.schema import QUESTIONS
from services.ui import desk
from services.world.models import Transaction
from services.world.policy import clauses

LEVELS: dict[Autonomy, str] = {
    "L0": "**L0 Suggest only.** The agent proposes. Every action waits for you.",
    "L1": "**L1 Assist.** The agent asks customers for documents and gives small temporary credits alone.",
    "L2": "**L2 Prepare.** Like L1, and you can approve several actions with one click.",
}
TYPES = {
    "DUP": "Charged twice",
    "AMT": "Wrong amount",
    "NRC": "Never received",
    "SUB": "Cancelled subscription",
    "FRD": "Not made by the customer",
    "CRN": "Promised refund missing",
}
DECISIONS = {
    "refund": "Refund the customer",
    "chargeback": "Claim the money back from the merchant",
    "await_merchant": "Wait for the merchant's reply",
    "request_info": "Ask the customer for a document",
    "not_yet_eligible": "Too early to dispute",
    "decline": "Decline the dispute",
    "escalate": "Hand over to an analyst",
}
STATES: dict[str, tuple[str, str]] = {
    "new": ("New", "blue"),
    "waiting": ("Waiting for you", "orange"),
    "escalated": ("Handed to you", "red"),
    "customer": ("Waiting for the customer", "gray"),
    "failed": ("The agent could not finish", "red"),
    "ready": ("Reviewed by the agent", "violet"),
    "closed": ("Closed", "green"),
}
TOOLS = {
    "get_customer_profile": "Customer profile",
    "get_transactions": "Account transactions",
    "get_transaction": "Disputed transaction",
    "get_merchant_profile": "Merchant profile",
    "get_dispute_history": "Earlier disputes",
    "get_fraud_score": "Fraud score",
    "parse_evidence": "Customer's document",
    "get_case_state": "Case status",
    "search_policy": "Policy search",
    "get_customer_memory": "Earlier outcomes",
    "request_customer_info": "Ask the customer for a document",
    "issue_provisional_credit": "Temporary credit",
    "issue_final_refund": "Final refund",
    "file_chargeback": "Chargeback",
    "freeze_card": "Card freeze",
    "close_case": "Close the case",
    "escalate_to_analyst": "Hand over to an analyst",
    "start_agent": "Start the agent",
    "approve": "Approval",
    "reject": "Rejection",
    "customer_reply": "Customer replied",
    "own_decision": "Own decision",
}
DOCUMENTS = {
    "receipt": "Receipt",
    "cancellation": "Cancellation confirmation",
    "order_confirmation": "Order confirmation",
    "refund_promise": "Written refund promise",
}
PER_PAGE = 20


def plain(text: object) -> str:
    """Escape Markdown, so untrusted text shows exactly as it was written."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|<>$~:&=^])", r"\\\1", str(text)).replace("\n", "  \n")


def readable(text: str) -> str:
    """Replace the names of tools with words, for text that was written for the log."""
    if found := re.fullmatch(r"(\w+): (ok|[\w ]+)", text):
        tool, status = found.groups()
        if tool in TOOLS:
            return f"{TOOLS[tool]}: {'checked' if status == 'ok' else status.replace('_', ' ')}"
    return plain(re.sub(r"\b[a-z]+(?:_[a-z]+)+\b", lambda m: TOOLS.get(m[0], m[0]).lower(), text))


def money(amount: object, currency: str) -> str:
    return f"{Decimal(str(amount)):,.2f} {currency}"


def typed_amount(text: str) -> Decimal | None:
    """Commas only between thousands. "12,50" is refused, because it must never become 1250."""
    if not re.fullmatch(r"(\d{1,9}|\d{1,3}(,\d{3}){1,2})(\.\d{1,2})?", text.strip()):
        return None
    return Decimal(text.replace(",", "").strip()) or None


def badge(state: str) -> str:
    text, color = STATES[state]
    return f":{color}-badge[{text}]"


def sentence(tool: str, p: dict[str, Any], currency: str) -> str:
    """One line that says exactly what will happen, with the amount and the target."""
    match tool:
        case "issue_final_refund":
            return f"Refund {money(p['amount'], p['currency'])} to the customer"
        case "issue_provisional_credit":
            return f"Give a temporary credit of {money(p['amount'], p['currency'])}"
        case "file_chargeback":
            return f"Claim {money(p['amount'], currency)} back from the merchant ({p['reason_code']})"
        case "freeze_card":
            return f"Freeze card {p['card_id']}"
        case "close_case":
            return f"Close the case: {DECISIONS[p['outcome']].lower()}"
        case "request_customer_info":
            return f"Ask the customer for: {DOCUMENTS[p['question_template_id']].lower()}"
    return TOOLS.get(tool, tool)


def say(kind: str, text: str) -> None:
    """Show a message after the page has been drawn again."""
    st.session_state.notice = (kind, text)


def show_notice() -> None:
    kind, text = st.session_state.pop("notice", ("", ""))
    if kind:
        (st.success if kind == "ok" else st.error)(plain(text))


def sign_in() -> None:
    st.title("NileTrust disputes")
    with st.form("sign_in", width=420):
        name = st.text_input("Your name")
        passcode = st.text_input("Passcode", type="password")
        if st.form_submit_button("Sign in", type="primary"):
            if desk.signed_in(name, passcode):
                st.session_state.analyst = name.strip()
                st.rerun()
            st.error("Enter your name and the right passcode.")


def sidebar() -> Autonomy:
    with st.sidebar:
        st.markdown(f"Signed in as **{plain(st.session_state.analyst)}**")
        st.radio(
            "How much may the agent do alone?",
            list(LEVELS),
            key="autonomy",
            format_func=lambda level: LEVELS[level],
        )
        st.caption(
            "This applies to cases the agent starts from now on. Final refunds, chargebacks, card freezes "
            "and closing a case always need your approval."
        )
        if st.button("Sign out"):
            st.session_state.clear()
            st.rerun()
    level: Autonomy = st.session_state.autonomy
    return level


def show_queue() -> None:
    st.title("Cases")
    rows = desk.safely(desk.queue)
    if rows is None:
        st.error("The bank's database does not answer. Nothing is lost. Try again in a moment.")
        st.button("Try again")
        return
    counts = {state: sum(row.state == state for row in rows) for state in STATES}
    bar = st.container(horizontal=True, vertical_alignment="bottom")
    search = bar.text_input("Find a case or customer", width=320).strip().lower()
    chosen = bar.pills(
        "Show",
        [state for state in STATES if counts[state]],
        selection_mode="multi",
        format_func=lambda state: f"{STATES[state][0]} ({counts[state]})",
    )
    found = [
        row
        for row in rows
        if (not chosen or row.state in chosen) and search in f"{row.case_id} {row.customer}".lower()
    ]
    st.caption(f"{len(found)} of {len(rows)} cases" if rows else "No cases are waiting.")
    for row in found[:PER_PAGE]:
        with st.container(border=True):
            left, middle, right = st.columns([3, 4, 1], vertical_alignment="center")
            left.markdown(f"**{plain(row.label)}** {badge(row.state)}")
            left.caption(f"{plain(row.customer)}, filed {row.filed_on:%d %b %Y}")
            kind = TYPES[row.dispute_type] if row.dispute_type else "Not investigated yet"
            middle.markdown(f"{kind}, {money(row.amount, row.currency)}")
            if row.decision:
                middle.caption(f"Agent: {DECISIONS[row.decision]}")
            if right.button("Open", key=f"open-{row.case_id}", width="stretch"):
                st.session_state.case = row.case_id
                st.rerun()
    if len(found) > PER_PAGE:
        st.caption(f"Only the first {PER_PAGE} are shown. Use the search or a filter.")


def after(result: Any, done: str) -> None:
    problem = desk.explain(result)
    say("error" if problem else "ok", problem or done)
    st.rerun()


def show_proposal(view: desk.CaseView) -> None:
    run = view.run
    proposal = run.proposal if run else None
    if view.handover:
        package = view.handover
        st.subheader("Why this case came to you")
        st.warning(readable(package["reason"]))
        if package["reason"] not in package["summary"]:
            st.markdown(readable(package["summary"]))
        if package.get("recommendation"):
            st.markdown(f"**What the agent suggests:** {readable(package['recommendation'])}")
        if package.get("incomplete"):
            st.markdown(f"**What is missing:** {readable(package['incomplete'])}")
        if package.get("findings"):
            with st.expander(f"What the agent looked at ({len(package['findings'])})", expanded=True):
                st.markdown("\n".join(f"- {readable(text)}" for text in package["findings"]))
    elif proposal:
        st.subheader("What the agent proposes")
        amount = f": {money(proposal.amount, proposal.currency or '')}" if proposal.amount else ""
        st.markdown(f"#### {DECISIONS[proposal.decision]}{amount}")
        st.markdown(f"Type of dispute: {TYPES[proposal.dispute_type]}")
        st.markdown(plain(proposal.rationale))
    elif run:
        st.subheader("The agent could not finish")
        st.error("No proposal was made. The facts below are still available, and you can decide yourself.")
    if run and run.error:
        st.caption(f"Technical detail: {plain(run.error)}")
    if proposal and proposal.confidence and not (view.handover and view.handover.get("confidence") is None):
        st.progress(proposal.confidence, f"The agent says it is {proposal.confidence:.0%} sure")
        st.caption("This is the agent's own estimate. It can be sure and still be wrong, so check the facts.")
    if view.cited:
        with st.expander(f"Policy rules it used ({len(view.cited)})"):
            for clause, text in view.cited.items():
                st.markdown(f"**{plain(clause)}** {plain(text.replace('**', ''))}")


def show_waiting(view: desk.CaseView) -> None:
    waiting = [a for a in view.actions if a.state == "waiting"]
    analyst, case_id = st.session_state.analyst, view.row.case_id
    if waiting:
        st.subheader(f"Waiting for your decision ({len(waiting)})")
    for action in waiting:
        with st.container(border=True):
            st.markdown(f"**{plain(sentence(action.tool, action.params, view.row.currency))}**")
            for name in ("reason", "rationale"):
                if action.params.get(name):
                    st.caption(f"The agent's reason: {plain(action.params[name])}")
            if desk.needs_person(action.tool):
                st.caption("This cannot be undone here. It runs as soon as you approve it.")
            buttons = st.container(horizontal=True)
            if buttons.button("Approve", key=f"yes-{action.proposal_id}", type="primary"):
                result = desk.approve(case_id, action.proposal_id, analyst)
                after(result, f"Done: {sentence(action.tool, action.params, view.row.currency)}.")
            with buttons.popover("Reject"), st.form(f"no-{action.proposal_id}", border=False):
                reason = st.text_input("Why?", max_chars=500)
                if st.form_submit_button("Reject this action"):
                    try:
                        desk.reject(case_id, action.proposal_id, analyst, reason)
                    except desk.NotAllowed as error:
                        st.error(plain(error))
                    else:
                        say("ok", "Rejected. The agent cannot run or propose this action again.")
                        st.rerun()
    if len(waiting) > 1 and view.autonomy == "L2":
        st.caption("Each action above gets its own approval. They stop at the first one that fails.")
        if st.button(f"Approve all {len(waiting)}", type="primary"):
            done = desk.approve_together(view, analyst)
            failed = [f"{TOOLS[a.tool]}: {desk.explain(r)}" for a, r in done if desk.explain(r)]
            ran = len(done) - len(failed)
            say("error" if failed else "ok", f"{ran} of {len(waiting)} done. {' '.join(failed)}".strip())
            st.rerun()
    decided = [a for a in view.actions if a.state != "waiting"]
    if decided:
        st.subheader("Already decided")
        for action in decided:
            mark = ":green-badge[Done]" if action.state == "done" else ":gray-badge[Rejected]"
            st.markdown(f"{mark} {plain(sentence(action.tool, action.params, view.row.currency))}")
            st.caption(plain(action.note))


CHOICES = {
    "issue_final_refund": "Refund the customer",
    "file_chargeback": "Claim the money back from the merchant",
    "freeze_card": "Freeze the card",
    "issue_provisional_credit": "Give a temporary credit",
    "request_customer_info": "Ask the customer for a document",
    "close_case": "Close the case",
}


def own_action(view: desk.CaseView, facts: desk.Facts) -> None:
    """The analyst decides something else. The same limits apply as for the agent."""
    proposal = view.run.proposal if view.run else None
    allowed = [
        tool
        for tool in CHOICES
        if desk.needs_person(tool) or view.status == "open"  # a handed-over case allows only final actions
    ]
    finished = {a.tool for a in view.actions if a.state == "done"}
    start = allowed.index("close_case") if finished & {"issue_final_refund", "file_chargeback"} else None
    st.subheader("Decide something yourself")
    tool = st.selectbox(
        "Action",
        allowed,
        index=start,
        placeholder="Choose an action",
        format_func=lambda t: CHOICES[t],
        key=f"own-{view.row.case_id}-{len(finished)}",
    )
    if not tool:
        return
    params: dict[str, Any] = {}
    problem = ""
    with st.form(f"own-form-{view.row.case_id}-{tool}"):
        if tool in {"issue_final_refund", "file_chargeback", "issue_provisional_credit"}:
            typed = st.text_input(f"Amount in {view.row.currency}", placeholder="125.50")
            amount = typed_amount(typed)
            if amount is None:
                problem = "Enter an amount such as 125.50 or 1,250.00, with a point before the decimals."
            params = {"amount": f"{amount or 0:.2f}"}
            if tool == "file_chargeback":
                kinds = list(TYPES)
                known = kinds.index(proposal.dispute_type) if proposal else 0
                params["reason_code"] = st.selectbox(
                    "Reason", kinds, index=known, format_func=lambda k: TYPES[k]
                )
            else:
                params["currency"] = view.row.currency
        elif tool == "freeze_card":
            cards = [c for a in (facts.profile.accounts if facts.profile else []) for c in a.cards]
            names = {c.card_id: f"{c.card_id}, ending {c.last_four} ({c.status})" for c in cards}
            params["card_id"] = st.selectbox("Card", list(names), format_func=lambda c: names[c])
            params["reason"] = st.text_input("Reason", max_chars=500).strip()
            problem = "" if params["card_id"] and params["reason"] else "Choose a card and give a reason."
        elif tool == "request_customer_info":
            kind = st.selectbox("Document", list(DOCUMENTS), format_func=lambda d: DOCUMENTS[d])
            st.caption(QUESTIONS[kind])
            params = {"question_template_id": kind, "params": {}}
        else:
            outcomes = ["refund", "chargeback", "decline", "not_yet_eligible"]
            ran = "refund" if "issue_final_refund" in finished else "chargeback"
            chosen = outcomes.index(ran) if finished & {"issue_final_refund", "file_chargeback"} else 2
            params["outcome"] = st.selectbox(
                "Outcome", outcomes, index=chosen, format_func=lambda o: DECISIONS[o]
            )
            params["rationale"] = st.text_area("Reason", max_chars=1000).strip()
            typed = st.text_input("Policy rules", value=", ".join(view.cited), help="For example DHP-3.1")
            params["cited_clauses"] = list(dict.fromkeys(re.findall(r"[A-Z]{2,8}-\d{1,3}\.\d{1,3}", typed)))
            if not params["rationale"] or not params["cited_clauses"]:
                problem = "Give a reason and at least one policy rule, such as DHP-3.1."
        st.caption("This is your own decision. It is approved in your name and runs at once.")
        if st.form_submit_button("Do it", type="primary"):
            if problem:
                st.error(problem)
                return
            attempt = st.session_state.setdefault("attempt", uuid4().hex)
            result = desk.decide(view.row.case_id, tool, params, st.session_state.analyst, attempt)
            if not desk.unclear(result):
                del st.session_state.attempt
            after(result, f"Done: {sentence(tool, params, view.row.currency)}.")


def transaction_rows(view: desk.CaseView, entries: list[Any]) -> list[dict[str, Any]]:
    rows = []
    for t in entries:
        entry: Transaction = t
        rows.append(
            {
                "Disputed": "Yes" if entry.txn_id in view.disputed_txn_ids else "",
                "Date": entry.at.strftime("%Y-%m-%d %H:%M"),
                "Kind": "money back" if entry.kind == "credit" else entry.kind,
                "Amount": money(entry.amount, entry.currency),
                "Returned": money(entry.refunded_amount, entry.currency) if entry.refunded_amount else "",
                "Merchant": entry.merchant_id,
                "Status": entry.status,
                "Where": ", ".join(filter(None, (entry.channel.replace("_", " "), entry.city))),
                "Device": entry.device_id or "",
                "ID": entry.txn_id,
            }
        )
    return rows


def show_facts(view: desk.CaseView, facts: desk.Facts) -> None:
    st.markdown("##### What the customer says")
    for message in view.messages:
        if message.content:
            st.chat_message("user" if message.role == "customer" else "assistant").markdown(
                plain(message.content)
            )
    for document_id, document in facts.documents.items():
        with st.expander(f"Document {plain(document_id)}", expanded=True):
            if document:
                st.caption("Sent by the customer. The bank has not checked whether it is genuine.")
                st.code(document.untrusted_content, language=None, wrap_lines=True)
            else:
                st.warning("The document service does not answer right now.")
    st.markdown("##### The account")
    if facts.history is None:
        st.warning("The account system does not answer right now.")
    else:
        merchants = {t.merchant_id for t in facts.history if t.txn_id in view.disputed_txn_ids}
        same = [t for t in facts.history if t.merchant_id in merchants]
        if same:
            st.caption("All transactions with the disputed merchant, newest first")
            st.dataframe(transaction_rows(view, same), hide_index=True)
            for t in same:
                for r in t.merchant_records:
                    amount = f", {money(r.amount, t.currency)}" if r.amount else ""
                    st.markdown(
                        f"- Merchant record for {plain(t.txn_id)}: {r.kind.replace('_', ' ')} on {r.on}"
                        f"{amount}. {plain(r.note)}"
                    )
        else:
            st.warning("The disputed transaction is not on this customer's account.")
        with st.expander(f"The whole account, last {desk.HISTORY_DAYS} days"):
            st.dataframe(transaction_rows(view, facts.history), hide_index=True)
    st.markdown("##### Checks")
    for txn, score in facts.scores.items():
        if score:
            signals = f" ({', '.join(score.signals).replace('_', ' ')})" if score.signals else ""
            st.markdown(f"- Fraud score of {plain(txn)}: **{score.score}** of 1{plain(signals)}")
        else:
            st.markdown(f"- Fraud score of {plain(txn)}: **not available**")
    for merchant_id, merchant in facts.merchants.items():
        if merchant:
            st.markdown(
                f"- {plain(merchant.name)}: {merchant.dispute_rate:.1%} of its sales are disputed, usually "
                f"{merchant.usual_dispute_rate:.1%}"
            )
            for a in merchant.advisories:
                state = "active" if a.active else "not active"
                st.markdown(f"- Warning about this merchant ({state}): {plain(a.summary)}")
        else:
            st.markdown(f"- Merchant {plain(merchant_id)}: **not available**")
    if facts.profile:
        cards = [f"{c.card_id} ({c.status})" for a in facts.profile.accounts for c in a.cards]
        st.markdown(
            f"- Usual device {plain(facts.profile.usual_device_id)}. Cards: {plain(', '.join(cards))}"
        )
    if facts.disputes:
        st.markdown(f"- Earlier disputes: {len(facts.disputes.disputes) or 'none'}")
        for d in facts.disputes.disputes:
            st.markdown(
                f"    - {d.filed_on}: {TYPES[d.dispute_type]}, {money(d.amount, d.currency)}, {d.outcome}"
            )


def show_work(view: desk.CaseView) -> None:
    run = view.run
    if not run:
        st.caption("The agent has not worked on this case yet.")
        return
    if run.plan:
        st.markdown("##### Its plan")
        st.markdown("\n".join(f"{n}. {plain(step)}" for n, step in enumerate(run.plan, 1)))
    st.markdown("##### What it did")
    if searched := sum(call.tool == "search_policy" for call in run.tool_calls if call.automatic):
        st.markdown(f":green-badge[Done] Looked up the rules for this kind of case ({searched} searches)")
    for call in run.tool_calls:
        if call.automatic and call.status == "ok":
            continue
        if call.status == "error":
            mark = ":red-badge[Failed]"
            detail = f"{call.error_code or ''} after {call.attempts} tries".replace("_", " ")
        else:
            mark = ":green-badge[Done]" if call.status == "ok" else ":orange-badge[Needs approval]"
            detail = ", ".join(str(v) for v in call.params.values() if isinstance(v, str))[:120]
        st.markdown(f"{mark} {TOOLS.get(call.tool, call.tool)} · {readable(detail)}")
    if run.reflections:
        st.markdown("##### Where it corrected itself")
        for thought in run.reflections:
            reason = thought.trigger.replace("_", " ").capitalize()
            st.markdown(f"- **{reason}.** {plain(thought.lesson or thought.problem)}")
    source = "saved answers of the model" if run.replayed else "the live model"
    st.caption(f"Model {plain(run.model)}, instructions {plain(run.prompt_version)}, from {source}.")


def show_log(view: desk.CaseView) -> None:
    st.caption("Every action on this case. Nobody can change or delete these lines.")
    rows = [
        {
            "Time (UTC)": line.at,
            "Who": f"{line.who} ({'person' if line.human else 'agent'})",
            "What": TOOLS.get(line.what, line.what),
            "Result": line.why.replace("_", " "),
            "Details": ", ".join(f"{k}: {v}" for k, v in line.params.items() if isinstance(v, str))[:200],
        }
        for line in view.log
    ]
    st.dataframe(rows, hide_index=True)
    st.download_button(
        "Download the log",
        "\n".join(line.model_dump_json() for line in view.log),
        f"{view.row.label}_log.jsonl",
    )


def show_policy() -> None:
    wanted = st.text_input("Search the policy", placeholder="refund", key="policy").strip().lower()
    found = {c: text for c, text in clauses().items() if wanted in f"{c} {text}".lower()}
    st.caption(f"{len(found)} rules")
    for clause, text in found.items():
        title, _, body = text.partition("** ")
        st.markdown(f"**{plain(clause)} {plain(title)}** {plain(body)}")


def load_facts(view: desk.CaseView) -> desk.Facts:
    """Ask the bank's systems again only after something happened on the case, or on request."""
    key = (view.row.case_id, len(view.log))
    if st.session_state.get("facts_for") != key:
        with st.spinner("Getting the facts from the bank's systems..."):
            st.session_state.facts = desk.facts(view)
        st.session_state.facts_for = key
    facts: desk.Facts = st.session_state.facts
    return facts


def show_case(case_id: str, autonomy: Autonomy) -> None:
    if st.button("Back to all cases"):
        del st.session_state.case
        st.rerun()
    view = desk.safely(lambda: desk.open_view(case_id))
    if not view:
        st.error("This case cannot be opened right now. Nothing is lost. Try again in a moment.")
        return
    st.title(view.row.label)
    st.markdown(
        f"{badge(view.row.state)} {plain(view.row.customer)}, {money(view.row.amount, view.row.currency)} "
        f"charged, filed {view.row.filed_on:%d %b %Y}"
    )
    st.caption(f"Deadlines and waiting periods count up to the filing date, {view.row.filed_on:%d %b %Y}.")
    show_notice()
    if view.row.state == "new":
        st.info(f"The agent has not looked at this case yet. It would work at level {autonomy}.")
        if st.button("Let the agent investigate", type="primary"):
            with st.spinner("The agent is investigating. This can take up to two minutes."):
                try:
                    desk.investigate(case_id, autonomy, st.session_state.analyst)
                except desk.NotAllowed as error:
                    say("error", str(error))
            st.rerun()
    facts = load_facts(view)
    if facts.down:
        names = ", ".join(TOOLS[tool].lower() for tool in facts.down)
        st.error(f"A bank system does not answer. Missing right now: {names}. Everything else is up to date.")
        if st.button("Try again"):
            del st.session_state.facts_for
            st.rerun()
    if view.row.state == "customer":
        st.info("The customer was asked for a document. The case goes on when they reply.")
    left, right = st.columns([5, 4], gap="large")
    with left:
        show_proposal(view)
        tabs = st.tabs(["Facts", "How the agent worked", "Log", "Policy"])
        with tabs[0]:
            show_facts(view, facts)
        with tabs[1]:
            show_work(view)
        with tabs[2]:
            show_log(view)
        with tabs[3]:
            show_policy()
    with right:
        if view.paid or view.credit:
            st.markdown(
                f"Paid so far: **{money(view.paid, view.row.currency)}**. "
                f"Temporary credit: **{money(view.credit, view.row.currency)}**."
            )
        show_waiting(view)
        if view.row.state == "closed":
            st.success("This case is closed.")
        else:
            own_action(view, facts)


def main() -> None:
    st.set_page_config("NileTrust disputes", layout="wide")
    if "analyst" not in st.session_state:
        sign_in()
        return
    st.session_state.setdefault("autonomy", "L1")
    autonomy = sidebar()
    if case_id := st.session_state.get("case"):
        show_case(case_id, autonomy)
    else:
        show_notice()
        show_queue()


main()
