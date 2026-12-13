"""Business logic for the AI conversation features.

Depends on `init()` being called from the application entry point with the
configured LLM clients and chains before any other function is invoked.
"""
import asyncio
import json
import logging
import os
import re
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.messages import HumanMessage, AIMessage, BaseMessage, ToolMessage

import memory
import persistence as db
import mcp_service
from ai_models import TranslationResult, ExamplePhrase, ReviewResult, ReviewItem


_client_text = None
_llm_text = None
_model_api = None
_chains: dict = {}
_max_history: int = 12
_logger: logging.Logger = logging.getLogger(__name__)
_max_mcp_tool_rounds: int = 5

# How many user turns between automatic memory consolidations during a long
# conversation. 0 disables the periodic refresh (consolidation still runs at
# logout). Override with MEMORY_CONSOLIDATE_EVERY env var.
_consolidate_every: int = int(os.getenv("MEMORY_CONSOLIDATE_EVERY") or 20)


def init(client_text, llm_text, model_api: str, chains: dict, max_history: int, logger: logging.Logger):
    """Wire the service with concrete LLM clients and chains."""
    global _client_text, _llm_text, _model_api, _chains, _max_history, _logger
    _client_text = client_text
    _llm_text = llm_text
    _model_api = model_api
    _chains = chains
    _max_history = max_history
    _logger = logger


def _sanitize_json_value(value) -> str:
    """Normalize text so it can be safely embedded in a prompt and JSON payload."""
    if value is None:
        return ""
    text = str(value)
    text = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    text = re.sub(r"[\x00-\x1F\x7F]+", "", text)
    # Double quotes in the input survive verbatim into the model's JSON
    # output, where they break the surrounding "sentence": "..." string
    # (the LLM doesn't escape them reliably). Swap them for single quotes
    # so the JSON the model produces is always parseable. Smart/typographic
    # quotes are normalised too because some TTS/STT pipelines emit them.
    text = (text
            .replace("\u201c", "'")
            .replace("\u201d", "'")
            .replace("\u201e", "'")
            .replace("\u2033", "'")
            .replace('"', "'"))
    return text.strip()


def _normalize_chat_messages(msgs: list) -> list:
    """Enforce strict Human/AI alternation in a chat-history slice.

    Some chat-tuned models (notably Gemma 3 via Ollama) require strict
    alternation between `user` and `assistant` turns and react poorly
    (hallucinating things like "you accidentally pasted code again")
    when the same role appears twice in a row or when a message has
    empty content. Gemini is forgiving and works without this; Ollama
    is not. Filtering also drops empty messages so we never emit a
    blank turn.

    Consecutive same-role messages are merged by joining their
    contents with a blank line. Non-Human/AI messages (e.g. System)
    are left in place untouched.
    """
    cleaned: list = []
    for m in msgs:
        if not isinstance(m, BaseMessage):
            cleaned.append(m)
            continue
        content = m.content
        if isinstance(content, str) and content.strip() == "":
            continue
        if cleaned and isinstance(cleaned[-1], type(m)) and isinstance(m, (HumanMessage, AIMessage)):
            prev = cleaned[-1]
            prev_text = prev.content if isinstance(prev.content, str) else str(prev.content)
            new_text = content if isinstance(content, str) else str(content)
            merged_text = f"{prev_text}\n\n{new_text}".strip()
            cleaned[-1] = type(m)(content=merged_text)
        else:
            cleaned.append(m)
    return cleaned


