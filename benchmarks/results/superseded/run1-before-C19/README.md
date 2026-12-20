# Superseded run (kept for the record; do not cite)

First full 30-pair run, 2026-12-19. It is **invalid as a comparison** because of defect
C19: the sequential baseline called `capture()` with no timeout. On real Chromium a
screenshot taken across the page load after Enter could stall. The baseline then waited
until the 25 s trial deadline, so 28 of 90 multi-step browser baseline trials failed.

The concurrent observer always bounded captures at 2 s. The fix gives the baseline the
same bound (`BaselineConfig.capture_timeout_s`); its regression test is
`tests/integration/test_baseline.py::test_capture_hang_times_out_and_the_next_cycle_recovers`.
The fix for a second defect found right after (C20, concurrent inference waited for a new frame after a *rejected* action, ~300 ms in interruption recovery) also landed before the current run. The current results in `benchmarks/results/{synthetic,browser}/` were measured after the fix.
