"""Durable personal conversations. Replies run on-machine; browsers poll updates."""
import asyncio
import codecs
import contextlib
import secrets
import time
import json
from .store import Conflict
from .tasks import OwnedTask
from .settings import PARAMETERS
from .images import validate_images, image_content
from .web import TOOLS, WEB_SYSTEM

# One reply may run web tools in TOOL_ROUNDS model turns and TOOL_CALLS calls in all.
# When either runs out, the last tool result says so and the model gets one more
# turn without tools to write its answer, instead of the reply failing.
TOOL_ROUNDS = 8
TOOL_CALLS = 12
# A turn streams its tool calls by index; more than this in one turn is a malformed stream.
TURN_CALLS = 16
TOOLS_CLOSED = "No more web calls are available in this reply. Answer with the results you already have."


class ChatService:
    @staticmethod
    def repair_tool_history(wire):
        answered = {m['tool_call_id'] for m in wire if m['role'] == 'tool'}
        for message in list(wire):
            for call in message.get('tool_calls', []):
                if call['id'] not in answered:
                    wire.append({'role': 'tool', 'tool_call_id': call['id'], 'content': json.dumps({'error': 'This tool was interrupted before it returned a result.'})})
                    answered.add(call['id'])
        return wire

    def chat_summary(self, row):
        return {**{k: row[k] for k in ("id", "model", "createdAt", "updatedAt", "activeRequest")}, "title": self.s.unseal(row["sealedTitle"])}

    def chat_public(self, row):
        if not row:
            raise Conflict("Conversation not found.")
        result = self.chat_summary(row)
        result["messages"] = self.s.unseal(row["sealed"])
        for message in result["messages"]: message.pop("wire", None)
        result["parameters"] = self.s.unseal(row["options"]) if row.get("options") else {"system": "", "temperature": 0.7, "max_tokens": 4096}
        return result

    def chat_features(self, model, data):
        web = data.get("web", False)
        if type(web) is not bool: raise Conflict("Web tools must be on or off.")
        if web and not self.capabilities(model).get("tools"):
            raise Conflict("This profile does not have a supported tool-calling setup. Choose a model marked Web tools.")
        return {"web": True} if web else {}

    def chats(self):
        # The list never reads the sealed messages: a chat list polled every four seconds read all of them each time.
        return [self.chat_summary(r) for r in self.db.chat_summaries(100)]

    def new_chat(self, model):
        if not isinstance(model, str) or len(model) > 200:
            raise Conflict("Choose a model.")
        ident = secrets.token_hex(12)
        row = {"id": ident, "sealedTitle": self.s.seal("New conversation"), "model": model, "createdAt": time.time(), "updatedAt": time.time(),
               "activeRequest": None, "sealed": self.s.seal([]), "options": self.s.seal({"system": "", **self.defaults(model)})}
        self.db.put("chats", ident, row)
        return self.chat_public(row)

    async def save_chat_settings(self, ident, data):
        row = self.db.get("chats", ident)
        if not row: raise Conflict("Conversation not found.")
        if row.get("activeRequest"): raise Conflict("Stop the response before changing its settings.")
        system = data.get("system", "")
        if not isinstance(system, str) or len(system) > 64000: raise Conflict("The system prompt must be shorter than 64,000 characters.")
        model = data.get("model", row["model"])
        await self.s.require_model(model)
        parameters = self.validate_parameters(model, {k: data[k] for k in PARAMETERS if k in data})
        parameters.update(self.chat_features(model, data))
        row.update(model=model, options=self.s.seal({"system": system, **parameters}), updatedAt=time.time())
        self.db.put("chats", ident, row)
        return self.chat_public(row)

    async def send_chat(self, chat_id, data):
        row = self.db.get("chats", chat_id)
        if not row:
            raise Conflict("Conversation not found.")
        if row.get("activeRequest") or chat_id in self.chat_tasks:
            raise Conflict("This conversation already has a running request.")
        options = self.chat_public(row)["parameters"]
        if data.get("model", row["model"]) != row["model"]:
            options = {"system": options.get("system", ""), **self.defaults(data["model"])}
        data = {**options, **data}
        content, system = data.get("content", ""), data.get("system", "")
        images = validate_images(data.get("images"))
        if not isinstance(content, str) or (not content.strip() and not images and not data.get("retry")) or len(content) > 2 * 1024 * 1024:
            raise Conflict("Enter a message of up to 2 MB.")
        if not isinstance(system, str) or len(system) > 64000:
            raise Conflict("The system prompt must be shorter than 64,000 characters.")
        model = data.get("model", row["model"])
        await self.s.require_model(model)
        messages = self.s.unseal(row["sealed"])
        if data.get("retry"):
            last_user = next((i for i in range(len(messages)-1, -1, -1) if messages[i]["role"] == "user"), None)
            if last_user is None: raise Conflict("There is no message to retry.")
            content = messages[last_user]["content"]
            images = validate_images(messages[last_user].get("images"))
            messages = messages[:last_user]
        if images or any(m.get("images") for m in messages):
            if not self.capabilities(model).get("vision"):
                raise Conflict("This model cannot read images. Choose a vision model, or start a text-only conversation.")
            # vLLM's --limit-mm-per-prompt counts every image the history re-sends, not only this message's.
            carried = len(images) + sum(len(m.get("images", [])) for m in messages)
            limit = self.capabilities(model)["maxImages"]
            if self.engine(model) == "vllm" and limit is not None and carried > limit:
                raise Conflict(f"This conversation carries {carried} images, and this model reads up to {limit} {'image' if limit == 1 else 'images'} "
                               "in one conversation. Start a new conversation to send more.")
        history = []
        for message in messages:
            history.extend(message.get("wire", []))
            if message.get("content") or message.get("images"):
                history.append({"role": message["role"], "content": image_content(message["content"], message.get("images", []))})
        content = content.strip() or "Describe this image."
        history.append({"role": "user", "content": image_content(content, images)})
        parameters = self.validate_parameters(model, {k: data[k] for k in PARAMETERS if k in data})
        parameters.update(self.chat_features(model, data))
        instructions = system + ("\n\n" + WEB_SYSTEM if parameters.get("web") else "")
        payload = self.s.validate_payload({"model": model, "messages": ([{"role": "system", "content": instructions}] if instructions else []) + history,
                                          **{k: parameters[k] for k in ("temperature", "max_tokens", "top_p", "seed") if k in parameters},
                                          **({"tools": TOOLS if self.brave_key() else TOOLS[1:], "tool_choice": "auto"} if parameters.get("web") else {})}, allow_images=True)
        payload.update(self.reasoning_payload(model, parameters))
        payload, _ = self.live_fields(model, payload)
        # The browser call answers at once: a load or control operation holding the machines is reported instead of waited for.
        ident, deadline = await self.s.enter_request(model, wait=False, source="ownlight", meta={"chatId": chat_id})
        task = None
        try:
            if self.resident_models:
                await self.prepare_resident(model, ident, data.get('unloadChoice'))
            messages += [{"id": secrets.token_hex(8), "role": "user", "content": content, "createdAt": time.time(), **({"images": images} if images else {})},
                         {"id": ident, "role": "assistant", "content": "", "reasoning": "", "createdAt": time.time(), "status": "running", "requestId": ident, "model": model}]
            row.update(model=model, sealedTitle=self.s.seal(content.strip()[:70]) if not history[:-1] else row["sealedTitle"],
                       activeRequest=ident, updatedAt=time.time(), sealed=self.s.seal(messages),
                       options=self.s.seal({"system": system, **parameters}))
            self.db.put("chats", chat_id, row)
            started = asyncio.Event()
            task = OwnedTask(self.run_chat(chat_id, ident, deadline, payload, started))
            self.chat_tasks[chat_id] = task
            self.s.RT.requests[ident]["task"] = task
            await asyncio.shield(started.wait())
            return self.chat_public(row)
        except BaseException:
            if task is None: await self.s.finish_request(ident)
            raise

    async def run_chat(self, chat_id, ident, deadline, payload, started=None):
        if started is not None: started.set()
        text, reasoning, error, saved = "", "", None, 0
        wire, events = [], []
        generator = None
        status = "completed"
        def persist(terminal=False):
            row = self.db.get("chats", chat_id)
            if not row or row.get("activeRequest") != ident:
                return
            messages = self.s.unseal(row["sealed"])
            for message in messages:
                if message["id"] == ident:
                    message.update(content=text, reasoning=reasoning, status=status if terminal else "running", error=error)
                    if events: message.update(toolEvents=events, wire=wire)
            row.update(sealed=self.s.seal(messages), updatedAt=time.time())
            if terminal:
                row["activeRequest"] = None
            self.db.put("chats", chat_id, row)
        def event_line(line, calls):
            nonlocal text, reasoning, terminal_seen
            if not line.startswith("data:"):
                return
            raw = line[5:].strip()
            if raw == "[DONE]":
                terminal_seen = True
                return
            try:
                event = json.loads(raw)
            except ValueError:
                return
            if not isinstance(event, dict):
                return
            if event.get("error"):
                raise Conflict("The request failed. Check the model’s context and available memory.")
            choices = event.get("choices") or []
            if not choices or not isinstance(choices[0], dict):
                return
            terminal_seen = terminal_seen or choices[0].get("finish_reason") is not None
            delta = choices[0].get("delta") or {}
            text += delta.get("content") or ""
            reasoning += delta.get("reasoning_content") or delta.get("reasoning") or ""
            for chunk in delta.get("tool_calls") or []:
                index = chunk.get("index", 0)
                if type(index) is not int or not 0 <= index < TURN_CALLS: raise Conflict("The model requested too many tools at once.")
                call = calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                if chunk.get("id"): call["id"] = chunk["id"]
                fn = chunk.get("function") or {}
                for key in ("name", "arguments"):
                    if fn.get(key): call["function"][key] += fn[key]
                if len(call["function"]["arguments"]) > 16384 or len(call["function"]["name"]) > 64 or len(call["id"]) > 200:
                    raise Conflict("The model returned an oversized tool call.")
            if len(text) + len(reasoning) > 4 * 1024 * 1024:
                raise Conflict("The response reached the 4 MB limit.")
        used, tools_closed = 0, False
        try:
            async with asyncio.timeout(max(1, deadline - time.time())):
                for round_index in range(TOOL_ROUNDS + 1):
                    buffer, terminal_seen, calls = "", False, {}
                    decoder = codecs.getincrementaldecoder("utf-8")("replace")
                    generator = self.s.stream_upstream("/v1/chat/completions", payload, self.s.swap_base(payload["model"]), ident, deadline, release_request=False)
                    async for block in generator:
                        buffer += decoder.decode(block)
                        if len(buffer) > 2 * 1024 * 1024: raise Conflict("The model returned an oversized event.")
                        while "\n" in buffer:
                            line, buffer = buffer.split("\n", 1)
                            event_line(line, calls)
                        if time.time() - saved > 0.35:
                            persist(); saved = time.time()
                    event_line(buffer + decoder.decode(b"", final=True), calls)
                    await generator.aclose(); generator = None
                    if not terminal_seen: raise Conflict("The response was interrupted. Partial text is saved; retry to generate a complete answer.")
                    if not calls: break
                    if tools_closed: raise Conflict("The web tool limit was reached. Ask a follow-up to continue.")
                    if not payload.get("tools"): raise Conflict("The model requested a tool while web tools are off.")
                    ordered = [calls[i] for i in sorted(calls)]
                    for call in ordered:
                        call["id"] = call["id"] or "call_" + secrets.token_hex(8)
                    assistant = {"role": "assistant", "content": text, "tool_calls": ordered}
                    payload["messages"].append(assistant); wire.append(assistant)
                    text = ""
                    for position, call in enumerate(ordered):
                        name = call["function"]["name"]
                        event = {"id": call["id"], "name": name, "status": "running", "startedAt": time.time()}
                        events.append(event); persist()
                        trace = self.traces.get(ident)
                        if trace: trace.data.update(status="tools"); trace.save(force=True)
                        try:
                            arguments = json.loads(call["function"]["arguments"])
                            event["arguments"] = arguments
                            if used >= TOOL_CALLS: raise Conflict(TOOLS_CLOSED)
                            used += 1
                            result = await self.web_tool(name, arguments)
                            event.update(status="completed", result=result)
                        except asyncio.CancelledError: raise
                        except Exception as exc:
                            result = {"error": str(exc) if isinstance(exc, Conflict) else "The web request failed. Try another page or check your search key."}
                            event.update(status="failed", result=result)
                        event["completedAt"] = time.time()
                        tools_closed = used >= TOOL_CALLS or round_index == TOOL_ROUNDS - 1
                        if tools_closed and position == len(ordered) - 1 and result.get("error") != TOOLS_CLOSED:
                            result = {**result, "note": TOOLS_CLOSED}
                        message = {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result, ensure_ascii=False)}
                        payload["messages"].append(message); wire.append(message); persist()
                    if tools_closed:
                        payload.pop("tools", None); payload.pop("tool_choice", None)
                    self.s.RT.requests[ident]["cold"] = False
                    # Revalidate every continuation, including bounded image history and tool output.
                    # Validation rewrites stream_options, so the live fields are asked for again.
                    payload, _ = self.live_fields(payload["model"], {**payload, **self.s.validate_payload(payload, allow_images=True)})
            if not text and not reasoning:
                raise Conflict("The model ended without a response. Retry with another prompt or profile.")
        except asyncio.CancelledError:
            status = "cancelled"
            for event in events:
                if event["status"] == "running": event.update(status="cancelled", completedAt=time.time())
        except Exception as exc:
            status = "failed"
            error = str(exc) if isinstance(exc, Conflict) else "The connection ended. Retry when the model is ready."
        finally:
            if generator:
                with contextlib.suppress(BaseException):
                    await generator.aclose()
            # Interrupted batches still need one result per call in subsequent
            # conversation history. Never replay an unfinished tool exchange.
            self.repair_tool_history(wire)
            await self.s.finish_request(ident, status == "completed")
            trace = self.traces.get(ident)
            if trace and status != "completed":
                trace.data.update(status=status, error=error)
                trace.save(force=True)
            persist(terminal=True)
            self.chat_tasks.pop(chat_id, None)

    async def stop_chat(self, ident):
        task = self.chat_tasks.get(ident)
        if task:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        return self.chat_public(self.db.get("chats", ident))
