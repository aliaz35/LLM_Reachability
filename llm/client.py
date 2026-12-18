"""Shared DeepSeek multi-turn JSON chat client and C source sanitizer."""

import http.client
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


DEFAULT_API = "https://api.deepseek.com/chat/completions"
API = DEFAULT_API
MODEL = "deepseek-flash"
MODEL_RELEASE = "DeepSeek-V4.1-Flash-1017"
SEED = 224


def load_dotenv(*search_dirs: Path) -> None:
    """Load KEY=VALUE pairs from the first existing .env file without overriding os.environ."""
    seen: set[Path] = set()
    for directory in search_dirs:
        if directory is None:
            continue
        env_path = Path(directory).resolve() / ".env"
        if env_path in seen or not env_path.is_file():
            continue
        seen.add(env_path)
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export "):].strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            if key and key not in os.environ:
                os.environ[key] = val


def get_api_url() -> str:
    """Return the chat completions endpoint from DEEPSEEK_BASE_URL or default."""
    raw = (os.environ.get("DEEPSEEK_BASE_URL") or "").strip()
    if not raw:
        return DEFAULT_API
    if raw.endswith("/chat/completions"):
        return raw
    return raw.rstrip("/") + "/chat/completions"


def get_model() -> str:
    return (os.environ.get("DEEPSEEK_MODEL") or MODEL).strip() or MODEL

C_TOKEN = re.compile(
    r'''"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|/\*.*?\*/|//(?:[^\n\\]|\\[^\n]|\\\n)*''',
    re.S,
)
LINE_MARKER = re.compile(r'^(\s*#\s*(?:line\s+)?\d+\s+)"[^"\n]*"', re.M)
ASSERT_FILENAME = re.compile(r'(__assert_fail\s*\(\s*"(?:[^"\\]|\\.)*"\s*,\s*)"[^"\n]*"')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ServiceError(Exception):
    pass


def sanitize_source(source: str) -> str:
    """Remove comments and mask source file paths to prevent label leakage."""
    def strip_comment(match):
        value = match[0]
        return " " + "\n" * value.count("\n") if value.startswith(("//", "/*")) else value

    source = C_TOKEN.sub(strip_comment, source)
    source = LINE_MARKER.sub(r'\1"source.c"', source)
    return ASSERT_FILENAME.sub(r'\1"source.c"', source)


def extract_json_object(text: str) -> dict:
    """Parse a JSON object from model output, tolerating optional markdown fences."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.S).strip()
    record = json.loads(cleaned)
    if not isinstance(record, dict):
        raise ValueError("Expected top-level JSON object")
    return record


def chat_json(
    key: str,
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 2048,
    temperature: float = 0,
    timeout: int = 90,
    max_attempts: int = 3,
    model: str | None = None,
    api_url: str | None = None,
) -> dict:
    """Send a multi-turn chat completion request expecting a JSON object."""
    endpoint = api_url or get_api_url()
    resolved_model = model or get_model()
    opener = build_opener(ProxyHandler({}), NoRedirect())
    started = time.monotonic()
    failures: list[str] = []
    cur_messages = list(messages)
    cur_max_tokens = max_tokens
    for attempt in range(1, max_attempts + 1):
        choice = None
        try:
            payload = {
                "model": resolved_model,
                "thinking": {"type": "disabled"},
                "temperature": temperature,
                "max_tokens": cur_max_tokens,
                "response_format": {"type": "json_object"},
                "messages": cur_messages,
            }
            request = Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {key}",
                },
            )
            with opener.open(request, timeout=timeout) as response:
                result = json.load(response)
            choice = result["choices"][0]
            content = choice["message"].get("content") or ""
            parsed = extract_json_object(content)
            return {
                "ok": True,
                "parsed": parsed,
                "raw": content.replace(key, "[redacted]"),
                "model": result.get("model"),
                "system_fingerprint": result.get("system_fingerprint"),
                "response_id": result.get("id"),
                "finish_reason": choice.get("finish_reason"),
                "usage": result.get("usage") or {},
                "attempts": attempt,
                "failures": failures,
                "seconds": round(time.monotonic() - started, 3),
            }
        except HTTPError as error:
            if error.code not in (408, 429) and error.code < 500:
                raise ServiceError(f"DeepSeek returned HTTP {error.code}") from None
            failures.append(f"HTTP {error.code}")
        except (URLError, TimeoutError, http.client.HTTPException, OSError) as error:
            failures.append(type(error).__name__)
        except (ValueError, IndexError, KeyError, TypeError) as error:
            if choice is not None and choice.get("finish_reason") == "length":
                failures.append("truncated JSON (finish_reason=length)")
                cur_max_tokens = min(4096, cur_max_tokens * 2)
                if not (cur_messages and "truncated" in cur_messages[-1].get("content", "")):
                    cur_messages.append({
                        "role": "user",
                        "content": "Your previous JSON response was truncated due to length. Respond again with a concise, complete JSON object (keep any lists to at most 16 items and explanations to 2-3 sentences).",
                    })
            else:
                failures.append(f"invalid JSON ({type(error).__name__})")
        if attempt < max_attempts:
            time.sleep(2 ** attempt)
    return {
        "ok": False,
        "parsed": None,
        "raw": "",
        "usage": {},
        "attempts": max_attempts,
        "failures": failures,
        "seconds": round(time.monotonic() - started, 3),
    }


def sum_usage(turns: list[dict]) -> dict[str, int]:
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    for turn in turns:
        usage = turn.get("usage") or {}
        prompt_tokens += int(usage.get("prompt_tokens") or 0)
        completion_tokens += int(usage.get("completion_tokens") or 0)
        total_tokens += int(usage.get("total_tokens") or 0)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }
