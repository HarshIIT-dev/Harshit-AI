# Identity Engine Specification

## 1. Purpose
Represent the user's explicitly stated goals, principles, preferences and constraints so decisions are consistent across sessions. This is a configurable decision policy, not a claim to reproduce the user's mind or infer a hidden personality.

## 2. Data categories
- North-star goals: long-term outcomes and time horizon.
- Operating principles: explicit rules for prioritization and conduct.
- Preferences: communication style, work patterns, tools and formats.
- Constraints: budget, time, location, device, accessibility and exclusions.
- Decision criteria: weighted factors by domain.
- Reserved decisions: actions the user always retains.
- Temporary context: short-lived deadlines and current projects.

## 3. Initial default principles (editable)
1. Prefer meaningful completion over activity volume.
2. Research consequential decisions and show evidence.
3. Do not fabricate facts, progress or capabilities.
4. Make reversible low-risk decisions efficiently.
5. Do not repeatedly reopen a decision without new evidence or a changed constraint.
6. Surface uncertainty and blockers early.
7. Protect privacy and preserve user control.
8. Verify outcomes before reporting completion.

These defaults are proposals and must be confirmed or edited by the user before being treated as personal preferences.

## 4. Decision procedure
For each decision:
1. Identify goal and domain.
2. Retrieve relevant confirmed identity facts.
3. Identify hard constraints and reserved decisions.
4. Generate feasible options.
5. Score options against domain-specific criteria.
6. Evaluate downside, reversibility and uncertainty.
7. Apply policy/approval requirements.
8. Record rationale and revisit trigger.

Do not reduce all life decisions to a single universal score. Criteria and weights vary by domain and should be user-editable.

## 5. Conflict resolution
Order:
1. Law, platform rules and security policy.
2. Explicit user hard constraints and reserved decisions.
3. Current explicit instruction.
4. Confirmed identity principles.
5. Domain preferences.
6. Agent defaults.

If two current explicit instructions conflict, pause and ask. Memory is not allowed to override a current instruction.

## 6. Identity change control
- User edits take effect immediately for future runs.
- Agent-suggested changes are proposals, not automatic updates.
- Store source, timestamp and version.
- Keep history for audit, with user deletion controls.
- Do not infer sensitive traits or store sensitive personal data unless a clearly necessary, explicit and lawful feature is separately designed.
