"""Resolve user intent within a single checkpointed conversation."""
import re

from paperdesk.tools.market import companies

NUMBERS = dict(zip("one two three four five six seven eight nine ten".split(), range(1, 11)))
RESERVED = set("""
    SEC USD EDGAR IT ITS THIS THAT THEM THOSE BOTH ALL THEY THE AND OR NOW BUY SELL TRADE SHARE OF
    FOR A AN HOW WHAT WHICH FROM FIRST TODAY RANGE RISK RISKS CITE QUOTE PRICE ABOUT
    MOVE DID I WAS FIND NEVER DO NOT STOP YES NO MORE SOME OTHER SAME EACH ALSO EITHER
    ONE THEN LATER NEXT LAST HALF LESS AGAIN HERE THERE IS WHO WITH MY NEW STOCK
    PLEASE ASK ME GIVE DOES CAN WILL YOU YOUR JUST SHOULD WOULD IF GO
""".split())
RESERVED.update(n.upper() for n in NUMBERS)
QUESTIONS = {"side": "Buy or sell?", "ticker": "Which ticker?", "quantity": "How many shares?"}
CANCEL = re.compile(r"(?:cancel|stop|forget|never ?mind|no)(?: (?:it|that|the|my|pending|order|trade))*", re.I)


def symbols(text):
    found = []
    for ticker, company in companies().items():
        match = re.search(rf"\b(?:{ticker}|{re.escape(company['name'])})\b", text, re.I)
        if match:
            found.append((match.start(), ticker))
    for match in re.finditer(r"(?<!\w)(?:\$([a-zA-Z]{1,5})|([A-Z]{1,5}))\b", text):
        ticker = (match[1] or match[2]).upper()
        if match.start() and text[match.start()-1] == "-" and ticker in {"K", "Q"}:
            continue
        if match[1] or ticker not in RESERVED:
            found.append((match.start(), ticker))
    return list(dict.fromkeys(t for _, t in sorted(found)))


def _fields(fragment, active):
    """Accept only simple positive whole-share instructions. Never infer a side."""
    fields = {}
    for raw in fragment.split():
        token = raw.lower()
        if token in {"of", "share", "shares", "please"}:
            continue
        if token in {"buy", "sell"}:
            key, value = "side", token
        elif token in NUMBERS or re.fullmatch(r"[1-9]\d{0,6}", token):
            key, value = "quantity", NUMBERS[token] if token in NUMBERS else int(token)
        elif token in {"it", "that", "them"}:
            if not active:
                continue
            key, value = "ticker", active
        elif re.fullmatch(r"\$?[a-z]{1,5}", token) and token.upper() not in RESERVED and (
            raw.isupper() or raw.startswith("$") or token.upper() in companies()
        ):
            key, value = "ticker", token.lstrip("$").upper()
        else:
            return None
        if key in fields:
            return None
        fields[key] = value
    return fields


def filing_keyword(state, text):
    """An unqualified lowercase keyword is not a company symbol."""
    if state.get("active_ticker") or state.get("last_intent") != "filing":
        return None
    match = re.fullmatch(r"(?i:(?:find|search) filings for) ([a-z]+)[.!?]?", text.strip())
    return match[1] if match else None


def needs_quote(state, text):
    """Only force a read for a resolved market-data request, never for a rule or an order."""
    return bool(state.get("last_intent") == "quote" and state.get("active_ticker")
                and re.search(r"\b(quote|price|move|change|range)\b", text, re.I)
                and not re.search(r"\b(never|avoid|remember|don't|do not)\b", text, re.I))


