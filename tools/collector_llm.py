"""Small, stdlib-only client for non-search collector JSON tasks.

DeepSeek Flash is used only for supplied public data, without web tools or
thinking. Google Search-grounded verification stays on Gemini.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = "deepseek-flash"


def deepseek_key():
    return os.environ.get("DEEPSEEK_API_KEY", "").strip()


def valid_list(value, field):
    return (isinstance(value, dict) and isinstance(value.get(field), list)
            and all(isinstance(item, dict) for item in value[field]))


def deepseek_json(prompt, max_tokens, field):
    key = deepseek_key()
    if not key:
        return None
    body = json.dumps({
        "model": DEEPSEEK_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
        "max_tokens": max_tokens,
    }).encode("utf-8")
    for attempt in range(2):
        try:
            req = urllib.request.Request(DEEPSEEK_URL, data=body, headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + key,
            })
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.load(resp)
            usage = data.get("usage") or {}
            print(f"  deepseek {field}: input={usage.get('prompt_tokens', '?')} "
                  f"output={usage.get('completion_tokens', '?')}")
            choice = data["choices"][0]
            if choice.get("finish_reason") != "stop":
                # Do not spend twice on the same truncated/refused response.
                return None
            result = json.loads(choice["message"]["content"])
            return result if valid_list(result, field) else None
        except urllib.error.HTTPError as exc:
            print(f"  deepseek {field}: HTTP {exc.code}", file=sys.stderr)
            if exc.code != 429 and exc.code < 500:
                return None
        except (urllib.error.URLError, TimeoutError):
            print(f"  deepseek {field}: network error", file=sys.stderr)
        except (ValueError, TypeError, KeyError, IndexError):
            print(f"  deepseek {field}: invalid JSON response", file=sys.stderr)
            return None
        if attempt == 0:
            time.sleep(3)
    return None


def collector_json(prompt, field, max_tokens, gemini_fallback):
    """Return (JSON, provider); fall back once, without exposing key/errors."""
    result = deepseek_json(prompt, max_tokens, field)
    if valid_list(result, field):
        return result, "deepseek"
    try:
        result = gemini_fallback()
        if valid_list(result, field):
            return result, "gemini"
    except Exception as exc:
        print(f"  gemini {field}: {type(exc).__name__}", file=sys.stderr)
    return None, "fallback"
