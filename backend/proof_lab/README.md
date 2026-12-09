# AI Proof Lab

The Demo Lab links to `frontend/ai-proof-lab.html`. Serve it with the
existing Quart app to enable the same-origin Lean checks.

Use Lean 4.19.0 and put `lean` on the app's PATH or set `PROOF_LAB_LEAN`
to the absolute path of the Lean executable. With Elan, install the
`leanprover/lean4:v4.19.0` toolchain and point to the executable
inside the installed toolchain. Run the app from `backend` with
`python -m hypercorn --workers 0 --bind 127.0.0.1:8011 app:app` for local review.

The checker runs bundled Lean files, fixed √2 tactic variants, and
finite graph claims keyed by a seven-bit edge mask. No visitor-supplied
Lean source is evaluated. The local tactic search compiles each
candidate and records its checker output. The optional model chooses
from the same finite set of √2 steps. A successful proposal is cached per app
process, and a guided repair is cached for one minute. The model uses the
existing `GEMINI_API_KEY` and defaults to `gemini-2.5-flash`.
Set `PROOF_LAB_AI_ENABLED=0` to use the guided repair, or set
`PROOF_LAB_GEMINI_MODEL` to configure the model. The page identifies
guided repairs when the provider is unavailable or disabled.

From the repository root, run `node --test tests/ai-proof-lab.test.mjs`
and `python -m pytest backend/test_proof_lab.py`.

On Render x86-64, the first check starts a background download and
verification of the pinned official Lean archive. Set `PROOF_LAB_LEAN` to use a
preinstalled executable and skip provisioning. Exercise the checker
through the deployed backend once the runtime has initialized.
