# Security fixes 0.5.1 Implementation Plan

> **For agentic workers:** execute natively with executing-plans, test first. Local only: nothing is pushed until the owner says so.

**Goal:** close the findings of the 2027-01-01 review, one failing test each.
**Spec:** `docs/superpowers/specs/2027-01-01-browser-sign-in-design.md` (H1); the other fixes are described per task here.

## Global Constraints
- Tests only through `scripts/test.sh`, `scripts/test-web.sh`, `scripts/test-mobile.sh`; one run at a time.
- An approval the owner gave before the update stays valid, unless its text is ambiguous.
- Phone app 0.3.0 keeps working unchanged.
- CHANGELOG under Unreleased, FILETREE and guides in the same commits.

## Tasks
- [ ] 1 Approvals (H2, H3): texts carry the node type and every setting; seen also by body; stored approvals moved over once.
- [ ] 2 Operator limits (L8, L9, L10): one line to the super-operator; a message answers once and only a later question; reminders at most an hour apart.
- [ ] 3 Devices (M1): a public id beside the cookie secret, in lists and routes.
- [ ] 4 Folders (M2, M4): `/tmp` and folders holding sockets refused; a remote save that adds a folder needs the shell unlock.
- [ ] 5 Small ones (L1, L2, L3, L4, L5, L6).
- [ ] 6 HTML frame (L7).
- [ ] 7 GitHub sessions and installer (M3).
- [ ] 8 Browser sign-in, backend (H1).
- [ ] 9 Browser sign-in, web page (H1).
- [ ] 10 Guides, changelog, full suites, Chrome, independent review.
