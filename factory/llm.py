"""OpenAI-compatible chat client: retries, backoff, model fallback, reasoning-tag stripping.

Works with any endpoint that serves POST {base_url}/chat/completions
(vLLM, Ollama, LM Studio, OpenRouter, Together, Groq, LiteLLM, ...).
Standard library only.
"""
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request

from . import redact

USER_AGENT = "software-factory/1.0"

THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)


class LLMError(Exception):
    pass


# Agent roles, and the role each one falls back to when it has no models of its own.
ROLE_FALLBACK = {"plan": "analyze", "fix": "build", "test": "review"}


class CallTimeout(Exception):
    """A model call ran past its time limit. Treated like any other failed attempt: retry, fall back, or give up."""


class LLM:
    """config["llm"]:
        base_url, api_key            the default endpoint
        endpoints: {name: {base_url, api_key, kind: "free"|"paid", prices: {model: {in, out}}}}   optional extra
                                     endpoints; prices are USD per 1M tokens, used only for the cost estimate
        models: {role: [entry, ...]} roles: analyze, plan, build, fix, test, review, default.
                                     entry = "model" (default endpoint) or "endpoint::model"
    """

    def __init__(self, cfg, log):
        self.transcript_dir = None   # when set, every call's prompt and reply are saved there, one file per call
        self.endpoints = {"default": {"base_url": cfg["base_url"], "api_key": cfg.get("api_key", ""),
                                      "kind": cfg.get("kind", "free")}}
        for name, ep in (cfg.get("endpoints") or {}).items():
            if ep.get("base_url"):
                self.endpoints[name] = dict(ep)
        for ep in self.endpoints.values():
            redact.add(ep.get("api_key"))
        self.models = cfg["models"]
        self.temperature = cfg.get("temperature", 0.2)
        self.max_tokens = cfg.get("max_tokens", 4096)
        self.token_caps = {}   # models that told us their largest max_tokens
        self.reasoning_effort = cfg.get("reasoning_effort", "off")
        self.timeout = cfg.get("timeout_s", 300)
        self.stream = cfg.get("stream", True)   # stream replies, so the live log shows progress during long calls
        self.no_stream = set()                  # endpoints that refused streaming: use plain calls there
        self.progress_every = cfg.get("progress_every_s", 15)
        self.call_max_s = cfg.get("call_max_s", 900)
        self.stall_s = cfg.get("stall_s", 180)   # a reply that sends no new text for this long is given up   # one call never takes longer than this, whatever the server does
        self.deadline = None                            # epoch seconds: the run's end; no call runs past it
        self.retries = cfg.get("retries", 4)
        self.extra_headers = cfg.get("headers", {})
        self.log = log
        self.last_finish = None
        self.usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "seconds": 0.0, "cost_usd": 0.0}
        self.usage_by_role = {}
        self.usage_by_model = {}   # model -> running token totals, for the event's status screen
        self.active = 0            # model calls in flight right now
        self.blocked_models = closed_models(self.models) if not cfg.get("allow_closed_models") else []

    def _models_for(self, role):
        m = self.models.get(role) or self.models.get(ROLE_FALLBACK.get(role, "")) or self.models.get("default")
        out = []
        for entry in (m if isinstance(m, list) else [m]):
            if isinstance(entry, dict):
                out.append((entry.get("endpoint", "default"), entry["model"]))
            elif "::" in entry:
                ep, model = entry.split("::", 1)
                out.append((ep if ep in self.endpoints else "default", model))
            else:
                out.append(("default", entry))
        return out

    def describe(self):
        """role -> [(endpoint, kind, model)], for the report."""
        roles = ["analyze", "plan", "build", "fix", "test", "review"]
        return {r: [(ep, self.endpoints[ep].get("kind", "free"), m) for ep, m in self._models_for(r)] for r in roles}

    def _call_until(self):
        until = time.time() + self.call_max_s
        if self.deadline:
            until = min(until, self.deadline)
        return until

    def _post(self, endpoint, model, messages, max_tokens, role="", until=None):
        until = until or self._call_until()
        if time.time() >= until:
            raise CallTimeout("no time left for this call")
        ep = self.endpoints[endpoint]
        stream = self.stream and endpoint not in self.no_stream
        payload = {"model": model, "messages": messages, "temperature": self.temperature, "max_tokens": max_tokens, "stream": stream}
        if stream:
            payload["stream_options"] = {"include_usage": True}
        if "openrouter.ai" in ep["base_url"]:
            # thinking models (DeepSeek V4.1 Flash) can spend the whole reply on hidden reasoning and answer nothing
            payload["reasoning"] = {"enabled": False} if self.reasoning_effort == "off" else {"effort": self.reasoning_effort}
        body = json.dumps(payload).encode()
        # Some providers (Groq, behind Cloudflare) block Python's default User-Agent with a 403 "error code: 1010".
        headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT, **self.extra_headers, **(ep.get("headers") or {})}
        if ep.get("api_key"):
            headers["Authorization"] = "Bearer " + ep["api_key"]
        req = urllib.request.Request(ep["base_url"].rstrip("/") + "/chat/completions", data=body, headers=headers)
        try:
            r = urllib.request.urlopen(req, timeout=max(5, min(self.timeout, until - time.time())))
        except urllib.error.HTTPError as e:
            e.detail_text = e.read().decode(errors="replace")   # read once: the retry logic needs it too
            if stream and e.code in (400, 422) and "stream" in e.detail_text.lower():
                self.no_stream.add(endpoint)       # this endpoint can't stream: plain calls from now on
                self.log("llm_no_stream", endpoint=endpoint)
                return self._post(endpoint, model, messages, max_tokens, role, until)
            raise
        dog = Watchdog(r, until, self.stall_s, self.call_max_s)
        try:
            data = self._read(r, stream, role, model, until, dog)
            if dog.fired:   # the stream "ended" because the watchdog closed it: the reply is incomplete
                raise CallTimeout(dog.fired)
            return data
        except (OSError, ValueError, AttributeError) as e:
            if dog.fired:   # the watchdog closed a connection that hung or stopped sending text
                raise CallTimeout(dog.fired) from e
            raise
        finally:
            dog.stop()

    def _read(self, r, stream, role, model, until, dog):
        with r:
            if not stream or "text/event-stream" not in (r.headers.get("Content-Type") or ""):
                body = b""
                while True:        # read in pieces, so a server that trickles bytes forever can't hold the run
                    chunk = r.read1(65536)   # whatever has arrived: read() would wait for all 64 KB
                    if not chunk:
                        break
                    body += chunk
                    dog.progress()
                    if time.time() > until:
                        raise CallTimeout("the model call took longer than %ds" % self.call_max_s)
                return json.loads(body.decode())
            return self._read_stream(r, role, model, until, dog)

    def _read_stream(self, r, role, model, until, dog=None):
        """Read a server-sent-events reply into the same shape as a plain reply, logging progress as it comes."""
        parts, thinking, finish, usage = [], 0, None, {}
        t0 = last = time.time()
        for raw in r:
            if time.time() > until:
                raise CallTimeout("the model call took longer than %ds (%d chars written)"
                                  % (self.call_max_s, sum(len(p) for p in parts)))
            line = raw.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                ev = json.loads(data)
            except ValueError:
                continue
            if ev.get("usage"):
                usage = ev["usage"]
            for ch in ev.get("choices") or []:
                d = ch.get("delta") or {}
                if d.get("content"):
                    parts.append(d["content"])
                    if dog:
                        dog.progress()
                thinking += len(d.get("reasoning_content") or d.get("reasoning") or "")
                finish = ch.get("finish_reason") or finish
            if time.time() - last >= self.progress_every:
                last = time.time()
                written = sum(len(p) for p in parts)
                self.log("llm_writing", role=role, model=model, seconds=int(last - t0), chars=written,
                         **({"thinking_chars": thinking} if thinking else {}),
                         **({"chars_per_s": round(written / max(1, last - t0))} if written else {}))
        return {"choices": [{"message": {"role": "assistant", "content": "".join(parts)}, "finish_reason": finish}],
                "usage": usage}

    def _record(self, role, endpoint, model, usage, seconds):
        ep = self.endpoints[endpoint]
        pt, ct = usage.get("prompt_tokens", 0) or 0, usage.get("completion_tokens", 0) or 0
        price = (ep.get("prices") or {}).get(model) or {}
        p_in = price.get("in") if price.get("in") not in (None, "") else ep.get("price_in")
        p_out = price.get("out") if price.get("out") not in (None, "") else ep.get("price_out")
        cost = (pt * float(p_in or 0) + ct * float(p_out or 0)) / 1e6
        for bucket in (self.usage, self.usage_by_role.setdefault(role, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                                                                         "seconds": 0.0, "cost_usd": 0.0, "models": {}})):
            bucket["calls"] += 1
            bucket["prompt_tokens"] += pt
            bucket["completion_tokens"] += ct
            bucket["seconds"] += seconds
            bucket["cost_usd"] += cost
        m = self.usage_by_model.setdefault(model, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
        m["calls"] += 1
        m["input_tokens"] += pt
        m["output_tokens"] += ct
        m["cost_usd"] += cost
        key = "%s (%s)" % (model, ep.get("kind", "free"))
        models = self.usage_by_role[role]["models"]
        models[key] = models.get(key, 0) + 1

    def _transcript(self, role, model, system, user, reply, took):
        """Save one call as <n>-<role>.md: the prompt that was sent and the reply. Never fails the call."""
        if not self.transcript_dir:
            return
        try:
            os.makedirs(self.transcript_dir, exist_ok=True)
            n = len([f for f in os.listdir(self.transcript_dir) if f.endswith(".md")]) + 1
            with open(os.path.join(self.transcript_dir, "%04d-%s.md" % (n, role)), "w") as f:
                f.write("# Call %d · role %s · model %s · %s · %.1fs\n\n## System prompt\n\n%s\n\n## User prompt\n\n%s\n\n## Reply\n\n%s\n"
                        % (n, role, model, time.strftime("%Y-%m-%d %H:%M:%S"), took, redact.scrub(system), redact.scrub(user),
                           redact.scrub(reply) or "(empty)"))
        except OSError:
            pass

    def chat(self, role, system, user, max_tokens=None):
        """Return the assistant text. Tries each model for the role in order, with retries."""
        if self.blocked_models:
            raise LLMError("closed models are not allowed in this run: %s (set llm.allow_closed_models to use them "
                           "outside the competition)" % ", ".join(self.blocked_models))
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        max_tokens = max_tokens or self.max_tokens
        self.last_prompt = messages
        last_err = None
        for endpoint, model in self._models_for(role):
            for attempt in range(self.retries):
                if self.deadline and time.time() >= self.deadline - 5:
                    raise LLMError("the run's time limit is up (%s)" % (last_err or "no reply yet"))
                t0 = time.time()
                try:
                    self.active += 1
                    try:
                        if attempt == 0:
                            self.log("llm_start", role=role, model=model, endpoint=endpoint,
                                     prompt_chars=len(system) + len(user))
                        data = self._post(endpoint, model, messages, min(max_tokens, self.token_caps.get(model, max_tokens)), role)
                    finally:
                        self.active -= 1
                    choice = data["choices"][0]
                    self.last_finish = choice.get("finish_reason")
                    text = THINK_RE.sub("", choice["message"].get("content") or "").strip()
                    took = time.time() - t0
                    usage = data.get("usage") or {}
                    if not usage:   # streamed without a usage block: estimate, about 4 characters a token
                        usage = {"prompt_tokens": (len(system) + len(user)) // 4, "completion_tokens": len(text) // 4}
                    self._record(role, endpoint, model, usage, took)
                    self.log("llm", role=role, model=model, endpoint=endpoint, seconds=round(took, 1),
                             prompt_chars=len(system) + len(user), reply_chars=len(text))
                    self._transcript(role, model, system, messages[1]["content"], text, took)
                    if not text:
                        raise LLMError("empty reply")
                    return text
                except urllib.error.HTTPError as e:
                    full = getattr(e, "detail_text", None)
                    if full is None:
                        full = e.read().decode(errors="replace")
                    detail = full[:300]
                    last_err = "HTTP %s %s" % (e.code, detail)
                    if too_big(e.code, full) or daily_cap(e.code, full):
                        # this request can never fit this model's limit, or its quota is gone for today: next model now
                        self.log("llm_skip_model", role=role, model=model, reason="request too large" if too_big(e.code, full)
                                 else "daily limit reached", detail=detail[:160])
                        break
                    cap = MAX_TOKENS_CAP.search(full)
                    if e.code == 400 and cap and int(cap.group(1)) < self.token_caps.get(model, max_tokens):
                        # the model allows smaller replies than we asked for: ask again within its limit
                        self.token_caps[model] = int(cap.group(1))
                        self.log("llm_max_tokens_capped", role=role, model=model, max_tokens=int(cap.group(1)))
                        continue
                    if e.code == 429:
                        wait = retry_after(e, full)
                        if self.deadline and time.time() + wait >= self.deadline:
                            break
                        self.log("llm_rate_limited", role=role, model=model, wait=round(wait, 1))
                        time.sleep(wait)
                        continue
                    if e.code in (400, 401, 403, 404):
                        # bad request / auth / unknown model: retrying the same model won't help
                        if e.code == 400 and "context" in detail.lower():
                            messages[1]["content"] = shrink(messages[1]["content"])   # prompt too long: shrink, retry
                            continue
                        break
                except Exception as e:  # timeouts, connection resets, bad JSON, empty reply
                    last_err = repr(e)
                    if "empty reply" in last_err and attempt >= 1:
                        break   # twice nothing: this model won't answer this prompt, try the next one now
                wait = min(60, 2 ** attempt * 3)
                if self.deadline:   # never sleep past the run's end
                    wait = max(0, min(wait, self.deadline - time.time()))
                self.log("llm_retry", role=role, model=model, attempt=attempt + 1, error=last_err, wait=wait)
                time.sleep(wait)
            self.log("llm_fallback", role=role, from_model=model, error=last_err)
        raise LLMError("all models failed for role %s: %s" % (role, last_err))


CLOSED_MODEL = re.compile(r"claude|anthropic|\bopus\b|\bsonnet\b|\bhaiku\b|\bfable\b", re.I)


class Watchdog:
    """Closes a model connection from outside when the call passes its time limit or stops sending text. A server that
    trickles keep-alive bytes would otherwise hold a blocked read for as long as it likes (once 40 minutes)."""

    def __init__(self, resp, until, stall_s, limit_s=0):
        self.resp, self.until, self.stall_s, self.limit_s = resp, until, stall_s, limit_s
        self.last, self.fired, self.done = time.time(), "", threading.Event()
        threading.Thread(target=self._watch, daemon=True).start()

    def progress(self):
        self.last = time.time()

    def stop(self):
        self.done.set()

    def _watch(self):
        while not self.done.wait(2):
            now = time.time()
            if now > self.until:
                self.fired = "the model call took longer than %ds" % self.limit_s
            elif self.stall_s and now - self.last > self.stall_s:
                self.fired = "the model sent nothing new for %ds" % self.stall_s
            if self.fired:
                try:
                    sock = self.resp.fp.raw._sock
                    sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
                try:
                    self.resp.close()
                except Exception:
                    pass
                return


MAX_TOKENS_CAP = re.compile(r"max_tokens`? must be (?:less than or equal to|<=|at most) `?(\d+)", re.I)


def too_big(code, text):
    """The request alone is bigger than the model's per-minute token limit (Groq: 413, or 429 with Requested > Limit)."""
    if code == 413:
        return True
    m = re.search(r"Limit (\d+), Requested (\d+)", text or "")
    return bool(m and int(m.group(2)) > int(m.group(1)))


def daily_cap(code, text):
    if code == 402:   # out of credit (OpenRouter: the team's budget is used up): this key won't work again today
        return True
    return code == 429 and bool(re.search(r"per[- _]day|requests per day|\bRPD\b|daily", text or "", re.I))


def retry_after(err, text):
    """How long the provider asks us to wait before the next try (header or 'try again in 7.5s'), within 1-60 s."""
    wait = None
    try:
        wait = float(err.headers.get("retry-after"))
    except (TypeError, ValueError, AttributeError):
        pass
    if wait is None:
        m = re.search(r"try again in (?:(\d+)m)?([\d.]+)(ms|s)", text or "")
        if m:
            wait = int(m.group(1) or 0) * 60 + float(m.group(2)) / (1000 if m.group(3) == "ms" else 1)
    return max(1.0, min(60.0, (wait or 5.0) + 0.5))


def closed_models(models):
    """Model names the event forbids once the problem is revealed (Claude in any form)."""
    names = []
    for entries in (models or {}).values():
        for e in (entries if isinstance(entries, list) else [entries]):
            name = e.get("model", "") if isinstance(e, dict) else str(e)
            if CLOSED_MODEL.search(name) and name not in names:
                names.append(name)
    return names


def shrink(text, keep=0.6):
    """Cut the middle out of an over-long prompt, keeping the head and tail."""
    n = int(len(text) * keep / 2)
    return text[:n] + "\n\n...[trimmed to fit context]...\n\n" + text[-n:]


def extract_json(text):
    """Pull the first JSON object/array out of a model reply (fenced or bare)."""
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    candidates = [m.group(1)] if m else []
    candidates.append(text)
    for c in candidates:
        c = c.strip()
        for opener, closer in (("{", "}"), ("[", "]")):
            i, j = c.find(opener), c.rfind(closer)
            if i != -1 and j > i:
                try:
                    return json.loads(c[i:j + 1])
                except json.JSONDecodeError:
                    pass
    raise ValueError("no valid JSON in reply")
