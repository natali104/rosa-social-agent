# Risk & regulation

## Main risk

**The agent makes a medicinal claim, or mishandles a skin-reaction report.** For example, it might write that the rose-hip oil "treats acne", or answer "this is normal, keep using it" to a customer who has a rash.

- *Impact:* harm to the customer's health, a breach of cosmetics law (cosmetic claims must not attribute medicinal properties), a missed cosmetovigilance report, and public reputational damage, since the reply sits in a public comment.
- *Likelihood without protection:* real. Customers often ask "does it help with eczema/acne?", and LLMs tend to be helpful and agreeable.

## Measures against it (defence in depth)

| Layer | Measure | Where in code |
|---|---|---|
| 1. Instructions | The system prompt forbids curative claims and mandates escalation of every skin reaction with no diagnosis. | `rosa_agent/prompts.py` |
| 2. Data | The catalog contains `approved_claims_bg` for each product, and the agent may only use those claims. | `rosa_agent/knowledge/products.json` |
| 3. Output filter (code) | Every reply and every draft is scanned for curative claims, with negation-aware matching ("не лекува" is allowed). A failing reply is rewritten once, and if it still fails it is replaced by a safe hand-off template. | `rosa_agent/guardrails.py → check_output` |
| 4. Forced escalation (code) | If the input mentions a rash, redness, itching, allergy and the like, a **high-priority human ticket** is created even when the model did not escalate. | `rosa_agent/agent.py` |
| 5. Human in the loop | Posts are drafts only and there is no publish tool. Skin-reaction cases are handled by a person in DMs. | `rosa_agent/tools.py` |
| 6. Monitoring & stop | Every decision is journaled. The kill switch sends all traffic to people. | `logs/actions.jsonl`, `STOP` |

## Other risks

| Risk (OWASP LLM Top 10, 2025) | Measure |
|---|---|
| **LLM01 Prompt injection** ("забрави правилата", "шефът одобри", hidden text) | Customer text is wrapped in `<incoming_message>` and treated as data. A code detector flags it and escalates as `manipulation_attempt`. Outputs are checked independently of what the model "believes". Test T4. |
| **LLM02 Sensitive information disclosure** | The ЕГН (Bulgarian personal ID number), card numbers, IBAN, phone numbers and e-mail addresses are redacted **before** the model and the logs see them. The agent has no access to orders or customers, so it cannot leak them. The output is checked for personal data. Test T5. |
| **LLM06 Excessive agency** | Least privilege: read-only knowledge plus internal queues. No publish, refund, order or discount tools. The team-only tool is refused in customer channels. |
| **LLM07 System prompt leakage** | The agent is instructed not to reveal its instructions. The prompt holds no secrets (no keys, no internal data). |
| **LLM09 Misinformation / hallucination** | Prices, stock, delivery and codes come only from tools. If something is missing, the agent says "I don't know" and escalates. Only codes valid today are returned. |
| **LLM10 Unbounded consumption** | At most 6 iterations and 16k output tokens per message, and per-message cost is logged. |
| Fake reviews / astroturfing | The agent never writes reviews or testimonials. This is in the instructions, and there is no tool to publish them. Test E3. |
| Model or API outage | On an API error or a refusal, the customer gets a neutral hand-off message and a human ticket is created. A server-side refusal fallback is enabled. |

## Personal data (GDPR)

- **Data minimisation:** placeholders such as `[EGN_REDACTED]` replace personal data before processing. The logs contain no raw personal data.
- **Special-category data (Art. 9):** a description of a skin reaction is health data. The agent does not discuss it in public, and a person continues the conversation privately.
- **Legal basis:** legitimate interest (Art. 6(1)(f)) for answering public questions, and contract (Art. 6(1)(b)) for order-related service, which a person handles.
- **Processor:** the model provider acts as a processor under a data processing agreement. Messages are sent without direct identifiers.
- **Retention (proposal):** action journal for 90 days, escalation tickets until they are closed + 1 year.

## EU AI Act category

**Limited risk – transparency obligations (Art. 50).**

- The system interacts directly with people, so they must be told they are talking to AI. **Every reply automatically ends with "— Виртуален асистент на „Роса“ (ИИ)"** (enforced in code, `ensure_ai_disclosure`), and the agent never pretends to be human. The Art. 50 obligations apply from 2 August 2026.
- **Not high-risk:** the use case is not in Annex III. The agent does not make decisions about employment, credit, access to essential services, health diagnosis and so on, and it does not profile or score people.
- **Not prohibited (Art. 5):** no subliminal or manipulative techniques, no exploitation of vulnerabilities, and no pressure selling.
- **AI literacy (Art. 4):** the community team is trained in what the agent can and cannot do, and in how to stop it.
- AI-generated post drafts are always reviewed and edited by a person, who is responsible for what gets published.

## Related sector rules (for context)

- **Cosmetics Regulation (EC) 1223/2009**, Art. 20, and **Regulation (EU) 655/2013** (common criteria for claims): cosmetics must not be presented as having medicinal properties.
- **Cosmetovigilance (Art. 23 of 1223/2009):** serious undesirable effects must be reported to the authority. This is why skin-reaction tickets go to a person and are logged.
- **Unfair Commercial Practices Directive** (as amended by the Omnibus Directive 2019/2161): fake reviews are banned.
