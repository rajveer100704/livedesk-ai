# Superseded browser run (kept for the record; do not cite)

Third full run, browser part, 2026-12-19. All 256 trials succeeded: 0 failures in
either arm. Superseded because of defect C21: in 4 trials `PlaywrightSurface.close()`
exceeded the coordinator's 5 s shutdown budget and was cancelled before the
Playwright driver was stopped. Driver subprocesses leaked and may have perturbed
neighbouring trials; one baseline trial right after three leaks had a first-action
latency of 2258 ms.

The measured code path was the same as in the final run. Only shutdown changed
(`close()` is now bounded, and the driver is always stopped). The final browser
results in `benchmarks/results/browser/` were measured after the fix. The synthetic
results of this third run are the current ones in `benchmarks/results/synthetic/`:
the synthetic surface does not use the browser adapter.
