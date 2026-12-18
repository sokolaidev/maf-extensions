"""Host-owned Jev transport and choice adapter for the frozen record-role experiment."""

from __future__ import annotations

import hashlib
import json
import os

from maf_compaction import (
    RecordRoleBatch,
    RecordRoleCandidate,
    RecordRoleResponse,
    RecordRoleVerdict,
)
from maf_compaction._decision_roles import decision_role_payload

MODEL = "typesafe/jev-1.14"
RESPONSE_MODEL = "typesafe/jev-1.14-20261014"


def make_jev_role_judge(model, send):
    """Keep the original question and rubric, and bind choices to the pinned Jev revision."""
    return make_openrouter_role_judge(model, send, response_model=RESPONSE_MODEL)


def make_openrouter_role_judge(model, send, *, response_model):
    """Compare providers on the same payload with an explicit expected response identity."""
    if not response_model.strip():
        raise ValueError("supply the pinned response model")

    async def judge(batch: RecordRoleBatch) -> RecordRoleResponse:
        payload = decision_role_payload(model, batch)
        response = await send(payload)
        if not isinstance(response, dict):
            return RecordRoleResponse({})
        identity = response.get("model")
        answers = response.get("answers")
        usage = response.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        verdicts = {}
        if (
            identity == response_model
            and isinstance(answers, dict)
            and not answers.keys() - payload["questions"].keys()
        ):
            for key in batch.candidates:
                answer = answers.get(f"record_{key}")
                if not isinstance(answer, dict) or answer.get("type") != "choice":
                    continue
                label = answer.get("choice")
                scores = answer.get("probabilities")
                if label not in ("faithful", "changed", "uncertain") or not isinstance(
                    scores, dict
                ):
                    continue
                probability = scores.get(label)
                if (
                    isinstance(probability, (float, int))
                    and not isinstance(probability, bool)
                    and 0 <= probability <= 1
                ):
                    verdicts[key] = RecordRoleVerdict(label, probability)
        return RecordRoleResponse(
            verdicts, usage.get("input_tokens"), usage.get("output_tokens"), identity
        )

    return judge


async def run_jev(qualify):
    """Check the connection on non-corpus evidence before sending the frozen synthetic cases."""
    import httpx

    receipts = []
    headers = {"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"}
    async with httpx.AsyncClient(headers=headers, timeout=5.0, follow_redirects=False) as client:

        async def send(payload):
            encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
            receipt = {
                "questions": list(payload["questions"]),
                "payload_sha256": hashlib.sha256(encoded).hexdigest(),
                "status": None,
            }
            receipts.append(receipt)
            response = await client.post("https://openrouter.ai/api/v1/systemone", json=payload)
            receipt["status"] = response.status_code
            response.raise_for_status()
            result = response.json()
            if isinstance(result, dict):
                receipt["answers"] = result.get("answers")
            return result

        probe = RecordRoleBatch(
            "Which room is booked?",
            "Room",
            {0: RecordRoleCandidate(("Room: blue",), "The blue room is booked.")},
        )
        response = await make_jev_role_judge(MODEL, send)(probe)
        if not response.verdicts:
            raise ValueError("Jev preflight failed the response model or named choice check")
        receipts.clear()
        report = await qualify(send, MODEL, factory=make_jev_role_judge)
        report["response_model"] = RESPONSE_MODEL
        report["receipts"] = receipts
        return report