async def call_llm(state):
    memoryData = memory.getMemory(state['uuid'])
    max_length_answers = memoryData.getMaxLengthAnswer()
    limit_words = f"You answer should be less than {max_length_answers} words"
    context = memoryData.getContext()
    rememberText = ""
    if context is not None:
        rememberText = context.getRememberText()
    chat_history = memoryData.getChatHistory()
    # Lazy-load long-term memory once per session.
    if memoryData.getLongTermMemory() is None and memoryData.getUser():
        try:
            ltm = await load_long_term_memory(memoryData.getUser())
            memoryData.setLongTermMemory(ltm)
        except Exception as e:
            _logger.error(f"Could not load long-term memory: {e}")
            memoryData.setLongTermMemory("")
    long_term = memoryData.getLongTermMemory() or ""
    prompt = ChatPromptTemplate.from_messages([
        ("system", "{system_msg}"),
        ("placeholder", "{msgs}"),
        ("user", "{question}"),
    ])
    question = state["message"]
    if question.strip() != "":
        swRemember = False
        if context is not None and rememberText != "":
            if context.hasToRemember():
                question += f". {context.getRememberText()}"
                swRemember = True
            context.incrementRememberNumber()
        # The context is normally carried as the first line of chat_history
        # (the "Context of this conversation: ..." robot line saved by the
        # frontend). We fall back to context.getText() as the system prompt
        # when the history is still empty (very first turn of a brand-new
        # session, before that line has been persisted). For chat models
        # that require strict role alternation (Gemma via Ollama), we also
        # promote that pinned context line into the system prompt instead
        # of leaving it at the head of `msgs`, where it could collide with
        # a following AI message and cause two consecutive assistant turns.
        if len(chat_history) == 0:
            context_text = context.getText() if context is not None else ""
            msgs = []
        else:
            pinned = chat_history[0]
            if _max_history > 0 and len(chat_history) > _max_history:
                tail = chat_history[-(_max_history - 1):]
            else:
                tail = list(chat_history[1:])
            pinned_text = ""
            if isinstance(pinned, BaseMessage) and isinstance(pinned.content, str):
                pinned_text = pinned.content.strip()
            base_context = context.getText() if context is not None else ""
            context_text = "\n\n".join(t for t in (base_context, pinned_text) if t).strip()
            msgs = list(tail)
        if max_length_answers != 0:
            if context_text:
                context_text = f"{limit_words}. {context_text}".strip()
            else:
                context_text = limit_words
            # Append the reminder to the user's question instead of injecting
            # an out-of-order HumanMessage into the middle of `msgs` — that
            # injection used to create Human->Human pairs that confuse
            # strict-alternation chat templates (Gemma).
            question = f"{question}\n\n(Remember: {limit_words}.)"

        if long_term:
            context_text = f"{context_text}\n\n{long_term}".strip()

        url_context = memoryData.getUrlContext()
        if url_context:
            url_source = memoryData.getUrlSource()
            context_text += f"\n\nUse the following web page content as reference to answer questions. Source: {url_source}\n---\n{url_context}\n---"

        msgs = _normalize_chat_messages(msgs)

        # Check for MCP tools and set user context
        mcp_tools = await mcp_service.mcp_manager.get_tools_for_llm()
        current_user = memoryData.getUser() or "default"

        if mcp_tools:
            context_text += (
                "\n\nUse 'search_past_conversations' whenever the user's intent is to recall, revisit, continue, "
                "or discuss an earlier conversation. Decide from the meaning of the request, not exact keywords. "
                "If they refer generally to the last conversation without a topic or date, call it with empty topic and timeframe. "
                "For a specific subject or time period, pass the relevant topic or timeframe."
            )

        audio_data = memoryData.getAudioData()
        user_lang = str(getattr(audio_data, "language", "") or "").lower()
        user_voice = str(getattr(audio_data, "voice_name", "") or "").lower()
        is_spanish_voice = (
            user_lang == "e"
            or user_lang.startswith("es")
            or user_voice.startswith(("es-", "ef_", "em_"))
        )

        if state.get("sw_spanish_voice") and not is_spanish_voice:
            spanish_rule = (
                "\n\nIMPORTANT LANGUAGE INSTRUCTION:\n"
                "Enclose ONLY actual Spanish words or sentences inside <SP> and </SP> tags so they are read with a Spanish voice.\n"
                "- NEVER put English words inside <SP></SP> tags, even when highlighting, quoting, or teaching English vocabulary (use bold **word** or quotes for English words instead).\n"
                "- If your answer contains no Spanish at all, do NOT use <SP></SP> tags.\n"               
            )
            context_text = f"{context_text}{spanish_rule}".strip()
        else:
            context_text = context_text.strip()

        chat_prompt = prompt.format_messages(
            system_msg=context_text,
            context=[],
            msgs=msgs,
            question=question,
        )
        # _logger.debug(f"LLM Context: {context_text}\n Question: {question}")

        # Attempt tool-calling if MCP tools are available (streaming tokens
        # immediately so TTS and the UI don't wait for the full response).
        executed_tool = False
        if mcp_tools and hasattr(_client_text, "bind_tools"):
            try:
                tool_client = _client_text.bind_tools(mcp_tools)
                new_messages = list(chat_prompt)
                tool_results = []
                tool_rounds = 0

                while True:
                    ai_response = None
                    round_yielded = False
                    async for chunk in tool_client.astream(new_messages):
                        ai_response = chunk if ai_response is None else ai_response + chunk
                        text = _chunk_to_text(chunk.content)
                        if text:
                            executed_tool = True
                            round_yielded = True
                            yield text

                    tool_calls = (getattr(ai_response, "tool_calls", []) or []) if ai_response is not None else []

                    if not tool_calls:
                        if round_yielded:
                            break
                        # Some Ollama templates return empty output after a ToolMessage;
                        # fall back to a plain HumanMessage summary when tools ran.
                        if tool_rounds > 0 and tool_results:
                            yielded_any = False
                            try:
                                tool_summary = "\n".join(str(result) for result in tool_results)
                                followup_prompt = list(chat_prompt) + [
                                    HumanMessage(content=f"Tool results: {tool_summary}. Please answer the original question concisely using these results.")
                                ]
                                async for chunk in _client_text.astream(followup_prompt):
                                    text = _chunk_to_text(chunk.content)
                                    if text:
                                        yielded_any = True
                                        yield text
                            except Exception as err:
                                _logger.warning("Error streaming prompt follow-up: %s", err)
                            if not yielded_any:
                                _logger.info("Yielding direct tool result fallback")
                                yield f"The result is {tool_results[-1]}."
                        break

                    executed_tool = True
                    tool_rounds += 1
                    new_messages.append(ai_response)

                    for tc in tool_calls:
                        t_name = tc.get("name")
                        t_args = dict(tc.get("args") or {})
                        t_id = tc.get("id") or t_name
                        _logger.info("Executing MCP tool %s with args %s for user %s", t_name, t_args, current_user)

                        t_result = await mcp_service.mcp_manager.call_tool(t_name, t_args, user_id=current_user)
                        _logger.info("MCP tool %s returned: %s", t_name, t_result)
                        tool_results.append(t_result)

                        new_messages.append(ToolMessage(content=str(t_result), tool_call_id=t_id, name=t_name))

                    if tool_rounds < _max_mcp_tool_rounds:
                        continue

                    _logger.warning(
                        "Reached the maximum of %d MCP tool rounds; requesting a final answer",
                        _max_mcp_tool_rounds,
                    )
                    yielded_any = False
                    try:
                        async for chunk in _client_text.astream(new_messages):
                            text = _chunk_to_text(chunk.content)
                            if text:
                                yielded_any = True
                                yield text
                    except Exception as err:
                        _logger.warning("Error streaming final answer after MCP tool limit: %s", err)

                    if not yielded_any:
                        try:
                            tool_summary = "\n".join(str(result) for result in tool_results)
                            followup_prompt = list(chat_prompt) + [
                                HumanMessage(content=f"Tool results: {tool_summary}. Please answer the original question concisely using these results.")
                            ]
                            async for chunk in _client_text.astream(followup_prompt):
                                text = _chunk_to_text(chunk.content)
                                if text:
                                    yielded_any = True
                                    yield text
                        except Exception as err:
                            _logger.warning("Error streaming prompt follow-up: %s", err)

                    if not yielded_any and tool_results:
                        _logger.info("Yielding direct tool result fallback")
                        yield f"The result is {tool_results[-1]}."
                    break
            except Exception as e:
                _logger.warning("MCP tool execution check failed, falling back to direct stream: %s", e)

        if not executed_tool:
            if _model_api == 'ollama':            
                _logger.debug(f"Calling Ollama LLM with prompt: {chat_prompt}")
                async for chunk in _client_text.astream(chat_prompt):
                    text = _chunk_to_text(chunk.content)
                    if not text:
                        continue
                    yield text
            else:
                try:
                    async for chunk in _client_text.astream(chat_prompt):
                        yield _chunk_to_text(chunk.content)
                except Exception as e:
                    _logger.error(f"Error in LLM call: {e}")
                    yield ""
        if swRemember:
            yield "*"
    else:
        yield " "


