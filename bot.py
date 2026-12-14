"""A context-grounded, no-paid-LLM Vera challenge bot."""

from __future__ import annotations

import json
import os
import time
import uuid
import asyncio
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

app = FastAPI(title="Vera Merchant Assistant", version="0.1.0")
BASE_DIR = Path(__file__).resolve().parent
DATASET_DIR = BASE_DIR / "dataset"
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
STARTED_AT = time.time()
VALID_SCOPES = {"category", "merchant", "customer", "trigger"}
contexts: dict[tuple[str, str], dict[str, Any]] = {}
conversations: dict[str, dict[str, Any]] = {}
sent_suppressions: set[str] = set()
demo_conversations: dict[str, dict[str, Any]] = {}
gemini_last_error = ""


def _gemini_key() -> str:
    """Read the API key only from the process environment; never from browser data."""
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if key:
        return key
    # Local demo convenience: read an ignored .env file without adding a dependency.
    try:
        for line in (BASE_DIR / ".env").read_text(encoding="utf-8").splitlines():
            name, separator, value = line.partition("=")
            if separator and name.strip() == "GEMINI_API_KEY":
                return value.strip().strip("\"'")
    except OSError:
        pass
    return ""


def _gemini_generate(state: dict[str, Any], latest_message: str) -> dict[str, Any] | None:
    """Generate a grounded demo reply using Gemini's free-tier REST API, if configured."""
    global gemini_last_error
    key = _gemini_key()
    if not key:
        gemini_last_error = "No Gemini API key was found by this server."
        return None
    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    merchant = state.get("merchant", {})
    category = state.get("category", {})
    customer = state.get("customer")
    trigger = state.get("trigger", {})
    facts = {
        "business": merchant.get("identity", {}),
        "category": {"slug": category.get("slug"), "display_name": category.get("display_name"), "digest": category.get("digest", [])},
        "performance": merchant.get("performance", {}),
        "active_offers": [o for o in merchant.get("offers", []) if isinstance(o, dict) and o.get("status") == "active"],
        "trigger": trigger,
        "customer": customer.get("identity", {}) if isinstance(customer, dict) else None,
    }
    history = [
        {"speaker": "Vera" if turn.get("role") == "bot" else "Merchant/customer", "text": turn.get("body", "")}
        for turn in state.get("turns", [])[-12:]
    ]
    prompt = (
        "You are Vera, a careful merchant-engagement assistant in a PRIVATE challenge preview. "
        "Reply naturally in concise English, directly addressing the latest message and using conversation history. "
        "Use only the supplied facts. Never invent demand, metrics, prices, availability, medical guidance, or policy. "
        "If a fact is missing, say so plainly and ask a useful follow-up. Never claim you sent/published/booked/changed anything; "
        "you may suggest a draft, clearly labelled as a draft. Respect STOP/decline/defer. Keep the conversation moving without repeating yourself. "
        "Return ONLY JSON with exactly: {\"reply\": string, \"suggestions\": [three short English replies the merchant/customer could send next]}.\n\n"
        f"Grounding facts: {json.dumps(facts, ensure_ascii=False)}\n"
        f"Conversation: {json.dumps(history, ensure_ascii=False)}\n"
        f"Latest message: {latest_message}"
    )
    payload = json.dumps({
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 420, "responseMimeType": "application/json"},
    }).encode("utf-8")
    request = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=payload,
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=18) as response:
            response_data = json.loads(response.read().decode("utf-8"))
        text = response_data["candidates"][0]["content"]["parts"][0]["text"]
        generated = json.loads(text)
        reply = generated.get("reply")
        suggestions = generated.get("suggestions")
        if not isinstance(reply, str) or not reply.strip():
            gemini_last_error = "Gemini responded, but its reply was empty or not valid JSON."
            return None
        if not isinstance(suggestions, list):
            suggestions = []
        gemini_last_error = ""
        return {"reply": reply.strip(), "suggestions": [s.strip() for s in suggestions if isinstance(s, str) and s.strip()][:3]}
    except urllib.error.HTTPError as exc:
        gemini_last_error = f"Gemini API returned HTTP {exc.code}. Check the key, model access, or free-tier quota."
        return None
    except (urllib.error.URLError, TimeoutError) as exc:
        gemini_last_error = "Gemini API could not be reached or timed out. Check the server's network connection."
        return None
    except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError):
        gemini_last_error = "Gemini returned an unexpected response format."
        return None


class ContextPush(BaseModel):
    scope: str
    context_id: str
    version: int = Field(ge=1)
    payload: dict[str, Any]
    delivered_at: str | None = None


class TickRequest(BaseModel):
    now: str
    available_triggers: list[str] = Field(default_factory=list)


class ReplyRequest(BaseModel):
    conversation_id: str
    merchant_id: str | None = None
    customer_id: str | None = None
    from_role: str
    message: str
    received_at: str | None = None
    turn_number: int = 1


class PreviewRequest(BaseModel):
    category: dict[str, Any]
    merchant: dict[str, Any]
    trigger: dict[str, Any]
    customer: dict[str, Any] | None = None
    language: str = "en"


class ManualTickRequest(BaseModel):
    trigger_ids: list[str] = Field(default_factory=list)


def _payload(scope: str, context_id: str | None) -> dict[str, Any] | None:
    if not context_id:
        return None
    item = contexts.get((scope, context_id))
    return item["payload"] if item else None


def _first(mapping: Any, *keys: str, default: Any = None) -> Any:
    if not isinstance(mapping, dict):
        return default
    for key in keys:
        value = mapping.get(key)
        if value not in (None, "", []):
            return value
    return default


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return ""
    return str(value).strip()


def _merchant_name(merchant: dict[str, Any]) -> str:
    ident = merchant.get("identity", {})
    return _text(_first(ident, "owner_first_name", "name", default="there"))


def _customer_name(customer: dict[str, Any]) -> str:
    return _text(_first(customer.get("identity", {}), "name", default="there"))


def _active_offers(merchant: dict[str, Any]) -> list[str]:
    return [
        _text(offer.get("title"))
        for offer in merchant.get("offers", [])
        if isinstance(offer, dict) and offer.get("status") == "active" and _text(offer.get("title"))
    ]


def _percent(value: Any) -> str | None:
    if not isinstance(value, (int, float)):
        return None
    percentage = value * 100 if abs(value) <= 1 else value
    return f"{abs(percentage):g}%"


def _humanize(value: Any) -> str:
    return " ".join(_text(value).replace("_", " ").split())


def _trigger_facts(payload: dict[str, Any], limit: int = 5) -> list[str]:
    """Extract concise, non-identity facts from an unfamiliar trigger payload."""
    facts = []
    for key, value in payload.items():
        normalized = _text(key).lower()
        if (normalized in {"placeholder", "source", "scope", "kind"} or normalized.endswith("_id")
                or any(token in normalized for token in ("phone", "email", "address", "consent", "opt_in", "suppression", "expiry"))):
            continue
        if isinstance(value, bool) or value is None:
            continue
        label = _humanize(key)
        if isinstance(value, (str, int, float)):
            text = _text(value)
            if text and text.lower() not in {"true", "false", "none"}:
                facts.append(f"{label}: {text}")
        elif isinstance(value, list):
            items = [_text(item) for item in value if isinstance(item, (str, int, float)) and _text(item)]
            if items:
                facts.append(f"{label}: {', '.join(items[:3])}")
        if len(facts) >= limit:
            break
    return facts


def _business_voice(merchant: dict[str, Any]) -> str:
    languages = merchant.get("identity", {}).get("languages", [])
    return "hinglish" if isinstance(languages, list) and "hi" in languages and "en" in languages else "english"


