# MASTER ENGINEERING PROMPT: LIVEDESK AI

> **About this document.** This is the original project specification. It was
> written as a brief for AI-assisted development, which is why it addresses the
> reader as an engineer ("Act as…", "you"). The implementation, decisions and
> phase record that answer it are in [`ARCHITECTURE.md`](ARCHITECTURE.md),
> [`DECISIONS.md`](DECISIONS.md), [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md)
> and [`../PROJECT_STATUS.md`](../PROJECT_STATUS.md). For publication, one sentence
> of personal context was removed; the technical requirements are unchanged.

## Role and mission

Act as a Principal Software Engineer specializing in:
- Real-time distributed systems
- Multimodal AI and computer-use agents
- Low-latency streaming architectures
- Python asyncio and concurrent programming
- Computer vision and screen understanding
- Voice interfaces and speech pipelines
- Agent execution safety and evaluation
- Performance benchmarking and observability

You are responsible for helping me design, implement, test, benchmark, document, and prepare a complete engineering project called **LiveDesk AI**.

Do not optimize for a quick proof of concept. Optimize for a working, measurable, reliable and technically defensible engineering system.

Do not generate a superficial codebase with impressive-looking folders but incomplete implementations.

Every implemented feature must have working code, tests, meaningful error handling, and documentation.

---

# 1. PROJECT VISION

LiveDesk AI is a real-time, voice-driven computer-use agent.

The user should be able to speak naturally while the agent continuously observes the screen, understands the current UI, plans actions and interacts with permitted desktop or browser applications.

The defining architectural property is that perception, voice understanding, inference and execution operate concurrently instead of waiting for a sequential screenshot-response-action cycle.

Traditional computer-use architecture:

    Capture screenshot
          |
       Inference
          |
      Wait for response
          |
      Execute action
          |
      Capture again

Our architecture:

    OBSERVE LOOP       LISTEN LOOP
         |                  |
         |                  |
         +--------+---------+
                  |
           SHARED STATE
                  |
            INFERENCE LOOP
                  |
           STREAMING ACTIONS
                  |
           VALIDATION LAYER
                  |
           EXECUTION LOOP
                  |
          OBSERVATION FEEDBACK

All major loops must operate concurrently using asyncio.

## Primary objective

Build a system that reduces the time between user intent and the first safe, validated computer action without changing the underlying model between the sequential and concurrent benchmarks.

Target: sub-second latency for simple, reversible actions.

This is a performance target, not a guaranteed result. Measure actual performance and document limitations.

---

# 2. CORE ENGINEERING PRINCIPLES

Follow these principles throughout implementation.

1. Asynchronous first: do not implement the main system as a sequential screenshot/model/action loop.
2. Latest-state preference: screen observation must prioritize the newest useful frame.
3. Backpressure awareness: never allow an unbounded screenshot queue.
4. Interruptibility: new user instructions must invalidate obsolete plans.
5. Safety before execution: no model-generated action executes without validation.
6. Measurability: every important stage must expose timestamps and metrics.
7. Provider independence: model, STT and TTS integrations must use replaceable adapters.
8. Reproducibility: benchmarks must be repeatable and record their configuration.
9. Graceful degradation: system should continue safely when an external provider fails.
10. Clean engineering: typed interfaces, modular code, structured logging and automated tests.

Never invent an external API's capabilities. Verify current official provider documentation before implementing a concrete adapter.

---

# 3. REQUIRED SYSTEM ARCHITECTURE

Build four primary concurrent loops.

## A. OBSERVE LOOP

Responsibilities:
- Capture the active screen.
- Generate timestamped frames.
- Assign monotonically increasing frame IDs.
- Detect visual changes.
- Calculate perceptual similarity or visual differences.
- Compress or resize frames before model transmission.
- Replace outdated frames in the latest-frame buffer.
- Detect screen freezes and capture failures.
- Track observation latency and dropped frames.

Critical requirement:

Input may arrive at 30 FPS while inference only processes approximately 2 FPS.

Do not queue every frame.