def _chunk_to_text(content) -> str:
    """Coerce an LLM streaming chunk into a plain string.

    Newer langchain-google-genai (and some other providers) return
    `chunk.content` as a list of content blocks like
    `[{"type": "text", "text": "Hello"}]` instead of a string.
    Quart's ASGI body field requires bytes/str, so we flatten anything
    non-string into one string before yielding.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                # OpenAI-style: {"type": "text", "text": "..."}
                # Google-style sometimes uses "content" instead of "text".
                txt = block.get("text") or block.get("content") or ""
                if isinstance(txt, str):
                    parts.append(txt)
        return "".join(parts)
    if isinstance(content, dict):
        return content.get("text") or content.get("content") or ""
    return str(content)


async def call_llm_internal(chat_prompt):
    response = await asyncio.to_thread(_llm_text.invoke, chat_prompt)
    content = getattr(response, "content", response)
    return _chunk_to_text(content)


async def sumary_history(uuid, type):
    chain = _chains['resume'] if type == 'resume' else _chains['detail']
    memoryData = memory.getMemory(uuid)
    chat_history = memoryData.getChatHistory()
    msg = ""
    i = 1
    for line in chat_history:
        if isinstance(line, HumanMessage):
            msg += f'- Sentence number {i}: "{line.content}" \n'
            i += 1
    return await asyncio.to_thread(chain.invoke, {"sentences_input": msg})


async def rating_phrase(phrase):
    phrase = _sanitize_json_value(phrase)
    # phrase = _ensure_single_sentence(phrase)
    try:
        return await asyncio.to_thread(_chains['rating'].invoke, {"sentence_input": phrase})
    except Exception as e:
        # The LLM occasionally produces text the PydanticOutputParser can't
        # decode (code fences, trailing commas, extra prose). Don't surface a
        # 500 to the frontend for what is just a flaky grading call: log it
        # and return a neutral "Good" rating so the conversation continues.
        _logger.error(f"rating_phrase: parser failed for phrase {phrase!r}: {e}")
        from ai_models import AnalizePhrase
        return AnalizePhrase(
            sentence=phrase,
            rating="Good",
            explication="(grading unavailable — the AI grader returned an unreadable response)",
            correction="",
        )


def save_msg(uuid, type, msg):
    chat_history = memory.getMemory(uuid).getChatHistory()
    if type == 'R':
        chat_history.append(AIMessage(content=msg))
    else:
        chat_history.append(HumanMessage(content=msg))


def pop_last_turn(uuid) -> bool:
    """Remove the last (HumanMessage, AIMessage) pair from the in-memory
    chat_history of the given session. Used when the user edits their last
    message: the previous user line and the previous assistant reply are
    discarded so the next call_llm sees a clean history.

    Returns True if a pair was popped, False otherwise.
    """
    memoryData = memory.getMemory(uuid)
    if memoryData is None:
        return False
    chat_history = memoryData.getChatHistory()
    if (len(chat_history) >= 2
            and isinstance(chat_history[-1], AIMessage)
            and isinstance(chat_history[-2], HumanMessage)):
        chat_history.pop()
        chat_history.pop()
        return True
    return False


def restore_history(uuid, jsonHistory):
    chat_history = memory.getMemory(uuid).getChatHistory()
    chat_history.clear()
    for line in jsonHistory:
        if line['type'] == 'R':
            chat_history.append(AIMessage(content=line['msg']))
        else:
            chat_history.append(HumanMessage(content=line['msg']))


async def call_llm_translate(word: str):
    """Translate a word to Spanish with examples."""
    try:
        return await asyncio.to_thread(_chains['translation'].invoke, {"word_input": word})
    except Exception as e:
        _logger.error(f"Translation error for word '{word}': {str(e)}")
        return TranslationResult(
            translation=f"Translation for '{word}'",
            examples=[
                ExamplePhrase(
                    english_phrase="Example sentence in English",
                    spanish_phrase="Oración de ejemplo en español",
                )
            ],
        )


async def translate_text(text: str, target_language: str = "Spanish") -> str:
    """Translate a free-form snippet of text to `target_language`.

    Uses the cheap chat LLM directly (no structured output parser) because
    the answer is a single short string. Returns the translation, or an
    empty string on error.
    """
    text = (text or "").strip()
    if not text:
        return ""
    prompt = (
        f"Translate the following text to {target_language}. "
        "Return ONLY the translation, no quotes, no commentary, no original. "
        "Keep the tone and register (formal/informal) of the source.\n\n"
        f"Text:\n{text}"
    )
    try:
        return _chunk_to_text(await call_llm_internal(prompt))
    except Exception as e:
        _logger.error(f"translate_text error: {e}")
        return ""


async def call_llm_review(items: list, direction: str):
    """Evaluate a list of vocabulary quiz answers using the LLM.

    `items` is a list of dicts with keys: word, expected, user_answer.
    `direction` is one of "en->es" or "es->en".
    """
    payload = json.dumps(items, ensure_ascii=False)
    try:
        return await asyncio.to_thread(
            _chains['review'].invoke,
            {"direction": direction, "items_input": payload},
        )
    except Exception as e:
        _logger.error(f"Review error: {str(e)}")
        # Fallback: do a simple case-insensitive comparison so the user still gets feedback.
        fallback = []
        for it in items:
            expected = (it.get('expected') or '').strip().lower()
            answer = (it.get('user_answer') or '').strip().lower()
            is_correct = bool(answer) and answer in expected.split(',')[0].split('/')[0].strip().split()
            fallback.append(ReviewItem(
                word=it.get('word', ''),
                user_answer=it.get('user_answer', ''),
                is_correct=bool(answer) and answer == expected,
                feedback="Could not reach the AI grader; showing a basic comparison.",
            ))
        return ReviewResult(items=fallback)


# ---------------------------------------------------------------------------
# Long-term memory
# ---------------------------------------------------------------------------
async def load_long_term_memory(user_id: str) -> str:
    """Build the system-prompt block that lets the assistant 'know' the user.

    Returns an empty string if the user has memory disabled or has nothing
    stored yet. Otherwise returns a short labelled block that can be appended
    to the existing context text.
    """
    if not user_id:
        return ""
    try:
        profile_data = await db.get_user_profile(user_id)
    except Exception as e:
        _logger.error(f"load_long_term_memory: could not read profile: {e}")
        return ""
    if not profile_data.get("memory_enabled", True):
        return ""
    profile_text = (profile_data.get("profile") or "").strip()
    facts = await db.get_user_facts(user_id, limit=30)
    if not profile_text and not facts:
        return ""
    parts = ["What you remember about the user from previous conversations (use it naturally, do not list it back unless asked):"]
    if profile_text:
        parts.append(f"Profile: {profile_text}")
    if facts:
        # Group facts by category for readability.
        by_cat: dict = {}
        for f in facts:
            by_cat.setdefault(f["category"], []).append(f"{f['key']}: {f['value']}")
        for cat, entries in by_cat.items():
            parts.append(f"{cat.capitalize()}: " + "; ".join(entries))
    return "\n".join(parts)


def _format_transcript(chat_history) -> str:
    lines = []
    for msg in chat_history:
        role = "User" if isinstance(msg, HumanMessage) else "Assistant"
        lines.append(f"{role}: {msg.content}")
    return "\n".join(lines)


async def consolidate_memory(uuid: str) -> bool:
    """Distill the current chat history into the user's long-term memory.

    Reads the existing profile + facts, asks the LLM to extract stable info,
    then upserts the result. Safe to call multiple times. Returns True if it
    actually ran an update, False if there was nothing to do.
    """
    _logger.info(f"Attempting memory consolidation for UUID: {uuid}")
    memoryData = memory.getMemory(uuid)
    if memoryData is None:
        return False
    user_id = memoryData.getUser()
    if not user_id:
        return False
    chat_history = memoryData.getChatHistory()
    if len(chat_history) < 2:
        return False
    try:
        profile_data = await db.get_user_profile(user_id)
    except Exception as e:
        _logger.error(f"consolidate_memory: cannot read profile: {e}")
        return False
    if not profile_data.get("memory_enabled", True):
        _logger.info(f"Memory disabled for user {user_id}; skipping consolidation")
        memoryData.resetTurnsSinceConsolidation()
        return False
    existing_profile = profile_data.get("profile") or ""
    existing_facts = await db.get_user_facts(user_id, limit=50)
    existing_facts_payload = json.dumps(
        [{"category": f["category"], "key": f["key"], "value": f["value"]} for f in existing_facts],
        ensure_ascii=False,
    )
    transcript = _format_transcript(chat_history)
    # Cap transcript length to keep the consolidation prompt cheap.
    if len(transcript) > 8000:
        transcript = transcript[-8000:]
    try:
        result = await asyncio.to_thread(
            _chains['memory'].invoke,
            {
                "existing_profile": existing_profile,
                "existing_facts": existing_facts_payload,
                "transcript": transcript,
            },
        )
    except Exception as e:
        _logger.error(f"consolidate_memory: LLM extraction failed: {e}")
        return False
    new_profile = (result.profile or "").strip()
    if new_profile and new_profile != existing_profile:
        try:
            await db.set_user_profile(user_id, new_profile)
        except Exception as e:
            _logger.error(f"consolidate_memory: could not save profile: {e}")
    saved = 0
    for fact in (result.facts or []):
        try:
            cat = (fact.category or "").strip().lower() or "profile"
            if cat not in {"profile", "preference", "mistake", "goal", "instruction"}:
                cat = "profile"
            key = (fact.key or "").strip().lower()
            value = (fact.value or "").strip()
            if not key or not value:
                continue
            await db.upsert_user_fact(
                user_id, cat, key, value,
                confidence=max(0.0, min(1.0, float(fact.confidence or 0.7))),
            )
            saved += 1
        except Exception as e:
            _logger.error(f"consolidate_memory: could not save fact {fact}: {e}")
    _logger.info(f"Consolidated memory for {user_id}: profile_updated={bool(new_profile)} facts_saved={saved}")
    # Refresh in-memory cached LTM so the next turn sees the new info.
    try:
        memoryData.setLongTermMemory(await load_long_term_memory(user_id))
    except Exception:
        memoryData.clearLongTermMemory()
    memoryData.resetTurnsSinceConsolidation()
    return True


def schedule_consolidation_if_due(uuid: str):
    """Call from per-turn hooks. Triggers a background consolidation when the
    turn counter crosses the configured threshold. No-op if disabled.
    """
    if _consolidate_every <= 0:
        return
    memoryData = memory.getMemory(uuid)
    if memoryData is None or not memoryData.getUser():
        return
    memoryData.incrementTurnsSinceConsolidation()
    if memoryData.getTurnsSinceConsolidation() < _consolidate_every:
        return
    # Reset immediately so concurrent turns don't all schedule.
    memoryData.resetTurnsSinceConsolidation()
    try:
        asyncio.get_event_loop().create_task(consolidate_memory(uuid))
    except RuntimeError:
        # No running loop (e.g. called from sync context); fall back to a one-shot run.
        try:
            asyncio.run(consolidate_memory(uuid))
        except Exception as e:
            _logger.error(f"schedule_consolidation_if_due: {e}")