def _allowed_customer_message(customer: dict[str, Any], trigger: dict[str, Any]) -> bool:
    """Require explicit opt-in and compatible scope before composing customer copy."""
    consent = customer.get("consent", {})
    preferences = customer.get("preferences", {})
    if preferences.get("reminder_opt_in") is False:
        return False
    if consent.get("opted_in_at") in (None, ""):
        return False
    scopes = consent.get("scope", [])
    if not isinstance(scopes, list) or not scopes:
        return False
    kind = _text(trigger.get("kind", "")).lower()
    if "appointment" in kind:
        expected = ("appointment",)
    elif "wedding" in kind or "bridal" in kind:
        expected = ("bridal", "appointment")
    elif "refill" in kind or "medication" in kind:
        expected = ("refill", "delivery")
    elif "trial_followup" in kind:
        expected = ("trial", "program", "renewal", "appointment")
    elif "recall" in kind:
        expected = ("recall",)
    elif "winback" in kind or "lapsed_hard" in kind:
        expected = ("winback", "promotional")
    elif "lapsed" in kind:
        expected = ("recall", "promotional", "winback")
    else:
        expected = ("promotional",)
    return any(any(allowed in _text(scope).lower() for allowed in expected) or "all" in _text(scope).lower() for scope in scopes)