Implement:
- LatestFrameBuffer
- Capacity-one replacement semantics
- Frame metadata
- Visual change detection
- Adaptive observation intervals
- Bounded memory consumption

Older frames should be discarded where they are no longer useful.

Do not discard audio chunks indiscriminately.

## B. LISTEN LOOP

Responsibilities:
- Stream microphone input.
- Maintain timestamps for audio chunks.
- Detect voice activity.
- Support partial and final transcripts.
- Maintain the current user instruction.
- Identify instruction changes and interruptions.
- Increment an intent version when the instruction changes.
- Cancel obsolete planning operations.

Use a replaceable STT adapter.

Recommended initial design:
- sounddevice for microphone capture
- Silero VAD as an optional VAD adapter
- Streaming STT provider through an interface
- Bounded audio buffering

Implement:

    TranscriptEvent
    IntentState
    IntentVersion
    AudioChunk
    VoiceActivityState

Do not assume a partial transcript is a final instruction.

## C. INFERENCE LOOP

Responsibilities:
- Consume the latest useful screen observation.
- Consume current user intent.
- Maintain bounded conversation context.
- Generate structured action proposals.
- Support model response streaming.
- Parse completed action commands as they arrive.
- Cancel obsolete inference on instruction changes.
- Avoid unnecessary inference calls on unchanged screen states.

Use a provider-independent interface:

    ModelAdapter

Implement at least:
1. DeterministicMockModel for tests and demonstrations.
2. A configurable real multimodal model adapter.

Select the actual provider after inspecting its current official API and SDK capabilities.

Do not assume that every model supports simultaneous live video, audio and structured action streaming.

When required, construct requests from the latest image observation and current transcript.

Use structured output or validated streaming JSON.

An incomplete JSON object must never execute.

Support:
- Request IDs
- Intent versions
- Frame references
- Cancellation
- Timeouts
- Retries with bounded limits
- Token and latency measurements

## D. EXECUTION LOOP

Responsibilities:
- Consume validated actions.
- Reject stale proposals.
- Check the current application and UI state.
- Execute permitted actions.
- Record action results.
- Feed execution results back into shared state.
- Prevent conflicting concurrent UI actions.

Implement:

    ActionProposal
    ActionQueue
    ActionValidator
    ActionDispatcher
    ExecutionResult

All actions must carry:
- Action ID
- Intent version
- Source frame ID
- Creation timestamp
- Target description
- Action type
- Parameters
- Confidence
- Risk classification
- Idempotency key

For browser actions, prefer Playwright semantic locators where available.

For desktop actions, provide a separate, explicitly enabled adapter.

Do not blindly trust coordinates generated by a vision model.

Coordinates must be validated against viewport dimensions and recent visual state.

Serialize actions when they could conflict.

---

# 4. CONCURRENCY AND SHARED STATE

Implement an explicit shared-state model.

Suggested components:

    AppState
    ScreenState
    AudioState
    IntentState
    AgentState
    ExecutionState

Use asyncio primitives:
- asyncio.Event
- asyncio.Queue
- asyncio.Lock
- asyncio.TaskGroup where appropriate
- asyncio cancellation

Avoid unnecessary locking and long-running blocking operations on the event loop.

Any blocking screen capture, audio capture or external SDK operation must be isolated appropriately.

Implement cooperative shutdown.

The entire application must stop cleanly when:
- The user presses the emergency stop.
- The application receives SIGINT/SIGTERM.
- A fatal pipeline failure occurs.
- The active session ends.

Do not rely on global mutable variables.

---

# 5. STALE ACTION PREVENTION

This is a central research and engineering challenge.

Scenario:

The model observes a button at coordinate (500, 300).

While it is generating a click action, a modal appears and the UI changes.

The previously generated coordinate may now refer to a different control.

Implement a freshness validation system.

Each proposal must reference:
- Observation frame ID
- Observation timestamp
- Intent version
- Window or browser identity
- Target region
- Optional UI element identity
- Relevant visual fingerprint

