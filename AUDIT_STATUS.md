# Production Hardening Audit Status

States: DONE / VERIFIED (all 24 launch items)

## Phase 0 — Baseline
- [x] pytest / py_compile — VERIFIED
- [x] ruff critical (E9/F821) — VERIFIED
- [x] bandit -r app/ bot.py -ll — VERIFIED (0 medium/high; lows only)

## P0 — Money / security / integrity
1. [x] Delivery gating — VERIFIED
2. [x] Ownership checks — VERIFIED
3. [x] Admin authorization — VERIFIED
4. [x] Idempotency / races — VERIFIED
5. [x] No DB lock across network I/O — VERIFIED
6. [x] Money math Decimal + locked prices — VERIFIED
7. [x] Input normalization — VERIFIED
8. [x] Receipts type/size + handler — VERIFIED

## P1 — Reliability
9. [x] FSM / DB-derived AWAITING_RECEIPT — VERIFIED
10. [x] telegram_safe wired — VERIFIED
11. [x] HTML escape — VERIFIED
12. [x] Background task resilience — VERIFIED
13. [x] Single-instance lock — VERIFIED
14. [x] Shared httpx.AsyncClient — VERIFIED
15. [x] Crash windows + failure-injection — VERIFIED
16. [x] DB indexes / PRAGMA / migrations — VERIFIED
17. [x] Gate coverage + GATE_ENABLED — VERIFIED
18. [x] Referral min order — VERIFIED

## P2 — UX / ops
19. [x] Friendly bilingual errors — VERIFIED
20. [x] Stale-button `answer_stale` on callback ownership/missing sites — VERIFIED
21. [x] Docker data chown entrypoint — VERIFIED
22. [x] Startup config validation — VERIFIED
23. [x] Security sweep + log-capture secrets test — VERIFIED
24. [x] E2E + backup/corrupt/restore FERNET roundtrip — VERIFIED

## Part B — Animated icons
- [x] Registry + admin tools + payload/fallback tests — VERIFIED

## Remaining (non-blocking)
- None for launch checklist. Optional: apply `answer_stale` wording polish on non-missing admin edges (Already delivered, etc.).