def _compose(category: dict[str, Any], merchant: dict[str, Any], trigger: dict[str, Any],
             customer: dict[str, Any] | None, *, language: str | None = None) -> tuple[str, str, str]:
    """Compose using only supplied context values; return body, CTA, rationale."""
    kind = _text(trigger.get("kind", "update")).lower()
    data = trigger.get("payload", {}) if isinstance(trigger.get("payload"), dict) else {}
    who = _merchant_name(merchant)
    biz = _text(_first(merchant.get("identity", {}), "name", default=who))
    scope = _text(trigger.get("scope", "merchant"))

    if scope == "customer" and customer is None:
        return "", "none", "Suppressed because no customer context was supplied."

    if customer is not None and scope == "customer":
        if not _allowed_customer_message(customer, trigger):
            return "", "none", "Suppressed because the recorded consent does not cover this message type."
        name = _customer_name(customer)
        slots = data.get("available_slots", [])
        slot_labels = [
            _text(slot.get("label")) for slot in slots
            if isinstance(slot, dict) and _text(slot.get("label"))
        ]
        service = _text(_first(data, "service_due", "service", "service_name", default=""))
        if not service:
            services = customer.get("relationship", {}).get("services_received", [])
            if isinstance(services, list) and services:
                service = _text(services[-1]).replace("_", " ")
        service = service or "follow-up"
        due = _text(_first(data, "due_date", "appointment_date", default=""))
        if any(x in kind for x in ("appointment", "recall", "refill")):
            if "refill" in kind:
                service = "prescription refill"
            else:
                service = service.replace("_", " ")
            due_phrase = "your appointment is tomorrow" if "appointment_tomorrow" in kind else f"your {service} is due"
            detail = " " + due_phrase + (f" ({due})" if due else "") + "."
            detail = detail[0] + detail[1].upper() + detail[2:]
            if slot_labels:
                labels = slot_labels[:2]
                detail += " Available times: " + " or ".join(labels) + "."
            if "refill" in kind:
                stock_out = _text(data.get("stock_runs_out_iso"))
                if stock_out:
                    detail += f" The supplied record says the current supply may run out by {stock_out[:10]}."
            hinglish = language != "en" and _business_voice(merchant) == "hinglish" and "hi" in _text(customer.get("identity", {}).get("language_pref")).lower()
            if hinglish:
                ask = ("Kya inmein se koi time theek rahega? YES reply karke confirm karein, ya STOP bhejein agar reminders nahi chahiye."
                       if slot_labels else "Kya aap next step mein madad chahenge? YES reply karein, ya STOP bhejein agar reminders nahi chahiye.")
                body = f"Hi {name}, {biz} ki taraf se ek reminder: {detail.strip()} {ask}"
            else:
                ask = ("Would either time work? Reply YES to confirm, or STOP to opt out."
                       if slot_labels else "Would you like help with the next step? Reply YES, or STOP to opt out.")
                body = f"Hi {name}, {biz} here.{detail} {ask}"
            return (body, "binary_yes_no", "Uses customer relationship and trigger details, respects consent, and offers one clear yes-or-stop choice.")
        if "wedding_package_followup" in kind:
            days = data.get("days_to_wedding")
            timing = f"Your wedding is in {days} days. " if isinstance(days, int) else (f"Your wedding is on {data['wedding_date']}. " if data.get("wedding_date") else "")
            trial = "Your bridal trial is complete. " if data.get("trial_completed") else ""
            window = "The next-step window is open. " if data.get("next_step_window_open") else ""
            return (f"Hi {name}, {biz} here. {timing}{trial}{window}Would you like help choosing your next appointment? Reply YES, or STOP to opt out.",
                    "binary_yes_no", "Uses the wedding timeline and completed trial status when supplied, with one low-pressure booking action and explicit opt-out.")
        if "trial_followup" in kind:
            trial_date = _text(data.get("trial_date"))
            options = data.get("next_session_options", [])
            option = _text(options[0]) if isinstance(options, list) and options else ""
            context = f"You visited for a trial on {trial_date}. " if trial_date else ""
            next_step = f"The next session option is {option}. " if option else ""
            return (f"Hi {name}, {biz} here. {context}{next_step}Would you like help choosing your next session? Reply YES, or STOP to opt out.",
                    "binary_yes_no", "Continues the customer's trial journey using only the recorded date and session options, while respecting consent.")
        if "lapsed" in kind:
            last_visit = _text(customer.get("relationship", {}).get("last_visit"))
            owner = _merchant_name(merchant)
            offers = _active_offers(merchant)
            when = f"You last visited on {last_visit}. " if last_visit else ""
            offer = f"Your current offer is {offers[0]}. " if offers else ""
            elapsed = data.get("days_since_last_visit")
            when = f"It’s been {elapsed} days since your last visit. " if isinstance(elapsed, int) else when
            next_step = {
                "dentists": "If you’d like to plan a follow-up, reply YES and I’ll help find a suitable time.",
                "salons": "If you’d like to plan another visit, reply YES and I’ll help find a suitable time.",
                "restaurants": "If you’d like to visit again, reply YES and I’ll help find a suitable time.",
                "gyms": "If getting back to your routine is on your mind, reply YES and I’ll help find a suitable time.",
                "pharmacies": "If you’d like to check on a previous purchase, reply YES and I’ll connect you with the team.",
            }.get(_text(category.get("slug")), "If a visit is on your mind, reply YES and I’ll help find a suitable time.")
            return (f"Hi {name}, {owner} from {biz} here. {when}{offer}{next_step} Reply STOP to opt out.",
                    "binary_yes_no", "Uses the last-visit record when available, includes an active offer only if present, and offers a category-appropriate next step with opt-out.")
        return (f"Hi {name}, {biz} here. We have a quick update related to your recent visit. "
                "Reply YES for details, or STOP to opt out.", "binary_yes_no",
                "Customer message kept general because the trigger contains no specific service details.")

    if kind == "supply_alert":
        molecule = _text(data.get("molecule"))
        manufacturer = _text(data.get("manufacturer"))
        batches = data.get("affected_batches", [])
        batch_text = ", ".join(_text(x) for x in batches if _text(x)) if isinstance(batches, list) else _text(batches)
        details = []
        if molecule:
            details.append(molecule)
        if manufacturer:
            details.append(f"from {manufacturer}")
        if batch_text:
            details.append(f"batches {batch_text}")
        alert = " — ".join(details) or _text(data.get("alert_id")) or "a supply alert"
        return (f"Hi {who}, an alert is flagged for {alert}. Please verify affected stock against the supplied alert before advising customers. Want me to draft a staff check-list using these batch details?",
                "binary_yes_no", "Surfaces the supplied product and batch identifiers, avoids giving medical advice, and proposes a concrete verification step.")

    if kind == "wedding_package_followup" and (customer is None or scope != "customer"):
        days = data.get("days_to_wedding")
        wedding_date = _text(data.get("wedding_date"))
        timing = f"{days} days to the wedding" if isinstance(days, int) else (f"the wedding is on {wedding_date}" if wedding_date else "the bridal follow-up window is open")
        trial = " The bridal trial is complete." if data.get("trial_completed") else ""
        offers = _active_offers(merchant)
        offer = f" Your active bridal offer is {offers[0]}." if offers else ""
        return (f"Hi {who}, {timing}.{trial}{offer} Want me to prepare one appointment follow-up for your approval?",
                "binary_yes_no", "Uses the recorded wedding timeline and trial status to tee up one approval-ready salon follow-up.")

    if kind in {"research_digest", "research_digest_release", "regulation_change", "compliance_alert"}:
        item_id = _text(data.get("top_item_id"))
        digest = category.get("digest", [])
        item = next((d for d in digest if isinstance(d, dict) and d.get("id") == item_id), None)
        if not item and isinstance(data.get("top_item"), dict):
            item = data["top_item"]
        if item:
            title = _text(item.get("title"))
            source = _text(item.get("source"))
            summary = _text(item.get("summary"))
            actionable = _text(item.get("actionable"))
            fact = summary or title
            citation = f" ({source})" if source else ""
            segment = _humanize(item.get("patient_segment"))
            trial_n = item.get("trial_n")
            cohort = merchant.get("customer_aggregate", {})
            cohort_count = _first(cohort, "high_risk_adult_patients", "high_risk_adults", "high_risk_patient_count")
            body = f"Hi {who}, {title}."
            if fact and fact != title:
                body += f" {fact}"
            if isinstance(trial_n, int):
                body += f" The study included {trial_n:,} participants."
            observed = f"{title} {fact}".lower().replace("-", " ").replace("_", " ")
            observed_words = {word.rstrip("s") for word in observed.split()}
            if segment and not all(word.rstrip("s") in observed_words for word in segment.lower().split()):
                body += f" The finding is for {segment}"
                if cohort_count is not None:
                    body += f", a cohort of {cohort_count:,} in your account"
                body += "."
            if actionable:
                body += f" {actionable}."
            body += citation + " Want me to pull together a short summary?"
            return body, "open_ended", "Selects the matching digest item, uses its supplied evidence and source, and offers to summarize it."
        return (f"Hi {who}, there is a new {kind.replace('_', ' ')} update for your category. "
                "Would a short summary be useful?", "open_ended",
                "Digest reference was unavailable, so the message avoids inventing its details.")

    if kind in {"perf_dip", "seasonal_perf_dip", "perf_spike", "performance_change"}:
        metric = _text(data.get("metric", "performance"))
        delta = data.get("delta_pct")
        window = _text(data.get("window", "the recent period"))
        if data.get("placeholder") or (not _text(data.get("metric")) and not isinstance(delta, (int, float))):
            deltas = merchant.get("performance", {}).get("delta_7d", {})
            if not isinstance(deltas, dict):
                deltas = {}
            observed = [(name[:-4] if name.endswith("_pct") else name, value) for name, value in deltas.items()
                        if isinstance(value, (int, float))]
            if observed:
                expected_negative = kind in {"perf_dip", "seasonal_perf_dip"}
                matching = [entry for entry in observed if (entry[1] < 0) == expected_negative and entry[1] != 0]
                if not matching:
                    latest = ", ".join(f"{name} {_percent(value)} {'down' if value < 0 else 'up'}" for name, value in observed[:2])
                    expected_word = "decline" if expected_negative else "spike"
                    body = f"Hi {who}, the {kind.replace('_', ' ')} alert has no metric, and your latest 7-day snapshot shows {latest}. I won’t label that a {expected_word} without matching data. Want me to refresh the alert?"
                    return body, "binary_yes_no", "Compares the incomplete trigger with the merchant's latest performance snapshot and flags the contradiction instead of repeating a false alert."
                metric, delta = min(matching, key=lambda entry: entry[1]) if expected_negative else max(matching, key=lambda entry: entry[1])
                window = "7d"
            elif data.get("placeholder"):
                return (f"Hi {who}, the {kind.replace('_', ' ')} alert arrived without a metric or period. Can you share the number it refers to so I can suggest the right next step?",
                        "open_ended", "Does not invent performance data when both trigger and merchant snapshot are missing the needed metric.")
        percentage = _percent(delta)
        direction = "fell" if isinstance(delta, (int, float)) and delta < 0 else "rose"
        movement = f"{direction} {percentage}" if percentage else "changed"
        baseline = data.get("vs_baseline")
        baseline_text = f" versus the {baseline}-call baseline" if baseline is not None and metric == "calls" else (f" versus the {baseline} baseline" if baseline is not None else "")
        seasonal = bool(data.get("is_expected_seasonal")) or "seasonal" in kind
        if kind == "perf_spike" and percentage:
            driver = _humanize(data.get("likely_driver"))
            driver_fact = f" The trigger points to the {driver} as a likely driver." if driver else ""
            offers = _active_offers(merchant)
            offer_fact = f" Your active {offers[0]} could help keep that momentum." if offers else ""
            body = f"Hi {who}, {biz}'s {metric} rose {percentage} over {window}{baseline_text}.{driver_fact}{offer_fact} Want me to draft one next step to build on it?"
            return body, "binary_yes_no", "Recognizes a positive movement, names its supplied driver and uses an active offer only when available."
        if seasonal and category.get("slug") == "gyms":
            aggregate = merchant.get("customer_aggregate", {})
            members = _first(aggregate, "total_active_members", "active_members")
            churn = aggregate.get("monthly_churn_pct")
            member_fact = f" You have {members} active members" if members is not None else ""
            churn_fact = f" and monthly churn is {churn * 100:g}%" if isinstance(churn, (int, float)) else ""
            offers = _active_offers(merchant)
            offer_fact = f" Your active offer is {offers[0]}." if offers else "."
            body = (f"Hi {who}, your {metric} {movement} over {window}, and this trigger flags the dip as seasonal."
                    f"{member_fact}{churn_fact}.{offer_fact} Want me to draft a member-retention idea using those facts?")
            return body, "binary_yes_no", "Acknowledges the expected seasonal dip, then redirects to the merchant's supplied retention signals and active offer."
        body = f"Hi {who}, {biz}'s {metric} {movement} over {window}{baseline_text}."
        offers = _active_offers(merchant)
        if offers:
            body += f" Your active {offers[0]} is one concrete option to feature."
        body += " Want me to draft one profile update aimed at improving this metric?"
        return body, "binary_yes_no", "States the supplied direction, magnitude, period and baseline, and proposes a measurable next step without claiming an outcome."

    if kind == "active_planning_intent":
        topic = _text(data.get("intent_topic", "this idea")).replace("_", " ")
        ask = _text(data.get("merchant_last_message", ""))
        body = f"Hi {who}, picking up your plan for {topic}."
        offers = [o.get("title") for o in merchant.get("offers", []) if isinstance(o, dict) and o.get("status") == "active" and o.get("title")]
        if "kids_yoga" in _text(data.get("intent_topic", "")):
            body += " One starting concept: a 4-week beginner pilot with parent registration; age band, schedule, and price stay for your approval before anything is published. Reply YES and I’ll draft the GBP post with those fields marked for your input."
        elif "thali" in _text(data.get("intent_topic", "")):
            anchor = f" Keep your current {offers[0]} as the anchor." if offers else " Build around the menu items you approve."
            body += anchor + " Pilot office group pre-orders with a clear order cutoff and quantity confirmation; set a separate bulk price only after you approve it. Reply YES and I’ll draft the post and order flow."
        else:
            if ask:
                body += f" You asked: “{ask}.”"
            body += " I’ll move straight to a first draft using only the details you shared."
        return body, "binary_yes_no", "Recognizes expressed intent and moves directly to the requested draft/action."

    if kind in {"curious_ask_due", "dormant_with_vera", "dormancy"}:
        prompt = _text(data.get("ask_template", ""))
        days_silent = data.get("days_since_last_merchant_message")
        last_topic = _text(data.get("last_topic"))
        if kind == "dormant_with_vera" and (isinstance(days_silent, int) or last_topic):
            context = f"It’s been {days_silent} days since we last spoke" if isinstance(days_silent, int) else "Following up"
            topic = f" about {_humanize(last_topic)}" if last_topic else ""
            return (f"Hi {who}, {context}{topic}. Want me to pick that back up?",
                    "binary_yes_no", "Resumes the prior topic with a single low-effort yes/no handoff instead of a generic campaign re-introduction.")
        if kind == "dormant_with_vera":
            performance = merchant.get("performance", {})
            calls = performance.get("calls")
            directions = performance.get("directions")
            window_days = performance.get("window_days", 30)
            if calls is not None and directions is not None:
                return (f"Hi {who}, your listing recorded {calls} calls and {directions} direction requests in the last {window_days} days. Want me to draft one local post to help turn that interest into visits?",
                        "binary_yes_no", "Uses recent merchant performance as a relevant re-entry point and offers one concrete local next step.")
        history = merchant.get("conversation_history", [])
        latest = history[-1] if isinstance(history, list) and history and isinstance(history[-1], dict) else {}
        if latest.get("from") in {"vera", "bot"} and latest.get("engagement") in {"merchant_no_reply", "no_reply"}:
            offers = _active_offers(merchant)
            if offers:
                return (f"Hi {who}, I’ll avoid repeating my last check-in. Your active {offers[0]} is a useful starting point; want me to draft a short post around it?",
                        "binary_yes_no", "Avoids repeating an unanswered message and offers a specific next step around the merchant's active offer.")
        if prompt == "what_service_in_demand_this_week":
            body = f"Hi {who}, what service has been asked about most at {biz} this week? I’ll turn your answer into a Google post and a short customer reply you can reuse."
        else:
            slug = _text(category.get("slug"))
            questions = {
                "dentists": "Which patient question came up most this week? I’ll turn your answer into a short education post.",
                "salons": "Which service did customers ask for most this week? I’ll turn your answer into a Google post and a reusable price reply.",
                "restaurants": "Which menu item should more nearby customers know about? I’ll turn it into one local post.",
                "gyms": "Which class or time slot would you most like to fill this week? I’ll draft one member update around it.",
                "pharmacies": "Which service or product should customers know to ask your team about this week? I’ll draft a clear profile update.",
            }
            body = f"Hi {who}, {questions.get(slug, f'What is one task I can take off your plate at {biz} this week?')}"
        return body, "open_ended", "Low-pressure check-in with a concrete offer of help."

    if kind == "winback_eligible":
        days = data.get("days_since_expiry")
        added = data.get("lapsed_customers_added_since_expiry")
        dip = _percent(data.get("perf_dip_pct"))
        facts = []
        if isinstance(days, int): facts.append(f"the plan expired {days} days ago")
        if isinstance(added, int): facts.append(f"{added} customers have lapsed since then")
        if dip: facts.append(f"performance is down {dip}")
        detail = "; ".join(facts) or "the account flags a win-back opportunity"
        return (f"Hi {who}, {biz}'s account shows {detail}. Want me to draft one respectful win-back message for review?",
                "binary_yes_no", "Connects the supplied expiry, lapse and performance signals to a concrete win-back action without promising recovery.")

    if kind in {"renewal_due", "trial_followup"}:
        days = data.get("days_remaining")
        plan = _text(data.get("plan", ""))
        detail = f" Your {plan} plan" if plan else " Your plan"
        if days is not None:
            detail += f" has {days} days remaining."
        else:
            detail += " may need a quick review."
        amount = data.get("renewal_amount")
        if amount is not None:
            detail += f" Renewal amount: {amount}."
        return f"Hi {who},{detail} Want me to summarise the available renewal options?", "binary_yes_no", "Uses the supplied plan, remaining time and renewal amount when present, then offers one next step."

    if kind == "ipl_match_today":
        event = _text(_first(data, "match", "event", "fixture", default="today's match"))
        match_time = _text(_first(data, "match_time_iso", "date", "date_iso", default=""))
        venue = _text(data.get("venue"))
        parsed_match_time = _parse_time(match_time) if match_time else None
        time_label = parsed_match_time.strftime("%I:%M %p").lstrip("0") if parsed_match_time else ""
        when = f" at {time_label}" if time_label else " tonight"
        venue_text = f" at {venue}" if venue else ""
        offers = _active_offers(merchant)
        restricted_offer = next((offer for offer in merchant.get("offers", []) if isinstance(offer, dict)
                                 and offer.get("status") == "active" and "tue-thu" in _text(offer.get("title")).lower()), None)
        if restricted_offer and data.get("is_weeknight") is False:
            body = (f"Quick heads-up {who} — {event}{venue_text}{when}. Your active {restricted_offer['title']} is limited to Tue–Thu, so it won’t apply to this match."
                    " Want me to draft a match-night post that doesn't promise the wrong offer?")
            return body, "binary_yes_no", "Uses the match time and the active offer's weekday restriction to prevent a misleading promotion and proposes a timely alternative."
        offer = f" Your active offer is {offers[0]}." if offers else ""
        body = f"Quick heads-up {who} — {event}{venue_text}{when}.{offer} Want me to draft one match-night post using only the offer details that apply?"
        return body, "binary_yes_no", "Uses the specific match context and references only active merchant offers, without inventing event performance claims."

    if kind in {"festival_upcoming", "seasonal_demand_shift"}:
        if kind == "festival_upcoming" and data.get("placeholder") and not any(data.get(key) for key in ("festival", "date", "days_until")):
            return (f"Hi {who}, the festival alert for {biz} has no event or date. Which local occasion should I plan around? I’ll use only your listed offers.",
                    "open_ended", "Requests the missing event and date instead of inventing a festival or timing.")
        event = _text(_first(data, "festival", "match", "event", "season", default=kind.replace("_", " ")))
        date = _text(_first(data, "date", "match_time_iso", "date_iso", default=""))
        days = data.get("days_until")
        when = f" on {date}" if date else (f" in {days} days" if isinstance(days, int) else "")
        relevance = _humanize(data.get("category_relevance"))
        relevance_text = f" The supplied category signal is {relevance}." if relevance else ""
        offers = _active_offers(merchant)
        offer_text = f" Your active offer is {offers[0]}." if offers else ""
        return (f"Hi {who}, {event}{when} is coming up.{relevance_text}{offer_text} Want me to draft one timely post using only details that apply?",
                "binary_yes_no", "Ties the message to the named event and timing, includes category relevance and active offer only when present, and makes one clear ask.")

    if kind == "category_seasonal":
        signals = data.get("trends", [])
        readable = [str(x).replace("_demand_", " demand ").replace("_", " ") for x in signals if isinstance(x, str)]
        facts = ", ".join(readable[:4]) if readable else _text(data.get("season", "seasonal demand" )).replace("_", " ")
        shelf = " The trigger recommends reviewing shelf coverage." if data.get("shelf_action_recommended") else ""
        return (f"Hi {who}, the supplied seasonal signal for {facts} may be relevant to {biz}.{shelf} Want me to draft a quick category-specific checklist?",
                "binary_yes_no", "Surfaces the trigger's seasonal demand signals and recommended action without adding stock or sales claims.")

    if kind == "cde_opportunity":
        item_id = _text(data.get("digest_item_id"))
        item = next((d for d in category.get("digest", []) if isinstance(d, dict) and d.get("id") == item_id), None)
        if item:
            title = _text(item.get("title")); source = _text(item.get("source"))
            citation = f" ({source})" if source else ""
            detail = f"{title}{citation}"
        else:
            detail = "the category education opportunity noted in your context"
        terms = []
        if data.get("credits") is not None: terms.append(f"{data['credits']} credits")
        if data.get("fee"): terms.append(_text(data["fee"]).replace("_", " "))
        access = f" Access noted: {', '.join(terms)}." if terms else ""
        return (f"Hi {who}, there’s a relevant continuing-education item for {category.get('display_name', 'your category')}: {detail}.{access} Want me to share a short summary?",
                "open_ended", "Retrieves the referenced category digest item and includes only the opportunity terms present in the trigger.")

    if kind in {"competitor_opened", "gbp_unverified", "category_trend_movement"}:
        topic = _text(_first(data, "topic", "competitor_name", "event", "opportunity", "metric_or_topic", default=kind.replace("_", " "))).replace("_", " ")
        if kind == "competitor_opened":
            locality = _text(merchant.get("identity", {}).get("locality"))
            competitor = _text(data.get("competitor_name"))
            if not competitor and data.get("placeholder"):
                area = f" in {locality}" if locality else ""
                return (f"Hi {who}, a competitor alert{area} arrived without a listing name or distance. Can you share the listing so I can compare verified details before suggesting a response?",
                        "open_ended", "Requests the missing competitor identity instead of inventing a nearby business or claim.")
            distance = data.get("distance_km")
            their_offer = _text(data.get("their_offer"))
            details = f"{competitor} opened {f'{distance} km away' if distance is not None else f'near {locality}' if locality else 'nearby'}" if competitor else f"A new business is flagged{f' near {locality}' if locality else ''}"
            if their_offer: details += f" with a listed {their_offer}"
            body = f"Hi {who}, {details}. I can help review your existing profile and offers so your strengths are easy to find. Shall I prepare a quick checklist?"
            reason = "Uses the competitor facts provided but avoids recommending an unsupported price response or claiming an impact."
        elif kind == "gbp_unverified":
            path = _text(data.get("verification_path", "")).replace("_", " ")
            method = f" The recorded path is {path}." if path else ""
            uplift = _percent(data.get("estimated_uplift_pct"))
            estimate = f" The account estimates {uplift} potential uplift; that is not a guarantee." if uplift else ""
            body = f"Hi {who}, the Google Business Profile for {biz} is marked unverified in the account context.{method}{estimate} Want me to outline the verification steps?"
            reason = "Names the supplied verification status and path, caveats the estimated uplift, and offers one concrete next step."
        else:
            signals = category.get("trend_signals", [])
            query = _text(data.get("query"))
            trend = next((item for item in signals if isinstance(item, dict) and (not query or item.get("query") == query)), None)
            query = query or _text(trend.get("query")) if trend else query
            change = data.get("delta_yoy", trend.get("delta_yoy") if trend else None)
            change_text = _percent(change)
            direction = "up" if isinstance(change, (int, float)) and change >= 0 else "down"
            evidence = f" Search interest for {query} is {change_text} {direction} year over year." if query and change_text else (f" Search interest for {query} is noted in the category context." if query else "")
            offer = _active_offers(merchant)
            offer_text = f" Your active offer is {offer[0]}." if offer else ""
            body = f"Hi {who}, the category trend flagged for {biz} is {topic}.{evidence}{offer_text} Want me to draft one profile update around it?"
            reason = "Uses only the supplied trend query, movement and active offer, without turning a search trend into a sales guarantee."
        return body, "binary_yes_no", reason

    if kind in {"milestone_reached"}:
        metric = _humanize(_first(data, "metric", "metric_or_topic", default=""))
        current, target = data.get("value_now"), data.get("milestone_value")
        if metric == "milestone reached":
            metric = ""
        if metric and current is not None and target is not None:
            gap = max(0, target - current)
            unit = "reviews" if metric in {"review count", "review counts", "reviews count"} else metric
            fact = f"{biz} has {current} {unit}; the next milestone is {target} ({gap} to go)"
            return f"Hi {who}, {fact}. Want me to draft a short Google post to mark it?", "binary_yes_no", "Uses current and target counts without claiming an imminent milestone has already been reached."
        return (f"Hi {who}, a milestone alert came through for {biz}, but the context has no metric or count. What milestone did you reach? I can draft a post once I have the number.",
                "open_ended", "Avoids repeating a placeholder as a fact; asks for the missing milestone detail before drafting.")

    if kind in {"review_theme_emerged", "review_theme"}:
        theme = _text(data.get("theme", "")).replace("_", " ")
        count = data.get("occurrences_30d")
        if not theme:
            themes = merchant.get("review_themes", [])
            best = max((item for item in themes if isinstance(item, dict) and item.get("theme")),
                       key=lambda item: item.get("occurrences_30d", 0), default=None)
            if best:
                theme = _humanize(best.get("theme"))
                count = best.get("occurrences_30d", count)
        if not theme:
            return (f"Hi {who}, the review alert arrived without a theme or quote. Can you share the feedback it refers to? I’ll draft a response once we have the exact issue.",
                    "open_ended", "Does not invent a customer complaint when the trigger and review context lack its details.")
        evidence = f" It appeared in {count} reviews in the last 30 days." if count is not None else ""
        quote = _text(data.get("common_quote"))
        quote_text = f' One review put it this way: “{quote[:180]}”.' if quote else ""
        return (f"Hi {who}, recent feedback mentions {theme}.{evidence}{quote_text} Want me to draft a response that addresses it?",
                "open_ended", "Uses the review theme and count only when the trigger provides them.")

    details = _trigger_facts(data)
    evidence = (" The trigger includes " + "; ".join(details) + ".") if details else ""
    if data.get("placeholder") and not details:
        return (f"Hi {who}, the {kind.replace('_', ' ')} alert for {biz} has no supporting details yet. Can you share what it refers to so I can suggest a useful next step?",
                "open_ended", "Requests missing trigger context rather than sending a generic or invented message.")
    return (f"Hi {who}, the {kind.replace('_', ' ')} update for {biz} includes relevant details.{evidence} Want me to suggest one practical next step?",
            "open_ended", "Uses safe, non-identity facts supplied in the trigger and does not invent missing details.")