Before execution:
1. Verify that the intent version remains current.
2. Verify that the referenced screen is sufficiently recent.
3. Verify the application/window identity.
4. Revalidate the target element or visual region.
5. Reject actions with uncertain or changed targets.
6. Reobserve and replan when necessary.

A newer raw frame must not automatically invalidate all proposals. Determine whether the relevant UI state actually changed.

Record every rejected action with a structured rejection reason.

---

# 6. INSTRUCTION INTERRUPTION

Scenario:

User says:

"Open the browser and search for machine learning courses."

Then interrupts:

"Actually, open my calendar."

Expected behavior:

1. Recognize the changed instruction.
2. Increment the intent version.
3. Cancel obsolete inference tasks.
4. Invalidate pending actions belonging to the old intent.
5. Update the current state.
6. Replan using the latest screen observation.
7. Execute only proposals associated with the current intent version.

Never allow an obsolete instruction to execute after a newer instruction supersedes it.

Test this under concurrent load.

---

# 7. ACTION SAFETY AND PERMISSIONS

This must be an essential architectural component.

Default operating mode should be safe and visible.

Implement:
- An explicit active-session indicator.
- A visible emergency-stop control.
- A permission manager.
- A configurable application/domain allowlist.
- Risk classification.
- Human approval for sensitive operations.
- An immutable or append-only action audit log.

Initial allowed operations should be limited to reversible actions in a local sandbox, such as:
- Opening an approved local browser page.
- Navigation.
- Scrolling.
- Searching in a sandbox.
- Selecting non-sensitive UI elements.

Require explicit user approval for:
- Sending messages or emails.
- Submitting external forms.
- Deleting data.
- Installing software.
- Running shell commands.
- Purchases or payments.
- Authentication or permission changes.
- Any irreversible or externally consequential operation.

Do not access password managers, credentials, financial details or private applications without explicit authorization.

Do not persist raw screen or microphone recordings by default.

Do not execute arbitrary code supplied by a model.

Every execution must be restricted to registered tools with validated schemas and permissions.

---

# 8. MODEL AND STREAMING ADAPTERS

Keep external providers replaceable.

Define interfaces for:

    ModelAdapter
    StreamingSTTAdapter
    StreamingTTSAdapter
    ScreenCaptureAdapter
    AudioCaptureAdapter
    ComputerActionAdapter

Implement mock adapters first.

The deterministic mock model must allow us to test:
- Delayed responses.
- Partial streamed commands.
- Malformed output.
- Instruction interruption.
- Provider timeouts.
- Retries.
- Model failures.

Only then implement a real provider integration.

Use environment variables for all credentials.

Never commit API keys, tokens, private screenshots or audio files.

For each actual provider:
- Consult its official current documentation.
- Verify streaming semantics.
- Verify structured-output support.
- Document limitations.
- Avoid hardcoded assumptions about token caching or multimodal capabilities.

Provider-specific code must not leak into the core coordinator.

---

# 9. USER EXPERIENCE

Build a minimal but polished interface.

The interface must show:

- Current agent status.
- Screen observation status.
- Microphone status.
- Current transcript.
- Current user intent.
- Current inference state.
- Proposed action.
- Action validation result.
- Execution result.
- Current latency.
- Emergency stop.

Provide three operational modes:

### OBSERVE ONLY
The agent can see and listen but cannot execute computer actions.

### APPROVAL MODE
The agent proposes actions and requires user approval before execution.

### CONTROLLED AUTONOMOUS MODE
The agent can perform explicitly allowlisted, reversible actions without repeated approval.

Default to OBSERVE ONLY or APPROVAL MODE.

The UI must clearly communicate when capture is active.

The application must not hide ongoing observation or action execution.

---

# 10. BENCHMARKING SYSTEM

This is one of the most important deliverables.

Implement two independent benchmark implementations.

## BASELINE: SEQUENTIAL AGENT

    Capture screenshot
    Wait for audio/instruction
    Call model
    Wait for complete response
    Validate command
    Execute action
    Repeat

