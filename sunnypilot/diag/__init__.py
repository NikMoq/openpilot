"""Owner-controlled remote diagnostics and administration channel.

Device side only. State lives in plain files under diag_root() (not Params),
so no native artifact rebuild is needed. Stdlib-only on purpose: imported by
the process manager predicate and runnable in tests without device bindings.
See docs/REMOTE_DIAG.md.
"""
