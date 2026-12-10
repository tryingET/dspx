---
summary: "Current DSPx voice-turn provider settings for Soma, separate from the frozen historical example."
read_when:
  - "You need the workstation endpoint or model alias for an authorized voice-turn run."
  - "You are reconciling current routing guidance with the historical voice-turn inventory."
type: "reference"
---

# Voice-turn routing on the workstation

For an already authorized DSPx voice-turn run, use the workstation’s Soma
OpenAI-compatible text endpoint. The AK8362 settings are:

```bash
export DSPX_PROVIDER=openai-compatible
export DSPX_OPENAI_COMPAT_API_BASE="${DSPX_OPENAI_COMPAT_API_BASE:-http://127.0.0.1:1200/v1}"
export DSPX_OPENAI_COMPAT_MODEL="${DSPX_OPENAI_COMPAT_MODEL:-baseline-text}"
```

DSPx checks that the server echoes the requested model ID. Soma echoes the
`baseline-text` alias. The defaults above preserve an explicit endpoint or model
override. The old workstation port `1234` is not the current Soma default.
These settings do not start a server, authorize a provider call, or select a
candidate. The AK8362 live invocation also requires `DSPX_POLICY_ALLOW_NETWORK_MUTATE=1`;
that opt-in is for a separately authorized run, not for offline verification.

## Why the example README differs

The [historical example README](../../examples/voice_turn_brains/README.md) is
part of the AK4793 artifact inventory. Its old endpoint and commands are retained
as evidence, **not** as current operating instructions. Edit this guide for
routing changes; do not edit the historical README or refresh its expected hash.

The six historical optimized candidates remain permanently sealed and blocked for
`program-run` (AK8370, completed 2026-12-10 after hardware voice-turn cut over to
direct Soma under `soomfon-control` and `local-ai-control-plane` was archived).
Changing the endpoint does not unblock those historical candidates. Do not execute
them, widen trusted roots, load their optimizer payloads, or change their routing
record to make a run pass.