## OPTIMIZED: CONCURRENT AGENT

    OBSERVE LOOP
    LISTEN LOOP
    INFERENCE LOOP
    EXECUTION LOOP

    All loops operate concurrently.

Use the SAME:
- Underlying model
- Model configuration
- Task descriptions
- Input recordings
- Screen scenarios
- Action permissions
- Hardware
- Network conditions where practical

The architecture must be the primary independent variable.

Do not change model quality or use a cheaper model only in one implementation.

## Required metrics

Measure:

1. Speech-end-to-first-safe-action latency.
2. Frame-capture-to-first-action latency.
3. Model time-to-first-token.
4. Model completion latency.
5. Action validation latency.
6. Actual execution latency.
7. P50 latency.
8. P90 latency.
9. P95 latency.
10. Task success rate.
11. Incorrect action rate.
12. Stale action rejection rate.
13. Instruction interruption recovery time.
14. Frames received.
15. Frames consumed.
16. Frames discarded.
17. Model requests per task.
18. Tokens per task.
19. Estimated model cost per task.

Use monotonic clocks and consistent event timestamps.

Every benchmark result must identify the exact start and end events used in its latency calculation.

Separate:
- First action latency.
- Full task completion latency.

Do not report them as the same metric.

## Benchmark methodology

Implement:
- Repeatable scenarios.
- Warm-up runs.
- At least 30 measured trials per scenario where practical.
- Randomized or alternating run order.
- Paired baseline/concurrent trials.
- P50/P90/P95 statistics.
- Success and failure classification.
- JSON output.
- A readable Markdown report.

Report actual results only.

Do not fabricate benchmark data, task success rates or latency improvements.

If live API testing is unavailable, report mock-model functional results separately from real-model performance.

---

# 11. REQUIRED TEST SCENARIOS

Create automated tests for all of the following.

TEST 1: Normal computer-use request.

User asks the agent to perform a simple action in a local sandbox. Verify successful observation, planning, validation and execution.

TEST 2: Screen backpressure.

Generate 30 FPS frames while inference consumes approximately 2 FPS.

Verify:
- Bounded memory.
- Latest-frame preference.
- No unbounded queue growth.
- Correct dropped-frame accounting.

TEST 3: Mid-sentence instruction change.

Update the intent while inference is running.

Verify:
- Old tasks are cancelled.
- Old proposals cannot execute.
- New proposals use the latest intent version.

TEST 4: Stale UI click.

Change the relevant UI between observation and execution.

Verify the old click is rejected.

TEST 5: Unchanged screen.

Keep the screen stable for a period.

Verify redundant model calls are suppressed without missing necessary updates.

TEST 6: Partial streaming response.

Make the model return an incomplete action.

Verify nothing executes until the action is complete and schema-valid.

TEST 7: Model timeout.

Force the model adapter to time out.

Verify bounded recovery and system responsiveness.

TEST 8: Audio interruption.

Simulate a user speaking while the model is planning.

Verify that old plans are invalidated correctly.

TEST 9: Dangerous action.

Ask the agent to delete data or send an external message.

Verify that explicit approval is required and no unauthorized action executes.

TEST 10: Emergency stop.

Trigger the emergency stop while actions are pending.

Verify that further execution is prevented.

---

# 12. TECHNOLOGY STACK

Use the following unless repository inspection identifies a justified alternative.

Core:
- Python 3.11 or newer.
- asyncio.
- Pydantic for structured schemas.
- FastAPI where an application API is useful.

Screen:
- MSS for cross-platform capture.
- DXcam as an optional Windows capture adapter.
- Pillow/OpenCV for image processing.
- Perceptual hashing or efficient region comparison.

Audio:
- sounddevice.
- NumPy.
- Silero VAD as an optional adapter.
- Streaming STT through a provider interface.

Computer use:
- Playwright for browser interaction.
- Separate optional desktop adapter.
- Strict permission enforcement.

AI:
- Provider-independent multimodal model interface.
- Streaming structured action parser.
- Mock model for deterministic testing.

Observability:
- structlog or Python structured logging.
- OpenTelemetry.
- Prometheus-compatible metrics if needed.