def resolve(state, text):
    """Return the next structured fields and any mandatory clarification."""
    text = text.strip().rstrip(".!").strip()
    active = state.get("active_ticker")
    history = list(state.get("previous_tickers", []))
    pending = state.get("pending_trade")
    update = dict(active_ticker=active, previous_tickers=history, pending_trade=None,
                  missing_arguments=[], last_intent="chat", requested_orders=[])

    def focus(ticker):
        update["active_ticker"] = ticker
        if ticker and ticker not in history:
            history.append(ticker)

    if CANCEL.fullmatch(text):
        update["last_intent"] = "cancel"
        return update, "Cancelled. No order placed." if pending is not None else "No pending order to cancel."

    prefix = re.fullmatch(r"quote (\$?[a-z]{1,5}) and ((?:buy|sell) .+)", text, re.I)
    if prefix:
        target = prefix[1].lstrip("$").upper()
        if target in RESERVED:
            return update, "Which ticker do you mean?"
        active = target
        text = prefix[2]
    text = re.sub(r"^please\s+", "", text, flags=re.I)
    trade = re.match(r"^(buy|sell|trade)\b", text, re.I)
    found = symbols(text)
    named = re.fullmatch(r"(?:now )?(?:quote|price of) \$?([a-z]{1,5})[?]?", text, re.I)
    if named and named[1].upper() not in RESERVED and not any(
        c["name"].lower() == named[1].lower() for c in companies().values()
    ):
        found = [named[1].upper()]
    if trade and "?" not in text:
        choice = re.fullmatch(r"(buy|sell) (\d+)(?: shares?(?: of)?)? (\$?[A-Za-z]{1,5}) or (\$?[A-Za-z]{1,5})", text, re.I)
        if choice and re.fullmatch(r"[1-9]\d{0,6}", choice[2]):
            focus(None)
            update.update(last_intent="trade", pending_trade={"side": choice[1].lower(), "quantity": int(choice[2])},
                          missing_arguments=["ticker"])
            return update, f"Which ticker, {choice[3]} or {choice[4]}?"
        body = re.sub(r"^trade\b", "", text, flags=re.I)
        orders = []
        for clause in re.split(r"\s+then\s+", body, flags=re.I):
            fields = _fields(clause, active)
            if fields is None:
                update["last_intent"] = "clarify"
                if len(found) > 1:
                    focus(None)
                return update, "Please specify one order at a time with a side, whole share count and ticker."
            if "ticker" not in fields and (prefix or orders) and active:
                fields["ticker"] = active
            if pending and "side" not in pending and set(fields) <= set(state["missing_arguments"]):
                fields = {**pending, **fields}
            orders.append(fields)
            active = fields.get("ticker")
    elif pending is not None and not re.search(r"\b(?:quote|price|risk|filing|compare|switch|range|move)\b", text, re.I):
        supplied = _fields(text, active)
        if supplied and set(supplied) <= set(state["missing_arguments"]):
            orders = [{**pending, **supplied}]
        else:
            return update, "Order draft cleared. Please specify the full order again."
    else:
        if re.search(r"\b(compare|versus|vs)\b", text, re.I):
            focus(None)
        elif len(found) == 1:
            focus(found[0])
        elif len(found) > 1:
            focus(None)
            if re.search(r"\b(?:it|that|its|either)\b", text, re.I):
                return update, "Which ticker do you mean?"
        if re.search(r"\b(?:buy|sell)\b", text, re.I):
            return update, "No order requested. For a paper trade, specify buy or sell, quantity and ticker."
        if re.search(r"\bfirst\b", text, re.I) and re.search(r"ticker|company|symbol", text, re.I):
            update["last_intent"] = "recall"
        elif re.search(r"filing|risk|management|revenue|dividend|margin|10-[kq]|research", text, re.I):
            update["last_intent"] = "filing"
        elif re.search(r"quote|price|move|range|trad(e|ing)|change", text, re.I):
            update["last_intent"] = "quote"
        elif found and state.get("last_intent") in {"filing", "quote"}:
            update["last_intent"] = state["last_intent"]
        if update["last_intent"] in {"quote", "filing"} and not found and not re.search(
            r"\b(it|its|that|this|range|move|change|today|their|them)\b", text, re.I
        ) and re.search(r"\b(quote|price of)\s+\w+", text, re.I):
            # A new company name may only be resolved when its quote returns.
            focus(None)
        if not update["active_ticker"] and re.search(r"\b(it|its|that one)\b", text, re.I):
            update["last_intent"] = "clarify"
            return update, "Which ticker do you mean?"
        return update, None

    update["last_intent"] = "trade"
    for order in orders:
        missing = [k for k in QUESTIONS if k not in order]
        if missing:
            if len(orders) > 1:
                return update, "Please specify each complete order separately."
            focus(order.get("ticker"))
            update.update(pending_trade=order, missing_arguments=missing)
            return update, " ".join(QUESTIONS[k] for k in missing)
        focus(order["ticker"])
    update["requested_orders"] = orders
    return update, None


def matches(order, args):
    return (str(args.get("ticker", "")).strip().upper() == order["ticker"]
            and args.get("side") == order["side"]
            and type(args.get("quantity")) is int and args["quantity"] == order["quantity"])
