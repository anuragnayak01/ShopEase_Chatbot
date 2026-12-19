#!/usr/bin/env python3
"""List the model IDs your API key can use.

  python list_models.py groq        (needs GROQ_API_KEY)
  python list_models.py openai      (needs OPENAI_API_KEY, optional OPENAI_BASE_URL)
  python list_models.py gemini      (needs GEMINI_API_KEY)
Then run e.g.:  --model groq:<id from this list>
"""
import json
import os
import sys
import urllib.request

UA = {"user-agent": "shopease-eval/1.0 (+judge-client)", "accept": "application/json"}


def get(url, headers):
    with urllib.request.urlopen(urllib.request.Request(url, headers={**UA, **headers}), timeout=30) as r:
        return json.loads(r.read())


def main():
    prov = sys.argv[1] if len(sys.argv) > 1 else "groq"
    if prov in ("groq", "openai"):
        base = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1") if prov == "groq" else \
            os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
        key = os.environ.get("GROQ_API_KEY" if prov == "groq" else "OPENAI_API_KEY")
        if not key:
            sys.exit("set the API key environment variable first")
        d = get(base.rstrip("/") + "/models", {"Authorization": f"Bearer {key}"})
        ids = sorted(m["id"] for m in d.get("data", []))
    elif prov == "gemini":
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            sys.exit("set GEMINI_API_KEY first")
        d = get("https://generativelanguage.googleapis.com/v1beta/models", {"x-goog-api-key": key})
        ids = sorted(m["name"].split("/")[-1] for m in d.get("models", []) if "generateContent" in m.get("supportedGenerationMethods", []))
    else:
        sys.exit("provider must be groq, openai or gemini")
    skip = ("whisper", "tts", "guard", "embed", "orpheus", "playai")
    print("\n".join(f"{prov}:{i}" + ("   (not a chat model)" if any(k in i.lower() for k in skip) else "") for i in ids))


if __name__ == "__main__":
    main()
