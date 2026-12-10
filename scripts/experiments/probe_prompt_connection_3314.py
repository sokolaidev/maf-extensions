"""Diagnose Decision connection with non-corpus requests; never print credentials."""
import asyncio
import base64
import json
import re
from urllib.parse import urlsplit
from azure.identity import AzureCliCredential
import httpx
import run_prompt_live_3314 as live

async def main():
    matches = []
    for account in live.az("cognitiveservices", "account", "list"):
        if account.get("kind") not in ("AIServices", "OpenAI", "CognitiveServices"):
            continue
        for deployment in live.az("cognitiveservices", "account", "deployment", "list", "--resource-group", account["resourceGroup"], "--name", account["name"]):
            if deployment.get("properties", {}).get("model", {}).get("name") == "Microsoft-Decision-1.1":
                matches.append((account, deployment))
    if len(matches) != 1:
        raise RuntimeError("Decision selection is ambiguous")
    account, deployment = matches[0]
    private = [account["name"], account["resourceGroup"], account["id"], deployment["name"]]
    props = account["properties"]
    endpoints = [("default", props.get("endpoint"))]
    endpoints += [("services", value) for value in props.get("endpoints", {}).values() if ".services.ai.azure.com" in value]
    with AzureCliCredential() as credential:
        token = credential.get_token("https://cognitiveservices.azure.com/.default").token
    private.append(token)
    part = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    report = {"scope_matches_documentation": claims.get("aud", "").rstrip("/") == "https://cognitiveservices.azure.com",
              "principal_type": claims.get("idtyp"), "requests": [], "corpus_calls": 0}
    seen = set()
    for _, endpoint in endpoints:
        if endpoint:
            private.extend([endpoint, urlsplit(endpoint).hostname or ""])
    def safe(value):
        text = str(value)
        for secret in sorted(private, key=len, reverse=True):
            if secret:
                text = text.replace(secret, "[redacted]")
        text = re.sub(r"https?://[^\\s\"<>]+", "[endpoint]", text)
        text = re.sub(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", "[identifier]", text)
        return text[:1200]
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, timeout=15, transport=httpx.AsyncHTTPTransport(retries=0), follow_redirects=False) as client:
        for label, endpoint in endpoints:
            if not endpoint:
                continue
            host = urlsplit(endpoint).hostname or ""
            if host in seen or not host.endswith((".services.ai.azure.com", ".cognitiveservices.azure.com")):
                continue
            seen.add(host)
            url = "https://" + host + "/providers/microsoft/v1/systemone"
            response = await client.post(url, json={"model": deployment["name"], "state": "The box is blue.", "questions": {"blue": {"type": "noul", "instructions": "Is the box blue?"}}})
            row = {"endpoint_kind": label, "domain_family": "services.ai.azure.com" if host.endswith(".services.ai.azure.com") else "cognitiveservices.azure.com", "http_status": response.status_code}
            try:
                payload = response.json()
                if response.is_success:
                    row["valid_answer"] = isinstance(payload.get("answers", {}).get("blue", {}).get("noul"), (float, int))
                    row["response_model"] = safe(payload.get("model"))
                else:
                    error = payload.get("error", payload)
                    row["error"] = safe(json.dumps(error))
            except ValueError:
                row["error"] = "non-JSON response"
            report["requests"].append(row)
    live.write("connection-probe.json", report)
    print("CONNECTION_PROBE " + json.dumps(report), flush=True)

if __name__ == "__main__":
    asyncio.run(main())