def compose(category: dict[str, Any], merchant: dict[str, Any], trigger: dict[str, Any],
            customer: dict[str, Any] | None = None) -> dict[str, Any]:
    """Challenge batch interface: deterministic, grounded, and shared by API + JSONL."""
    message, cta, rationale = _compose(category, merchant, trigger, customer)
    customer_scoped = _text(trigger.get("scope")) == "customer"
    return {
        "body": message,
        "cta": cta,
        "send_as": "merchant_on_behalf" if customer_scoped else "vera",
        "suppression_key": _text(trigger.get("suppression_key")) or _text(trigger.get("id")),
        "rationale": rationale,
    }


def _parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def _demo_scenarios() -> list[dict[str, Any]]:
    """Read a small set of supplied synthetic scenarios without loading them into judge state."""
    categories = {
        _read_json(path)["slug"]: _read_json(path)
        for path in sorted((DATASET_DIR / "categories").glob("*.json"))
    }
    merchants_file = _read_json(DATASET_DIR / "merchants_seed.json")["merchants"]
    customers_file = _read_json(DATASET_DIR / "customers_seed.json")["customers"]
    triggers_file = _read_json(DATASET_DIR / "triggers_seed.json")["triggers"]
    selected = [
        "trg_001_research_digest_dentists",
        "trg_008_curious_ask_studio11",
        "trg_010_ipl_match_delhi",
        "trg_014_seasonal_acquisition_dip_powerhouse",
        "trg_019_chronic_refill_grandfather",
    ]
    merchants = {item["merchant_id"]: item for item in merchants_file}
    customers = {item["customer_id"]: item for item in customers_file}
    triggers = {item["id"]: item for item in triggers_file}
    scenarios = []
    for trigger_id in selected:
        trigger = triggers.get(trigger_id)
        if not trigger:
            continue
        merchant = merchants.get(trigger.get("merchant_id"))
        if not merchant:
            continue
        category = categories.get(merchant.get("category_slug"))
        if not category:
            continue
        customer_id = trigger.get("customer_id")
        scenarios.append({
            "id": trigger_id,
            "label": trigger.get("kind", "scenario").replace("_", " ").title(),
            "category": category,
            "merchant": merchant,
            "trigger": trigger,
            "customer": customers.get(customer_id) if customer_id else None,
        })
    return scenarios


