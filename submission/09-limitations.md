# 9. Limitations

**Validation gaps** (owner actions, not engineering gaps):
* No live model calls: the Anthropic adapter is tested only against a mocked
  transport.
* No human speech through a real microphone end to end.
* No container build, because Docker is unavailable here.
* No cloud deployment.

**Product scope:**
* The agent acts only in its sandbox browser (local pages on a private origin) or
  the synthetic GUI. It does not browse the web, control the desktop, or run
  other applications.
* The web client is typed-only; voice is the local CLI.
* The planner used in every measured result is a rule-based mock, so no figure
  describes a language model's accuracy or speed.

**Architecture:**
* One server process holds the agent sessions, so there is no horizontal scaling
  (docs/DEPLOYMENT.md).
* Browser isolation is per context or per Chromium process, not per container or
  VM. A Chromium sandbox escape would run as the server's uid.
* Known windows (README):
  * an action admitted in the ~60 ms before the VAD fires can still run;
  * the hit-test and the click are separate browser round trips;
  * a browser command already sent before an e-stop may complete.

**Security residuals** (docs/SECURITY.md):
* a per-process login throttle;
* no per-user cumulative model budget;
* the audit chain is not signed;
* manual retention purge;
* no MFA.

**Speech:**
* Mis-heard slots are executed faithfully. In the voice-to-task evaluation (tiny.en,
  10 dB noise), "search for cheap flights to lisbon" became a search for "keep
  flights to Lisbon". These actions
  are reversible, and sensitive actions still need approval, but the agent does
  not ask for confirmation of what it heard.
* Full duplex leaks echo in simulated far, noisy rooms: 10 of 11 prompts leaked in
  the v0.2 run. Half duplex is the default.
* Piper's synthesis is non-deterministic, so category D results vary between runs.
  They are single runs, not intervals.
* Barge-in residual: 0.47 obsolete actions per interruption trial still execute (the
  ~60 ms VAD window).

**Measurement:**
* One machine (WSL2, 4 logical CPUs, CPU only).
* P99 is reported by nearest rank. With fewer than 100 samples it equals the
  maximum and should be read as such.