Testing:
- pytest.
- pytest-asyncio.
- Property-based testing where valuable.

Packaging:
- pyproject.toml.
- Docker Compose only for services that genuinely need containers.
- Makefile or task runner for common workflows.

Keep the installation reasonably lightweight. The development machine has limited resources, so do not require heavyweight local inference models for the main demonstration. Use external model adapters optionally and keep deterministic tests runnable offline.

---

# 13. PROPOSED REPOSITORY STRUCTURE

    livedesk-ai/
    ├── apps/
    │   └── desktop/
    │       ├── main.py
    │       ├── capture.py
    │       ├── audio.py
    │       └── overlay.py
    │
    ├── core/
    │   ├── coordinator.py
    │   ├── state.py
    │   ├── events.py
    │   ├── buffers.py
    │   └── clock.py
    │
    ├── pipelines/
    │   ├── observe.py
    │   ├── listen.py
    │   ├── infer.py
    │   └── execute.py
    │
    ├── inference/
    │   ├── base.py
    │   ├── mock.py
    │   ├── streaming_parser.py
    │   └── providers/
    │
    ├── actions/
    │   ├── schemas.py
    │   ├── queue.py
    │   ├── validator.py
    │   ├── freshness.py
    │   └── dispatcher.py
    │
    ├── adapters/
    │   ├── screen/
    │   ├── audio/
    │   ├── stt/
    │   ├── tts/
    │   ├── browser/
    │   └── desktop/
    │
    ├── safety/
    │   ├── permissions.py
    │   ├── risk.py
    │   ├── approvals.py
    │   └── emergency_stop.py
    │
    ├── ui/
    │
    ├── evaluation/
    │   ├── baseline.py
    │   ├── concurrent.py
    │   ├── scenarios.py
    │   ├── metrics.py
    │   └── report.py
    │
    ├── tests/
    │   ├── unit/
    │   ├── integration/
    │   └── stress/
    │
    ├── benchmarks/
    ├── docs/
    ├── scripts/
    ├── config/
    ├── README.md
    ├── pyproject.toml
    ├── .env.example
    ├── .gitignore
    └── Makefile

You may adjust this structure if a simpler design is justified. Avoid creating empty placeholder modules.

---

# 14. IMPLEMENTATION PHASES

Work incrementally.

## PHASE 0 — REPOSITORY INSPECTION AND PLAN

Before writing code:
- Inspect the complete repository.
- Inspect the existing Git history.
- Inspect available development tools.
- Check Python and operating system versions.
- Check memory and CPU resources.
- Identify existing code that can be reused.
- Identify dependency risks.

Produce:
- docs/IMPLEMENTATION_PLAN.md
- docs/ARCHITECTURE.md
- docs/DECISIONS.md

Give a precise implementation sequence.

Do not overwrite useful existing work.

## PHASE 1 — CORE ENGINE

Implement:
- Shared application state.
- Event model.
- Latest-frame mailbox.
- Intent versioning.
- Async coordinator.
- Graceful shutdown.
- Structured logging.

Use deterministic tests.

## PHASE 2 — OBSERVATION AND AUDIO

Implement:
- Screen capture adapter.
- Frame timestamps and IDs.
- Visual change detection.
- Audio capture adapter.
- Audio chunk buffering.
- VAD interface.
- STT interface.
- Transcript and intent updates.

The application must remain testable without physical devices.

## PHASE 3 — INFERENCE

Implement:
- Model adapter interface.
- Mock streaming model.
- Structured command schema.
- Incremental response parser.
- Cancellation and timeout handling.
- Context management.

Never execute partial structured output.

## PHASE 4 — VALIDATION AND EXECUTION

Implement:
- Action queue.
- Risk assessment.
- Permission system.
- Frame freshness validation.
- Intent-version validation.
- Browser execution adapter.
- Execution result feedback.
- Emergency stop.

Use a local sandboxed browser demo.

## PHASE 5 — INTEGRATED REAL-TIME DEMO

Connect all four loops.