@app.get("/", include_in_schema=False)
async def dashboard() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/ui/demo-scenarios")
async def demo_scenarios() -> dict[str, Any]:
    try:
        return {"scenarios": _demo_scenarios()}
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=503, detail=f"Demo dataset unavailable: {exc}") from exc


@app.get("/ui/ai-status")
async def ai_status() -> dict[str, str | bool]:
    enabled = bool(_gemini_key())
    return {
        "enabled": enabled,
        "provider": "Gemini" if enabled else "Context-based fallback",
        "model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite") if enabled else "",
    }


@app.post("/ui/preview")
async def preview_message(body: PreviewRequest) -> dict[str, Any]:
    customer_scoped = _text(body.trigger.get("scope")) == "customer"
    if customer_scoped and (not body.customer or not _allowed_customer_message(body.customer, body.trigger)):
        return {"accepted": False, "reason": "customer_consent_missing_or_out_of_scope"}
    message, cta, rationale = _compose(
        body.category, body.merchant, body.trigger,
        body.customer if customer_scoped else None, language=body.language,
    )
    conversation_id = f"demo_{uuid.uuid4().hex[:16]}"
    demo_conversations[conversation_id] = {
        "merchant_id": _text(body.merchant.get("merchant_id")),
        "customer_id": _text((body.customer or {}).get("customer_id")) or None,
        "send_as": "merchant_on_behalf" if customer_scoped else "vera",
        "trigger": body.trigger, "merchant": body.merchant,
        "category": body.category, "customer": body.customer,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "turns": [{"role": "bot", "body": message}], "ended": False,
    }
    return {"accepted": True, "body": message, "cta": cta, "rationale": rationale,
            "conversation_id": conversation_id,
            "send_as": "merchant_on_behalf" if customer_scoped else "vera",
            "template_name": "merchant_customer_update_v1" if customer_scoped else "vera_contextual_v1"}


