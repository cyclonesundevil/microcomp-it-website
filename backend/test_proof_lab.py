import os
import shutil
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from quart import Quart

import proof_lab_routes
from proof_lab_routes import proof_lab


class ProofLabTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        app = Quart(__name__)
        app.register_blueprint(proof_lab)
        self.client = app.test_client()

    async def check(self, challenge, step):
        return await self.client.post(
            "/api/proof-lab/check", json={"challenge": challenge, "step": step}
        )

    async def test_unknown_steps_and_arbitrary_code_are_rejected(self):
        for challenge, step in [("sqrt", "#eval 42"), ("other", "verify"), ([], "verify")]:
            self.assertEqual((await self.check(challenge, step)).status_code, 400)
        for mask in [-1, 128, True, "127"]:
            response = await self.client.post("/api/proof-lab/check", json={
                "challenge": "bridges", "step": "configuration", "mask": mask, "expected": True,
            })
            self.assertEqual(response.status_code, 400)

    async def test_agent_checks_the_step_selected_by_gemini(self):
        rejected = {"accepted": False, "diagnostic": "type mismatch", "source": "bad"}
        accepted = {"accepted": True, "diagnostic": "", "source": "checked"}
        provider = MagicMock()
        generate = AsyncMock(return_value=SimpleNamespace(text="parity"))
        provider.aio.__aenter__.return_value.models.generate_content = generate
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "PROOF_LAB_AI_ENABLED": "1"}),
            patch("google.genai.Client", return_value=provider),
            patch.object(proof_lab_routes, "agent_result", None),
            patch.object(proof_lab_routes, "_check", AsyncMock(side_effect=[rejected, accepted])) as check,
        ):
            response = await self.check("sqrt", "agent")

        self.assertEqual(response.status_code, 200)
        result = await response.get_json()
        self.assertTrue(result["accepted"])
        self.assertEqual(result["agent"], "gemini")
        self.assertEqual(check.await_args_list[0].args, ("sqrt", "direct"))
        self.assertEqual(check.await_args_list[1].args, ("sqrt", "parity"))
        self.assertIn("type mismatch", generate.await_args.kwargs["contents"])

    @unittest.skipUnless(
        shutil.which(os.getenv("PROOF_LAB_LEAN") or "lean"), "Lean 4 is required"
    )
    async def test_lean_rejects_the_bad_step_and_checks_all_three_examples(self):
        wrong = await self.check("sqrt", "direct")
        self.assertEqual(wrong.status_code, 200)
        result = await wrong.get_json()
        self.assertFalse(result["accepted"])
        self.assertIn("type mismatch", result["diagnostic"])

        for challenge, step in [("sqrt", "parity"), ("bridges", "verify"), ("booking", "verify")]:
            response = await self.check(challenge, step)
            self.assertEqual(response.status_code, 200)
            self.assertTrue((await response.get_json())["accepted"])

    @unittest.skipUnless(shutil.which(os.getenv("PROOF_LAB_LEAN") or "lean"), "Lean 4 is required")
    async def test_lean_workbench_search_trace_and_graph_claims(self):
        search = await self.check("sqrt", "search")
        self.assertEqual(search.status_code, 200)
        data = await search.get_json()
        self.assertEqual([(row["step"], row["accepted"]) for row in data["attempts"]],
                         [("direct", False), ("arithmetic", False), ("apply", True)])

        trace = await self.check("sqrt", "trace")
        self.assertEqual(trace.status_code, 200)
        data = await trace.get_json()
        self.assertTrue(data["accepted"])
        self.assertIn("⊢ 2 ∣ a", data["diagnostic"])
        self.assertIn("depends on axioms:", data["diagnostic"])
        self.assertNotIn("sorryAx", data["diagnostic"])

        for mask, expected, accepted in [(127, False, True), (111, True, True), (0, False, False)]:
            result = await self.client.post("/api/proof-lab/check", json={
                "challenge": "bridges", "step": "configuration", "mask": mask, "expected": expected,
            })
            self.assertEqual(result.status_code, 200)
            self.assertIs((await result.get_json())["accepted"], accepted)
