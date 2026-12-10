"""Read existing deployment metadata without retaining private resource identifiers."""
import json
import os
import pathlib
import subprocess
from urllib.parse import urlsplit

out = pathlib.Path(os.environ["RUNNER_TEMP"], "prompt-preflight")
out.mkdir(exist_ok=True)
report = {"source_sha": os.environ["SOURCE_SHA"], "provider_calls": 0}
def az(*args):
    result = subprocess.run(["az", *args, "--output", "json", "--only-show-errors"], capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise RuntimeError(f"Azure metadata query failed with exit {result.returncode}")
    return json.loads(result.stdout)
try:
    accounts = az("cognitiveservices", "account", "list")
    target = urlsplit(os.environ["AZURE_OPENAI_ENDPOINT"]).hostname or ""
    target_prefix = target.split(".")[0]
    matches, decisions, jevs = [], [], []
    for account in accounts:
        if account.get("kind") not in ("AIServices", "OpenAI", "CognitiveServices"):
            continue
        deployments = az("cognitiveservices", "account", "deployment", "list",
                         "--resource-group", account["resourceGroup"], "--name", account["name"])
        for deployment in deployments:
            model = deployment.get("properties", {}).get("model", {})
            public = {"model": model.get("name"), "version": model.get("version"),
                      "format": model.get("format"), "sku": deployment.get("sku", {}).get("name"),
                      "state": deployment.get("properties", {}).get("provisioningState")}
            if deployment["name"] == os.environ["AZURE_OPENAI_CHAT_MODEL"] and (
                account["name"].lower() == target_prefix.lower()
                or target in json.dumps(account.get("properties", {}).get("endpoints", {}))
            ):
                matches.append(public)
            if model.get("name") == "Microsoft-Decision-1.1":
                decisions.append(public)
            if "jev" in model.get("name", "").lower():
                jevs.append(public)
    report.update(status="metadata-checked", configured_summarizer=matches,
                  decision_11=decisions, jev_on_foundry=jevs)
except Exception as error:
    report.update(status="unavailable", error_type=type(error).__name__)
finally:
    (out / "preflight.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
if report["status"] != "metadata-checked":
    raise SystemExit(1)