@app.post("/ui/reply")
async def preview_reply(body: ReplyRequest) -> dict[str, Any]:
    """Continue a UI conversation with Gemini where configured, including one opened from a tick."""
    state = demo_conversations.get(body.conversation_id) or conversations.get(body.conversation_id)
    if not state:
        raise HTTPException(status_code=404, detail="Preview conversation expired. Compose a new message first.")
    if state.get("ended"):
        return {"action": "end", "rationale": "This preview conversation is already closed."}

    message = body.message.strip()
    lowered = message.lower()
    state["turns"].append({"role": body.from_role, "body": message})
    inbound = [turn["body"].strip().lower() for turn in state["turns"][:-1]
               if turn.get("role") != "bot"]
    if any(word in lowered for word in ("stop", "unsubscribe", "not interested", "don't message", "do not message")):
        state["ended"] = True
        return {"action": "end", "rationale": "Understood. We’ll stop this conversation."}
    if sum(1 for prior in inbound if prior == lowered) >= 2:
        state["ended"] = True
        return {"action": "end", "rationale": "The same reply was repeated, so this conversation is closed."}
    if any(word in lowered for word in ("not now", "later", "busy", "next week", "remind me")):
        return {"action": "wait", "wait_seconds": 1800,
                "rationale": "Got it. The assistant would wait before following up."}

    trigger = state.get("trigger", {})
    kind = _text(trigger.get("kind", "")).lower()
    data = trigger.get("payload", {}) if isinstance(trigger.get("payload"), dict) else {}
    customer_facing = state.get("send_as") == "merchant_on_behalf"
    ai_response = await asyncio.to_thread(_gemini_generate, state, message)
    if ai_response:
        state["turns"].append({"role": "bot", "body": ai_response["reply"]})
        state["last_action"] = "send"
        return {
            "action": "send", "body": ai_response["reply"], "suggestions": ai_response["suggestions"],
            "provider": "gemini", "rationale": "Generated by Gemini using this scenario’s supplied facts and recent conversation."
        }
    merchant = state.get("merchant", {})
    previous_bot = next((turn.get("body", "") for turn in reversed(state["turns"][:-1])
                         if turn.get("role") == "bot"), "")
    active_offers = [offer.get("title") for offer in merchant.get("offers", [])
                     if isinstance(offer, dict) and offer.get("status") == "active" and offer.get("title")]
    explain_intent = any(phrase in lowered for phrase in (
        "explain", "what does", "what is", "meaning", "main takeaway", "tell me more", "business update"
    ))
    next_step_intent = any(phrase in lowered for phrase in (
        "suggest", "next step", "what next", "what should i", "recommend", "what do you advise"
    ))
    draft_intent = any(phrase in lowered for phrase in ("draft", "write a post", "write it", "make a post"))
    service = next((offer for offer in active_offers if any(
        token in lowered for token in offer.lower().replace("@", " ").split() if len(token) > 3
    )), None)
    affirmative = any(word in lowered for word in ("yes", "yeah", "yep", "sure", "please", "pls", "go ahead"))

    # Handle the salon's actual ask explicitly: this scenario asks the merchant
    # which service is getting enquiries, but the pack contains no service-level counts.
    if not customer_facing and "perf" in kind and "short checklist" in previous_bot.lower() and affirmative:
        metric = _text(data.get("metric", "performance"))
        delta = data.get("delta_pct")
        movement = f"{abs(delta) * 100:g}% decline in {metric}" if isinstance(delta, (int, float)) and delta < 0 else f"change in {metric}"
        window = _text(data.get("window", "the supplied period"))
        result = (
            f"Here’s a practical checklist for the {movement} over {window}: "
            "1) Confirm your business profile is live and its hours, phone number and category are current. "
            "2) Compare this period with the same weekdays in the previous period, and check calls and directions too. "
            "3) Review whether your photos, service details and active offers are still accurate; update one item at a time. "
            "4) Track views and enquiries again next week to see whether the change helped. "
            "The supplied data shows the drop, but doesn’t explain its cause."
        )
    elif not customer_facing and kind == "curious_ask_due" and explain_intent:
        result = (
            "This check-in is asking which service customers have been enquiring about most this week, "
            "so Vera can help prepare a relevant business post. The supplied sample does not include "
            "service-by-service enquiry counts, so I can’t identify a top service. Your account does list "
            + (", ".join(active_offers) + ". " if active_offers else "no active offers. ")
            + "You can tell me which service you want to feature, or check this week’s enquiries first."
        )
    elif not customer_facing and kind == "curious_ask_due" and next_step_intent:
        offers_text = " and ".join(active_offers[:2])
        result = (
            "A practical next step: check this week’s enquiries and choose the service people actually asked about. "
            + (f"Your active offers are {offers_text}; I can draft an English post around either one, but the sample "
               "doesn’t say which service is most popular." if offers_text else
               "The sample has no service-level enquiry counts, so I won’t guess which service is most popular.")
        )
    elif not customer_facing and kind == "curious_ask_due" and service and draft_intent:
        result = f"Draft idea: ‘Thinking about {service.split('@')[0].strip()}? Ask us about {service} at Studio11 Family Salon, Kapra.’ This uses the active offer from the account; please confirm the wording before publishing."
    elif not customer_facing and kind == "curious_ask_due" and service:
        result = f"{service} is listed as an active offer. I can draft a short English post using that exact offer, without claiming it is the most requested service. Would you like me to draft it?"
    elif "?" in message or explain_intent:
        if customer_facing and any(word in lowered for word in ("stock", "available", "delivery", "price")):
            result = "I don’t have stock, delivery, or price details in the supplied information, so I won’t guess. Please check with the pharmacy directly."
        elif "views" in lowered and state.get("merchant", {}).get("performance", {}).get("views") is not None:
            perf = state["merchant"]["performance"]
            result = f"The supplied account data shows {perf['views']} views over {perf.get('window_days', 30)} days."
        else:
            result = "I don’t have that detail in the supplied information, so I won’t guess. What would you like me to clarify?"
    elif any(word in lowered for word in ("yes", "sounds good", "go ahead", "please do", "interested", "draft it", "write it")):
        if customer_facing and "refill" in kind:
            result = "Thanks. I’ve noted that you’d like help with your refill. The supplied information doesn’t include stock or delivery details, so please confirm those with the pharmacy."
        elif any(word in kind for word in ("research", "digest", "regulation", "compliance")):
            result = "I can put together a short summary using the cited update. Is there a specific part you want me to focus on?"
        elif "perf" in kind:
            metric = _text(data.get("metric", "performance"))
            delta = data.get("delta_pct")
            movement = f"{abs(delta) * 100:g}% {'down' if delta < 0 else 'up'}" if isinstance(delta, (int, float)) else "changed"
            result = f"I can draft a practical next step around the {movement} in {metric}, using only the supplied figures. Would you like a short checklist?"
        elif kind == "curious_ask_due":
            offer = service or (active_offers[0] if active_offers else None)
            if offer:
                result = f"Draft idea: ‘Thinking about {offer.split('@')[0].strip()}? Ask us about {offer} at Studio11 Family Salon, Kapra.’ This uses the active offer from the account; please confirm the wording before publishing."
            else:
                result = "I can draft the post once you choose a service to feature. I don’t have service-level enquiry counts in this sample, so I won’t pick one for you."
        else:
            result = "Great. I’ll use the information already shared. What would you like help with first?"
    elif any(word in lowered for word in ("hello", "hi", "hey")):
        result = "Hi! I’m here to help with the update I shared. What would you like to know?"
    else:
        if kind == "curious_ask_due" and not customer_facing:
            result = (
                "Got it. This sample doesn’t show which service received the most enquiries. "
                "Tell me the service you want to feature, or ask me to explain the check-in or suggest a next step."
            )
        elif previous_bot and previous_bot.lower().startswith("a practical next step"):
            result = "I can turn that into a short English post once you choose one of the active offers. Which should I use?"
        else:
            result = "I can help with this update. Ask about a specific detail, request a next step, or tell me what you’d like included."

    state["turns"].append({"role": "bot", "body": result})
    state["last_action"] = "send"
    return {"action": "send", "body": result, "cta": "open_ended",
            "provider": "fallback",
            "fallback_reason": gemini_last_error or "Gemini did not return a usable reply.",
            "rationale": "Gemini did not generate this reply; the local fallback answered using the supplied scenario facts."}


