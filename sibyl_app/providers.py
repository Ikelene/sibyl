"""AI providers and fallback chains.

A provider is one API (OpenAI, Gemini, Anthropic, OpenRouter, Ollama or anything OpenAI-compatible) with zero or more API keys.
A chain is an ordered list of steps, each one {provider, model}. Asking a chain tries every key of the first step, then every key
of the next step, and so on, until one answers. So when a key is out of credit, rate limited or revoked, the next one takes over.

Messages handed to a provider are plain dicts: {"role": "user"|"assistant", "content": str, "images": [(mime, base64)]}."""
import asyncio
import base64
import json
import logging
import os
import shutil
import tempfile
import time

import aiohttp

log = logging.getLogger("sibyl.providers")

KINDS = {
    "openai": {"label": "OpenAI (ChatGPT)", "base_url": "https://api.openai.com/v1", "needs_key": True},
    "gemini": {"label": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta", "needs_key": True},
    "anthropic": {"label": "Anthropic (Claude)", "base_url": "https://api.anthropic.com/v1", "needs_key": True},
    "openrouter": {"label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "needs_key": True},
    "ollama": {"label": "Ollama (local)", "base_url": "http://127.0.0.1:11434", "needs_key": False},
    "compatible": {"label": "OpenAI-compatible", "base_url": "http://127.0.0.1:8080/v1", "needs_key": False},
    # subscription kinds: a CLI signed in on this machine does the asking, no API key
    "claude_code": {"label": "Claude subscription", "base_url": "", "needs_key": False, "cli": "claude"},
    "codex": {"label": "ChatGPT subscription", "base_url": "", "needs_key": False, "cli": "codex"},
}
CLI_KINDS = ("claude_code", "codex")
# both CLIs are agents with tools of their own; those are off, but "don't use tools" also scared the model off the [tag] tools the
# instructions describe (computer mode, search...), which are plain text in the reply. Say which is which.
# (never word this as tools being "off": small models then tell the chat "my tools are off" and stop using the [tags])
CLI_NOTE = ("Write the next assistant message only. Your tools are the [tag] commands described in the instructions (web, "
            "computer, browser, email and the rest, whichever are listed): they work, and they are how you act. When one fits, "
            "write it as plain text in your reply and it gets run for you, with the results sent back. That's the only way "
            "anything gets done here, so never say your tools are off or unavailable; if a tag isn't listed, that one thing just "
            "isn't set up.\n\n")
CLAUDE_MODELS = ["sonnet", "opus", "haiku", "claude-sonnet-4-5", "claude-opus-4-1", "claude-haiku-4-5"]
CODEX_DEFAULT = "default"  # = no -m: codex picks the account's own default model


def codex_models(home=None):
    """the models this ChatGPT account may use, read from codex's own cache (~/.codex/models_cache.json, written at login and
    refreshed by codex itself), best first. Hard-coding names went stale: a ChatGPT login refuses plain API names like gpt-5."""
    home = home or os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
    try:
        with open(os.path.join(home, "models_cache.json"), encoding="utf-8") as f:
            models = json.load(f).get("models") or []
    except (OSError, ValueError, AttributeError):
        models = []
    listed = sorted((m for m in models if isinstance(m, dict) and m.get("slug") and m.get("visibility", "list") == "list"),
                    key=lambda m: m.get("priority", 999))
    return [CODEX_DEFAULT] + [m["slug"] for m in listed]


class ProviderError(Exception):
    def __init__(self, message, status=0, retry_other=True):
        super().__init__(message)
        self.status = status
        self.retry_other = retry_other  # False: the request itself is bad, another key won't help (but another model might)


def _err(status, body):
    try:
        data = json.loads(body)
        e = data.get("error")
        msg = (e.get("message") if isinstance(e, dict) else e) or data.get("message") or body
    except (ValueError, AttributeError):
        msg = body
    return ProviderError(f"HTTP {status}: {str(msg)[:300]}", status)


async def _post(url, payload, headers, timeout):
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
            async with s.post(url, json=payload, headers=headers) as r:
                body = await r.text()
                if r.status >= 400:
                    raise _err(r.status, body)
                return json.loads(body) if body else {}
    except asyncio.TimeoutError:
        raise ProviderError(f"no answer in {int(timeout)}s (timed out)") from None


async def _get(url, headers, timeout=20):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
        async with s.get(url, headers=headers) as r:
            body = await r.text()
            if r.status >= 400:
                raise _err(r.status, body)
            return json.loads(body) if body else {}


class Provider:
    def __init__(self, row):
        self.id = row["id"]
        self.name = row["name"]
        self.kind = row["kind"]
        self.base = (row.get("base_url") or KINDS.get(row["kind"], {}).get("base_url", "")).rstrip("/")
        self.keys = [k for k in row.get("keys") or [] if k]
        self.extra = row.get("extra") or {}

    def key_list(self):
        return self.keys or [None]

    async def chat(self, model, system, messages, opts, key):
        k = self.kind
        if k in ("openai", "openrouter", "compatible"):
            return await self._openai(model, system, messages, opts, key)
        if k == "ollama":
            return await self._ollama(model, system, messages, opts)
        if k == "gemini":
            return await self._gemini(model, system, messages, opts, key)
        if k == "anthropic":
            return await self._anthropic(model, system, messages, opts, key)
        if k == "claude_code":
            return await self._claude_code(model, system, messages, opts)
        if k == "codex":
            return await self._codex(model, system, messages, opts)
        raise ProviderError(f"unknown provider kind {k}", retry_other=False)

    # -- OpenAI and everything that talks like it --
    async def _openai(self, model, system, messages, opts, key):
        out = [{"role": "system", "content": system}] if system else []
        for m in messages:
            if m.get("images"):
                parts = [{"type": "text", "text": m["content"] or "(picture)"}]
                parts += [{"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}} for mime, b64 in m["images"]]
                out.append({"role": m["role"], "content": parts})
            else:
                out.append({"role": m["role"], "content": m["content"]})
        payload = {"model": model, "messages": out, "temperature": opts.get("temperature", 0.8)}
        if opts.get("max_tokens"):
            payload["max_tokens" if self.kind != "openai" else "max_completion_tokens"] = opts["max_tokens"]
        if opts.get("json"):
            payload["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if self.kind == "openrouter":
            headers.update({"HTTP-Referer": "https://github.com/Ikelene/sibyl", "X-Title": "Sibyl"})
        data = await _post(self.base + "/chat/completions", payload, headers, opts.get("timeout", 120))
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise ProviderError(f"unexpected reply: {str(data)[:200]}")

    # -- Ollama's own API (pictures, keep_alive and think: false work better here than on its /v1) --
    async def _ollama(self, model, system, messages, opts):
        out = [{"role": "system", "content": system}] if system else []
        for m in messages:
            item = {"role": m["role"], "content": m["content"]}
            if m.get("images"):
                item["images"] = [b64 for _, b64 in m["images"]]
            out.append(item)
        payload = {"model": model, "messages": out, "stream": False, "keep_alive": self.extra.get("keep_alive", "15m"),
                   "options": {"temperature": opts.get("temperature", 0.8), "num_ctx": int(self.extra.get("num_ctx", 8192))}}
        if self.extra.get("think") is not None:
            payload["think"] = bool(self.extra["think"])
        if opts.get("json"):
            payload["format"] = "json"
        data = await _post(self.base + "/api/chat", payload, {}, opts.get("timeout", float(self.extra.get("timeout") or 120)))
        text = (data.get("message") or {}).get("content") or ""
        return _strip_think(text)

    # -- Gemini --
    async def _gemini(self, model, system, messages, opts, key):
        contents = []
        for m in messages:
            parts = [{"text": m["content"] or "(picture)"}]
            parts += [{"inline_data": {"mime_type": mime, "data": b64}} for mime, b64 in m.get("images") or []]
            contents.append({"role": "model" if m["role"] == "assistant" else "user", "parts": parts})
        payload = {"contents": contents, "generationConfig": {"temperature": opts.get("temperature", 0.8)}}
        if opts.get("max_tokens"):
            payload["generationConfig"]["maxOutputTokens"] = opts["max_tokens"]
        if opts.get("json"):
            payload["generationConfig"]["responseMimeType"] = "application/json"
        if system:
            payload["system_instruction"] = {"parts": [{"text": system}]}
        data = await _post(f"{self.base}/models/{model}:generateContent", payload, {"x-goog-api-key": key or ""}, opts.get("timeout", 120))
        try:
            return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError, TypeError):
            reason = (data.get("promptFeedback") or {}).get("blockReason") or str(data)[:200]
            raise ProviderError(f"no answer: {reason}")

    # -- Anthropic --
    async def _anthropic(self, model, system, messages, opts, key):
        out = []
        for m in messages:
            parts = [{"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}} for mime, b64 in m.get("images") or []]
            parts.append({"type": "text", "text": m["content"] or "(picture)"})
            if out and out[-1]["role"] == m["role"]:  # it wants user/assistant turns to alternate
                out[-1]["content"] += parts
            else:
                out.append({"role": m["role"], "content": parts})
        if out and out[0]["role"] != "user":
            out.insert(0, {"role": "user", "content": [{"type": "text", "text": "(conversation start)"}]})
        payload = {"model": model, "max_tokens": opts.get("max_tokens") or 1024, "messages": out,
                   "temperature": min(1.0, opts.get("temperature", 0.8))}
        if system:
            payload["system"] = system
        headers = {"x-api-key": key or "", "anthropic-version": "2023-06-01"}
        data = await _post(self.base + "/messages", payload, headers, opts.get("timeout", 120))
        return "".join(p.get("text", "") for p in data.get("content") or [] if p.get("type") == "text")

    # -- subscription CLIs (Claude Code, Codex): headless, no tools, one answer --
    @property
    def owner_only(self):
        return bool(self.extra.get("owner_only"))

    def _cli(self):
        name = KINDS[self.kind]["cli"]
        exe = (self.extra.get("command") or "").strip() or shutil.which(name)
        if not exe:
            raise ProviderError(f"the '{name}' command isn't installed on this machine (see docs/subscriptions.md)", retry_other=False)
        return exe

    async def _run_cli(self, argv, stdin_text, timeout, cwd=None):
        try:
            proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.PIPE, cwd=cwd)
        except FileNotFoundError:
            raise ProviderError(f"can't run '{argv[0]}': not installed (see docs/subscriptions.md)", retry_other=False)
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin_text.encode("utf-8")), timeout)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            raise ProviderError(f"{os.path.basename(argv[0])} didn't answer within {int(timeout)}s")
        return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    @staticmethod
    def _login_hint(text):
        low = (text or "").lower()
        if any(w in low for w in ("not logged in", "login", "log in", "sign in", "unauthorized", "401", "authenticate", "credential")):
            return " (not signed in? see docs/subscriptions.md)"
        return ""

    @staticmethod
    def flatten(messages):
        """the conversation as one transcript for a CLI that takes a single prompt"""
        lines = []
        for m in messages:
            who = "assistant" if m["role"] == "assistant" else "user"
            lines.append(f"[{who}]\n{m['content'] or '(picture)'}")
        return "\n\n".join(lines) + "\n\n[assistant]\n"

    def claude_argv(self, exe, model, system):
        argv = [exe, "-p", "--output-format", "json", "--tools", "", "--max-turns", "1", "--strict-mcp-config",
                "--disable-slash-commands", "--model", model]
        if system:
            argv += ["--system-prompt", system]
        return argv

    async def _claude_code(self, model, system, messages, opts):
        argv = self.claude_argv(self._cli(), model, system)
        prompt = CLI_NOTE + self.flatten(messages)
        code, out, err = await self._run_cli(argv, prompt, opts.get("timeout", 180))
        try:
            data = json.loads(out)
        except ValueError:
            raise ProviderError(f"claude exited {code}: {(err or out).strip()[:300]}{self._login_hint(err + out)}")
        if isinstance(data, list):  # (verbose output is a list of events: the last one is the result)
            data = next((d for d in reversed(data) if isinstance(d, dict) and d.get("type") == "result"), {})
        text = data.get("result")
        if data.get("is_error") or code != 0 or not isinstance(text, str):
            raise ProviderError(f"claude: {str(text or err or out).strip()[:300]}{self._login_hint(str(text) + err)}")
        return text.strip()

    def codex_argv(self, exe, model, workdir, outfile, images=()):
        argv = [exe, "exec", "--skip-git-repo-check", "--sandbox", "read-only", "--ephemeral", "--color", "never",
                "-C", workdir] + (["-m", model] if model and model != CODEX_DEFAULT else []) + ["-o", outfile]
        for path in images:
            argv += ["-i", path]
        return argv + ["-"]  # the prompt comes on stdin

    async def _codex(self, model, system, messages, opts):
        exe = self._cli()
        with tempfile.TemporaryDirectory(prefix="sibyl-codex-") as work:
            images = []
            for m in messages:
                for mime, b64 in m.get("images") or []:
                    path = os.path.join(work, f"img{len(images)}.{mime.split('/')[-1].replace('jpeg', 'jpg')}")
                    with open(path, "wb") as f:
                        f.write(base64.b64decode(b64))
                    images.append(path)
            outfile = os.path.join(work, "answer.txt")
            argv = self.codex_argv(exe, model, work, outfile, images)
            prompt = ((f"[instructions]\n{system}\n\n" if system else "")
                      + CLI_NOTE + self.flatten(messages))
            code, out, err = await self._run_cli(argv, prompt, opts.get("timeout", 240), cwd=work)
            text = ""
            if os.path.exists(outfile):
                with open(outfile, encoding="utf-8", errors="replace") as f:
                    text = f.read().strip()
        if code != 0 or not text:
            raise ProviderError(f"codex exited {code}: {(err or out).strip()[-300:] or 'no answer'}{self._login_hint(err + out)}")
        return text

    # -- models list, for the web UI's model pickers --
    async def models(self):
        if self.kind == "claude_code":
            return list(CLAUDE_MODELS)
        if self.kind == "codex":
            return codex_models()
        key = self.keys[0] if self.keys else None
        k = self.kind
        if k == "ollama":
            data = await _get(self.base + "/api/tags", {})
            return sorted(m["name"] for m in data.get("models") or [])
        if k == "gemini":
            data = await _get(f"{self.base}/models?pageSize=200", {"x-goog-api-key": key or ""})
            return sorted(m["name"].split("/", 1)[-1] for m in data.get("models") or []
                          if "generateContent" in (m.get("supportedGenerationMethods") or []))
        if k == "anthropic":
            data = await _get(self.base + "/models?limit=100", {"x-api-key": key or "", "anthropic-version": "2023-06-01"})
            return [m["id"] for m in data.get("data") or []]
        data = await _get(self.base + "/models", {"Authorization": f"Bearer {key}"} if key else {})
        return sorted(m["id"] for m in data.get("data") or [])


def _strip_think(text):
    import re
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()


def mask(key):
    key = str(key or "")
    return key[:4] + "..." + key[-4:] if len(key) > 12 else "set" if key else ""


class Router:
    """asks chains. Keys that just failed with auth/quota errors sit out for a while, so every message doesn't wait on them first."""
    COOLDOWN = {401: 1800, 402: 1800, 403: 1800, 429: 60}

    def __init__(self, store):
        self.store = store
        self.benched = {}  # (provider id, key) -> until

    def _resolve(self, chain_name):
        chain = self.store.chain(chain_name) or self.store.chain("")
        if not chain:
            raise ProviderError("no model chain is set up yet: add a provider and a chain in the web UI", retry_other=False)
        providers = {p["id"]: p for p in self.store.providers()}
        steps = []
        for s in chain["steps"]:
            row = providers.get(int(s.get("provider") or 0))
            if row and row["enabled"] and s.get("model"):
                steps.append((Provider(row), s["model"]))
        if not steps:
            raise ProviderError(f"chain '{chain['name']}' has no usable steps", retry_other=False)
        return chain["name"], steps

    async def ask(self, chain_name, system, messages, bot_id=None, is_owner=True, **opts):
        """-> (text, {"provider": name, "model": model, "chain": name, "tried": n}).
        is_owner=False skips steps whose provider is set to "owner only" (the default is True: internal jobs aren't a person)."""
        name, steps = self._resolve(chain_name)
        if not is_owner:
            allowed = [(p, m) for p, m in steps if not p.owner_only]
            if not allowed:
                raise ProviderError("this chain only has owner-only models, and you're not my owner", retry_other=False)
            steps = allowed
        errors = []
        tried = 0
        now = time.time()
        attempts = [(p, m, k) for p, m in steps for k in p.key_list()]
        fresh = [a for a in attempts if self.benched.get((a[0].id, a[2]), 0) <= now]
        for provider, model, key in fresh or attempts:  # (all benched: try them anyway)
            tried += 1
            started = time.monotonic()
            try:
                text = await provider.chat(model, system, messages, opts, key)
                ms = (time.monotonic() - started) * 1000
                self.store.add_usage(bot_id, provider.id, model, True, ms)
                if tried > 1:
                    log.warning("fell back to %s / %s after %d failed tries", provider.name, model, tried - 1, extra={"bot": bot_id})
                return text, {"provider": provider.name, "provider_id": provider.id, "kind": provider.kind, "model": model,
                              "chain": name, "tried": tried}
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - every failure means: try the next one
                ms = (time.monotonic() - started) * 1000
                status = getattr(e, "status", 0)
                if status in self.COOLDOWN and key:
                    self.benched[(provider.id, key)] = time.time() + self.COOLDOWN[status]
                msg = f"{provider.name} / {model} (key {mask(key) or 'none'}): {str(e) or type(e).__name__}"
                errors.append(msg)
                self.store.add_usage(bot_id, provider.id, model, False, ms, str(e))
                log.warning("model call failed, trying the next: %s", msg, extra={"bot": bot_id})
        raise ProviderError("every model in the chain failed:\n" + "\n".join(errors[-6:]))

    async def test(self, provider_row, model):
        p = Provider(provider_row)
        results = []
        for key in p.key_list():
            started = time.monotonic()
            try:
                text = await p.chat(model, "Answer with one short sentence.", [{"role": "user", "content": "Say hello."}],
                                    {"max_tokens": 60, "timeout": 60}, key)
                results.append({"key": mask(key), "ok": True, "ms": int((time.monotonic() - started) * 1000), "text": text[:200]})
            except Exception as e:  # noqa: BLE001
                results.append({"key": mask(key), "ok": False, "ms": int((time.monotonic() - started) * 1000), "text": str(e)[:300]})
        return results