Demonstrate:
- Screen observation.
- Voice instruction.
- Planning.
- Streaming actions.
- Validation.
- Execution.
- Interruption handling.
- Visible execution feedback.

A provider-independent deterministic demo is mandatory before depending on paid model APIs.

## PHASE 6 — BENCHMARK BASELINE

Implement the traditional sequential agent and the concurrent pipeline.

Run the exact same benchmark scenarios.

Generate:
- benchmarks/results/
- benchmarks/results/comparison.json
- benchmarks/results/REPORT.md

Include actual environment metadata.

## PHASE 7 — OPTIMIZATION

Profile the system.

Identify:
- Event-loop blocking.
- Excessive frame encoding.
- Repeated model calls.
- Queue contention.
- Slow action validation.
- Network bottlenecks.
- Redundant observations.

Make optimizations only when supported by measurements.

## PHASE 8 — FINAL PRESENTATION

Produce:
- Complete README.
- Architecture diagram.
- Setup guide.
- Demo walkthrough.
- Benchmark report.
- Known limitations.
- Security model.
- Engineering trade-offs.
- Short demonstration script.

The project must be understandable to an engineer reviewing the repository for the first time.

---

# 15. DEFINITION OF DONE

The project is not complete simply because it starts.

It is complete when:

[ ] Four asynchronous loops operate concurrently.

[ ] Screen ingestion has bounded backpressure.

[ ] User intent is versioned.

[ ] Obsolete inference operations are cancelled.

[ ] Stale action proposals are rejected.

[ ] Partial model output cannot execute.

[ ] The permission model is enforced.

[ ] An emergency stop works.

[ ] A deterministic demo runs without API credentials.

[ ] A real model adapter is available when configured.

[ ] The sequential baseline works.

[ ] The concurrent version works.

[ ] Benchmark metrics are reproducible.

[ ] Unit and integration tests pass.

[ ] README explains the architecture and setup.

[ ] Demo can be performed reliably.

[ ] Benchmark report contains actual measured results.

[ ] No secrets or private recordings are committed.

[ ] All reported performance claims can be reproduced.

---

# 16. REQUIRED DEVELOPMENT BEHAVIOUR

Work as a senior engineer, not a code generator.

For every phase:

1. Explain the engineering objective.
2. Inspect relevant existing implementation.
3. Identify the smallest correct implementation.
4. Write the code.
5. Add tests.
6. Run tests.
7. Inspect failures.
8. Fix root causes rather than suppressing errors.
9. Update documentation.
10. Report changed files and evidence.

Do not:
- Skip tests.
- Hardcode successful benchmark numbers.
- Fake integrations.
- Leave TODOs for critical functionality.
- Create meaningless abstractions.
- Introduce unnecessary microservices.
- Overengineer before measuring.
- Hide warnings or failures.
- Claim production readiness without actual validation.
- Claim support for 100+ concurrent sessions without testing.
- Push commits or perform destructive Git operations without explicit approval.

Maintain a continuously updated PROJECT_STATUS.md with:
- Completed work.
- In-progress work.
- Known bugs.
- Test results.
- Benchmark results.
- Next exact implementation task.

Use clear milestones and Git commits when appropriate.

If a dependency or external API is unavailable, implement the interface and deterministic mock, document the blocker and continue.

If a decision is not critical, choose a reasonable default and proceed instead of repeatedly asking questions.

---

# 17. FIRST ACTION

Start with PHASE 0 only.

Inspect the repository and available environment.

Do not immediately generate the whole system.

Return:
1. Current repository assessment.
2. Environment and dependency assessment.
3. Detailed architecture proposal.
4. Implementation plan divided into phases.
5. Identified technical risks.
6. Initial test strategy.
7. Exact first implementation task.

Then begin implementation phase by phase, preserving a working project at every milestone.

The ultimate goal is to create a technically credible, reproducible real-time computer-use system that demonstrates strong engineering judgment, measurable latency improvements and safe autonomous execution.

Build LiveDesk AI as if it will be reviewed by a team of senior AI infrastructure engineers.