@app.get("/ui/summary")
async def ui_summary() -> dict[str, Any]:
    counts = {scope: 0 for scope in VALID_SCOPES}
    for scope, _ in contexts:
        counts[scope] = counts.get(scope, 0) + 1
    recent = []
    all_conversations = list(conversations.items()) + list(demo_conversations.items())
    all_conversations.sort(key=lambda item: item[1].get("created_at", ""), reverse=True)
    for conversation_id, conversation in all_conversations[:12]:
        recent.append({
            "conversation_id": conversation_id,
            "merchant_id": conversation.get("merchant_id"),
            "customer_id": conversation.get("customer_id"),
            "trigger_id": conversation.get("trigger_id") or _text((conversation.get("trigger") or {}).get("id")) or None,
            "turn_count": len(conversation.get("turns", [])),
            "ended": bool(conversation.get("ended")),
        })
    return {"contexts_loaded": counts, "conversation_count": len(all_conversations), "recent_conversations": recent}


@app.get("/ui/conversations/{conversation_id}")
async def ui_conversation_detail(conversation_id: str) -> dict[str, Any]:
    """Return the transcript for a conversation already visible in the local UI."""
    conversation = conversations.get(conversation_id) or demo_conversations.get(conversation_id)
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found. It may have expired when the local service restarted.")
    return {
        "conversation_id": conversation_id,
        "merchant_id": conversation.get("merchant_id"),
        "trigger_id": conversation.get("trigger_id") or _text((conversation.get("trigger") or {}).get("id")),
        "turns": conversation.get("turns", []),
        "ended": bool(conversation.get("ended")),
        "last_action": conversation.get("last_action"),
    }


@app.get("/v1/healthz")
async def healthz() -> dict[str, Any]:
    counts = {scope: 0 for scope in VALID_SCOPES}
    for scope, _ in contexts:
        counts[scope] = counts.get(scope, 0) + 1
    return {"status": "ok", "uptime_seconds": int(time.time() - STARTED_AT), "contexts_loaded": counts}


