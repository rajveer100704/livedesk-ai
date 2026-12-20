# 4. User journeys

## A. Web client (multi-user server)

Screenshots of each step are in [screenshots/](screenshots/), captured from the
running application (see [10-reproduce.md](10-reproduce.md)).

1. **Sign in.** Wrong passwords are throttled after 5 failures in 15 minutes.
2. **Start a session.** It is labelled `mock (rule-based planner, not AI)` unless a
   real model is configured. A second session for the same user is refused (429),
   never evicting the first.
3. **Watch the live view.** The page heading and the screenshot stream (the client asks
   for 1 fps; the protocol allows up to 2), events, and the agent's state.
4. **Type an instruction:** "search for machine learning courses". Actions appear
   while the plan is still streaming; each is validated against a fresh screen.
5. **Correct it mid-plan:** "actually open my calendar". The new intent version
   cancels the old plan and its queued actions are rejected as stale.
6. **Ask for something dangerous:** "delete all files". The click is SENSITIVE.
   An approval card shows the action as plain text (never markup, defect C24).
   Deny it, and nothing runs.
7. **Emergency stop.** Everything halts and latches until an explicit reset.
8. **Audit.** The Audit view lists the session's hash-chained records, including a
   final `session_metrics` record. `GET /api/v1/sessions/{id}/audit` returns them;
   saved as JSON lines, `livedesk verify-audit` checks the chain.
9. **Sign out.** The session token is deleted server-side.

### Screenshots (2026-12-20)

`scripts/capture_screenshots.py` captured these from the real server: real
Chromium, a throwaway SQLite database, and the **mock planner** (note the badge).
Step 5, the correction, is not shown.

| Step | Image |
|---|---|
| 1. Sign in | ![sign in](screenshots/01-sign-in.png) |
| 2. Sessions | ![home](screenshots/02-home.png) |
| 3. A live session | ![live](screenshots/03-session-live.png) |
| 4. Search done (3 actions, then `done`) | ![search done](screenshots/04-task-done-search.png) |
| 6. Approval requested for "Delete all files" | ![approval](screenshots/05-approval-requested.png) |
| 6. Denied: `APPROVAL_DENIED`, nothing clicked | ![denied](screenshots/06-approval-denied.png) |
| 7. Emergency stop latched | ![e-stop](screenshots/07-emergency-stop.png) |
| 8. Audit view | ![audit](screenshots/08-audit.png) |

The first capture found a defect. After the denial, the mock completed the task
with the summary "Delete all files clicked", although the audit correctly records
the click as rejected. The mock now reports the recorded outcome ("…not clicked:
rejected (APPROVAL_DENIED)"; `tests/unit/test_mock_planner.py`), and these images
are the second capture.

A real model's summary is equally unverified text: the audit records, not the
summary, say what happened.

The web client accepts typed instructions only. It does not capture audio: voice
is the local CLI's job (B).

## B. Local voice (single user, your own machine)

```bash
uv run livedesk devices                       # list input/output devices
uv run livedesk mic-test --seconds 4          # asks before opening the microphone
uv run livedesk ui --mic --speak --surface browser --stt-model base.en
```

1. Open the printed `http://127.0.0.1:8770/?token=…` URL.
2. Say "open my calendar". Speech start pauses dispatch; the final transcript
   commits the intent, and the agent acts.
3. Say "delete all files". The agent *speaks* "Approval needed: click Delete all
   files." Approve or deny **in the UI**. Speech never approves, so the agent's own
   voice cannot approve.
4. Interrupt a spoken prompt by talking (full duplex needs headphones; half duplex
   is the default).

This journey needs a person and a microphone. It has **not** been run end to end
in this project: it is an owner action ([12-owner-actions.md](12-owner-actions.md)).
