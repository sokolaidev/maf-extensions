"""Run the frozen prompt protocol with existing Foundry deployments and retain synthetic evidence."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import traceback
from contextlib import AsyncExitStack
from datetime import datetime, timezone
from importlib.metadata import version
from time import perf_counter
from urllib.parse import urlsplit

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packages/maf-compaction/tests"))
import prompt_qualification as protocol
from maf_compaction import RecordRoleIdentity

OUTPUT = pathlib.Path(os.environ["RUNNER_TEMP"], "prompt-live-evidence")
OUTPUT.mkdir(exist_ok=True)
WIRE = []
PRIVATE = []
PRIVATE_ALIASES = []
METADATA = {}

def write(name, value):
    path = OUTPUT / name
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if any(secret and secret in text for secret in PRIVATE) or any(
        json.dumps(alias, ensure_ascii=False) in text for alias in PRIVATE_ALIASES
    ):
        raise RuntimeError("Private configuration appeared in evidence")
    path.write_text(text, encoding="utf-8")

def az(*args):
    result = subprocess.run(["az", *args, "--output", "json", "--only-show-errors"], capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise RuntimeError("Azure metadata query unavailable")
    return json.loads(result.stdout)

def discover():
    decisions, summaries = [], []
    target = urlsplit(os.environ["AZURE_OPENAI_ENDPOINT"]).hostname or ""
    for account in az("cognitiveservices", "account", "list"):
        if account.get("kind") not in ("AIServices", "OpenAI", "CognitiveServices"):
            continue
        deployments = az("cognitiveservices", "account", "deployment", "list",
                         "--resource-group", account["resourceGroup"], "--name", account["name"])
        for deployment in deployments:
            properties = deployment.get("properties", {})
            model = properties.get("model", {})
            public = {"model": model.get("name"), "version": model.get("version"),
                      "format": model.get("format"), "sku": deployment.get("sku", {}).get("name")}
            if properties.get("provisioningState") != "Succeeded":
                continue
            if model.get("name") == "Microsoft-Decision-1.1":
                endpoint = account.get("properties", {}).get("endpoint")
                if not endpoint:
                    candidates = account.get("properties", {}).get("endpoints", {}).values()
                    endpoint = next((value for value in candidates if ".services.ai.azure.com" in value), None)
                if not endpoint:
                    raise RuntimeError("Decision resource endpoint unavailable")
                decisions.append((deployment["name"], endpoint, public))
            if deployment["name"] == os.environ["AZURE_OPENAI_CHAT_MODEL"] and (
                account["name"].lower() == target.split(".")[0].lower()
                or target in json.dumps(account.get("properties", {}).get("endpoints", {}))
            ):
                summaries.append(public)
    if len(decisions) != 1 or len(summaries) != 1:
        raise RuntimeError("Live deployment selection is missing or ambiguous")
    alias, endpoint, decision = decisions[0]
    summary = summaries[0]
    if decision["version"] != "1" or summary["model"] != "gpt-6-luna" or summary["version"] != "2026-09-22":
        raise RuntimeError("Deployment metadata changed after connection preflight")
    endpoint_host = urlsplit(endpoint).hostname or ""
    if not endpoint.startswith("https://") or not endpoint_host.endswith((".services.ai.azure.com", ".cognitiveservices.azure.com")):
        raise RuntimeError("Unsupported Decision resource endpoint")
    PRIVATE.extend([endpoint, endpoint_host, os.environ["AZURE_OPENAI_ENDPOINT"], target])
    if alias != decision["model"]:
        PRIVATE_ALIASES.append(alias)
    summary_alias = os.environ["AZURE_OPENAI_CHAT_MODEL"]
    if summary_alias != summary["model"]:
        PRIVATE_ALIASES.append(summary_alias)
    METADATA.update(judge=decision, summarizer=summary, configuration_id="decision11-v1-gpt6luna-20260922-prompt-v1",
                    summarizer_options={"max_tokens": 1024}, judge_timeout_seconds=5,
                    summarizer_timeout_seconds=60, hidden_retries=0,
                    deployment_aliases="host-owned; public model identities retained",
                    actual_transport_request_digest="SHA256 of serialized request bytes; private deployment aliases omitted from retained payloads")
    return alias, "https://" + endpoint_host + "/providers/microsoft/v1/systemone"

class Summarizer:
    def __init__(self, client):
        self.client = client

    async def get_response(self, messages, **kwargs):
        options = dict(kwargs.get("options") or {})
        options["max_tokens"] = 1024
        kwargs["options"] = options
        row = {"kind": "summarizer", "attempt": 1, "options": options}
        WIRE.append(row)
        started = perf_counter()
        try:
            response = await self.client.get_response(messages, **kwargs)
            raw = getattr(response, "raw_representation", None)
            if raw is not None and hasattr(raw, "model_dump"):
                native = raw.model_dump(mode="json")
                row["response"] = native
                row["response_model"] = native.get("model")
            row["usage"] = dict(response.usage_details or {})
            row["answer"] = response.text
            row["outcome"] = "completed"
            return response
        except BaseException as error:
            row["error_type"] = type(error).__name__
            raise
        finally:
            row["seconds"] = perf_counter() - started

def retain(report):
    write("report.json", report)
    write("transport.json", WIRE)
    for row in report["rows"]:
        write("cases/" + row["id"].replace("/", "__") + ".json", row)
    print(json.dumps({"completed_cases": len(report["rows"]), "transport_attempts": len(WIRE)}), flush=True)

def packets(report):
    views = {}
    for row in report["rows"]:
        for arm in row["arms"]:
            binding = arm["view_binding"]
            item = views.setdefault(binding, {
                "view_binding": binding, "case_arms": [], "projected_history": arm["projected_history"]
            })
            item["case_arms"].append(row["id"] + "/" + arm["arm"])
    ordered = list(views.values())
    for i, item in enumerate(ordered):
        write(f"views/{i:03}.json", item)
        # Display-only elision removes synthetic padding, not words or role markers.
        item["display_history"] = re.sub(r"x{100,}", "[synthetic x padding]", item["projected_history"])
        item["display_history"] = re.sub(r" {20,}", " [padding] ", item["display_history"])
        del item["projected_history"]
    write("view-index.json", ordered)
    write("summary.json", {
        "completed_cases": len(report["rows"]), "unique_views": len(views),
        "scores_without_reviews": report["scores"], "metadata": METADATA,
        "transport_counts": {kind: sum(row["kind"] == kind for row in WIRE) for kind in ("judge", "summarizer")},
        "judge_http_statuses": sorted({row.get("http_status") for row in WIRE if row["kind"] == "judge" and row.get("http_status")}),
        "provider_monetary_cost": None,
        "independent_review": "pending"
    })

async def run():
    import httpx
    from agent_framework.openai import OpenAIChatClient
    from azure.identity import AzureCliCredential
    from openai import AsyncOpenAI

    alias, judge_url = discover()
    write("plan.json", protocol.plan())
    METADATA.update(source_sha=os.environ["SOURCE_SHA"],
                    harness_sha=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                    started_at=datetime.now(timezone.utc).isoformat(),
                    packages={name: version(name) for name in ("maf-compaction", "agent-framework-core", "openai", "httpx")})
    write("manifest.json", METADATA)
    with AzureCliCredential() as credential:
        token = credential.get_token("https://cognitiveservices.azure.com/.default").token
    PRIVATE.append(token)
    async with AsyncExitStack() as stack:
        judge_http = await stack.enter_async_context(httpx.AsyncClient(
            headers={"Authorization": "Bearer " + token}, timeout=5.0,
            transport=httpx.AsyncHTTPTransport(retries=0), follow_redirects=False))
        sdk = await stack.enter_async_context(AsyncOpenAI(
            api_key=token,
            base_url=os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/") + "/openai/v1/",
            max_retries=0, timeout=60.0))
        client = OpenAIChatClient(model=os.environ["AZURE_OPENAI_CHAT_MODEL"], async_client=sdk)
        summarizer = Summarizer(client)

        async def send(payload):
            body = {**payload, "model": alias}
            request = judge_http.build_request("POST", judge_url, json=body)
            row = {"kind": "judge", "attempt": 1, "request_sha256": hashlib.sha256(request.content).hexdigest()}
            WIRE.append(row)
            started = perf_counter()
            try:
                response = await judge_http.send(request)
                row["http_status"] = response.status_code
                response.raise_for_status()
                result = response.json()
                row["response"] = result
                return result
            except BaseException as error:
                row["error_type"] = type(error).__name__
                raise
            finally:
                row["seconds"] = perf_counter() - started

        report = await protocol.qualify(send=send, summarizer=summarizer,
            model="Microsoft-Decision-1.1",
            identity=RecordRoleIdentity("Microsoft-Decision-1.1", METADATA["configuration_id"]),
            save=retain)
        retain(report)
        packets(report)
        print("QUALIFICATION_SUMMARY " + json.dumps(json.loads((OUTPUT / "summary.json").read_text())), flush=True)

if __name__ == "__main__":
    try:
        asyncio.run(asyncio.wait_for(run(), timeout=1500))
    except BaseException as error:
        write("run-error.json", {
            "error_type": type(error).__name__, "completed_transport_attempts": len(WIRE),
            "location": [{"file": pathlib.Path(frame.filename).name, "line": frame.lineno, "function": frame.name}
                         for frame in traceback.extract_tb(error.__traceback__)],
            "reason": str(error) if isinstance(error, RuntimeError) and str(error) in (
                "Azure metadata query unavailable", "Decision resource endpoint unavailable",
                "Live deployment selection is missing or ambiguous", "Deployment metadata changed after connection preflight",
                "Unsupported Decision resource endpoint", "Private configuration appeared in evidence"
            ) else "details omitted"
        })
        write("transport.json", WIRE)
        print("Qualification stopped: " + type(error).__name__, flush=True)
        raise SystemExit(1) from None
