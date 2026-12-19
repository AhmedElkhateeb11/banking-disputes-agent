# ADR 0007: The analyst workbench is a Streamlit app without rules of its own

Status: accepted, 2026-12-18

## Context
Analysts need one screen to see what the agent did, approve or reject each action, and decide something else. One person builds it in two days, and at least five people test it.

## Options
1. **React.** Full control over the screen, but it needs its own API, build and tests.
2. **Streamlit.** Python only, so it reuses our typed models. Every click reruns the page, and layout control is limited.

## Decision
Streamlit, split in two parts:

- `services/ui/app.py` draws the screen. `services/ui/desk.py` does the work and can be tested without a browser.
- Neither holds a rule about money. An action on the screen goes through the same bank tools as the agent's, so amounts, ownership and approvals are checked there.
- The screen has the owner login, because only that role may issue an approval. It is the only long-running service with both that login and a page for people, so it sits behind a passcode.
- Text from customers, documents and the model is escaped and never shown as formatting, links or images.
- The agent answers only to signed requests. The screen signs one for a single case.
- The confidence bar says that it is the agent's own estimate. On the dev set it stays near 0.9 when the agent is wrong.

## Consequences
- One shared passcode and a typed name are enough for a local demo, not for a bank. A real one needs single sign-on, because the name goes into the audit log.
- The agent's results are stored with the case. The three-agent version can replace the single agent without a change to the screen.
- The limits of the screen are measured with people: see [the human tests](../human_tests/README.md).