@app.get("/v1/metadata")
async def metadata() -> dict[str, Any]:
    members = [name.strip() for name in os.getenv("VERA_TEAM_MEMBERS", "").split(",") if name.strip()]
    return {
        "team_name": os.getenv("VERA_TEAM_NAME", "Participant name not set"),
        "team_members": members,
        "model": "rules-and-templates (no external model)",
        "approach": "Context-grounded trigger routing with deterministic message composition",
        "contact_email": os.getenv("VERA_CONTACT_EMAIL", ""),
        "version": "0.1.0",
        "submitted_at": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/v1/context")
async def push_context(body: ContextPush) -> dict[str, Any]:
    if body.scope not in VALID_SCOPES:
        return JSONResponse(status_code=400, content={"accepted": False, "reason": "invalid_scope", "details": body.scope})
    key = (body.scope, body.context_id)
    current = contexts.get(key)
    if current and current["version"] == body.version:
        return {"accepted": True, "ack_id": f"ack_{body.context_id}_v{body.version}",
                "stored_at": datetime.now(timezone.utc).isoformat(), "unchanged": True}
    if current and current["version"] > body.version:
        return JSONResponse(status_code=409, content={"accepted": False, "reason": "stale_version", "current_version": current["version"]})
    contexts[key] = {"version": body.version, "payload": body.payload}
    return {"accepted": True, "ack_id": f"ack_{body.context_id}_v{body.version}",
            "stored_at": datetime.now(timezone.utc).isoformat()}


@app.post("/v1/tick")
async def tick(body: TickRequest) -> dict[str, Any]:
    now = _parse_time(body.now)
    actions: list[dict[str, Any]] = []
    emitted: set[tuple[str, str]] = set()
    for trigger_id in body.available_triggers:
        if len(actions) >= 20:
            break
        trigger = _payload("trigger", trigger_id)
        if not trigger:
            continue
        merchant_id = _text(trigger.get("merchant_id"))
        merchant = _payload("merchant", merchant_id)
        if not merchant:
            continue
        category_id = _text(merchant.get("category_slug"))
        category_id = category_id or _text(merchant.get("category"))
        category = _payload("category", category_id)
        if not category:
            continue
        expiry = _parse_time(_text(trigger.get("expires_at")))
        if now and expiry and expiry < now:
            continue
        suppression = _text(trigger.get("suppression_key"))
        if suppression and suppression in sent_suppressions:
            continue
        dedupe = (merchant_id, suppression or trigger_id)
        if dedupe in emitted:
            continue
        customer_id = _text(trigger.get("customer_id")) or None
        customer = _payload("customer", customer_id) if customer_id else None
        customer_scoped = _text(trigger.get("scope")) == "customer"
        if customer_scoped and (not customer or not _allowed_customer_message(customer, trigger)):
            continue
        message, cta, rationale = _compose(category, merchant, trigger, customer if customer_scoped else None)
        conversation_id = f"conv_{uuid.uuid4().hex[:16]}"
        send_as = "merchant_on_behalf" if customer_scoped else "vera"
        recipient = _customer_name(customer) if customer_scoped and customer else _merchant_name(merchant)
        template_name = "vera_contextual_v1" if not customer_scoped else "merchant_customer_update_v1"
        action = {
            "conversation_id": conversation_id,
            "merchant_id": merchant_id,
            "customer_id": customer_id if customer_scoped else None,
            "send_as": send_as,
            "trigger_id": trigger_id,
            "template_name": template_name,
            "template_params": [recipient, _text(trigger.get("kind")), message],
            "body": message,
            "cta": cta,
            "suppression_key": suppression or trigger_id,
            "rationale": rationale,
        }
        actions.append(action)
        emitted.add(dedupe)
        if suppression:
            sent_suppressions.add(suppression)
        conversations[conversation_id] = {"merchant_id": merchant_id, "customer_id": customer_id,
                                          "send_as": send_as, "trigger_id": trigger_id,
                                          "trigger": trigger, "merchant": merchant, "category": category,
                                          "customer": customer,
                                          "created_at": datetime.now(timezone.utc).isoformat(),
                                          "turns": [{"role": "bot", "body": message}],
                                          "ended": False}
    return {"actions": actions}


@app.post("/v1/reply")
async def reply(body: ReplyRequest) -> dict[str, Any]:
    state = conversations.setdefault(body.conversation_id, {
        "merchant_id": body.merchant_id, "customer_id": body.customer_id,
        "turns": [], "ended": False,
    })
    state["turns"].append({"role": body.from_role, "body": body.message})
    message = body.message.strip()
    lowered = message.lower()
    history = state["turns"]

    if state.get("ended"):
        return {"action": "end", "rationale": "This conversation has already been closed."}
    if any(token in lowered for token in ("stop", "unsubscribe", "not interested", "don't message", "do not message", "no thanks", "no thank", "remove me")):
        state["ended"] = True
        return {"action": "end", "rationale": "Respecting the explicit request to stop or decline."}
    prior_inbound = [turn["body"].strip().lower() for turn in history[:-1] if turn.get("role") != "bot"]
    repeats = sum(1 for previous in prior_inbound if previous == lowered)
    auto_reply = any(phrase in lowered for phrase in ("automatic reply", "auto-reply", "out of office", "thanks for contacting", "we are currently closed", "this is an automated message"))
    if repeats >= 2:
        state["ended"] = True
        return {"action": "end", "rationale": "Same inbound message repeated; closing to avoid an unproductive loop."}
    if auto_reply:
        state["auto_reply_count"] = state.get("auto_reply_count", 0) + 1
        if state["auto_reply_count"] >= 2:
            state["ended"] = True
            return {"action": "end", "rationale": "Repeated canned auto-reply detected; ending without spending further turns."}
        return {"action": "wait", "wait_seconds": 14400, "rationale": "Likely auto-reply; pause for four hours before any possible retry."}
    if any(token in lowered for token in ("later", "not now", "busy", "next week", "remind me")):
        return {"action": "wait", "wait_seconds": 86400 if "next week" in lowered else 1800,
                "rationale": "The merchant asked to defer; pausing follow-up."}

    if any(token in lowered for token in ("idiot", "stupid", "shut up", "scam", "fraud", "hate this")):
        result = "I hear you. I’ll keep this focused on the business task and stop here if you prefer."
        history.append({"role": "bot", "body": result})
        return {"action": "send", "body": result, "cta": "binary_yes_no", "rationale": "Responds calmly to hostility, redirects to task, and leaves a clear exit."}

    if any(token in lowered for token in ("gst", "politics", "weather", "movie", "cricket score")) and state.get("trigger"):
        result = "I’m here to help with your business context. Want to continue with the update I sent, or should I leave it here?"
        history.append({"role": "bot", "body": result})
        return {"action": "send", "body": result, "cta": "binary_yes_no", "rationale": "Politely redirects unrelated conversation to the active business task."}

    agreed = any(token in lowered for token in ("yes", "go ahead", "let's do it", "lets do it", "send it", "please do", "interested", "sounds good"))
    if agreed:
        trigger = state.get("trigger", {})
        kind = _text(trigger.get("kind"))
        if kind == "active_planning_intent":
            raw_topic = _text(trigger.get("payload", {}).get("intent_topic", "the plan"))
            topic = raw_topic.replace("_", " ")
            if "kids_yoga" in raw_topic:
                result = "First draft outline: a 4-week beginner kids-yoga pilot with parent registration. I’ll leave age band, session schedule, and price as approval fields so we don’t publish guesses."
            elif "thali" in raw_topic:
                merchant = state.get("merchant", {})
                active = [o.get("title") for o in merchant.get("offers", []) if isinstance(o, dict) and o.get("status") == "active" and o.get("title")]
                anchor = f"using your active {active[0]} as the anchor " if active else "using your approved menu as the anchor "
                result = f"First draft: pilot office group pre-orders {anchor}with one order cutoff and quantity confirmation; keep bulk pricing pending your approval."
            else:
                result = f"Great, I’ll prepare the first draft for {topic} from the details you shared and flag any missing decisions for approval."
        elif any(word in kind for word in ("digest", "research", "regulation", "compliance")):
            result = "Great, I’ll pull together the cited summary and a practical next step based on the update I shared."
        elif "competitor" in kind or "gbp" in kind:
            result = "Great, I’ll prepare the profile checklist using the account details available."
        else:
            result = "Great, I’ll prepare that next step using the details already shared."
        rationale = "Acknowledges intent and immediately advances the action instead of restarting qualification."
    elif "?" in message:
        merchant = state.get("merchant", {})
        perf = merchant.get("performance", {}) if isinstance(merchant, dict) else {}
        lowered_q = lowered
        if "view" in lowered_q and "views" in perf:
            result = f"The account context shows {perf['views']} views over {perf.get('window_days', 30)} days."
        elif "call" in lowered_q and "calls" in perf:
            result = f"The account context shows {perf['calls']} calls over {perf.get('window_days', 30)} days."
        elif "offer" in lowered_q:
            offers = [o.get("title") for o in merchant.get("offers", []) if isinstance(o, dict) and o.get("status") == "active"]
            result = "Active offer in the account context: " + ", ".join(offers) + "." if offers else "I don’t see an active offer in the context I received, so I won’t guess."
        else:
            result = "I don’t have that detail in the supplied context, so I won’t guess. I can help with the update I sent if you tell me which part you mean."
        rationale = "Answers only from the stored context; explicitly marks unavailable facts rather than fabricating."
    elif not message:
        state["ended"] = True
        return {"action": "end", "rationale": "Empty reply; ending without sending another message."}
    else:
        result = "Thanks for letting me know. Would a short summary help, or should I leave it here?"
        rationale = "Responds politely and offers an easy choice without adding unsupported facts."

    history.append({"role": "bot", "body": result})
    reply_cta = "none" if agreed and _text(state.get("trigger", {}).get("kind")) == "active_planning_intent" else "open_ended"
    return {"action": "send", "body": result, "cta": reply_cta, "rationale": rationale}


@app.post("/v1/teardown")
async def teardown() -> dict[str, bool]:
    contexts.clear()
    conversations.clear()
    demo_conversations.clear()
    sent_suppressions.clear()
    return {"cleared": True}
