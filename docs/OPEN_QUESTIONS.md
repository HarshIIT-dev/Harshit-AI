# Open Questions and Deferred Decisions

These items are intentionally not fabricated or silently decided.

## Must decide before implementation
1. Model provider(s): quality, privacy terms, latency, structured output/tool calling, cost and regional availability.
2. Cloud provider and hosting region.
3. Budget: monthly hosting, model and search spend; per-workflow cap.
4. Local hardware and whether GPU inference is desired.
5. Authentication method and whether the system is truly single-user.
6. Workspace folders the local worker may access.
7. Backup location and retention.
8. Preferred notification channel.
9. Whether email/calendar connectors are required in the first pilot.
10. Whether the user wants local model fallback and what latency/quality trade-off is acceptable.

## Domain policy questions
- Which personal routines may be changed automatically?
- Which calendar events may be created without external invitees?
- May the system create job application drafts? Submission remains approval-gated.
- Which project repositories/workspaces may the local worker modify?
- What are the maximum daily and monthly model/tool budgets?

## Deferred features
- Voice interface.
- Mobile app.
- Multi-user/team support.
- Long-running computer-use automation.
- Local foundation model hosting.
- Automatic investment or purchase execution.
- Self-improving prompt/policy mutation.
- Agent marketplace and dynamic agent spawning.
